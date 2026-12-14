# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the downloadable ``uv.AvailablePythons`` catalogue.

Like ``uv_pythons.py``, this reads one fact directly over the real SSH transport.
It validates the inventory file named by ``--inventory``, assumes uv is already
provisioned on every host, gathers the fact concurrently with ``gather_fact``,
and prints each host's catalogue as JSON.

``AvailablePythons`` runs ``uv python list --only-downloads
--output-format=json``. The filter excludes installed-only interpreters, which
have no downloadable artifact. Its ``AvailablePythonInfo`` entries contain uv's
``key``, the ``implementation`` and the downloadable ``version``; they carry no
path or managed flag because a release need not be installed on the host.
Entries are unique by key and sorted by key. The catalogue stays scoped to uv's
default platform and architecture, so every listed release is a candidate for
this host.
``uv.pythons(latest=True)`` reads this same fact to resolve the newest CPython
satisfying a version request before issuing an exact-patch install.

A host without uv exits 127 and raises ``CommandNotFoundError``; provision uv
beforehand with the standalone ``provision_uv.py --inventory inventory.json
--present True``.
Provisioning installs only the uv tool, not a managed interpreter, so the
catalogue is independent of installed state.

Run it with::

    uv run python examples/modules/uv/uv_available_pythons.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    AvailablePythons,
    CommandError,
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
from provision_uv import inventory_parser


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        hosts = [Host.from_inventory(entry) for entry in inventory]
        catalogues = await gather_fact(hosts, AvailablePythons)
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
        print(f"== {host.name}: uv.AvailablePythons ==")
        print(json.dumps(catalogues[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
