# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``iptables.Ip6tablesVersion`` fact on every inventory host.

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
3. Gather on **every** inventory entry -- there is no ``when`` guard and no
   host-family filter. ``main`` provisions the ``iptables`` package (which
   provides both the IPv4 and IPv6 binaries) on all three families first, so
   the read reaches the binary on every host and each contributes a result
   line.
4. Gather ``Ip6tablesVersion`` on all hosts at once with the driver's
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

The Alpine demo host ships without ``ip6tables``, and ``Ip6tablesVersion`` is
an unmasked read, so ``main`` first awaits ``provision_iptables`` from the
sibling ``provision_iptables.py``, which installs the family's own
``iptables`` package (via ``apt``/``dnf``/``apk``, elevated with the family's
escalator) idempotently. The ``iptables`` package provides both the IPv4 and
IPv6 binaries, so provisioning it covers this fact too. This is the same
two-run split ``two_deploy_split.py`` demonstrates: a fact that needs
prerequisite software must be read after that software is installed.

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


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Prerequisite run: Ip6tablesVersion shells out to `ip6tables --version`,
        # an unmasked read that raises CommandNotFoundError on a host without
        # the binary. Provision iptables first (idempotent, per-family manager
        # and escalator) -- the package provides ip6tables -- so the fact read
        # below succeeds on every demo host, including the Alpine one, which
        # ships without it.
        await provision_iptables(inventory)
        # No ``when`` guard and no family filter: gather on every inventory
        # host so each family contributes a result line.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across every host concurrently: gather_fact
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