# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``server.Locales`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/server/server_arch.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model:

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Provision the command, then gather the fact on **every** inventory host --
   the read needs no ``when`` guard. ``main`` first awaits
   ``provision_server_tools`` from the sibling ``provision_server.py``, which
   installs the family's own owner of ``/usr/bin/locale`` (glibc itself on
   Enterprise Linux, ``musl-locales`` on Alpine, where BusyBox ships no
   ``locale`` applet at all, and ``locales`` on Ubuntu). ``gather_fact`` takes
   no ``when`` parameter of its own, so a predicate could only ever have
   narrowed the host list before the fan-out; with nothing to exclude, every
   materialized host is connected and
   gathered. Hosts in the ``\"Alpine\"``, ``\"Ubuntu\"`` and ``\"RedHat\"``
   families all answer the same command, and no name appears on a
   ``== Skipped ... ==`` line.
4. Gather ``Locales`` on every inventory host at once with the driver's ``gather_fact``
   helper -- it fans the fact's ``process`` coroutine out across the
   inventory with ``asyncio.gather`` and returns a host-name-keyed mapping
   -- then print each host's locale list with ``json.dumps(..., indent=2)``.

``Locales`` mirrors the baseline's ``server.Locales``: it runs ``locale -a`` and
returns the installed locale names with lowercase ``utf8`` replaced by
``UTF-8`` (e.g. ``["C.UTF-8", "en_US.UTF-8"]``), so a deploy can check for a
locale's presence before configuring it as the system default. The listing is
the family's own: glibc prints a charset on every name (``fr_FR.UTF-8``), where
musl prints the bare ``fr_FR``, and a host with no ``locale`` binary exits 127
and raises ``CommandNotFoundError`` -- which is why step 3 installs the command
first rather than filtering the hosts that lack it.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/server/server_locales.py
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
    Locales,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The shared provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_server`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_server import provision_server_tools


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Put ``locale`` on every host before the gather, so the example runs
        # even on an image whose libc ships no such applet (see
        # provision_server.py); on a host that already has the package the
        # request plans no change.
        print("\n== Provisioning server tools (provision_server.py) ==")
        await provision_server_tools(inventory)

        # Materialize every inventory entry: the read needs no family guard,
        # so no host is filtered out of the fan-out below and none is skipped.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across every inventory host concurrently: gather_fact
        # fans Locales.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so both SSH round-trips overlap instead of
        # running one host at a time. process runs ``locale -a`` and returns
        # the locale names with utf8 normalized to UTF-8.
        locales = await gather_fact(hosts, Locales)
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
        # refused escalation as a typed error whose message already names the
        # host. Print that message
        # -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: server.Locales ==")
        print(json.dumps(locales[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())