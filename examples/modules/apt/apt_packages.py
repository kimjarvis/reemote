# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install packages by name with version-pin idempotence.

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
real, and ``run`` closes those connections when it finishes. The inventory is read from
the file named by ``--inventory`` (e.g. ``inventory.json``); edit that file to target
your machines.

The example assumes the module's supporting software is already provisioned with
``provision_apt.py --inventory inventory.json --present True``; it does not
provision it itself. ``--check`` (``-c``) stops after the dry plan without
touching any host.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``apt.packages`` installs (or with ``present=False`` removes) packages by
name -- here two small CLI utilities, the kind of baseline tooling a deploy
ensures on every machine. It reads the installed versions through the
``AptPackages`` fact and installs only what is missing, so re-running is a
no-op. A name can be pinned as ``<pkg>=<version>``: a pin counts as present
only when an installed version satisfies it -- verbatim for a literal pin
(the baseline's ``ensure_packages`` version match), by ``fnmatch`` for a
wildcard pin such as ``nodejs=16.*``, Ansible's ``apt`` spelling, so "any
16.x" converges on the second pass instead of reinstalling every run (issue
#41). ``latest=True`` would additionally upgrade installed,
unpinned names that have a pending upgrade (the ``AptUpgradable`` fact
gates it, so a converged host is a no-op -- Ansible's ``state=latest``);
``update=True`` runs a
stateless ``apt-get update`` first, and ``upgrade=True`` an
``apt-get upgrade`` gated by the ``SimulateOperationWillChange`` simulation,
exactly like ``apt.dist_upgrade``. ``default_release`` would add apt's
``-t <release>`` to the install -- and, unlike a raw ``extra_install_args``,
to the ``latest`` upgrade too -- so unpinned names resolve their candidate
from a target release; this example leaves it unset, since the demo host's
own release is already apt's default. ``cache_valid_time`` (Ansible's ``apt``
module option of the same name) gates the ``update=True`` prefix on the
in-namespace ``AptUpdateStamp`` fact -- the mtime of
``/var/lib/apt/periodic/update-success-stamp``, which ``apt-get update``
itself touches on success -- so a stamp at most ``cache_valid_time`` seconds
old (compared against the controller's UTC clock) skips the update with
reason ``apt update skipped, cache is fresh``; ``0`` (the default) keeps the
always-update behaviour, and a missing or unreadable stamp counts as stale.
The example leaves it unset since it does not combine ``update=True`` with a
freshness gate. The baseline's ``cache_time`` keyword is still absorbed by
``**kwargs`` with no effect -- the first-class spelling is
``cache_valid_time``, matching Ansible. The baseline's ``force`` option
(``--force-yes``) is dropped as deprecated, the same decision as ``apt.deb``.

The script yields the *same* install request twice to show that idempotence
across the two phases: the prepare phase plans both as changes (nothing is
installed yet, so both compare against the same pre-deployment state), while
the apply phase installs on the first and reports the second as a no-op,
because the fresh per-step fact cache now sees the packages the first step
installed. A read-only ``AptPackages`` snapshot taken before the run tells
the example which baseline packages it installed itself: the deploy then
yields the removal direction (``present=False``) twice for only those names
-- the first removes them and the second is a no-op once the fresh fact
cache reports them gone -- and a cleanup run in a ``finally`` repeats that
removal as a safety net if the deploy fails partway. Packages that were
already installed before the run are left in place and never removed. The
deploy is therefore self-restoring relative to what it installed.

Installing packages writes to the root-owned dpkg database, so the requests
are flagged ``sudo=True`` and the driver elevates their commands.

Every request also carries ``when=is_ubuntu``, the declarative eligibility guard (see
``examples/demonstrations/composition/composed_when_guard.py``). Two rules make it
deterministic: the predicate reads only **static** inventory data -- ``host.family``,
set by the ``"family"`` key of the inventory entry -- never a mutable fact, and it is a
stable module-level function, so the prepare and apply phases reach the same skip
decision. ``when`` is a meta-parameter like ``sudo``: captured on the request, never
forwarded to the operation, and skipped by the *driver*, so every host keeps the
identical two-request schedule (no ``if`` in the deploy body) and each request still
consumes its lockstep slot. On a host the guard rejects, the plan and the run log render
the step as ``[skipped: when guard is_ubuntu]`` and none of its commands -- nor the
``AptPackages`` fact behind it -- is materialized at all, which is exactly why a package
manager's operations must be guarded rather than run blind on a host without ``apt``.
The inventory file holds hosts in the ``"Ubuntu"`` family alongside hosts in
other families, so the run visibly installs and removes on the Ubuntu hosts
and skips every other one.

Guarding per request is the operation-side counterpart of what the read-only
fact example ``apt_apt_packages.py`` does for a gather: ``gather_fact`` takes
no ``when`` parameter, so there the predicate filters the host list before
the fan-out, while a deploy request carries the guard itself and the driver
skips it per host.

Run it with::

    uv run python examples/modules/apt/apt_packages.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    AptPackages,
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

# The packages to ensure, as a tuple -- OperationRequest kwargs must stay
# hashable. Shared by both requests below so they carry identical operation
# kwargs (only the log ``name`` differs).
BASELINE_PACKAGES = ("htop", "tree")


def is_ubuntu(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. apt itself is the reason for the guard: on a
    non-Ubuntu host every request below would fail on a missing ``apt-get``
    binary, so the driver skips them all instead.
    """
    return host.family == "Ubuntu"


async def _read_snapshot(
    inventory: list[dict[str, Any]],
) -> dict[str, frozenset[str]]:
    """One unprivileged ``AptPackages`` pass over the Ubuntu hosts only.

    Maps each Ubuntu host name to the set of ``BASELINE_PACKAGES`` already
    installed before the run. ``gather_fact`` has no ``when`` parameter, so the
    predicate filters the materialized hosts before the fan-out -- a skipped
    host is never connected, exactly as a skipped request is never
    materialized. Every connection opened here is closed again, whatever the
    gather raises.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        ubuntu_hosts = [host for host in hosts if is_ubuntu(host)]
        installed = await gather_fact(ubuntu_hosts, AptPackages)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return {
        host.name: frozenset(
            entry["name"]
            for entry in installed[host.name]
            if entry["name"] in BASELINE_PACKAGES
        )
        for host in ubuntu_hosts
    }


def make_deploy(
    snapshot: dict[str, frozenset[str]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy factory: install the baseline packages, then remove only the new ones.

    *snapshot* maps each Ubuntu host name to the baseline package names that
    were already installed before the run. The returned generator looks the
    host up in that plain mapping, so both phases schedule identically: the two
    install requests always run (the second a no-op in the apply phase), and
    the removal requests carry only names the example installed itself --
    packages present before the run are left untouched.
    """

    def deploy_packages(host: Host) -> Generator[OperationRequest]:
        preinstalled = snapshot.get(host.name, frozenset())
        yield op(
            apt.packages,
            name="Install baseline packages",
            packages=BASELINE_PACKAGES,
            sudo=True,
            when=is_ubuntu,
        )
        yield op(
            apt.packages,
            name="Re-install baseline packages (no-op)",
            packages=BASELINE_PACKAGES,
            sudo=True,
            when=is_ubuntu,
        )
        to_remove = tuple(pkg for pkg in BASELINE_PACKAGES if pkg not in preinstalled)
        if to_remove:
            yield op(
                apt.packages,
                name="Remove the baseline packages this example installed",
                packages=to_remove,
                present=False,
                sudo=True,
                when=is_ubuntu,
            )
            yield op(
                apt.packages,
                name="Re-remove the example packages (no-op)",
                packages=to_remove,
                present=False,
                sudo=True,
                when=is_ubuntu,
            )

    return deploy_packages


def build_cleanup(
    snapshot: dict[str, frozenset[str]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: remove the packages this example installed as a safety net.

    The deploy already removes them at the end; repeating the removal in a
    ``finally`` guarantees a partial deploy leaves nothing behind. Only names
    that were absent from the pre-run *snapshot* are removed, so a package the
    host already had is left untouched.
    """

    def cleanup_packages(host: Host) -> Generator[OperationRequest]:
        preinstalled = snapshot.get(host.name, frozenset())
        to_remove = tuple(pkg for pkg in BASELINE_PACKAGES if pkg not in preinstalled)
        if not to_remove:
            return
        yield op(
            apt.packages,
            name="Remove the baseline packages this example installed",
            packages=to_remove,
            present=False,
            sudo=True,
            when=is_ubuntu,
        )

    return cleanup_packages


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

        # The snapshot, taken before anything is written: which baseline
        # packages were already installed decides what the example removes.
        snapshot = await _read_snapshot(inventory)
        skipped = sorted(
            entry["host"] for entry in inventory if entry["host"] not in snapshot
        )
        if skipped:
            print("== Skipped (when guard is_ubuntu): " + ", ".join(skipped) + " ==")
        if not snapshot:
            print("\n== No host in the 'Ubuntu' family; nothing to do ==")
            return

        # Build both deploys ONCE, before either phase of either run: each closes
        # over the same frozen snapshot, so the two phases agree by construction.
        deploy = make_deploy(snapshot)
        cleanup = build_cleanup(snapshot)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent. A request the ``when`` guard rejects is
        # planned as [skipped: when guard is_ubuntu] without materializing it,
        # so its fact is not read on that host either.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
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
            # Remove the baseline packages this example installed whatever
            # happened above -- packages already on the shared hosts stay in
            # place. A cleanup failure must not replace the deploy's own error:
            # print it and exit non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up ==")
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