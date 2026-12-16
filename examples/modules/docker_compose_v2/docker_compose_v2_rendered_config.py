# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: print resolved Compose YAML for a project.

This is a *usage* example, not part of the library. It reads the target hosts
from the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
validates it up front with ``validate_inventory``. Only hosts in the ``Ubuntu``,
``RedHat`` and ``Alpine`` families are driven, with the family's own escalation
tool (``sudo`` on Ubuntu and RedHat, passwordless ``doas`` on Alpine); entries
of any other family are named in a skip line and left alone. With no supported
host the script prints a notice and exits 0 rather than failing.

``ComposeRenderedConfig`` runs ``docker compose config`` and returns the YAML
text after environment interpolation and overlay merging (or ``None`` when
nothing is rendered). The script gathers it twice per host: first using
Compose's own file discovery (no ``files`` argument) and then with the base plus
production overlays (``compose.yaml`` and ``compose.prod.yaml``) and a custom
``compose_command`` prefix (``docker compose --ansi never``). The second result
shows the production environment merged into ``web``.

The gather is read-only and makes no host changes, and every opened connection
is closed in ``finally``.

This example assumes Docker and Compose v2 are already provisioned on the hosts:
run the standalone ``provision_docker_compose_v2.py --inventory inventory.json
--present True`` first. This example does not provision them; it only imports
utility functions such as ``inventory_parser`` and ``privilege_kwargs`` from
that script.

Edit the inventory file named by ``--inventory`` to target your own machines
before running the example.

Run it with::

    uv run python examples/modules/docker_compose_v2/docker_compose_v2_rendered_config.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    ComposeRenderedConfig,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_docker_compose_v2`` resolves whether the
# example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_docker_compose_v2 import (
    SUPPORTED_FAMILIES,
    inventory_parser,
    privilege_kwargs,
)

BASE_FILES = ("compose.yaml", "compose.prod.yaml")


async def _gather_by_family(
    entries: list[dict[str, Any]], fact: Any, **kwargs: Any
) -> dict[str, Any]:
    """Gather one elevated fact per family with that family's escalator."""
    values: dict[str, Any] = {}
    for family in SUPPORTED_FAMILIES:
        family_entries = [entry for entry in entries if entry.get("family") == family]
        if not family_entries:
            continue
        hosts = [Host.from_inventory(entry) for entry in family_entries]
        try:
            gathered = await gather_fact(
                hosts, fact, **kwargs, **privilege_kwargs(family)
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        values.update(gathered)
    return values


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        supported = [
            entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
        ]
        unsupported = [
            entry["host"]
            for entry in inventory
            if entry.get("family") not in SUPPORTED_FAMILIES
        ]
        if unsupported:
            print(
                "\n== Skipped (unsupported family): " + ", ".join(unsupported) + " =="
            )
        if not supported:
            print(
                "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
                "nothing to gather =="
            )
            return

        configs = await _gather_by_family(
            supported,
            ComposeRenderedConfig,
            project_directory="/srv/app",
            project_name="app",
        )
        overlay_configs = await _gather_by_family(
            supported,
            ComposeRenderedConfig,
            project_directory="/srv/app",
            files=BASE_FILES,
            project_name="app",
            compose_command="docker compose --ansi never",
        )
        for entry in supported:
            name = entry["host"]
            print(f"== {name}: docker_compose_v2.ComposeRenderedConfig ==")
            print("discovered files:")
            print(configs[name])
            print("base plus production overlay:")
            print(overlay_configs[name])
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
