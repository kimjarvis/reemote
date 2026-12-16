# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``apt.DebPackage`` fact on a real Ubuntu server.

This is a *usage* example, not part of the library. Like
``examples/modules/apt/apt_apt_packages.py``, it reads a single **fact** directly over
the *real SSH transport* (asyncssh) instead of driving the two-phase execution model --
the target hosts are not hard-coded: the inventory comes from the file named by
``--inventory`` (e.g. ``inventory.json``):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and parse
   it as JSON -- an inventory is just a list of dictionaries, which is exactly what JSON
   expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Guard the gather with a ``when`` predicate, the same style as the deploy
   meta-parameter (see ``examples/demonstrations/composition/
   composed_when_guard.py``): ``is_ubuntu`` reads only **static** inventory
   data -- ``host.family`` -- and the fact is gathered on the hosts that pass
   it. ``gather_fact`` itself takes no ``when`` parameter, so the predicate
   filters the host list before the fan-out -- the direct equivalent of a
   driver-side skip. The inventory file holds hosts in the ``"Ubuntu"``
   family alongside hosts in other families, so the run prints its Ubuntu
   results plus a ``== Skipped (when guard is_ubuntu): ... ==`` line naming
   every other one.
4. Gather ``DebPackage`` for the package named by ``PACKAGE`` on the guarded
   hosts at once with the driver's ``gather_fact`` helper -- it fans the fact's
   ``process`` coroutine out across the inventory with ``asyncio.gather``,
   forwarding the package name as the fact's argument, and returns a
   host-name-keyed mapping -- then print each host's ``DebPackageInfo`` dict
   (``name`` and ``version``, or ``None`` when absent) with
   ``json.dumps(..., indent=2)``.

``DebPackage`` reads a ``.deb`` file's control metadata with ``dpkg -I`` or an
installed package's record with ``dpkg -s`` and returns the plain
``{name, version}`` ``DebPackageInfo`` dict, or ``None`` when the path or
package is unknown. The fact is the identity read ``apt.deb`` uses to derive the
package name and version from a staged ``.deb`` file; passing an installed
package name -- here ``bash``, present on every Ubuntu host -- reads the same
shape from the package database instead.

The example reads the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
and assumes the module's supporting software is already provisioned with
``provision_apt.py --inventory inventory.json --present True``; it does not provide it
itself, and as a read-only fact gather it changes nothing on the host. Hosts outside the
``"Ubuntu"`` family are skipped by the ``when`` guard.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/apt/apt_deb_package.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    DebPackage,
    Host,
    HostConnectionError,
    InventoryError,
    gather_fact,
    validate_inventory,
)

# The apt provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_apt`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_apt import inventory_parser

# The installed package viewed through the same DebPackage identity fact
# ``apt.deb`` uses for a staged ``.deb`` file. bash is present on every Ubuntu
# host, so this reads {name, version} on each; pass a remote ``.deb`` path in
# its place to read a file's metadata instead.
PACKAGE = "bash"


def is_ubuntu(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "Ubuntu"


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front, then guard the gather
        # below -- a skipped host never reaches the fan-out at all.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        # Apply the ``when`` guard before the fan-out: gather_fact has no
        # ``when`` parameter of its own, so filtering the host list with the
        # predicate is the equivalent of the driver skipping a guarded
        # request on ineligible hosts -- the skipped hosts are never
        # connected, exactly as a skipped request is never materialized.
        hosts = [host for host in all_hosts if is_ubuntu(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_ubuntu): " + ", ".join(skipped) + " ==")
        # Gather the fact across the guarded hosts concurrently: gather_fact
        # fans DebPackage.process out with asyncio.gather, forwarding PACKAGE
        # as the fact's argument, and returns a host-name-keyed mapping.
        # process reads the package metadata over SSH and reports its name and
        # version, or None when the package is absent.
        packages = await gather_fact(hosts, DebPackage, PACKAGE)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        # The library reports an unreachable host or a failed fact command as a
        # typed error whose message already names the host (a missing dpkg
        # binary surfaces as CommandNotFoundError, a CommandError subclass).
        # Print that message -- no traceback -- and exit non-zero so the
        # failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: apt.DebPackage({PACKAGE!r}) ==")
        print(json.dumps(packages[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
