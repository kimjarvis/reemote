# SPDX-License-Identifier: EPL-2.0

"""Install a source package's build dependencies over a real SSH transport.

``apt.build_dep`` first simulates ``apt-get build-dep`` and runs the real
command only when apt proposes changes. The target must have ``deb-src``
repositories enabled; this example does not modify apt sources.

The deploy yields the same request twice. The prepare phase plans both as
changes, while the apply phase installs on the first and reports the second as
a no-op through the fresh per-step fact cache. The optional
``update_cache=True`` refreshes package indexes before resolving build
dependencies; it is left unset here so the repeat is a complete no-op.

The inventory is loaded from ``inventory.json`` in the current working
directory. Edit that file to target your machines. The Ubuntu ``when`` guard
skips hosts where apt is unavailable without materializing the requests.

Run it with::

    uv run python examples/modules/apt/apt_build_dep.py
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
    """Install hello's build dependencies twice to demonstrate convergence."""
    yield op(
        apt.build_dep,
        package="hello",
        name="Install build dependencies",
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        apt.build_dep,
        package="hello",
        name="Re-run build dependencies (no-op)",
        sudo=True,
        when=is_ubuntu,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Facts are gathered in a dry run, but no package mutation is sent.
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
