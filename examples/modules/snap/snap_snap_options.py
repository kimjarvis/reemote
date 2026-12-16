# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: read snap and snapd system configuration over real SSH.

The inventory is loaded from the file named by ``--inventory`` (e.g.
``inventory.json``). Ubuntu and RedHat hosts are guarded with
``is_ubuntu_or_redhat``; Alpine hosts are never contacted. The example assumes
the supporting software is already provisioned: run
``provision_snap.py --inventory inventory.json --present True`` first (Ubuntu
ships snapd in its base image, while Enterprise Linux gets it from EPEL) -- this
script does not provision the client and only imports utility functions from
the sibling helper.

``SnapOptions`` runs ``snap get -d <name>`` and parses its JSON into a flat
mapping. Nested objects become dotted keys and scalar values become strings.
The special ``system`` namespace reads snapd's global configuration, including
proxy settings. An empty configuration reads as ``{}``. A login-user read denied
by snapd is retried with the host-selected privilege method so the gathered
state remains accurate.

:data:`PACKAGES` covers the fact's namespace kinds: ``lxd`` is a per-snap
namespace present only on some hosts (and a denied unprivileged read there
exercises the escalation retry), ``snapd`` names Ubuntu's installed snapd snap
namespace with no configuration while the RedHat RPM-managed client has no
``snapd`` snap and also reads ``{}``, and ``system`` is snapd's global
namespace with nested configuration. The script is read-only, so it takes no
``--check`` and needs no cleanup.

Run it with::

    uv run python examples/modules/snap/snap_snap_options.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    SnapOptions,
    gather_fact,
    validate_inventory,
)

# The snap provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_snap`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_snap import SUPPORTED_FAMILIES, inventory_parser

# Per-snap namespace, client snap namespace and snapd's global namespace.
PACKAGES = ("lxd", "snapd", "system")


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Read only static inventory data when selecting eligible hosts."""
    return host.family in SUPPORTED_FAMILIES


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_ubuntu_or_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard is_ubuntu_or_redhat): "
                + ", ".join(skipped)
                + " =="
            )

        for package in PACKAGES:
            values = await gather_fact(hosts, SnapOptions, package)
            for host in hosts:
                print(f"== {host.name}: snap.SnapOptions({package!r}) ==")
                print(json.dumps(values[host.name], indent=2))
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
