# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``quadlet.QuadletGeneratedUnits`` fact over SSH.

This is a *usage* example, not part of the library. It runs one
``systemctl show`` over the generated systemd unit names you pass and maps each to
its ``QuadletGeneratedUnit`` record (``{load, active, enabled}``) -- the state
``quadlet.service`` reconciles against. The unit names are the *generated* ones
(``web.container`` generates ``web.service``, ``db.pod`` generates
``db-pod.service``), supplied as a tuple via the fact's ``process`` argument. The
probe asks for a service, a pod-generated service and a volume unit; a name that
was never generated comes back as a ``not-found`` record.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); connections are closed with ``aclose`` once gathered.

**Host prerequisite.** This fact is a read-only ``systemctl show``; the supporting
software is installed separately by ``provision_quadlet.py --inventory
inventory.json --present True`` before the suite runs. The script assumes it is
present, does not provision it, and only imports utility functions from that
script.

The probe is a ``systemctl show``, and Quadlet only exists as a systemd
generator: the ``Alpine`` hosts in the shared inventory boot OpenRC, so
``gather_fact`` -- which has no ``when`` guard -- runs on the systemd hosts only,
with the others reported as skipped rather than failing the gather with
``systemctl: not found``.

Run it with::

    uv run python examples/modules/quadlet/quadlet_quadlet_generated_units.py --inventory inventory.json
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

# The Quadlet provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_quadlet`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_quadlet import inventory_parser

# The generated systemd unit names to inspect (not the ``.container`` sources).
UNITS = ("web.service", "db-pod.service", "cache.volume")


def is_systemd_host(host: Host) -> bool:
    """Keep the gather on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``); the ``Alpine`` family
    boots OpenRC, where neither the generator nor ``systemctl`` exists.
    """
    return host.family in {"Ubuntu", "RedHat"}


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    all_hosts: list[Host] = []
    hosts: list[Host] = []
    generated: dict[str, object] = {}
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
