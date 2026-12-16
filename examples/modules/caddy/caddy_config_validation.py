# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``caddy.CaddyConfigValidation`` from hosts in the inventory.

The fact runs ``caddy validate`` and returns its verdict plus warning and error
lines. The script reads the inventory file named by ``--inventory``, gathers the
default Caddyfile verdict through each family's escalation tool (``sudo`` on
Ubuntu and RedHat, ``doas`` on the sudo-less Alpine image) and then gathers a
non-existent path to show the invalid verdict shape. Results are printed as JSON
in inventory order; all SSH connections are closed even when gathering fails.

The example assumes the supporting software is already present: run the
standalone ``provision_caddy.py --inventory inventory.json --present True``
first. It does not provision Caddy itself, makes no host changes, and so needs
no cleanup.

Run it with::

    uv run python examples/modules/caddy/caddy_config_validation.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CaddyConfigValidation,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_caddy`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_caddy import inventory_parser, privilege_kwargs

MISSING_PATH = "/etc/caddy/reemote-missing.Caddyfile"


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts = []
    results: dict[str, object] = {}
    missing_results: dict[str, object] = {}
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))
        hosts = [Host.from_inventory(entry) for entry in inventory]
        families: dict[str, list[Host]] = {}
        for host in hosts:
            families.setdefault(host.family, []).append(host)
        for family, group in families.items():
            results.update(
                await gather_fact(
                    group, CaddyConfigValidation, **privilege_kwargs(family)
                )
            )
            missing_results.update(
                await gather_fact(
                    group,
                    CaddyConfigValidation,
                    MISSING_PATH,
                    **privilege_kwargs(family),
                )
            )
        for host in hosts:
            print(f"== {host.name} ==")
            print(
                json.dumps(
                    {
                        "default": results[host.name],
                        "missing": missing_results[host.name],
                    },
                    indent=2,
                )
            )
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


if __name__ == "__main__":
    asyncio.run(main())
