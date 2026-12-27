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
``provision_apk.py --inventory inventory.json --present True``; it does not provision
it itself. ``apk`` ships with Alpine, so that prerequisite is an explicit no-op.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``apk.packages`` installs (or with ``present=False`` removes) packages by
name -- here two small CLI utilities, the kind of baseline tooling a deploy
ensures on every Alpine machine. It reads the installed versions through the
``ApkInstalledPackages`` fact and installs only what is missing with ``apk add``, so
re-running is a no-op. A name can be pinned as ``<pkg>=<version>``: a pin
counts as present when an installed version satisfies it -- verbatim for a
literal pin (the baseline's ``ensure_packages`` version match), or by
``fnmatch`` for a wildcard pin such as ``curl=8*``, so "any 8.x" converges
on the second pass instead of reinstalling every run (issue #81, mirroring
``apt.packages``' #41 and ``dnf.packages``' #80). apk's own CLI has no glob
syntax, so such a pin is emitted in apk's prefix grammar -- ``apk add
'curl~8'`` -- while the request keeps the ``<pkg>=<version>`` spelling. (A
wildcard whose prefix ends in punctuation, such as ``curl=8.*`` rendering
``curl~8.``, is rejected by apk-tools 3 as an invalid world dependency, hence
the prefix-shaped ``=8*`` spelling.) ``latest=True`` would additionally upgrade
each requested installed, unpinned name with ``apk upgrade <names>`` (the
baseline's legacy blind upgrade of the requested names; a wildcard pin is still
a pin, so it stays out of that set). apk never prompts,
so the commands carry no ``-y`` flag -- unlike
the apt and dnf examples. Where the baseline's ``apk.packages`` also takes
``update`` and ``upgrade`` options that prefix the operation with a
whole-system ``apk update`` / ``apk upgrade``, reemote drops
both from this operation -- use the standalone ``apk.update`` and
``apk.upgrade`` operations instead -- so those keywords are absorbed with
no effect here.

The script yields the request forms live fixtures do not already cover: a
tuple naming two packages (``htop`` and ``tree``) so one request installs both;
a wildcard pin on ``curl`` together with ``no_cache=True`` and
``no_scripts=True`` (which add ``--no-cache`` and ``--no-scripts``, bypassing
the package cache and skipping post-install triggers and scriptlets, on the
install path and the ``latest`` upgrade path alike), yielded only when ``curl``
was absent from the pre-run snapshot so an already-installed ``curl`` is never
upgraded; and the removal direction with ``present=False`` for the packages the
example installed itself. A read-only ``ApkInstalledPackages`` snapshot taken
before the run tells the example which packages it installed itself, so the
deploy's removal and the cleanup run in a ``finally`` remove only those
packages -- anything that was already installed stays in place, and the
wildcard pin on ``curl`` is skipped if ``curl`` was already present. The
deploy is therefore self-restoring, and the ``finally`` cleanup is a safety net
if the deploy fails partway.

Installing packages writes to the root-owned apk database, so the requests
are flagged ``doas=True`` and the driver elevates their commands. ``doas``
rather than ``sudo`` because the Alpine host has no ``sudo`` installed at
all -- ``sudo apk add`` would die with ``sh: sudo: not found`` (exit 127)
before reaching ``apk``. ``doas`` is passwordless here: reemote always runs
``doas -n``, which fails rather than prompts, so the host must grant the
login user a ``permit nopass`` rule in ``/etc/doas.conf`` (see
``examples/core/privilege/privilege_doas.py``); without one the
driver raises ``PrivilegeError``. No target user is named, so the command
sent is a bare ``doas -n apk add ...`` (doas already targets root, so there
is no ``-u``).

Every request also carries ``when=is_alpine``, the declarative eligibility guard (see
``examples/core/composition/composed_when_guard.py``). Two rules make it
deterministic: the predicate reads only **static** inventory data -- ``host.family``,
set by the ``"family"`` key of the inventory entry -- never a mutable fact, and it is a
stable module-level function, so the prepare and apply phases reach the same skip
decision. ``when`` is a meta-parameter like ``doas``: captured on the request, never
forwarded to the operation, and skipped by the *driver*, so every host keeps the
identical request schedule (no ``if`` in the deploy body) and each request still
consumes its lockstep slot. On a host the guard rejects, the plan and the run log render
the step as ``[skipped: when guard is_alpine]`` and none of its commands -- nor the
``ApkInstalledPackages`` fact behind it -- is materialized at all, which is exactly why
a package manager's operations must be guarded rather than run blind on a host without
``apk``. The shared ``inventory.json`` holds Alpine hosts alongside hosts in other
families, so the run visibly installs and removes on the Alpine hosts and skips every
other one. ``--check`` (``-c``) stops after the dry plan without touching any host.

Guarding per request is the operation-side counterpart of what the read-only
fact example ``apk_apk_package.py`` does for a gather: ``gather_fact`` takes
no ``when`` parameter, so there the predicate filters the host list before
the fan-out, while a deploy request carries the guard itself and the driver
skips it per host.

Run it with::

    uv run python examples/modules/apk/apk_packages.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    ApkInstalledPackages,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    apk,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The apk provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_apk`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_apk import inventory_parser

# The packages installed together in one request, as a tuple --
# OperationRequest kwargs must stay hashable.
BASELINE_PACKAGES = ("htop", "tree")

# Every package this example may install, so the removal requests and the
# finally cleanup can take back exactly what was not installed before the run.
EXAMPLE_PACKAGES = ("htop", "tree", "curl")

# A wildcard pin, matched by fnmatch against installed versions and rendered
# as apk's prefix constraint ``curl~8`` on the wire. The literal prefix has no
# trailing dot: apk-tools 3 rejects a prefix ending in punctuation.
WILDCARD_PIN_PACKAGE = "curl=8*"


def is_alpine(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Alpine"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. apk itself is the reason for the guard: on a
    non-Alpine host every request below would fail on a missing ``apk``
    binary, so the driver skips them all instead.
    """
    return host.family == "Alpine"


async def _read_snapshot(
    inventory: list[dict[str, Any]],
) -> dict[str, frozenset[str]]:
    """Read the pre-run installed example packages over the Alpine hosts only.

    Maps each Alpine host name to the set of example package names installed
    before the run. ``gather_fact`` has no ``when`` parameter, so the predicate
    filters the materialized hosts before the fan-out -- a skipped host is never
    connected, exactly as a skipped request is never materialized. Every
    connection opened here is closed again, whatever the gather raises.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        alpine_hosts = [host for host in hosts if is_alpine(host)]
        installed = await gather_fact(alpine_hosts, ApkInstalledPackages)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return {
        host.name: frozenset(
            entry["name"]
            for entry in installed[host.name]
            if entry["name"] in EXAMPLE_PACKAGES
        )
        for host in alpine_hosts
    }


def make_deploy(
    snapshot: dict[str, frozenset[str]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy factory: install the uncovered forms, then remove only the new ones.

    *snapshot* maps each Alpine host name to the package names installed before
    the run. The returned generator looks the host up in that plain mapping, so
    both phases schedule identically: the tuple install and the wildcard pin run
    for every host, while the removal carries only names the example installed
    itself -- packages present before the run are left untouched.
    """

    def install_packages(host: Host) -> Generator[OperationRequest]:
        preinstalled = snapshot.get(host.name, frozenset())
        yield op(
            apk.packages,
            name="Install two packages in one request",
            packages=BASELINE_PACKAGES,
            doas=True,
            when=is_alpine,
        )
        if "curl" not in preinstalled:
            yield op(
                apk.packages,
                name="Install with a wildcard pin and modifiers",
                packages=(WILDCARD_PIN_PACKAGE,),
                no_cache=True,
                no_scripts=True,
                doas=True,
                when=is_alpine,
            )
        to_remove = tuple(pkg for pkg in EXAMPLE_PACKAGES if pkg not in preinstalled)
        if to_remove:
            yield op(
                apk.packages,
                name="Remove the packages this example installed",
                packages=to_remove,
                present=False,
                doas=True,
                when=is_alpine,
            )

    return install_packages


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
        to_remove = tuple(pkg for pkg in EXAMPLE_PACKAGES if pkg not in preinstalled)
        if not to_remove:
            return
        yield op(
            apk.packages,
            name="Remove the packages this example installed",
            packages=to_remove,
            present=False,
            doas=True,
            when=is_alpine,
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

        # The snapshot, taken before anything is written: which example
        # packages were already installed decides what the example removes.
        snapshot = await _read_snapshot(inventory)
        skipped = sorted(
            entry["host"] for entry in inventory if entry["host"] not in snapshot
        )
        if skipped:
            print("== Skipped (when guard is_alpine): " + ", ".join(skipped) + " ==")
        if not snapshot:
            print("\n== No host in the 'Alpine' family; nothing to do ==")
            return

        # Build both deploys ONCE, before either phase of either run: each closes
        # over the same frozen snapshot, so the two phases agree by construction.
        deploy = make_deploy(snapshot)
        cleanup = build_cleanup(snapshot)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent. A request the ``when`` guard rejects is
        # planned as [skipped: when guard is_alpine] without materializing it,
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
            # Remove the example packages whatever happened above -- the shared
            # hosts must come back as the sweep found them. A cleanup failure
            # must not replace the deploy's own error: print it and exit
            # non-zero only when the deploy itself succeeded.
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
