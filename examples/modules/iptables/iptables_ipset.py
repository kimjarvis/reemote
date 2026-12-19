# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage an ipset blacklist on real Ubuntu and RedHat hosts.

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
   it) and carries the ``supports_ipsets`` ``when`` guard: ipset
   mutations need CAP_NET_ADMIN, so the commands ride under root.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

``iptables.ipset`` manages the performance companion to iptables rules:
one ``-m set --match-set`` rule (``iptables.rule``'s ``match_set``
argument) replaces thousands of per-address rules. It is idempotent on
the ``IpSets`` fact: a missing set is created with the requested type
(``-exist`` tolerates a stale fact read), missing entries are added in
sorted order, and an existing set of a *different* type raises
``ValueError`` rather than silently recreating it. Membership is
additive -- entries not listed are left alone; ``present=False`` with
entries removes just those, and with no entries destroys the whole set.
Tuple arguments (not lists) keep every request hashable.

Creating a set changes no packet flow until a rule references it, and
the members here are documentation addresses (RFC 5737 TEST-NET-2/3),
so this example is safe to run against a live host.

Why the probe and skip: an IP set is the one thing here a kernel can simply
not have. The Enterprise Linux 10 demo kernel installs no ipset module, so
every ``ipset`` call on it -- the ``IpSets`` read this operation checks
idempotence against above all -- answers ``Kernel error received: Invalid
argument`` and exits 1. That is a property of the running kernel, not of the
distribution name, so ``main`` probes it control-side first -- one read-only,
elevated ``gather_action`` + ``Shell`` running ``ipset list -n``, the
``dnf_module`` stream probe's shape -- and freezes the hosts that answered as
the table the ``when`` guard below reads. A host whose kernel refused the
probe is skipped instead of failing, so the same script proves set
idempotence where sets exist and exits 0 everywhere.

The deploy yields the same request twice: in the prepare phase (where
nothing is sent) both plan as changes, but in the apply phase the second
request's fresh per-step fact cache sees the created set and both
entries, and reports everything already present.

This example assumes iptables and ipset are already provisioned on every target
host: run the standalone ``provision_iptables.py --inventory inventory.json
--present True`` first. This example does not provision iptables itself. It
makes its own host changes and undoes them: the cleanup deploy destroys the
``blacklist`` set again with ``iptables.ipset present=False`` and no entries
in a ``finally``, so the host is left as found. A cleanup failure is printed
on its own and never masks the deploy's error.

Every request carries the same ``when`` guard, ``supports_ipsets``: the
deploy runs on the hosts the probe listed sets on, while the Alpine host (no
netfilter, never contacted) and a host whose kernel refused the probe each
report a ``[skipped: when guard supports_ipsets]`` line per request instead
-- their plan and log rows stay in lockstep with the elevated ``sudo`` the
eligible hosts use. The inventory is read from the file named by
``--inventory`` (e.g. ``inventory.json``); edit it to target your machines.

Run it with::

    uv run python examples/modules/iptables/iptables_ipset.py --inventory inventory.json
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

#: The capability probe: list the set names only. Read-only, so nothing has to
#: be cleaned up afterwards, and it still has to run as root -- an unprivileged
#: ``ipset list`` is refused by every host here, supported or not, and would
#: report a working kernel as a broken one.
IPSET_PROBE_COMMAND = "ipset list -n"

#: Hosts the probe found able to list (and so to create and fill) IP sets,
#: frozen by ``main`` before either deploy phase. Empty at import (the offline
#: harness builds the documented requests and the guard skips every one of
#: them), and stable across prepare and apply, so the determinism check never
#: sees a mutating argument.
IPSET_HOSTS: set[str] = set()


def supports_ipsets(host: Host) -> bool:
    """``when`` guard: a host whose kernel served the probe's ``ipset`` listing.

    Reads only stable data -- the pre-deployment probe table -- never a
    mutable fact, and stays a module-level function, so the prepare and apply
    phases reach the same skip decision. ``main`` adds a host to the table only
    when the elevated listing exited 0, which covers the family question too:
    an Alpine host is never contacted by the probe (no netfilter, no ``ipset``)
    and so is never a key here, and is skipped by this guard like any other
    unsupported host.
    """
    return host.name in IPSET_HOSTS


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the blacklist set and its two members twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    ipset create/add need CAP_NET_ADMIN, so every request is flagged
    ``sudo=True`` and carries ``when=supports_ipsets`` -- Alpine's kernel has
    no netfilter at all, and an Enterprise Linux 10 one no ipset module for
    the commands to talk to.
    """
    yield op(
        iptables.ipset,
        name="Ensure the blacklist ipset and its entries",
        set_name="blacklist",
        set_type="hash:ip",
        entries=("192.0.2.10", "198.51.100.23"),
        sudo=True,
        when=supports_ipsets,
    )
    yield op(
        iptables.ipset,
        name="Ensure the blacklist ipset and its entries (again)",
        set_name="blacklist",
        set_type="hash:ip",
        entries=("192.0.2.10", "198.51.100.23"),
        sudo=True,
        when=supports_ipsets,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Destroy the blacklist ipset again (``present=False``, no entries).

    With no entries listed, ``iptables.ipset present=False`` removes the
    whole set; an absent set is a no-op, so the shared host is left as found
    even if the deploy never created it. The set is example-owned and no
    rule references it, so destroying it is safe.
    """
    yield op(
        iptables.ipset,
        name="Remove the blacklist ipset",
        set_name="blacklist",
        present=False,
        sudo=True,
        when=supports_ipsets,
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

        # Control-side probe: list the sets on every netfilter host, so the
        # deploy below runs only where the kernel answers ``ipset`` at all.
        # Alpine hosts are never contacted here, only skipped by the deploy
        # guard. ``gather_action`` closes the connections it opened; ``run``
        # below re-connects its own hosts. The listing needs root -- an
        # unprivileged one fails on a supported host too -- hence ``sudo``.
        probe_entries = [
            entry for entry in inventory if entry["family"] in ("Ubuntu", "RedHat")
        ]
        if probe_entries:
            print("\n== ipset probe (ipset list -n) ==")
            probe_hosts = [Host.from_inventory(entry) for entry in probe_entries]
            probe = await gather_action(
                probe_hosts, Shell, command=IPSET_PROBE_COMMAND, sudo=True
            )
            for entry in probe_entries:
                result = probe.get(entry["host"])
                if result is None or result["exit_status"]:
                    print(
                        f"{entry['host']}: the kernel refuses ipset -- skipping "
                        "this host"
                    )
                    continue
                IPSET_HOSTS.add(entry["host"])
                print(f"{entry['host']}: ipset sets listable")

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