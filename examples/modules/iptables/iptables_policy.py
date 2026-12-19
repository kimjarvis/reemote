# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: set a built-in chain's default policy on real Ubuntu and RedHat hosts.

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

``iptables.policy`` is the standalone policy surface (the baseline couples
policy setting to ``iptables.chain``): it validates the policy word
against ACCEPT/DROP/QUEUE/RETURN, reads the ``IptablesChains`` fact and
yields ``-P`` only when the chain's current policy differs. The target
here is FORWARD -- the routed-traffic chain a non-router host can safely
default to DROP. INPUT is deliberately left alone: dropping INPUT
without first allowing SSH would lock the deploy out of its own hosts.

**This example is compile-checked by the test suite, not executed
against the shared demo hosts**: changing a live firewall's default
policy is an operator decision, not a demo side effect. Run it only
against hosts whose intended policy you have verified.

The deploy yields the same policy request twice: in the prepare phase
(where nothing is sent) both plan as changes, but in the apply phase the
second request's fresh per-step fact cache sees the first ``-P`` and
reports the policy is already DROP.

This example assumes iptables and ipset are already provisioned on every
target host: run the standalone ``provision_iptables.py --inventory
inventory.json --present True`` first. This example does not provision
iptables itself. It makes its own host changes and undoes them: the cleanup
deploy restores the FORWARD chain's policy to ACCEPT (``-P FORWARD ACCEPT``)
in a ``finally``. That assumes the host's FORWARD policy was ACCEPT before
the run -- the conventional default on both demo families -- because no fact
snapshots the previous policy. A cleanup failure is printed on its own and
never masks the deploy's error.

Every request carries the same ``when`` guard, ``is_iptables_host``: the
deploy runs on the Ubuntu and RedHat hosts, while the Alpine host has no
netfilter and reports a ``[skipped: when guard is_iptables_host]`` line
per request instead -- its plan and log rows stay in lockstep with the
elevated ``sudo`` the Ubuntu and RedHat hosts use. The inventory is read
from the file named by ``--inventory`` (e.g. ``inventory.json``); edit it to
target your machines.

Run it with::

    uv run python examples/modules/iptables/iptables_policy.py --inventory inventory.json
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
    """Set the FORWARD policy to DROP twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    iptables -P needs CAP_NET_ADMIN, so every request is flagged
    ``sudo=True`` and carries ``when=is_iptables_host`` -- Alpine's kernel has
    no netfilter for the commands to talk to.
    """
    yield op(
        iptables.policy,
        name="Drop forwarded traffic by default",
        chain="FORWARD",
        policy="DROP",
        sudo=True,
        when=is_iptables_host,
    )
    yield op(
        iptables.policy,
        name="Drop forwarded traffic by default (again)",
        chain="FORWARD",
        policy="DROP",
        sudo=True,
        when=is_iptables_host,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Restore the FORWARD chain's policy to ACCEPT.

    The inverse of :func:`deploy`'s ``policy="DROP"``: ``iptables.policy``
    yields ``-P FORWARD ACCEPT`` only when the chain's current policy differs,
    so an already-ACCEPT host is a no-op. This assumes the host's prior
    policy was ACCEPT (the conventional default); no fact snapshots the
    previous word.
    """
    yield op(
        iptables.policy,
        name="Restore the FORWARD policy to ACCEPT",
        chain="FORWARD",
        policy="ACCEPT",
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