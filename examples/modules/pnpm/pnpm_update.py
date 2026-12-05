# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Update every outdated direct dependency in a pnpm project.

The example reads ``inventory.json``, provisions Node.js/npm/pnpm on Ubuntu and
RedHat, prints a dry-run plan, and applies the update over real SSH. The shared
provisioner stages ``PROJECT_DIRECTORY`` with a manifest pinning an outdated
dependency, which is what gives this update a real pending change to converge on.

``pnpm.update`` reads ``PnpmOutdated`` and runs
``sh -c 'cd <directory> && pnpm update --latest'`` only when at least one
package's ``current`` version differs from ``latest``. Deprecation-only rows do
not trigger a command because an update cannot clear a package's deprecated
status. The update can cross major versions and rewrites both the manifest's
version ranges and the lockfile, so review the resulting changes before using it
on a production project.

The example repeats the operation to show apply-phase idempotence: both requests
are planned from the pre-deployment state, but the second apply step sees the
first update's fresh fact state and reports no change. ``sudo=True`` elevates the
read and write for a root-owned project; remove it for a user-owned project.
Alpine is skipped because the shared npm provisioner has no Alpine implementation.

Run it with::

    uv run python examples/modules/pnpm/pnpm_update.py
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
    pnpm,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_pnpm import PROJECT_DIRECTORY, provision_pnpm

INVENTORY = [
    {
        "host": "web1",
        "family": "Ubuntu",
        "connection": {
            "host": "192.168.0.10",
            "user": "kjarvis",
            "key_filename": "id_ed25519",
        },
    },
    {
        "host": "web2",
        "family": "RedHat",
        "connection": {
            "host": "192.168.0.11",
            "user": "kjarvis",
            "key_filename": "id_ed25519",
        },
    },
]


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Limit the deploy to the families the shared provisioner supports."""
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Update twice so the apply log shows the second request converging."""
    yield op(
        pnpm.update,
        name="Update project dependencies",
        directory=PROJECT_DIRECTORY,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pnpm.update,
        name="Repeat update (no-op)",
        directory=PROJECT_DIRECTORY,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        await provision_pnpm(inventory)
        plans, _report, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan ==")
        print(format_plan(plans))
        _plans, report, _hosts = await run(inventory, deploy)
        assert report is not None
        print("== Run log ==")
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
