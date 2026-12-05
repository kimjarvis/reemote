# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a Quadlet unit and start the systemd service it generates.

``quadlet.service`` manages the *generated* unit, not the ``.container`` source:
``web.container`` becomes ``web.service``, ``db.pod`` becomes ``db-pod.service``.
It reads ``QuadletGeneratedUnits`` and issues only the ``systemctl`` verbs that
still differ, so start/enable converge on a second pass. Pass ``user_mode=True``
to drive the per-user manager for a rootless Quadlet (usually no ``sudo`` then).

Run it with::

    uv run python examples/modules/quadlet/quadlet_service.py
"""

import asyncio
import json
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
    quadlet,
    run,
    validate_inventory,
)

WEB_SECTIONS = (
    ("Container", (("Image", "docker.io/library/nginx:alpine"), ("PublishPort", "8080:80"))),
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Write the unit file, then run the generated service enabled on boot."""
    yield op(
        quadlet.unit,
        name="Install the web quadlet",
        filename="web.container",
        sections=WEB_SECTIONS,
        sudo=True,
    )
    yield op(
        quadlet.service,
        name="Start and enable the web quadlet",
        unit="web.container",
        state="started",
        enabled=True,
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
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read inventory.json: {exc}")
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"Quadlet service deployment failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
