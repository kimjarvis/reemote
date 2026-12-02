# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install pam-u2f with ``pam_u2f.install_pam_u2f``.

The script reads and validates ``inventory.json``, builds a branch-free deploy
that installs the module only when absent, and runs a dry plan followed by the
real apply. The operation selects apt-get, dnf or apk on the target; Debian and
Ubuntu install both ``libpam-u2f`` and ``pamu2fcfg``. Edit the inventory before
running. ``run`` closes every connection it opens.

Run it with::

    uv run python examples/modules/pam_u2f/pam_u2f_install.py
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
    pam_u2f,
    run,
    validate_inventory,
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the PAM module and registration utility when absent."""
    yield op(pam_u2f.install_pam_u2f, name="Install pam-u2f", sudo=True)


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print(format_plan(plans))
        _plans, report, _hosts = await run(inventory, deploy)
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
