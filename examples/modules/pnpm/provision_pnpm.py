# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision pnpm on the Ubuntu and RedHat demo hosts for the pnpm examples.

The pnpm facts deliberately drop pyinfra's ``requires_command`` gate, so a
missing client raises ``CommandNotFoundError``. This helper first installs
Node.js and npm with ``provision_npm``, then installs pnpm globally through the
idempotent ``npm.packages`` operation. Both steps are elevated because the
packages live in root-owned system prefixes. Alpine is intentionally skipped:
the npm prerequisite has no Alpine provisioner.

``provision_npm`` is the npm examples' helper, so it sits in the ``npm`` example
directory beside this one, and both directories go on ``sys.path`` below. The
bare-name import convention the example suites share resolves purely from the
path: adding only this one let the import succeed under the offline harness,
which imports every example in a single process and has already put the npm
directory there, while a direct run of any pnpm example failed with
``ModuleNotFoundError``.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    npm,
    op,
    run,
    validate_inventory,
)

# The npm provisioner lives in the sibling npm example directory, so both
# directories go on sys.path: ``import provision_npm`` has to resolve whether a
# pnpm example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
_NPM_DIR = _HERE.parent / "npm"
for _dir in (_HERE, _NPM_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))
from provision_npm import provision_npm


def install_pnpm(host: Host) -> Generator[OperationRequest]:
    """Install pnpm globally, planning no change when it is already present."""
    yield op(
        npm.packages,
        name="Install pnpm globally",
        packages=("pnpm",),
        latest=True,
        sudo=True,
    )


async def provision_pnpm(inventory: list[dict[str, Any]]) -> None:
    """Install Node.js, npm and pnpm on each Ubuntu and RedHat inventory host."""
    eligible = [
        entry for entry in inventory if entry.get("family") in ("Ubuntu", "RedHat")
    ]
    if not eligible:
        return
    await provision_npm(eligible)
    await run(eligible, install_pnpm)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        await provision_pnpm(inventory)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
