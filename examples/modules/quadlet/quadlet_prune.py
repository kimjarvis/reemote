# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Prune the Quadlet files reemote does not manage.

``quadlet.prune`` lists the source files under ``path`` (``QuadletUnits``) and
removes every one not named in ``keep_units`` -- the deploy's own inventory of
managed units -- then reloads the daemon once so the generated units disappear.
``keep_units`` is a tuple (it keys the request), and the removals run in name
order so the two phases build an identical sequence; a converged directory yields
nothing.

The reload that follows a batch of removals is a ``systemctl daemon-reload``, so
the request carries ``when=is_systemd_host``: on the ``Alpine`` hosts, which boot
OpenRC, the generated units the prune is meant to clear never existed and the
reload would fail with ``systemctl: not found``. They are planned as skipped.

Run it with::

    uv run python examples/modules/quadlet/quadlet_prune.py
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

MANAGED_UNITS = ("nginx.container", "postgres.container", "cache.volume")


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``), never a mutable fact, so
    the prepare and apply phases reach the same eligibility decision. The
    ``Alpine`` family boots OpenRC, which has no generated units to clear and no
    ``systemctl`` to reload them.
    """
    return host.family in {"Ubuntu", "RedHat"}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Keep only the managed Quadlet files, drop the rest, then reload."""
    yield op(
        quadlet.prune,
        name="Prune unmanaged quadlets",
        path="/etc/containers/systemd",
        keep_units=MANAGED_UNITS,
        sudo=True,
        when=is_systemd_host,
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
        print(f"Quadlet prune failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
