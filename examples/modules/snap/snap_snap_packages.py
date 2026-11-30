# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``snap.SnapPackages`` fact on real Ubuntu and RedHat servers.

This is a *usage* example, not part of the library. Like
``examples/modules/apk/apk_apk_packages.py``, it reads a single **fact** directly over
the *real SSH transport* (asyncssh) instead of driving the two-phase execution model --
but the target host is not hard-coded: the inventory comes from ``inventory.json`` in
the current working directory:

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Guard the gather with a ``when`` predicate, the same style as the deploy
   meta-parameter (see ``examples/demonstrations/
   composed_when_guard.py``): ``is_ubuntu_or_redhat`` reads only **static**
   inventory data -- ``host.family`` -- and the fact is gathered on the hosts
   that pass it. ``gather_fact`` itself takes no ``when`` parameter, so the
   predicate filters the host list before the fan-out -- the direct equivalent
   of a driver-side skip. The shared ``inventory.json`` holds one host in the
   ``"Ubuntu"`` family and two in the ``"RedHat"`` family alongside one in
   ``"Alpine"``, so the run prints its three listings plus a
   ``== Skipped (when guard is_ubuntu_or_redhat): ... ==`` line
   naming the Alpine host.
4. Gather ``SnapPackages`` on the guarded hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` (this fact takes no
   argument, unlike its ``SnapPackage`` sibling) and returns a host-name-keyed
   mapping -- then print each host's list of installed snap names with
   ``json.dumps(..., indent=2)``.

``SnapPackages`` runs ``snap list``, drops the header row and keeps the
leading ``Name`` token of every row, in listing order -- the baseline's bare
installed-name list. A host without ``snap``, or with nothing installed,
prints no rows -- the command's ``2>/dev/null || true`` swallows the
non-zero exit -- so it reads as the empty list ``[]`` outright, matching
the baseline's ``default = list`` tolerance; the baseline's ``requires_command``
gating on ``snap`` is deliberately dropped for the same reason. Where
``SnapPackage`` answers *one* package's identity per call, this fact is the
cheap whole-fleet listing -- what to run ``snap.package`` against next.

The inventory is read from ``inventory.json`` in the current working directory (edit it
there to target your machines); hosts outside the ``"Ubuntu"`` and ``"RedHat"``
families -- the ``"Alpine"`` one -- are skipped by the ``when`` guard.

Enterprise Linux ships no snap client, so this example provisions it itself before
gathering: ``main`` first awaits ``provision_snap`` from the sibling
``provision_snap.py``, which installs the EPEL ``snapd`` RPM with ``dnf.packages`` and
brings ``snapd.service``/``snapd.socket`` and the ``/snap`` symlink up -- the steps
that RPM leaves to the operator. Ubuntu needs none of them, so the helper has no
Ubuntu entry. Each host then lists its own fleet: the demo Ubuntu host carries the
snaps installed there (``lxd``, ``mysql``, ``postgresql``, ...), the RedHat hosts
whatever their ``snap list`` holds.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/snap/snap_snap_packages.py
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
    SnapPackages,
    gather_fact,
    validate_inventory,
)

# The snap provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_snap`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_snap import provision_snap


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. snap is the
    client the gather runs: Ubuntu ships it and ``provision_snap.py`` installs it
    on the RedHat hosts, so the gather is guarded to those two families; the
    Alpine host outside them has no snap package at all.
    """
    return host.family in ("Ubuntu", "RedHat")


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install and start snapd on the RedHat hosts before the fact is
        # gathered, so the listing reads even on a host where the client was
        # never installed (see provision_snap.py).
        print("\n== Provisioning snap (provision_snap.py) ==")
        await provision_snap(inventory)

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
        # fans SnapPackages.process out with asyncio.gather -- no argument to
        # forward, the fact lists whatever the host has installed -- and
        # returns a host-name-keyed mapping of name lists. process runs
        # snap list over SSH and keeps each row's leading Name token; nothing
        # installed (or no snap at all) reads as [].
        snap_packages = await gather_fact(hosts, SnapPackages)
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
        # the host. The listing gather itself tolerates a missing tool (the
        # command ends in ``|| true``), so a CommandError here means the
        # connection broke or the snapd provisioning failed; PrivilegeError
        # means the elevated install or unit bring-up was rejected. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: snap.SnapPackages ==")
        print(json.dumps(snap_packages[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
