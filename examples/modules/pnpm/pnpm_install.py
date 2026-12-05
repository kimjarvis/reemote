# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a pnpm project's declared dependencies with ``pnpm.install``.

The example reads ``inventory.json``, provisions Node.js/npm/pnpm on Ubuntu and
RedHat, prints a dry-run plan, and applies the install over real SSH. The shared
provisioner stages ``PROJECT_DIRECTORY`` and its ``package.json``, so the project
is there even on a host that was never given one; ``pnpm-lock.yaml`` is what this
install writes.

``pnpm.install`` reads ``PnpmModulesUpToDate``, which compares the project's
lockfile with ``node_modules/.pnpm/lock.yaml``. When they match, the operation
reports no change. Otherwise it yields
``sh -c 'cd <directory> && pnpm install'`` with the requested lockfile,
lifecycle-script and package-import options. The shell wrapper ensures sudo
elevates both the directory change and pnpm. This means
a ``package.json`` edit not yet reflected in ``pnpm-lock.yaml`` is intentionally
missed; deploy both files together.

The example repeats the install to show apply-phase idempotence: both requests
are planned from the pre-deployment state, but the second apply step sees the
first install's updated lockfile and reports no change. The project is not
removed afterwards, so choose a disposable project directory.

``sudo=True`` elevates the install for a root-owned project. A user-owned project
can omit it. Alpine is skipped because the shared npm provisioner has no Alpine
implementation.

Run it with::

    uv run python examples/modules/pnpm/pnpm_install.py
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
    """Install twice so the apply log shows the second request converging."""
    yield op(
        pnpm.install,
        name="Install project dependencies",
        directory=PROJECT_DIRECTORY,
        frozen_lockfile=False,
        ignore_scripts=True,
        package_import_method="hardlink",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pnpm.install,
        name="Repeat install (no-op)",
        directory=PROJECT_DIRECTORY,
        frozen_lockfile=False,
        ignore_scripts=True,
        package_import_method="hardlink",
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
