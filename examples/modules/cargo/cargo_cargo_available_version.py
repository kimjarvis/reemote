# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``cargo.CargoAvailableVersion`` fact on real servers.

This is a *usage* example, not part of the library. Like
``cargo_cargo_packages.py``, it reads a single **fact** directly over the
*real SSH transport* (asyncssh) instead of driving the two-phase execution
model. The target hosts come from the inventory file named by ``--inventory``
(e.g. ``inventory.json``):

1. Read and parse the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``), then validate it up front with ``validate_inventory`` so
   a malformed entry fails before any host is materialized or connected.
2. Materialize every entry as a plain ``Host`` with ``Host.from_inventory``.
   Each host lazily opens its asyncssh connection when the fact is gathered.
3. Gather ``CargoAvailableVersion`` for ``ripgrep`` across every host with
   ``gather_fact`` and print each host's answer as JSON.

``CargoAvailableVersion`` runs ``cargo search <package> --limit 100`` against the
registry configured in the host's cargo home. Cargo search is fuzzy, so the fact
accepts only an exact crate-name row and returns ``None`` when no matching row is
published; registry command failures raise ``CommandError`` rather than looking
like an absent crate. The example leaves ``cargo_home`` unset, letting each
host use its own ``CARGO_HOME`` (or cargo's default).

This example assumes cargo is already provisioned on every host: run the
standalone ``provision_cargo.py --inventory inventory.json --present True``
first, so the bare ``cargo search`` command finds a real cargo binary. It does
not provision cargo itself; it only imports the shared ``inventory_parser``
utility from the helper. The gather is read-only and leaves every host as it
found it.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/cargo/cargo_cargo_available_version.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CargoAvailableVersion,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The cargo provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_cargo`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_cargo import inventory_parser

PACKAGE = "ripgrep"


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # No family guard: every host queries the same registry through cargo,
        # and a provisioned toolchain makes the command meaningful on all hosts.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # gather_fact fans CargoAvailableVersion.process out concurrently and
        # returns a host-name-keyed mapping. The required package argument is
        # forwarded to every host; each answer is a version string or None.
        available_versions = await gather_fact(
            hosts, CargoAvailableVersion, PACKAGE
        )
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # Host-level failures are typed and already name the host. A missing
        # cargo surfaces as CommandNotFoundError, a CommandError subclass, and
        # is caught here on an unprovisioned host.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))

    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: cargo.CargoAvailableVersion({PACKAGE}) ==")
        print(json.dumps(available_versions[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
