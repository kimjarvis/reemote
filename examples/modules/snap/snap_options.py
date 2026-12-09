# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: configure snaps and snapd's system namespace idempotently.

The deploy reads current values through ``SnapOptions`` and emits ``snap set -s``
only for missing or changed options. String storage keeps JSON-looking values
such as ``true``, ``false``, and ``null`` unchanged. Bare ``key=value`` entries
apply to every requested namespace; ``snap:key=value`` scopes an entry to one
snap. The special ``system`` namespace configures snapd itself and needs no
package install.

The first two requests configure a snap and snapd's proxy. They are repeated to
show convergence: prepare plans both pairs as changes against the original
state, while apply reports the second request in each pair as a no-op after the
first write is visible through the next step's fresh fact cache.

The two requests are guarded differently, because only one of them is about
snapd itself. ``system`` is snapd's own namespace and needs no package install,
so the proxy request runs wherever the client does -- ``is_ubuntu_or_redhat``.
The ``lxd`` request additionally carries ``has_lxd``: ``snap set -s lxd ...`` on
a host that has snapd but no lxd snap answers ``error: snap "lxd" not found``,
and ``snap.options`` cannot plan its way out of that because the option write is
what it is asked to reconcile. ``has_lxd`` reads the presence snapshot ``main``
gathers control-side with the ``SnapPackage`` fact before either deploy runs --
the same shape the SELinux autorelabel example uses -- so a host without the snap
plans ``[skipped: when guard has_lxd]`` instead of failing the row. Configuring a
snap the host never installed is skipped for the same reason removing one is a
no-op there.

The inventory comes from ``inventory.json`` in the current working directory.
Only Ubuntu and RedHat hosts have snapd at all -- the sibling
``provision_snap.py`` helper installs it on RedHat before the deploy runs, and
snap has no Alpine package -- while the demo fleet currently ships the lxd snap on
neither, so the lxd half of the row skips and the system half acts. The script
mutates shared system state, so it is offline-tested as well as swept.

Run it with::

    uv run python examples/modules/snap/snap_options.py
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
    SnapPackage,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    snap,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_snap import provision_snap


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Read only static inventory data when selecting eligible hosts."""
    return host.family in ("Ubuntu", "RedHat")


# The snap whose own namespace the example configures. Its daemon group option is
# the setting the ``lxd`` snap ships, so it cannot be swapped for a snap that is
# always present.
SNAP = "lxd"

# ``host.name`` -> that host has the snap installed. Filled in control-side by
# :func:`main` from the ``SnapPackage`` fact (``snap info lxd``, which reads ``None``
# for a snap that is not there) before either deploy runs, so :func:`has_lxd` reads
# a snapshot rather than a mutable fact and stays equal in both phases.
INSTALLED: dict[str, bool] = {}


def has_lxd(host: Host) -> bool:
    """``when`` guard: the snapshot says this host really has the ``lxd`` snap."""
    return INSTALLED.get(host.name) is True


async def _gather_installed(inventory: list[dict]) -> dict[str, bool]:
    """Read one host -> boolean map for :data:`INSTALLED`, control-side.

    Only the families the deploy can act on are asked: an Alpine host has no
    ``snap`` binary, so probing it would add a connection and a false answer.
    ``SnapPackage`` keys presence on the ``installed:`` row -- ``snap info`` prints
    store metadata for a snap that is not installed -- so this is an install test,
    not a store-availability one, and the command's own guard makes a host without
    snapd read ``None`` rather than fail. ``gather_fact`` closes nothing, so the
    connections built here are closed before returning; ``run`` below makes its own.
    """
    hosts = [
        Host.from_inventory(entry)
        for entry in inventory
        if entry.get("family") in ("Ubuntu", "RedHat")
    ]
    try:
        info = await gather_fact(hosts, SnapPackage, SNAP)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return {name: value is not None for name, value in info.items()}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Yield each configuration twice to demonstrate apply-phase idempotence."""
    requests = (
        op(
            snap.options,
            name="Configure lxd",
            packages=(SNAP,),
            options=("daemon.user.group=lxd",),
            sudo=True,
            when=(is_ubuntu_or_redhat, has_lxd),
        ),
        op(
            snap.options,
            name="Configure snapd system proxy",
            packages=("system",),
            options=(
                "proxy.http=http://proxy.example.com:3128/",
                "proxy.https=http://proxy.example.com:3128/",
            ),
            sudo=True,
            when=is_ubuntu_or_redhat,
        ),
    )
    yield from requests
    yield from requests


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        print("\n== Provisioning snap (provision_snap.py) ==")
        await provision_snap(inventory)

        # Snapshot which hosts really carry the snap, after the provisioning above
        # has put the client in place (a host without ``snap`` reads ``None``) and
        # before either deploy runs, so ``has_lxd`` can guard on it.
        INSTALLED.update(await _gather_installed(inventory))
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

        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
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
