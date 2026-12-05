# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``iptables.IpSets`` fact on real Ubuntu and RedHat hosts.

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
3. Probe the kernel, then guard the gather: ``main`` first runs one
   read-only, elevated ``ipset list -n`` per Ubuntu and RedHat host through
   ``gather_action`` + ``Shell``, and keeps the hosts that answered in the
   module-level table ``supports_ipsets`` reads. That ``when`` predicate uses
   only stable data -- the frozen probe table -- so it can filter the host list
   before the fan-out, which is the direct equivalent of a driver-side skip
   (``gather_fact`` itself takes no ``when`` parameter). The Enterprise Linux 10
   demo kernel answers ``ipset`` with ``Kernel error received: Invalid
   argument`` and is skipped here, and so is every ``"Alpine"`` host -- no
   netfilter, never even contacted -- both named on a
   ``== Skipped (when guard supports_ipsets): ... ==`` line.
4. Gather ``IpSets`` on the guarded hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's set inventory
   with ``json.dumps(..., indent=2)``.

The fact parses ``ipset list`` into a mapping from set name to its
``type`` (``hash:ip``, ``hash:net``, ...), ``revision``, ``header``
options, ``size_in_memory``, ``references`` (how many rules use the set)
and the current ``members``. IP sets are the performance companion to
iptables: one ``-m set --match-set`` rule replaces thousands of
per-address rules, and this fact shows both the containers and their
contents. Reading the sets needs CAP_NET_ADMIN, so the read is two-tier:
the login-user command, a passwordless ``sudo -n`` retry, and -- when both
are refused -- an elevated re-read through the inventory's configured
privilege (``sudo_user``/``sudo_password``), so a password-sudo host reads
the full mapping instead of the empty ``{}`` an unprivileged login fell
back to. A host without the ``ipset`` binary now surfaces a missing
command as ``CommandNotFoundError`` rather than silently reading ``{}``.

Why the probe rather than a family check: the ipset backend is a property of
the running kernel, not of the distribution name -- an Enterprise Linux 10
installation whose kernel carries the module answers ``ipset list`` perfectly,
and one that does not fails on every call this fact makes. Asking the kernel
directly is the only reading that holds on both, and it costs one read-only
command that leaves nothing behind to clean up.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/iptables/iptables_ip_sets.py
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
    IpSets,
    PrivilegeError,
    Shell,
    gather_action,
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


#: The capability probe: list the set names only -- what the gather below reads,
#: read-only, so nothing is left behind. It needs root because an unprivileged
#: ``ipset list`` is refused on a perfectly supported kernel as well.
IPSET_PROBE_COMMAND = "ipset list -n"

#: Hosts the probe found able to list IP sets, frozen by ``main`` before the
#: gather. Empty at import, so an imported module (the offline example harness)
#: would gather nothing.
IPSET_HOSTS: set[str] = set()


def supports_ipsets(host: Host) -> bool:
    """``when`` guard: a host whose kernel answered the probe's ``ipset`` listing.

    Reads only stable data -- the frozen probe table -- never a mutable fact,
    and stays a module-level function, so the host filter is decided identically
    wherever it runs. ``main`` adds a host to the table only when the elevated
    listing exited 0, which subsumes the family guard above: an Alpine host is
    never probed, and a host whose kernel refuses ``ipset`` ends up on the same
    skip line for the same reason.
    """
    return host.name in IPSET_HOSTS


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install iptables (and ipset) on the Ubuntu and RedHat hosts before
        # the gather: the read shells out to iptables-save/ip6tables-save (or
        # ipset), a binary a fresh host of either family may not ship, so
        # provisioning first keeps the read from raising
        # CommandNotFoundError there. The Alpine host is never contacted --
        # neither by the helper nor by the guarded gather below.
        await provision_iptables(inventory)
        # Materialize every inventory entry up front, then guard the gather
        # below -- a skipped host never reaches the fan-out at all.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        # Probe the kernel before gathering anything: one read-only, elevated
        # listing per netfilter host, awaited outside the fan-out. The family
        # guard picks which hosts are worth contacting -- an Alpine one has no
        # ``ipset`` at all and is left to the skip line below. ``gather_action``
        # closes the connections it opened, so the gather re-opens its own.
        probe_hosts = [host for host in all_hosts if is_iptables_host(host)]
        if probe_hosts:
            print("\n== ipset probe (ipset list -n) ==")
            probe = await gather_action(
                probe_hosts, Shell, command=IPSET_PROBE_COMMAND, sudo=True
            )
            for host in probe_hosts:
                result = probe.get(host.name)
                if result is None or result["exit_status"]:
                    print(f"{host.name}: the kernel refuses ipset -- skipping")
                    continue
                IPSET_HOSTS.add(host.name)
                print(f"{host.name}: ipset sets listable")
        # Apply the ``when`` guard before the fan-out: gather_fact has no
        # ``when`` parameter of its own, so filtering the host list with the
        # predicate is the equivalent of the driver skipping a guarded
        # request on ineligible hosts -- a skipped host is never connected,
        # exactly as a skipped request is never materialized.
        hosts = [host for host in all_hosts if supports_ipsets(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard supports_ipsets): "
                + ", ".join(skipped)
                + " =="
            )
        # Gather the fact across the guarded hosts concurrently: gather_fact
        # fans IpSets.process out with asyncio.gather and returns a
        # host-name-keyed mapping. The fact takes no arguments -- it always
        # lists every set the kernel knows about.
        ipsets = await gather_fact(hosts, IpSets)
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
        # -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: iptables.IpSets ==")
        print(json.dumps(ipsets[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())