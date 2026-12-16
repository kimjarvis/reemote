# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``quadlet.QuadletUnits`` fact over SSH.

This is a *usage* example, not part of the library. It lists the Quadlet source
files in a generator directory on each systemd-family host with ``gather_fact``,
mapping each file name to its ``QuadletUnit`` record (``{type, mtime}`` -- the
suffix type and the last-modified epoch). A missing directory reads as ``{}``.
The script gathers twice: once with the fact's default rootful path
(``/etc/containers/systemd``) and once with the ``admin`` user's rootless path
(``/home/admin/.config/containers/systemd``), exercising the default argument and
an explicit path.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); connections are closed with ``aclose`` once gathered.

**Host prerequisite.** The supporting software and the ``admin`` principal are
installed separately: run ``provision_quadlet.py --inventory inventory.json
--present True`` first. This script assumes they are already present, does not
provision them, and only imports utility functions from that script. The fact is
a plain directory listing and installs nothing itself.

The listing names the generator's source directory, and Quadlet is a systemd
generator, so the gather stays on the families that boot it: ``gather_fact`` takes
no ``when`` guard, so the OpenRC ``Alpine`` hosts are filtered out through
``is_systemd_host`` and reported as skipped rather than listed.

Run it with::

    uv run python examples/modules/quadlet/quadlet_quadlet_units.py --inventory inventory.json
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
    QuadletUnits,
    gather_fact,
    validate_inventory,
)

# The Quadlet provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_quadlet`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_quadlet import QUADLET_USER, inventory_parser

ROOTLESS_PATH = f"/home/{QUADLET_USER}/.config/containers/systemd"


def is_systemd_host(host: Host) -> bool:
    """Keep the gather on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``); the ``Alpine`` family
    boots OpenRC, which has no generator to read the directory.
    """
    return host.family in {"Ubuntu", "RedHat"}


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    all_hosts: list[Host] = []
    hosts: list[Host] = []
    rootful: dict[str, object] = {}
    rootless: dict[str, object] = {}
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_systemd_host(host)]
        skipped = [host.name for host in all_hosts if not is_systemd_host(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_systemd_host): "
                + ", ".join(skipped)
                + " =="
            )

        rootful = await gather_fact(hosts, QuadletUnits)
        rootless = await gather_fact(hosts, QuadletUnits, ROOTLESS_PATH)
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
        await asyncio.gather(*(host.aclose() for host in all_hosts))

    for host in hosts:
        print(f"== {host.name}: quadlet.QuadletUnits (rootful) ==")
        print(json.dumps(rootful[host.name], indent=2))
        print(f"== {host.name}: quadlet.QuadletUnits (rootless) ==")
        print(json.dumps(rootless[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
