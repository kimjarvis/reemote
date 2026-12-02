# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: reconcile a classic LXC container configuration entry.

The inventory is read from ``inventory.json`` in the current working directory
and validated before deployment. The container ``web-01`` must already exist;
create it with ``lxc_container.py`` first. The branch-free deploy yields the
same ``lxc.config`` request twice. The operation reads the raw config file,
preserves comments and unrelated lines, and installs the transformed text via
a deterministic spool; the second request is an apply-phase no-op.

Classic LXC must already be installed and usable on every target. The request
rides under ``sudo=True`` because the config file is root-owned. Set
``restart=True`` to stop and start a running container after every config request.

Run it with::

    uv run python examples/modules/lxc/lxc_config.py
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
    """Ensure the demo container has the requested environment entry, twice."""
    for label in ("Configure web-01", "Configure web-01 (again)"):
        yield op(
            lxc.config,
            name=label,
            container_name="web-01",
            options=("lxc.env.1=A=B",),
            present=True,
            restart=False,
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
