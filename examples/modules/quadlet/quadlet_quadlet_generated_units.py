# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``quadlet.QuadletGeneratedUnits`` fact over SSH.

This is a *usage* example, not part of the library. It runs one
``systemctl show`` over the generated systemd unit names you pass and maps each to
its ``QuadletGeneratedUnit`` record (``{load, active, enabled}``) -- the state
``quadlet.service`` reconciles against. The unit names are the *generated* ones
(``web.container`` generates ``web.service``, ``db.pod`` generates
``db-pod.service``), supplied as a tuple via the fact's ``process`` argument.

The inventory is read from ``inventory.json`` in the current working directory;
connections are closed with ``aclose`` once gathered.

The probe is a ``systemctl show``, and Quadlet only exists as a systemd
generator: the ``Alpine`` hosts in the shared inventory boot OpenRC, so
``gather_fact`` -- which has no ``when`` guard -- runs on the systemd hosts only,
with the others reported as skipped rather than failing the gather with
``systemctl: not found``.

Run it with::

    uv run python examples/modules/quadlet/quadlet_quadlet_generated_units.py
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
    QuadletGeneratedUnits,
    gather_fact,
    validate_inventory,
)

# The generated systemd unit names to inspect (not the ``.container`` sources).
UNITS = ("web.service", "db-pod.service")


def is_systemd_host(host: Host) -> bool:
    """Keep the gather on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``); the ``Alpine`` family
    boots OpenRC, where neither the generator nor ``systemctl`` exists.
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

        generated = await gather_fact(hosts, QuadletGeneratedUnits, UNITS)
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
        print(f"== {host.name}: quadlet.QuadletGeneratedUnits ==")
        print(json.dumps(generated[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
