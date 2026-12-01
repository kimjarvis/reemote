# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove obsolete cached apt package files over a real SSH transport.

``apt.autoclean`` is the equivalent of Ansible's standalone ``autoclean: yes``
step: it runs ``apt-get autoclean``, removing cached package files that can no
longer be downloaded while keeping files still available from a configured
repository. It does not uninstall packages. The operation is idempotent: a
read-only simulation runs first, and an already-clean cache yields no command
and reports no change, matching Ansible's ``autoclean: yes`` behaviour.

The inventory is loaded from ``inventory.json`` in the current working
directory. The Ubuntu ``when`` guard skips hosts where apt is unavailable
without materializing the request.

Run it with::

    uv run python examples/modules/apt/apt_autoclean.py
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
    apt,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)


def is_ubuntu(host: Host) -> bool:
    """Skip non-Ubuntu hosts using only static inventory data."""
    return host.family == "Ubuntu"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Clear obsolete apt package files; the second request proves convergence."""
    for _ in range(2):
        yield op(
            apt.autoclean,
            name="Clear obsolete apt package cache",
            sudo=True,
            when=is_ubuntu,
        )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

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
