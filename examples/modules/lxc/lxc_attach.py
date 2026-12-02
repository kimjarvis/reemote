# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: run a command inside a classic LXC container.

The inventory is read from ``inventory.json`` in the current working directory
and validated before deployment. The container ``web-01`` must already exist
and be running. ``lxc.attach`` is stateless: every deployment runs
``sh -c 'id && cat /etc/os-release'`` inside the container through
``lxc-attach -n web-01 -- ...``.

Classic LXC must already be installed and usable on every target. The request
rides under ``sudo=True`` because attaching to a rootful container normally
needs host privilege. ``run`` closes the connections it opens.

Run it with::

    uv run python examples/modules/lxc/lxc_attach.py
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
    """Inspect the demo container's identity and operating system."""
    yield op(
        lxc.attach,
        name="Inspect web-01",
        container_name="web-01",
        command="sh -c 'id && cat /etc/os-release'",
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
