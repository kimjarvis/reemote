# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: allow ICMP/ICMPv6 with typed matchers on real Ubuntu and RedHat hosts.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**
(asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which is
   exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects. Every request is elevated (``sudo`` -- both target families ship
   it) and carries the ``supports_icmp_matchers`` ``when`` guard: iptables
   mutations need CAP_NET_ADMIN, so the commands ride under root.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

ICMP is the one matcher class a firewall ruleset cannot do without --
ping, and on IPv6 the neighbour-discovery and router-advertisement types
SLAAC depends on -- and it is exactly where a naive ``-m <protocol>``
guess breaks idempotence (issue #49). ``iptables.rule`` now carries typed
ICMP matchers: ``icmp_type`` for IPv4 ``-p icmp`` and
``icmpv6_type``/``icmpv6_code`` for IPv6 ``-p ipv6-icmp``. A symbolic
type (``echo-request``) is normalized to the numeric form
``iptables-save`` prints (``8``), and the protocol match module is looked
up rather than guessed, so ``-p ipv6-icmp`` records ``-m icmp6`` -- the
rule definition read back from the fact compares equal and the operation
converges instead of re-appending on every deploy.

Why the probe and skip: this matcher class has no version-common rule to
fall back to. Enterprise Linux 10 kernels carry no ``xt_icmp`` module and
their iptables (nf_tables backend) rejects ``--icmp-type`` /
``--icmpv6-type`` matches with exit 4 -- the exact rules EL 9 accepted --
while a bare ``-p icmp``/``-p ipv6-icmp`` rule demonstrates nothing here
(and never converges, because ``iptables-save`` omits the ``-m`` token an
options-free protocol rule's definition carries). So ``main`` first reads
each RedHat host's ``/etc/os-release`` control-side -- one read-only
``gather_action`` + ``Shell``, like the ``dnf_module`` stream probe -- and
only deploys the ICMP rules on hosts whose distribution major is below 10
(plus every Ubuntu host). An EL10-style host is skipped cleanly by the
``supports_icmp_matchers`` guard, so the same script proves the matcher
round trip on EL 9 and exits 0 on EL10 with every step rendered as a skip.

The script allows IPv4 ping and the IPv6 echo plus SLAAC types, each
request yielded twice: in the prepare phase (where nothing is sent) both
plan as changes, but in the apply phase the second request's fresh
per-step fact cache sees the first ``-A`` and reports the rule exists.
Adding ACCEPT rules only widens what is allowed -- it never drops the
deploy's own SSH session -- so this example is safe to run live.

This example assumes iptables and ipset are already provisioned on every target
host: run the standalone ``provision_iptables.py --inventory inventory.json
--present True`` first. This example does not provision iptables itself. It
makes its own host changes and undoes them: the cleanup deploy removes the
IPv4 echo-request rule and the six IPv6 SLAAC/echo rules again with
``present=False`` (``-D``) in a ``finally``, so the host's ruleset is left as
found. A cleanup failure is printed on its own and never masks the deploy's
error.

Every request carries the same ``when`` guard, ``supports_icmp_matchers``:
the deploy runs on the Ubuntu and pre-EL10 RedHat hosts, while the Alpine
host has no netfilter and an Enterprise Linux 10 host has no ICMP match
module; both report a ``[skipped: when guard supports_icmp_matchers]``
line per request instead -- their plan and log rows stay in lockstep with
the elevated ``sudo`` the eligible hosts use. The inventory is read from the
file named by ``--inventory`` (e.g. ``inventory.json``); edit it to target
your machines.

Run it with::

    uv run python examples/modules/iptables/iptables_rule_icmp.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    format_log,
    format_plan,
    gather_action,
    iptables,
    op,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_iptables`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_iptables import inventory_parser

# The ICMPv6 types SLAAC and ping need, by their symbolic iptables names.
# Each normalizes to its numeric code (128..136) so the rule converges.
ICMPV6_SLAAC_TYPES = (
    "echo-request",
    "echo-reply",
    "router-solicitation",
    "router-advertisement",
    "neighbour-solicitation",
    "neighbour-advertisement",
)

#: World-readable distro identification, probed once per RedHat host ahead
#: of the deploy (unprivileged, like the ``LinuxDistribution`` reading of
#: ``/etc/os-release`` the EL-major discrimination convention uses).
OS_RELEASE_COMMAND = "cat /etc/os-release"

#: The distribution major version whose kernel dropped the ``xt_icmp``
#: match module (Enterprise Linux 10; AlmaLinux/RHEL 10 report 10).
ICMP_MIN_UNSUPPORTED_MAJOR = 10

#: Hosts the ICMP matchers were verified to serve, frozen by ``main``
#: before either deploy phase. Empty at import (the offline harness builds
#: the documented requests and the guard skips every one of them), and
#: stable across prepare and apply, so the determinism check never sees a
#: mutating argument.
ICMP_HOSTS: set[str] = set()


def os_release_major(stdout: str) -> int | None:
    """The ``VERSION_ID`` major number from ``/etc/os-release`` text.

    ``None`` when the file carries no numeric ``VERSION_ID`` -- the caller's
    signal to treat the host as unsupported rather than guess.
    """
    for line in stdout.splitlines():
        key, _, value = line.partition("=")
        if key == "VERSION_ID":
            version = value.strip().strip('"')
            head = version.split(".", 1)[0]
            return int(head) if head.isdigit() else None
    return None


def supports_icmp_matchers(host: Host) -> bool:
    """``when`` guard: a host whose netfilter serves typed ICMP matches.

    Reads only stable data -- ``host.family`` from the static inventory
    entry and the pre-deployment probe table -- never a mutable fact, and
    stays a module-level function, so the prepare and apply phases reach
    the same skip decision. Ubuntu hosts join the table unconditionally
    (their iptables ships the match modules); a RedHat host joins only if
    the probe read a major version below
    ``ICMP_MIN_UNSUPPORTED_MAJOR``; Alpine has no netfilter and is never
    probed nor added.
    """
    return host.name in ICMP_HOSTS


def deploy(host: Host) -> Generator[OperationRequest]:
    """Allow IPv4 ping and the IPv6 SLAAC/echo types, each twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    iptables -A needs CAP_NET_ADMIN, so every request is flagged
    ``sudo=True`` and carries ``when=supports_icmp_matchers`` -- Alpine's
    kernel has no netfilter and an EL10 kernel no ``xt_icmp`` module for
    the commands to talk to.
    """
    # IPv4 ping: -p icmp --icmp-type echo-request, normalized to 8.
    for _ in range(2):
        yield op(
            iptables.rule,
            name="Allow IPv4 ICMP echo-request (ping)",
            chain="INPUT",
            jump="ACCEPT",
            protocol="icmp",
            icmp_type="echo-request",
            sudo=True,
            when=supports_icmp_matchers,
        )
    # IPv6: the echo plus neighbour-discovery/router types SLAAC needs.
    # -p ipv6-icmp loads the icmp6 match module, recorded so each rule
    # converges against ip6tables-save instead of re-appending.
    for icmpv6_type in ICMPV6_SLAAC_TYPES:
        for _ in range(2):
            yield op(
                iptables.rule,
                name=f"Allow IPv6 ICMPv6 {icmpv6_type}",
                chain="INPUT",
                jump="ACCEPT",
                version=6,
                protocol="ipv6-icmp",
                icmpv6_type=icmpv6_type,
                sudo=True,
                when=supports_icmp_matchers,
            )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the ICMP/ICMPv6 rules again (``present=False``).

    Removes exactly the rules :func:`deploy` adds -- the IPv4 echo-request
    rule and the six IPv6 SLAAC/echo rules -- with ``present=False`` so
    ``iptables.rule`` deletes each with ``-D``; an absent rule is a no-op,
    so the shared host is left as found even if the deploy never landed it.
    """
    yield op(
        iptables.rule,
        name="Remove the IPv4 ICMP echo-request rule",
        chain="INPUT",
        jump="ACCEPT",
        present=False,
        protocol="icmp",
        icmp_type="echo-request",
        sudo=True,
        when=supports_icmp_matchers,
    )
    for icmpv6_type in ICMPV6_SLAAC_TYPES:
        yield op(
            iptables.rule,
            name=f"Remove the IPv6 ICMPv6 {icmpv6_type} rule",
            chain="INPUT",
            jump="ACCEPT",
            present=False,
            version=6,
            protocol="ipv6-icmp",
            icmpv6_type=icmpv6_type,
            sudo=True,
            when=supports_icmp_matchers,
        )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Control-side probe: Ubuntu hosts serve typed ICMP matches
        # outright; a RedHat host joins only if /etc/os-release reports a
        # major version whose kernel still ships xt_icmp. Alpine hosts are
        # never contacted here, only skipped by the deploy guard.
        # ``gather_action`` closes the connections it opened; ``run`` below
        # re-connects its own hosts.
        probe_entries = [
            entry
            for entry in inventory
            if entry["family"] in ("Ubuntu", "RedHat")
        ]
        print("\n== ICMP matcher probe (/etc/os-release) ==")
        redhat_entries = [entry for entry in probe_entries if entry["family"] == "RedHat"]
        for entry in probe_entries:
            if entry["family"] == "Ubuntu":
                ICMP_HOSTS.add(entry["host"])
                print(f"{entry['host']}: Ubuntu, typed ICMP matches supported")
        if redhat_entries:
            probe_hosts = [Host.from_inventory(entry) for entry in redhat_entries]
            probe = await gather_action(probe_hosts, Shell, command=OS_RELEASE_COMMAND)
            for entry in redhat_entries:
                result = probe.get(entry["host"])
                major = os_release_major(result["stdout"] if result else "")
                if major is None or major >= ICMP_MIN_UNSUPPORTED_MAJOR:
                    print(
                        f"{entry['host']}: distribution major {major} has no "
                        "xt_icmp match module -- skipping this host"
                    )
                    continue
                ICMP_HOSTS.add(entry["host"])
                print(f"{entry['host']}: distribution major {major}, supported")

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Undo this example's host changes whatever happened above (see
            # cleanup()). A cleanup failure must not replace the deploy's own
            # error: print it and exit non-zero only when the deploy itself
            # succeeded.
            print("\n== Cleanup pass (undo the example) ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
