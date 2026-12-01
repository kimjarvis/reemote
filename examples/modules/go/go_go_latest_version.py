# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``go.GoLatestVersion`` fact on real hosts.

Read and validate ``inventory.json``, provision the family's Go toolchain with
``provision_go``, then gather the latest published version of one module across
every inventory host with ``gather_fact``. The module is a constant because a
fact request must be identical across hosts and phases.

Unlike local go facts, a registry read is checked: an unreachable proxy or a
module lookup failure raises ``CommandError`` instead of pretending the host is
current. A successful response without a version reads ``None``. The query is
module-based, so this example asks for ``golang.org/x/tools`` rather than its
``cmd/stringer`` command package.

Run it with::

    uv run python examples/modules/go/go_go_latest_version.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    GoLatestVersion,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_go import provision_go

MODULE = "golang.org/x/tools"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        print("\n== Provisioning the go toolchain (provision_go.py) ==")
        await provision_go(inventory)

        hosts = [Host.from_inventory(entry) for entry in inventory]
        versions = await gather_fact(hosts, GoLatestVersion, MODULE)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name}: go.GoLatestVersion({MODULE}) ==")
        print(json.dumps(versions[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
