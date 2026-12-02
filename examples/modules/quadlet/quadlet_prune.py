# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Prune the Quadlet files reemote does not manage.

``quadlet.prune`` lists the source files under ``path`` (``QuadletUnits``) and
removes every one not named in ``keep_units`` -- the deploy's own inventory of
managed units -- then reloads the daemon once so the generated units disappear.
``keep_units`` is a tuple (it keys the request), and the removals run in name
order so the two phases build an identical sequence; a converged directory yields
nothing.

Run it with::

    uv run python examples/modules/quadlet/quadlet_prune.py
"""

import asyncio
from collections.abc import Generator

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

INVENTORY = [
    {
        "host": "quadlet1",
        "family": "Ubuntu",
        "connection": {
            "address": "192.168.0.111",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]

MANAGED_UNITS = ("nginx.container", "postgres.container", "cache.volume")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Keep only the managed Quadlet files, drop the rest, then reload."""
    yield op(
        quadlet.prune,
        name="Prune unmanaged quadlets",
        path="/etc/containers/systemd",
        keep_units=MANAGED_UNITS,
        sudo=True,
    )


async def main() -> None:
    try:
        validate_inventory(INVENTORY)
        plans, report, _hosts = await run(INVENTORY, deploy, dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None
        plans, report, _hosts = await run(INVENTORY, deploy)
        print("\n== Apply log ==")
        assert report is not None
        print(format_log(report))
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"Quadlet prune failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
