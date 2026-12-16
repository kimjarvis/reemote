# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: configure snaps and snapd's system namespace idempotently.

The deploy reads current values through ``SnapOptions`` and emits ``snap set -s``
only for missing or changed options. String storage keeps JSON-looking values
such as ``true``, ``false``, and ``null`` unchanged. Bare ``key=value`` entries
apply to every requested namespace; ``snap:key=value`` scopes an entry to one
snap. The special ``system`` namespace configures snapd itself and needs no
package install. The script exercises both assignment forms: the ``lxd`` request
uses bare ``key=value``, while the proxy request names two namespaces
(``packages=(SNAP, "system")``) and scopes both assignments with the ``system:``
prefix, so only snapd's namespace receives them.

The two requests are repeated to show convergence: prepare plans both pairs as
changes against the original state, while apply reports the second request in
each pair as a no-op after the first write is visible through the next step's
fresh fact cache.

The requests are guarded differently, because only one of them is about a snap
package. ``system`` is snapd's own namespace and needs no package install, so the
proxy request runs wherever the client does -- ``is_ubuntu_or_redhat``. The
``lxd`` request additionally carries ``has_lxd``: ``snap set -s lxd ...`` on a
host that has snapd but no lxd snap answers ``error: snap "lxd" not found``,
and ``snap.options`` cannot plan its way out of that because the option write is
what it is asked to reconcile. ``has_lxd`` reads the presence snapshot ``main``
gathers control-side with the ``SnapPackage`` fact before either deploy runs --
the same shape the SELinux autorelabel example uses -- so a host without the snap
plans ``[skipped: when guard has_lxd]`` instead of failing the row.

The example is self-restoring. ``main`` snapshots each host's ``SnapOptions``
for the ``system`` and ``lxd`` namespaces before either deploy runs, and a
cleanup deploy in a ``finally`` writes those captured values back: a
pre-existing value is restored verbatim, while a key that was absent before the
run is written with the empty value, snapd's documented unset form. Restoring
rather than blindly clearing matters for both namespaces -- ``system`` is
snapd's own, so leaving the placeholder URL in place makes every later store
transaction on the host fail with
``proxyconnect tcp: dial tcp: lookup ...: no such host``, and a host that
already configured ``daemon.user.group`` keeps its value. A cleanup failure does
not mask a main failure and exits non-zero after a successful run.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``). The script assumes the supporting software is already
provisioned: run ``provision_snap.py --inventory inventory.json --present True``
first; this example does not provision snapd and only imports utility functions
from the sibling helper. Only Ubuntu and RedHat hosts have snapd at all -- snap
has no Alpine package -- so requests are guarded to those families. The script
takes ``--check`` to stop after printing the prepare plan without changing any
host.

Run it with::

    uv run python examples/modules/snap/snap_options.py --inventory inventory.json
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
    SnapOptions,
    SnapPackage,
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


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Read only static inventory data when selecting eligible hosts."""
    return host.family in SUPPORTED_FAMILIES


# The snap whose own namespace the example configures. Its daemon group option is
# the setting the ``lxd`` snap ships, so it cannot be swapped for a snap that is
# always present.
SNAP = "lxd"

# ``host.name`` -> that host has the snap installed. Filled in control-side by
# :func:`main` from the ``SnapPackage`` fact (``snap info lxd``, which reads ``None``
# for a snap that is not there) before either deploy runs, so :func:`has_lxd` reads
# a snapshot rather than a mutable fact and stays equal in both phases.
INSTALLED: dict[str, bool] = {}

# ``host.name`` -> the flattened ``SnapOptions`` values each namespace carried
# before either deploy ran. ``main`` fills these control-side so cleanup can put
# pre-existing option values back instead of clearing them unconditionally.
ORIGINAL_LXD: dict[str, dict[str, str]] = {}
ORIGINAL_SYSTEM: dict[str, dict[str, str]] = {}


def has_lxd(host: Host) -> bool:
    """``when`` guard: the snapshot says this host really has the ``lxd`` snap."""
    return INSTALLED.get(host.name) is True


# The placeholder proxy the ``system`` request writes. RFC 2606 reserves the
# ``.invalid`` top-level domain, so the name cannot be mistaken for a reachable
# proxy.
PROXY_URL = "http://snap-proxy.invalid:3128/"

# The assignment keys the deploy touches in each namespace; cleanup writes the
# captured pre-run value back for each key (empty when the key was absent).
LXD_OPTION_KEYS = ("daemon.user.group",)
SYSTEM_PROXY_KEYS = ("proxy.http", "proxy.https")

# The two requests the deploy writes.
LXD_OPTIONS = ("daemon.user.group=lxd",)

# The system namespace scoped with the ``snap:key=value`` prefix while the
# request names both namespaces, exercising the mixed-package routing path.
SYSTEM_PROXY_OPTIONS = (
    f"system:proxy.http={PROXY_URL}",
    f"system:proxy.https={PROXY_URL}",
)


def _restore_assignments(
    original: dict[str, str], keys: tuple[str, ...]
) -> tuple[str, ...]:
    """Build ``key=value`` assignments restoring captured option values.

    A key the host did not carry before the run gets the empty value, snapd's
    unset form; a captured value is written back verbatim.
    """
    return tuple(f"{key}={original.get(key, '')}" for key in keys)


async def _gather_snapshot(
    inventory: list[dict],
) -> tuple[
    dict[str, bool],
    dict[str, dict[str, str]],
    dict[str, dict[str, str]],
]:
    """Read snap presence and pre-run option values, control-side.

    Only the families the deploy can act on are asked: an Alpine host has no
    ``snap`` binary, so probing it would add a connection and a false answer.
    ``SnapPackage`` keys presence on the ``installed:`` row -- ``snap info`` prints
    store metadata for a snap that is not installed -- so this is an install test,
    not a store-availability one, and the command's own guard makes a host without
    snapd read ``None`` rather than fail. ``SnapOptions`` reads as ``{}`` for an
    absent snap, no configuration, or a host without ``snap``. ``gather_fact``
    closes nothing, so the connections built here are closed before returning;
    ``run`` below makes its own.
    """
    hosts = [
        Host.from_inventory(entry)
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    try:
        info = await gather_fact(hosts, SnapPackage, SNAP)
        lxd_options = await gather_fact(hosts, SnapOptions, SNAP)
        system_options = await gather_fact(hosts, SnapOptions, "system")
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return (
        {name: value is not None for name, value in info.items()},
        lxd_options,
        system_options,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Yield each configuration twice to demonstrate apply-phase idempotence."""
    requests = (
        op(
            snap.options,
            name="Configure lxd",
            packages=(SNAP,),
            options=LXD_OPTIONS,
            sudo=True,
            when=(is_ubuntu_or_redhat, has_lxd),
        ),
        op(
            snap.options,
            name="Configure snapd system proxy",
            packages=(SNAP, "system"),
            options=SYSTEM_PROXY_OPTIONS,
            sudo=True,
            when=is_ubuntu_or_redhat,
        ),
    )
    yield from requests
    yield from requests


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Restore the snap options the deploy changed to their pre-run values.

    ``main`` captured each host's ``SnapOptions`` for the ``system`` and ``lxd``
    namespaces before either deploy ran. The proxy is restored first because it
    is the fleet-wide setting; a key that was absent before the run is written
    with the empty value, snapd's unset form. The ``lxd`` option is restored
    only on hosts the deploy configured, using the same presence snapshot guard.
    Both requests are idempotent against the values they restore.
    """
    restore_proxy = _restore_assignments(
        ORIGINAL_SYSTEM.get(host.name, {}), SYSTEM_PROXY_KEYS
    )
    restore_lxd = _restore_assignments(ORIGINAL_LXD.get(host.name, {}), LXD_OPTION_KEYS)
    yield op(
        snap.options,
        name="Restore the snapd system proxy (cleanup)",
        packages=("system",),
        options=restore_proxy,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        snap.options,
        name="Restore the lxd configure option (cleanup)",
        packages=(SNAP,),
        options=restore_lxd,
        sudo=True,
        when=(is_ubuntu_or_redhat, has_lxd),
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

        # Snapshot snap presence and pre-run option values before either deploy
        # runs, so ``has_lxd`` can guard on presence and cleanup can restore the
        # values each host carried beforehand; a host without ``snap`` reads
        # ``None`` and ``{}``.
        INSTALLED.clear()
        ORIGINAL_LXD.clear()
        ORIGINAL_SYSTEM.clear()
        installed, lxd_originals, system_originals = await _gather_snapshot(inventory)
        INSTALLED.update(installed)
        ORIGINAL_LXD.update(lxd_originals)
        ORIGINAL_SYSTEM.update(system_originals)
        print(f"\n== {SNAP} installed (SnapPackage) ==")
        print(json.dumps(INSTALLED, indent=2, sort_keys=True))
        skipped = sorted(
            entry["host"]
            for entry in inventory
            if INSTALLED.get(entry["host"]) is not True
        )
        if skipped:
            print(
                "\n== Skipped for the lxd request (no snapd, or no "
                + SNAP
                + " snap): "
                + ", ".join(skipped)
                + " =="
            )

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
            # Restore both namespaces whatever happened above. A cleanup failure
            # must not replace the deploy's own error: print it and exit non-zero
            # only when the deploy itself succeeded.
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
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
