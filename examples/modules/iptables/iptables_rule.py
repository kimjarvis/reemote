# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a rate-limited SSH rule with typed match extensions on real Ubuntu and RedHat hosts.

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
   it) and carries the ``is_iptables_host`` ``when`` guard: iptables
   mutations need CAP_NET_ADMIN, so the commands ride under root.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

``iptables.rule`` mirrors the baseline's operation and extends it with
first-class match extensions (the typed-matcher decision): ``limit``/
``limit_burst`` rate limiting renders ``-m limit``, ``ctstate`` renders
``-m conntrack --ctstate``, ``destination_ports``/``source_ports`` render
multiport matches, ``match_set`` an ipset match, and ``comment`` the
comment match. No raw ``extras`` string is needed for any of them: each
is folded into the same sorted-pair comparison the baseline's port
shortcuts use, so the rule definition read back from ``iptables-save``
compares order-independently and the operation stays idempotent. Tuple
arguments (not lists) keep every request hashable.

Why the ``limit`` matcher here: the Enterprise Linux 10 demo host's running
kernel ships no ``xt_*`` match module at all -- they arrive in
``kernel-modules-extra``, installed there only for its other kernel -- so
that release's iptables (nf_tables backend) has no compat matcher to load
and rejects ``-m conntrack``, ``-m comment`` and ``-m multiport`` rules with
exit 4, the exact rules EL 9 accepted. ``-m limit`` needs no module: it
translates to a native nft limit expression, so the demonstrated rule lands
on every target version whatever its kernel owns; pass ``limit="5/min"`` in
the abbreviated form because that is what ``iptables-save`` echoes on both,
and the round trip compares literally.

The rule here accepts a rate-limited stream of SSH traffic. Adding an
ACCEPT rule only widens what is allowed -- it never drops the deploy's
own SSH session -- so this example is safe to run against a live host.

The deploy yields the same rule request twice: in the prepare phase
(where nothing is sent) both plan as changes, but in the apply phase the
second request's fresh per-step fact cache sees the first ``-A`` and
reports the rule exists.

This example assumes iptables and ipset are already provisioned on every
target host: run the standalone ``provision_iptables.py --inventory
inventory.json --present True`` first. This example does not provision
iptables itself. It makes its own host changes and undoes them: the cleanup
deploy removes the same rate-limited SSH ACCEPT rule again with
``present=False`` (``-D``) in a ``finally``, so the host's ruleset is left
as found. A cleanup failure is printed on its own and never masks the
deploy's error.

Every request carries the same ``when`` guard, ``is_iptables_host``: the
deploy runs on the Ubuntu and RedHat hosts, while the Alpine host has no
netfilter and reports a ``[skipped: when guard is_iptables_host]`` line
per request instead -- its plan and log rows stay in lockstep with the
elevated ``sudo`` the Ubuntu and RedHat hosts use. The inventory is read
from the file named by ``--inventory`` (e.g. ``inventory.json``); edit it to
target your machines.

Run it with::

    uv run python examples/modules/iptables/iptables_rule.py --inventory inventory.json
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
    format_log,
    format_plan,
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


def is_iptables_host(host: Host) -> bool:
    """``when`` guard: the host is in the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The iptables
    module drives the netfilter ``iptables``/``ipset`` clients; the
    ``"Alpine"`` family has no netfilter and is skipped on purpose.
    """
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the rate-limited SSH ACCEPT rule twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    iptables -A needs CAP_NET_ADMIN, so every request is flagged
    ``sudo=True`` and carries ``when=is_iptables_host`` -- Alpine's kernel has
    no netfilter for the commands to talk to.
    """
    yield op(
        iptables.rule,
        name="Allow rate-limited SSH traffic",
        chain="INPUT",
        jump="ACCEPT",
        protocol="tcp",
        destination_port=22,
        limit="5/min",
        limit_burst=10,
        sudo=True,
        when=is_iptables_host,
    )
    yield op(
        iptables.rule,
        name="Allow rate-limited SSH traffic (again)",
        chain="INPUT",
        jump="ACCEPT",
        protocol="tcp",
        destination_port=22,
        limit="5/min",
        limit_burst=10,
        sudo=True,
        when=is_iptables_host,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the rate-limited SSH ACCEPT rule again (``present=False``).

    The same match arguments as :func:`deploy`, with ``present=False`` so
    ``iptables.rule`` deletes the rule with ``-D``; an absent rule is a no-op,
    so the shared host is left as found even if the deploy never landed it.
    """
    yield op(
        iptables.rule,
        name="Remove the rate-limited SSH rule",
        chain="INPUT",
        jump="ACCEPT",
        present=False,
        protocol="tcp",
        destination_port=22,
        limit="5/min",
        limit_burst=10,
        sudo=True,
        when=is_iptables_host,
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