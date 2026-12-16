# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: validate Fluent Bit configuration with ``FluentBitConfigCheck`` on real Ubuntu and RedHat hosts.

The example gathers ``FluentBitConfigCheck`` twice on each real host: once for
the default ``/etc/fluent-bit/fluent-bit.conf`` path and once for a custom
``path`` that does not exist, exercising the optional argument and showing an
invalid result as data. The fact runs ``fluent-bit --dry-run -c <path>`` and
returns a JSON-serializable mapping with ``valid`` and ``errors`` fields, so a
missing binary or invalid configuration is reported as data rather than aborting
the whole gather.

Hosts are read from the inventory file named by ``--inventory`` (e.g.
``inventory.json``) and validated up front with ``validate_inventory``, then the
gather is guarded with ``is_fluent_bit_host`` (the families
``SUPPORTED_FAMILIES`` lists -- ``Ubuntu`` and ``RedHat``, the officially
supported Fluent Bit Linux package targets). Skipped hosts are named on a
``== Skipped (when guard is_fluent_bit_host): ... ==`` line and never connected;
Alpine is excluded because Fluent Bit does not officially support it (musl libc,
no vendor package lane). The guarded hosts are gathered concurrently and closed
in ``finally``.

The example assumes Fluent Bit is already provisioned on the target hosts: run
the standalone ``provision_fluent_bit.py --inventory inventory.json --present
True`` first. It does not provision Fluent Bit itself and only imports utility
constants and functions from the helper. The fact makes no host changes and
needs no ``--check`` switch.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_config_check.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    FluentBitConfigCheck,
    Host,
    HostConnectionError,
    InventoryError,
    gather_fact,
    validate_inventory,
)

# The Fluent Bit provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_fluent_bit`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_fluent_bit import SUPPORTED_FAMILIES, inventory_parser

DEFAULT_CONFIG_PATH = "/etc/fluent-bit/fluent-bit.conf"
MISSING_CONFIG_PATH = "/etc/fluent-bit/reemote-missing.conf"


def is_fluent_bit_host(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact --
    the rule every ``when`` predicate follows so the guard stays stable. Fluent
    Bit publishes official packages for Ubuntu and the Red Hat family only, so an
    Alpine host could never report a supported configuration to validate; it is
    skipped on purpose and never connected.
    """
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
        # gather_fact takes no ``when`` of its own, so filtering the host list
        # is the equivalent of the driver skipping a guarded request -- the
        # skipped hosts never reach the fan-out and are never connected.
        hosts = [host for host in all_hosts if is_fluent_bit_host(host)]
        skipped = [host.name for host in all_hosts if not is_fluent_bit_host(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_fluent_bit_host): "
                + ", ".join(skipped)
                + " =="
            )
        checks = await gather_fact(hosts, FluentBitConfigCheck)
        missing_checks = await gather_fact(
            hosts, FluentBitConfigCheck, path=MISSING_CONFIG_PATH
        )
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        # The library reports an unreachable host or a failed fact command as a
        # typed error whose message names the host. Print it and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in hosts:
        print(f"== {host.name}: FluentBitConfigCheck ({DEFAULT_CONFIG_PATH}) ==")
        print(json.dumps(checks[host.name], indent=2))
        print(f"== {host.name}: FluentBitConfigCheck ({MISSING_CONFIG_PATH}) ==")
        print(json.dumps(missing_checks[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
