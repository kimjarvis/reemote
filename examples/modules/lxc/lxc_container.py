# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: create, configure and start a classic LXC container.

The inventory is read from ``inventory.json`` in the current working directory
and validated before deployment. The branch-free deploy yields the same
``lxc.container`` request twice. The first creates ``web-01`` with the
``download`` template, writes ``lxc.env.1 = A=B`` through the raw-config
spool-and-install path, and starts it; the second is an apply-phase no-op once
the container reaches that state.

Classic LXC must already be installed and usable on every target. The requests
ride under ``sudo=True`` because container creation and root-owned config writes
need host privilege. ``run`` closes the connections it opens.

Run it with::

    uv run python examples/modules/lxc/lxc_container.py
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
    lxc,
    op,
    run,
    validate_inventory,
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the demo container exists, is configured and is running, twice."""
    for label in ("Create web-01", "Create web-01 (again)"):
        yield op(
            lxc.container,
            name=label,
            container_name="web-01",
            template="download",
            template_args=("-d", "debian", "-r", "bookworm", "-a", "amd64"),
            config=("lxc.env.1=A=B",),
            running=True,
            sudo=True,
        )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, report, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Apply log ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError, ValueError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
