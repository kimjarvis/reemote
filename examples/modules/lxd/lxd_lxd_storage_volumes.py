# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``lxd.LxdStorageVolumes`` fact on real Ubuntu and RedHat hosts.

This is a *usage* example, not part of the library. It reads a single
**fact** directly over the *real SSH transport* (asyncssh) instead of
driving the two-phase execution model:

1. Read the inventory file named by the required ``-i``/``--inventory`` argument (e.g.
   ``inventory.json``) and parse it as JSON -- an inventory is just a list of
   dictionaries, which is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError`` naming
   the offending entry, *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Guard the gather with a ``when`` predicate: ``is_supported`` composes the
   ``"Ubuntu"`` and ``"RedHat"`` single-family guards and reads only **static**
   inventory data -- ``host.family`` -- so the fact is gathered on the hosts
   that pass it. ``gather_fact`` itself takes no ``when`` parameter, so the
   predicate filters the host list before the fan-out -- the direct equivalent
   of a driver-side skip. Hosts outside those two families are named on a
   ``== Skipped (when guard is_supported): ... ==`` line and never connected.
4. Gather ``LxdStorageVolumes`` on the guarded hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's list of volume
   entries with ``json.dumps(..., indent=2)``.

The fact runs ``lxc storage volume list fast --format json --project
default`` as the login user, who needs access to the LXD daemon socket
(member of the ``lxd`` group). The listing covers the pool's CUSTOM
volumes (the user-manageable ones ``lxd.storage_volume`` creates) and
its instance/image-managed volumes (type != custom, which LXD owns and
the operation refuses to touch). The read is guarded (``2>/dev/null ||
true``): a missing pool reads as ``[]`` rather than failing the gather.
The sibling ``lxd_storage_pool.py`` example creates and removes the ``fast``
pool, or pass another ``pool`` (and ``project``/``remote``) to
``gather_fact``.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

**Host prerequisite.** The fact examples assume LXD is already provisioned on
the hosts and do not provision it: run the standalone sibling
``provision_lxd.py`` first with ``--inventory inventory.json --present True``
(the same script with ``--present False`` removes the snap and returns the
hosts to their pre-provision state). On Ubuntu and RedHat it installs the
``lxd`` snap (pinned to the ``6/stable`` channel), enables EPEL ``snapd`` and
its ``/usr/sbin`` wrappers on RedHat, runs ``lxd init --auto`` and adds the
login user to the ``lxd`` group. Socket access for the gather is covered by
that group membership, and every run opens a fresh SSH session, which picks
it up. This example only imports the ``inventory_parser`` utility from that
script and makes no host changes, so there is nothing to undo.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); replace it with your own file to target your machines.

Run it with::

    uv run python examples/modules/lxd/lxd_lxd_storage_volumes.py --inventory inventory.json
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
    LxdStorageVolumes,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The LXD provisioning helper sits beside this script; add its directory
# to sys.path so ``import provision_lxd`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_lxd import inventory_parser


def is_ubuntu(host: Host) -> bool:
    """``when`` guard half: the host belongs to the ``"Ubuntu"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. One half of
    :func:`is_supported`, the filter this gather actually applies.
    """
    return host.family == "Ubuntu"


def is_redhat(host: Host) -> bool:
    """``when`` guard half: the host belongs to the ``"RedHat"`` OS family.

    The same static read of ``host.family``, and the other half of
    :func:`is_supported`. LXD reaches Enterprise Linux through the EPEL
    ``snapd`` package, which ``provision_lxd.py`` installs before this
    gather runs.
    """
    return host.family == "RedHat"


def is_supported(host: Host) -> bool:
    """``when`` guard: the host runs LXD, i.e. is Ubuntu or RedHat.

    Composes the two single-family guards, so it still reads only static
    inventory data inside a stable module-level function. Both families are
    the ones ``provision_lxd.py`` brings LXD up on before this gather runs
    (see the module docstring); the Alpine demo host fails the guard and is
    never connected.
    """
    return is_ubuntu(host) or is_redhat(host)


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
        hosts = [host for host in all_hosts if is_supported(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_supported): " + ", ".join(skipped) + " ==")
        # Gather the fact across the guarded hosts concurrently: gather_fact
        # fans LxdStorageVolumes.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so both SSH round-trips overlap instead of
        # running one host at a time. process runs lxc storage volume list for
        # the pool named fast and parses the volume entries (name, type,
        # config, used-by counts).
        volumes = await gather_fact(hosts, LxdStorageVolumes, "fast")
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
        # the host. Print that message -- no traceback -- and exit non-zero so
        # the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: lxd.LxdStorageVolumes ==")
        print(json.dumps(volumes[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())