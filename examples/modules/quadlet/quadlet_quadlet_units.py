# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``quadlet.QuadletUnits`` fact over SSH.

This is a *usage* example, not part of the library. It lists the Quadlet source
files in a generator directory on each systemd-family host with ``gather_fact``,
mapping each file name to its ``QuadletUnit`` record (``{type, mtime}`` -- the
suffix type and the last-modified epoch). A missing directory reads as ``{}``. The
default path is the rootful ``/etc/containers/systemd``; pass a rootless path as
the extra argument to ``gather_fact`` (forwarded verbatim to the fact's
``process``).

The inventory is read from ``inventory.json`` in the current working directory;
connections are closed with ``aclose`` once gathered.

The listing names the generator's source directory, and Quadlet is a systemd
generator, so the gather stays on the families that boot it: ``gather_fact`` takes
no ``when`` guard, so the OpenRC ``Alpine`` hosts are filtered out through
``is_systemd_host`` and reported as skipped rather than listed.

Run it with::

    uv run python examples/modules/quadlet/quadlet_quadlet_units.py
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
    QuadletUnits,
    gather_fact,
    validate_inventory,
)


def is_systemd_host(host: Host) -> bool:
    """Keep the gather on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``); the ``Alpine`` family
    boots OpenRC, which has no generator to read the directory.
    """
    return host.family in {"Ubuntu", "RedHat"}


async def main() -> None:
    all_hosts: list[Host] = []
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_systemd_host(host)]
        skipped = [host.name for host in all_hosts if not is_systemd_host(host)]
        if skipped:
            print("\n== Skipped (when guard is_systemd_host): " + ", ".join(skipped) + " ==")

        units = await gather_fact(hosts, QuadletUnits, "/etc/containers/systemd")
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in all_hosts))

    for host in hosts:
        print(f"== {host.name}: quadlet.QuadletUnits ==")
        print(json.dumps(units[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
