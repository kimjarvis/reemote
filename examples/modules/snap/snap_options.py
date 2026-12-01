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

The inventory comes from ``inventory.json`` in the current working directory.
Only Ubuntu and RedHat hosts are eligible, and the sibling ``provision_snap.py``
helper prepares snapd on RedHat before the deploy runs. The script mutates
shared system state, so it is offline-tested rather than run against the demo
inventory.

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
    format_log,
    format_plan,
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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Yield each configuration twice to demonstrate apply-phase idempotence."""
    requests = (
        op(
            snap.options,
            name="Configure lxd proxy",
            packages=("lxd",),
            options=("core.https_proxy=http://proxy.example.com:3128/",),
            sudo=True,
            when=is_ubuntu_or_redhat,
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
