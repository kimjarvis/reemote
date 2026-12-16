# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``flatpak.FlatpakPackages`` fact on real Ubuntu and
RedHat servers.

This is a *usage* example, not part of the library. Like
``flatpak_flatpak_package.py``, it reads a single **fact** directly over the
*real SSH transport* (asyncssh) instead of driving the two-phase execution
model -- but the target host is not hard-coded: the inventory comes from the
file named by ``--inventory`` (e.g. ``inventory.json``):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which
   is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Guard the gather with the same ``is_ubuntu_or_redhat`` predicate: it reads
   only **static** inventory data -- ``host.family`` -- and the fact is
   gathered on the hosts that pass it. ``gather_fact`` itself takes no ``when``
   parameter, so the predicate filters the host list before the fan-out -- the
   direct equivalent of a driver-side skip. Hosts in the ``"Alpine"`` family
   are named in a ``== Skipped (when guard is_ubuntu_or_redhat): ... ==`` line
   and never contacted.
4. Gather ``FlatpakPackages`` on the guarded hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a host-name-keyed
   mapping -- then print each host's raw ID list with ``json.dumps(...,
   indent=2)``. Both installation scopes are read: the default
   ``method="system"`` and ``method="user"``.

``FlatpakPackages`` runs ``flatpak list --system --app --columns=application``
(or ``--user`` for the user scope) and parses the one-column table into a bare
``list[str]`` of application IDs: the ``Application ID`` header is discarded,
each remaining non-blank row contributes one dotted reverse-domain ID in
flatpak's own listing order, duplicates are dropped at their first occurrence,
and the answer keeps the baseline's scalar-list shape rather than record
dicts. A host with nothing installed, or without ``flatpak`` at all, reads as
``[]`` -- the command's ``2>/dev/null || true`` tail swallows the non-zero exit
a missing tool produces, mirroring the baseline's deliberately dropped
``requires_command`` gating. The list returned here is normally empty because
the supporting provisioning installs only flatpak and its ``flathub`` remote,
not any application; run ``flatpak_packages.py`` to install and then remove an
application.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); edit that file to target your machines. Hosts outside the
``"Ubuntu"`` and ``"RedHat"`` families -- the ``"Alpine"`` hosts -- are skipped
by the guard.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The example assumes the module's supporting software is already provisioned
with ``provision_flatpak.py --inventory inventory.json --present True``; it
does not provision flatpak itself. This read-only fact script makes no host
changes and has no ``--check`` switch.

Run it with::

    uv run python examples/modules/flatpak/flatpak_flatpak_packages.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    FlatpakPackages,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The flatpak provisioning helper sits beside this script; add its directory
# to sys.path so ``import provision_flatpak`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_flatpak import SUPPORTED_FAMILIES, inventory_parser


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function so the two phases of any deploy using it reach the
    same eligibility decision. The Ubuntu and RedHat demo hosts are the ones
    ``provision_flatpak.py`` provisions with flatpak, so the gather is guarded
    to those two families; the Alpine hosts outside them are filtered out
    instead of being asked to run ``flatpak list``.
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

        # Materialize every inventory entry up front, then guard the gather
        # below -- a skipped host never reaches the fan-out at all.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_ubuntu_or_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard is_ubuntu_or_redhat): "
                + ", ".join(skipped)
                + " =="
            )
        # Gather the fact across the guarded hosts concurrently, reading both
        # installation scopes so the fact's ``method`` flag is exercised too.
        installed = await gather_fact(hosts, FlatpakPackages)
        user_installed = await gather_fact(hosts, FlatpakPackages, method="user")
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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports an unreachable host or a failed fact command as a
        # typed error whose message already names the host. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: flatpak.FlatpakPackages(method='system') ==")
        print(json.dumps(installed[host.name], indent=2))
        print(f"== {host.name}: flatpak.FlatpakPackages(method='user') ==")
        print(json.dumps(user_installed[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
