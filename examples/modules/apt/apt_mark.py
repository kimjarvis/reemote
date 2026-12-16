# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Hold apt packages back from upgrades with ``apt-mark hold``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information (address, username and client
   key), which is exactly what JSON expresses -- and validate it up front with
   ``validate_inventory``, so a malformed file fails with an ``InventoryError`` naming
   the offending entry before any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan without touching any host).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes. The inventory is read
from the file named by ``--inventory`` (e.g. ``inventory.json``); edit that file to
target your machines.

The example reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``) and assumes the module's supporting software is already
provisioned with ``provision_apt.py --inventory inventory.json --present True``;
it does not provision it itself. ``--check`` (``-c``) stops after the dry plan
without touching any host.

``apt.mark`` is a reemote original: the baseline ships no operation managing
package hold states. A held package is skipped by ``apt upgrade`` /
``apt.dist_upgrade`` until it is released again, which is how a deploy
pins critical packages at their current version without uninstalling
anything. The operation is idempotent on the ``AptHeldPackages`` fact
(``apt-mark showhold``): ``held=True`` marks only the requested names not
already held, ``held=False`` releases only the names currently held
(``apt-mark unhold``), and a request whose names are all in the wanted
state is a no-op. The script yields the *same* hold request twice to show
that idempotence across the two phases: the prepare phase plans both as
changes (nothing is sent yet), while the apply phase holds on the first
and reports the second as a no-op, because the fresh per-step fact cache
re-reads ``showhold`` against the updated marks. A read-only
``AptHeldPackages`` snapshot taken before the run tells the script which
critical names were already held: a third request then releases only the
holds this example added (``held=False``), so the example is
*self-restoring* relative to its own marks -- a pre-existing hold is left in
place, and the third request is yielded only when there is something to
release. That matters because the shared-host example sweep runs every
example over the same hosts -- a lingering hold on ``tree`` would make the
later ``apt_packages.py`` example fail to install it (``apt-get install``
refuses a held package), so the hold-then-release cycle keeps the sweep
clean.

Marking writes to the root-owned dpkg database, so the requests are
flagged ``sudo=True`` and the driver elevates their commands. Pair this
with ``apt_upgrade.py``'s ``apt.upgrade`` to compose the
hold-then-patch flow: everything except the held packages upgrades, and
the closing ``held=False`` request releases the holds this example added.

Like the other apt examples, every request carries ``when=is_ubuntu``: the
predicate reads only static inventory data (``host.family``) and is a stable
module-level function, so both phases reach the same skip decision. The
driver skips a rejected request without materializing it -- neither the
``apt-mark hold`` command nor the ``AptHeldPackages`` fact behind it runs
on a non-Ubuntu host -- and plan and log render
``[skipped: when guard is_ubuntu]``. The inventory file holds hosts in the
``"Ubuntu"`` family alongside hosts in other families, so each run holds on
the Ubuntu hosts and skips every other one.

Run it with::

    uv run python examples/modules/apt/apt_mark.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    AptHeldPackages,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apt,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The apt provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_apt`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_apt import inventory_parser

# The packages to keep out of upgrades -- the same baseline names the
# apt_packages.py example installs. A module-level tuple, so the request
# kwargs are hashable and identical in the prepare and apply phases.
CRITICAL_PACKAGES = ("htop", "tree")


def is_ubuntu(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. apt itself is the reason for the guard: on a
    non-Ubuntu host every request below would fail on a missing ``apt-mark``
    binary, so the driver skips them all instead.
    """
    return host.family == "Ubuntu"


async def _read_snapshot(
    inventory: list[dict[str, Any]],
) -> dict[str, frozenset[str]]:
    """One unprivileged ``AptHeldPackages`` pass over the Ubuntu hosts only.

    Maps each Ubuntu host name to the set of ``CRITICAL_PACKAGES`` already
    held before the run. ``gather_fact`` has no ``when`` parameter, so the
    predicate filters the materialized hosts before the fan-out -- a skipped
    host is never connected, exactly as a skipped request is never
    materialized. Every connection opened here is closed again, whatever the
    gather raises.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        ubuntu_hosts = [host for host in hosts if is_ubuntu(host)]
        held = await gather_fact(ubuntu_hosts, AptHeldPackages)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return {
        host.name: frozenset(
            entry["name"]
            for entry in held[host.name]
            if entry["name"] in CRITICAL_PACKAGES
        )
        for host in ubuntu_hosts
    }


def make_deploy(
    snapshot: dict[str, frozenset[str]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy factory: hold the critical packages twice, then release new holds.

    *snapshot* maps each Ubuntu host name to the critical package names already
    held before the run. The returned generator looks the host up in that plain
    mapping, so both phases schedule identically: the two hold requests always
    run (the second a no-op in the apply phase), and the closing release carries
    only names this example itself held -- any pre-existing hold stays in place.
    """

    def hold_packages(host: Host) -> Generator[OperationRequest]:
        prior_held = snapshot.get(host.name, frozenset())
        yield op(
            apt.mark,
            name="Hold critical packages",
            packages=CRITICAL_PACKAGES,
            sudo=True,
            when=is_ubuntu,
        )
        yield op(
            apt.mark,
            name="Re-run hold (no-op)",
            packages=CRITICAL_PACKAGES,
            sudo=True,
            when=is_ubuntu,
        )
        to_release = tuple(pkg for pkg in CRITICAL_PACKAGES if pkg not in prior_held)
        if to_release:
            yield op(
                apt.mark,
                name="Release the critical packages this example held",
                packages=to_release,
                held=False,
                sudo=True,
                when=is_ubuntu,
            )

    return hold_packages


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

        # The snapshot, taken before anything is written: which holds were
        # already present decides what the example releases again.
        snapshot = await _read_snapshot(inventory)
        skipped = sorted(
            entry["host"] for entry in inventory if entry["host"] not in snapshot
        )
        if skipped:
            print("== Skipped (when guard is_ubuntu): " + ", ".join(skipped) + " ==")
        if not snapshot:
            print("\n== No host in the 'Ubuntu' family; nothing to do ==")
            return

        # Build the deploy ONCE before either phase of either run so it closes
        # over the frozen pre-run snapshot.
        deploy = make_deploy(snapshot)

        # --dry: prepare phase only. Facts are still gathered over SSH (the
        # showhold read is read-only) so the plan reflects each host's real
        # pre-deployment state; no command that mutates a host is sent.
        # A request the ``when`` guard rejects is planned as
        # [skipped: when guard is_ubuntu] without materializing it, so its
        # fact is not read on that host either.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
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