# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``quadlet.QuadletGeneratorPath`` fact over SSH.

This is a *usage* example, not part of the library. It reads the located Quadlet
systemd generator binary on each systemd-family host with ``gather_fact`` -- a
plain ``Host`` over the real asyncssh transport, no two-phase deploy. The fact
probes the candidate generator paths and reports the first executable one, or
``None`` when the host has no Quadlet support, so the fleet read tells you which
machines can run ``quadlet.validate``/``quadlet.unit`` before you target them.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); every connection is closed with ``aclose`` once the facts are
gathered.

**Host prerequisite.** The supporting software is installed separately: run
``provision_quadlet.py --inventory inventory.json --present True`` first. This
script assumes Podman (which carries the Quadlet generator) is already present,
does not provision it, and only imports utility functions from that script. On a
distribution whose Podman predates the 4.4 vendoring (Ubuntu 22.04 ships 3.4.4)
the fact honestly answers ``None``.

Quadlet is a systemd generator and the suite is scoped to the families that boot
it: ``gather_fact`` takes no ``when`` guard, so the ``Alpine`` hosts -- which boot
OpenRC, where the located generator would never be invoked -- are filtered out
through ``is_systemd_host`` and reported as skipped, the same way the deploy
examples guard their requests.

Run it with::

    uv run python examples/modules/quadlet/quadlet_quadlet_generator_path.py --inventory inventory.json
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
    QuadletGeneratorPath,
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


def is_systemd_host(host: Host) -> bool:
    """Keep the gather on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``); the ``Alpine`` family
    boots OpenRC, which runs no Quadlet generator.
    """
    return host.family in {"Ubuntu", "RedHat"}


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    all_hosts: list[Host] = []
    hosts: list[Host] = []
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

        generators = await gather_fact(hosts, QuadletGeneratorPath)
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
        path = generators[host.name]
        print(f"== {host.name}: quadlet.QuadletGeneratorPath ==")
        print(path or "(no Quadlet generator installed)")


if __name__ == "__main__":
    asyncio.run(main())
