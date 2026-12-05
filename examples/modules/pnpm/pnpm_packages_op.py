# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and remove global pnpm packages with ``pnpm.packages``.

The example reads ``inventory.json``, provisions Node.js/npm/pnpm on the Ubuntu
and RedHat hosts, prints a dry-run plan, and applies a self-restoring install /
remove cycle. Real ``Host`` objects connect over SSH; the pytest suite never
runs this script.

``pnpm.packages`` reads ``PnpmPackages`` and installs only missing names or
versions that do not satisfy an exact pin. Reemote's ``<pkg>=<version>`` spelling
is translated to pnpm's native ``<pkg>@<version>`` token. ``latest=True`` updates
installed, unpinned packages on every run because the fact has no registry
version to compare. Removal is version-aware but sends bare package names.

Both requests repeat to demonstrate idempotence: prepare plans from the initial
state, while apply recreates its fact cache per lockstep step. The second install
and second removal therefore report no change. Removing the packages again leaves
the shared demo hosts as they were found, unless a package was already installed.

No request is elevated, because pnpm itself refuses an elevated global write
(``ERR_PNPM_SUDO_NOT_SUPPORTED``): its global tree lives in the invoking user's
home directory and needs no root, so ``sudo=True`` would abort the transaction
while the unprivileged ``PnpmPackages`` read addresses exactly the tree the write
touches. Alpine is skipped because the shared npm provisioner has no Alpine
implementation.

Run it with::

    uv run python examples/modules/pnpm/pnpm_packages_op.py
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
from provision_pnpm import provision_pnpm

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

PACKAGES = ("typescript=5.4.5", "cowsay")


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Limit the deploy to the families the shared provisioner supports."""
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install twice, then remove twice, without branching on host state."""
    yield op(
        pnpm.packages,
        name="Install pnpm packages",
        packages=PACKAGES,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pnpm.packages,
        name="Repeat install (no-op)",
        packages=PACKAGES,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pnpm.packages,
        name="Remove pnpm packages",
        packages=PACKAGES,
        present=False,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pnpm.packages,
        name="Repeat removal (no-op)",
        packages=PACKAGES,
        present=False,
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
