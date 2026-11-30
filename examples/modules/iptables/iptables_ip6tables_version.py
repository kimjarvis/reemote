# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``iptables.Ip6tablesVersion`` fact on real Ubuntu and RedHat hosts.

This is a *usage* example, not part of the library. It reads a single
**fact** directly over the *real SSH transport* (asyncssh) instead of
driving the two-phase execution model:

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Guard the gather with a ``when`` predicate: ``is_iptables_host`` reads
   only **static** inventory data -- ``host.family`` -- and the fact is
   gathered on the hosts that pass it. ``gather_fact`` itself takes no
   ``when`` parameter, so the predicate filters the host list before the
   fan-out -- the direct equivalent of a driver-side skip. Hosts in the
   ``"Alpine"`` family have no netfilter, are named on a
   ``== Skipped (when guard is_iptables_host): ... ==`` line and never
   connected.
4. Gather ``Ip6tablesVersion`` on the guarded hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's version info
   with ``json.dumps(..., indent=2)``.

The fact is the IPv6 sibling of ``IptablesVersion``: it parses
``ip6tables --version`` into ``{"version": ..., "backend": ...}``. The
two families can differ on one host (iptables-nft for IPv4 alongside a
legacy ip6tables, or vice versa), so check both before assuming a
``version=6`` operation behaves like its IPv4 twin. A banner without the
parenthesized suffix reads as ``legacy``; unparseable output reads
``None``. Unlike the table-reading facts this command needs no privilege
and is *not* exit-masked: a host without the binary raises
``CommandNotFoundError`` (a ``CommandError`` subclass), which the guard
below catches and reports.

The ``iptables`` package provides both the IPv4 and IPv6 binaries, and
some target hosts ship it while others do not, so ``main`` first awaits
``provision_iptables`` from the sibling ``provision_iptables.py``, which
installs the family's own ``iptables`` package (via ``apt``/``dnf``,
elevated with ``sudo``) idempotently -- provisioning it also
covers this fact. The Alpine host is left unprovisioned and ungathered:
``Ip6tablesVersion`` is an unmasked read, and Alpine's kernel has no
netfilter for the binary to talk to. This is the same two-run split
``two_deploy_split.py`` demonstrates: a fact that needs prerequisite
software must be read after that software is installed.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/iptables/iptables_ip6tables_version.py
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
    Ip6tablesVersion,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_iptables`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_iptables import provision_iptables


def is_iptables_host(host: Host) -> bool:
    """``when`` guard: the host is in the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both phases reach the same eligibility decision. The iptables module
    drives the netfilter ``iptables``/``ip6tables``/``ipset`` clients; the
    ``"Alpine"`` family has no netfilter and is skipped on purpose.
    """
    return host.family in ("Ubuntu", "RedHat")


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Prerequisite run: Ip6tablesVersion shells out to `ip6tables --version`,
        # an unmasked read that raises CommandNotFoundError on a host without
        # the binary. Provision iptables first (idempotent, per-family
        # manager under sudo, Ubuntu and RedHat only) -- the package provides
        # ip6tables -- so the fact read below succeeds on every host the
        # guard lets through.
        await provision_iptables(inventory)
        # Materialize every inventory entry up front, then guard the gather
        # below -- a skipped host never reaches the fan-out at all.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        # Apply the ``when`` guard before the fan-out: gather_fact has no
        # ``when`` parameter of its own, so filtering the host list with the
        # predicate is the equivalent of the driver skipping a guarded
        # request on ineligible hosts -- the Alpine host is never connected,
        # exactly as a skipped request is never materialized.
        hosts = [host for host in all_hosts if is_iptables_host(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard is_iptables_host): "
                + ", ".join(skipped)
                + " =="
            )
        # Gather the fact across the guarded hosts concurrently: gather_fact
        # fans Ip6tablesVersion.process out with asyncio.gather and returns a
        # host-name-keyed mapping. The fact takes no arguments -- it always
        # reads the binary's --version banner.
        versions = await gather_fact(hosts, Ip6tablesVersion)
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
        # typed error whose message already names the host. CommandError also
        # covers CommandNotFoundError: a host without ip6tables installed fails
        # here with exit 127 rather than returning None. Print that message
        # -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: iptables.Ip6tablesVersion ==")
        print(json.dumps(versions[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())