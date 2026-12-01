# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``cargo.CargoAvailableVersion`` fact on real servers.

This is a *usage* example, not part of the library. Like
``cargo_cargo_packages.py``, it reads a single **fact** directly over the
*real SSH transport* (asyncssh) instead of driving the two-phase execution
model. The target hosts come from ``inventory.json`` in the current working
directory:

1. Read and parse the inventory JSON, then validate it up front with
   ``validate_inventory`` so a malformed entry fails before any host is
   materialized or connected.
2. Materialize every entry as a plain ``Host`` with ``Host.from_inventory``.
   Each host lazily opens its asyncssh connection when the fact is gathered.
3. Await ``provision_cargo`` so every family has a real cargo binary before
   the bare ``cargo search`` command runs.
4. Gather ``CargoAvailableVersion`` for ``ripgrep`` across every host with
   ``gather_fact`` and print each host's answer as JSON.

``CargoAvailableVersion`` runs ``cargo search <package> --limit 100`` against the
registry configured in the host's cargo home. Cargo search is fuzzy, so the fact
accepts only an exact crate-name row and returns ``None`` when no matching row is
published; registry command failures raise ``CommandError`` rather than looking
like an absent crate. The example leaves ``cargo_home`` unset, letting each
host use its own ``CARGO_HOME`` (or cargo's default).

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/cargo/cargo_cargo_available_version.py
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
from provision_cargo import provision_cargo

PACKAGE = "ripgrep"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # The fact command is bare, so install the family's cargo toolchain
        # first rather than letting an unprovisioned host answer exit 127.
        print("\n== Provisioning cargo (provision_cargo.py) ==")
        await provision_cargo(inventory)

        # No family guard: every host queries the same registry through cargo,
        # and provisioning above makes the command meaningful on all families.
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
        # is caught here if provisioning did not leave a usable toolchain.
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
