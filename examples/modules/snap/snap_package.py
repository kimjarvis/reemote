# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install, re-channel, remove and classic-install snaps with ``snap.package``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory``
   (e.g. ``inventory.json``) -- an inventory is just a list of dictionaries,
   each holding a host's name plus its SSH ``connection`` information (address,
   username and client key), which is exactly what JSON expresses -- and
   validate it up front with ``validate_inventory``, so a malformed file fails
   with an ``InventoryError`` naming the offending entry before any host is
   materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example uses
the *default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens
an asyncssh connection from its ``connection`` data, gathers facts and runs
commands for real, and ``run`` closes those connections when it finishes. The
inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); edit that file to target your machines.

``snap.package`` installs (or with ``present=False`` removes) snaps by name, or
moves an installed snap between tracking ``channel``s. It reads the
``SnapPackage`` fact once per requested name: ``None`` means not installed (so
``present=True`` installs it), while an installed snap tracked on a different
``channel`` yields a ``snap refresh --channel=`` switch (snap has no separate
``switch`` verb). An installed snap already on the requested channel is a no-op,
so re-running converges. ``channel`` defaults to ``latest/stable``; ``classic=True``
adds snap's ``--classic`` confinement flag to installs only. The baseline's
``requires_command`` gating on ``snap`` is deliberately dropped, matching the
fact: the guarded command reads an absent package as ``None`` rather than
failing.

The deploy walks every direction of the operation on small store snaps:

* ``hello-world`` is installed on its default ``latest/stable`` channel, the
  install request is repeated (a guaranteed no-op in the apply phase, because
  the first install is visible through the fresh per-step fact cache), the snap
  is moved to ``latest/edge`` with a ``refresh --channel=`` switch, that switch
  is repeated, and the snap is removed (``present=False``) with its removal
  repeated.
* ``micro`` is installed with ``classic=True`` and then removed, covering the
  classic-confinement install flag.

The install-then-remove pairs restore the snap set on hosts that did not
already carry either snap: a pre-existing ``hello-world`` is still switched to
``latest/edge`` and removed, and a pre-existing ``micro`` is removed, because
the example does not snapshot those two snaps. Installing a snap can also pull
a base snap (``bare``, ``core``, ``core18``, ``core20``, ``core22``, ``core24``,
``core26``) that ``snap remove`` leaves behind, so ``main`` snapshots the
installed names with ``SnapPackages`` before the deploy and the cleanup deploy
removes any base snap the example introduced while leaving pre-existing base
snaps alone. A cleanup deploy in a ``finally`` repeats the removal of the
example snaps and the added base snaps as a safety net if the main deploy fails
partway; a cleanup failure does not mask a main failure and exits non-zero
after a successful run.

Installing, refreshing and removing snaps write system state, so every request
is flagged ``sudo=True`` and the driver elevates its commands. Every request
also carries ``when=is_ubuntu_or_redhat``: the Ubuntu and RedHat hosts are the
families the client is available on, and on a host outside those families the
driver skips each request without materializing it -- neither the ``snap``
commands nor the ``SnapPackage`` fact behind them runs -- so plan and log render
``[skipped: when guard is_ubuntu_or_redhat]``. The shared inventory holds hosts
in the ``"Ubuntu"`` and ``"RedHat"`` families alongside the ``"Alpine"`` hosts,
so each run acts on the supported ones and visibly skips Alpine.

Ubuntu ships snapd in its base image; Enterprise Linux needs EPEL's ``snapd``
RPM, its units enabled and the ``/snap`` symlink. The example assumes the
supporting software is already provisioned with
``provision_snap.py --inventory inventory.json --present True``; it does not
provision snapd itself and only imports utility functions from the helper.

Run it with::

    uv run python examples/modules/snap/snap_package.py --inventory inventory.json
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
    SnapPackages,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    snap,
    validate_inventory,
)

# The snap provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_snap`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_snap import SUPPORTED_FAMILIES, inventory_parser

# The snaps to exercise, as tuples -- OperationRequest kwargs must stay
# hashable. ``hello-world`` is tiny and carries every channel risk; ``micro`` is
# a small classic-confinement snap.
BASELINE_SNAPS = ("hello-world",)
CLASSIC_SNAPS = ("micro",)

# The channel the baseline snap is switched to after its stable install.
EDGE_CHANNEL = "latest/edge"

# Base snaps an install can pull automatically but ``snap remove`` leaves
# installed. ``PREEXISTING`` records which names a host already carried before
# the run, so cleanup removes only base snaps this example introduced.
BASE_SNAPS = ("bare", "core", "core18", "core20", "core22", "core24", "core26")
PREEXISTING: dict[str, frozenset[str]] = {}


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. snap is what the guard is for: Ubuntu ships the
    client and ``provision_snap.py`` installs it on the RedHat hosts, while on
    the Alpine hosts outside both families every request below would fail on a
    missing ``snap`` binary, so the driver skips them all instead.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install, re-channel and remove snaps, covering every operation direction.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError), and
    identical on every host: eligibility is expressed with the
    ``when=is_ubuntu_or_redhat`` guard each request carries, not with an ``if``.
    Repeated requests are guaranteed no-ops in the apply phase because the first
    write is already visible through the fresh per-step fact cache. Every
    request is flagged ``sudo=True`` because snap writes system state.
    """
    yield op(
        snap.package,
        name="Install baseline snap",
        packages=BASELINE_SNAPS,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        snap.package,
        name="Re-run install (no-op)",
        packages=BASELINE_SNAPS,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        snap.package,
        name="Switch baseline snap to latest/edge",
        packages=BASELINE_SNAPS,
        channel=EDGE_CHANNEL,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        snap.package,
        name="Re-run channel switch (no-op)",
        packages=BASELINE_SNAPS,
        channel=EDGE_CHANNEL,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        snap.package,
        name="Remove baseline snap",
        packages=BASELINE_SNAPS,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        snap.package,
        name="Re-run removal (no-op)",
        packages=BASELINE_SNAPS,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        snap.package,
        name="Install classic snap",
        packages=CLASSIC_SNAPS,
        classic=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        snap.package,
        name="Remove classic snap",
        packages=CLASSIC_SNAPS,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


def _cleanup_snaps(host: Host) -> tuple[str, ...]:
    """The snaps cleanup removes for this host.

    Always the two example snaps, plus any base snap the host did not carry
    before the run -- so a base snap pulled by installing ``hello-world`` or
    ``micro`` is removed again, while a pre-existing base snap survives.
    """
    preexisting = PREEXISTING.get(host.name, frozenset())
    base_snaps = tuple(name for name in BASE_SNAPS if name not in preexisting)
    return (*BASELINE_SNAPS, *CLASSIC_SNAPS, *base_snaps)


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example snaps and any base snap the example pulled.

    The deploy already removes both snaps at the end; repeating the removal in a
    ``finally`` guarantees a partial deploy leaves nothing behind. The request is
    idempotent on an absent snap, so a converged host plans no change, and it
    stays guarded to the supported families.
    """
    packages = _cleanup_snaps(host)
    yield op(
        snap.package,
        name="Remove the example snaps (cleanup)",
        packages=packages,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def _gather_preexisting(
    inventory: list[dict],
) -> dict[str, frozenset[str]]:
    """Read each supported host's pre-run snap names with ``SnapPackages``."""
    hosts = [
        Host.from_inventory(entry)
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    try:
        packages = await gather_fact(hosts, SnapPackages)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return {name: frozenset(names) for name, names in packages.items()}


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

        # Snapshot the pre-run snap set so cleanup can tell an example-pulled
        # base snap from one the host already carried.
        PREEXISTING.clear()
        PREEXISTING.update(await _gather_preexisting(inventory))

        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Cleaning up ==")
            try:
                _, cleanup_report, _hosts = await run(inventory, cleanup)
                if cleanup_report is not None:
                    print(format_log(cleanup_report))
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
