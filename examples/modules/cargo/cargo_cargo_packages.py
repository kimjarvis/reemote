# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``cargo.CargoPackages`` fact on every family's real server.

This is a *usage* example, not part of the library. Like
``examples/modules/go/go_go_packages.py``, it reads a single **fact** directly
over the *real SSH transport* (asyncssh) instead of driving the two-phase
execution model -- the target hosts are not hard-coded: the inventory comes from
the inventory file named by ``--inventory`` (e.g. ``inventory.json``):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which is
   exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather on every one of them, with no ``when`` predicate filtering the host
   list: the three families the shared inventory holds -- ``"Alpine"``,
   ``"Ubuntu"`` and ``"RedHat"`` -- each carry a cargo package the standalone
   provisioner can install. A family-only guard would be the wrong shape for this
   module: the fact command is the same ``cargo install --list`` everywhere, so
   the read is not per-family work but one fan-out over the whole inventory, and
   every host is connected and printed.
4. Gather ``CargoPackages`` on those hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out across
   the inventory with ``asyncio.gather`` and returns a host-name-keyed mapping --
   then print each host's list of ``CargoPackageInfo`` entries (a crate ``name``
   plus one installed ``version``) with ``json.dumps(..., indent=2)``.

``CargoPackages`` runs ``cargo install --list`` and keeps only its
``<crate> v<version>`` header rows, so the listing reports exactly the crates
installed globally via ``cargo install``. The baseline's ``dict[str, set[str]]``
is here a sorted, de-duplicated list of ``CargoPackageInfo`` entries -- one per
name/version pair, since the listing prints one header row per installed
version. The ``- <path>`` binary lines under each header, blank lines and stray
noise contribute nothing, and the ``v`` prefix is stripped from the version --
exactly the baseline's own rule. A host with cargo but nothing installed answers
the natural ``[]``.

This example calls the fact with no arguments, so its optional ``cargo_home``
and ``root`` selectors stay at their defaults: one global install tree is
listed per host, exactly as the toolchain reports it.

The baseline's ``requires_command = "cargo"`` gate is deliberately dropped, and
-- unlike the go module's self-guarded command -- the fact command here is bare:
on a host without cargo it exits 127 and the gather raises
``CommandNotFoundError`` (a ``CommandError``), because an environment without
the toolchain is an error the deployer hears about, not a silently empty fact.
This example assumes cargo is already provisioned on every host: run the
standalone ``provision_cargo.py --inventory inventory.json --present True``
first. The helper idempotently installs the family's own package (``rustup``
on Ubuntu 24.04+, the plain ``cargo`` deb on older Ubuntu, ``cargo`` through
``dnf.packages``, ``cargo`` through ``apk.packages``) plus the C compiler
``cargo install`` needs, so the fact
command runs against a real ``cargo`` on every host and no inventory entry is
left out of the listing. This example does not provision cargo itself; it only
imports the shared ``inventory_parser`` utility from the helper. The gather is
read-only and leaves every host as it found it.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/cargo/cargo_cargo_packages.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CargoPackages,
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


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front: nothing is filtered out,
        # so each family's host is connected and gets its own listing.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across the hosts concurrently: gather_fact
        # fans CargoPackages.process out with asyncio.gather and returns a
        # host-name-keyed mapping. process runs ``cargo install --list`` over
        # SSH and parses its header rows into a sorted list of CargoPackageInfo
        # entries; each host reports its own globally installed crates.
        cargo_packages = await gather_fact(hosts, CargoPackages)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, and it fails
        # before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports an unreachable host, a failed command or a
        # rejected sudo credential as a typed error whose message already names
        # the host -- and a missing cargo too: the fact command is bare, so a
        # 127 exit surfaces as ``CommandNotFoundError``, a ``CommandError``
        # subclass caught here (it surfaces on an unprovisioned host).
        # Print that message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: cargo.CargoPackages ==")
        print(json.dumps(cargo_packages[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
