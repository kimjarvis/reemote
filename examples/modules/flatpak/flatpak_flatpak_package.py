# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``flatpak.FlatpakPackage`` fact for one package on real
Ubuntu and RedHat servers.

This is a *usage* example, not part of the library. Like
``examples/modules/snap/snap_snap_package.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model -- but the target host is not hard-coded: the
inventory comes from the file named by ``--inventory`` (e.g. ``inventory.json``):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which
   is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Guard the gather with a ``when`` predicate, the same style as the deploy
   meta-parameter (see ``examples/demonstrations/
   composed_when_guard.py``): ``is_ubuntu_or_redhat`` reads only **static**
   inventory data -- ``host.family`` -- and the fact is gathered on the hosts
   that pass it. ``gather_fact`` itself takes no ``when`` parameter, so the
   predicate filters the host list before the fan-out -- the direct equivalent
   of a driver-side skip. The shared inventory holds three hosts in the
   ``"Ubuntu"`` family and two in the ``"RedHat"`` family alongside two in
   ``"Alpine"``, so the run prints two flatpak results per host -- one per
   installation scope -- plus a
   ``== Skipped (when guard is_ubuntu_or_redhat): ... ==`` line naming the
   Alpine hosts.
4. Gather ``FlatpakPackage`` for the package ``org.videolan.VLC`` on the
   guarded hosts at once with the driver's ``gather_fact`` helper -- it fans
   the fact's ``process`` coroutine out across the inventory with
   ``asyncio.gather``, forwarding the package name as the fact's argument, and
   returns a host-name-keyed mapping -- then print each host's raw metadata
   dict with ``json.dumps(..., indent=2)``. Both installation scopes are read:
   the default ``method="system"`` and ``method="user"``, so the printed
   results exercise the fact's scope flag as well.

``FlatpakPackage`` runs ``flatpak info --system org.videolan.VLC`` (or
``--user`` for the user scope) and parses the three tracked indented label rows
of its output into the application's reverse-domain ``id``, its full install
``ref`` and its installed ``version``. Only the indented label rows are read,
so the unindented title line, the blank separators and every other label
(``Arch``, ``Branch``, ``License``, ``Origin``, ``Installation``, ``Installed``
and the commit block) are ignored -- exactly as the baseline's three capture
groups do. An absent package (or a host without ``flatpak``) prints no tracked
row -- the command's ``2>/dev/null || true`` swallows the non-zero exit and the
``error: ... not installed`` line goes to the suppressed stderr -- so it
reports ``None`` outright, matching the ``apt.DebPackage`` tolerance rather
than the baseline's empty ``{}``. The baseline's ``requires_command`` gating on
``flatpak`` is deliberately dropped for the same reason. A present package that
simply prints no ``Version:`` row (a runtime) keeps the key with its
empty-string default, so the entry always carries all three fields.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); edit that file to target your machines, and point
``PACKAGE`` at the flatpak application ID you want to inspect. Hosts outside
the ``"Ubuntu"`` and ``"RedHat"`` families -- the ``"Alpine"`` hosts -- are
skipped by the guard.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The example assumes the module's supporting software is already provisioned
with ``provision_flatpak.py --inventory inventory.json --present True``; it
does not provision flatpak itself. Provisioning installs only the tool and the
``flathub`` remote, not any application, so the ``org.videolan.VLC`` ID this
example inspects still reads as ``None`` unless it was installed beforehand --
run ``flatpak_packages.py`` (which installs and then removes VLC) to see a
present package's metadata. This read-only fact script makes no host changes
and has no ``--check`` switch.

Run it with::

    uv run python examples/modules/flatpak/flatpak_flatpak_package.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    FlatpakPackage,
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

# The flatpak application whose identity to inspect: its ID, its install ref
# and its installed version.
PACKAGE = "org.videolan.VLC"


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The Ubuntu and
    RedHat demo hosts are the ones ``provision_flatpak.py`` provisions with
    flatpak before this gather (see the module docstring), so the gather is
    guarded to those two families; the ``flatpak info`` command would fail on
    the Alpine hosts outside them, so they are filtered out instead.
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
        # Apply the ``when`` guard before the fan-out: gather_fact has no
        # ``when`` parameter of its own, so filtering the host list with the
        # predicate is the equivalent of the driver skipping a guarded
        # request on ineligible hosts -- the skipped hosts are never
        # connected, exactly as a skipped request is never materialized.
        hosts = [host for host in all_hosts if is_ubuntu_or_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard is_ubuntu_or_redhat): "
                + ", ".join(skipped)
                + " =="
            )
        # Gather the fact across the guarded hosts concurrently: gather_fact
        # fans FlatpakPackage.process out with asyncio.gather, forwarding
        # PACKAGE as the fact's argument, and returns a host-name-keyed
        # mapping. Read both installation scopes so the fact's ``method``
        # flag is exercised on real hosts.
        flatpak_package = await gather_fact(hosts, FlatpakPackage, PACKAGE)
        flatpak_user_package = await gather_fact(
            hosts, FlatpakPackage, PACKAGE, method="user"
        )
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
        # The library reports an unreachable host, a failed fact command or a
        # rejected sudo credential as a typed error whose message already names
        # the host. The info gather itself tolerates an absent package (the
        # command ends in ``|| true``), so a CommandError here means the
        # connection broke. Print that message -- no traceback -- and exit
        # non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(
            f"== {host.name}: flatpak.FlatpakPackage({PACKAGE!r}, "
            "method='system') =="
        )
        print(json.dumps(flatpak_package[host.name], indent=2))
        print(
            f"== {host.name}: flatpak.FlatpakPackage({PACKAGE!r}, "
            "method='user') =="
        )
        print(json.dumps(flatpak_user_package[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
