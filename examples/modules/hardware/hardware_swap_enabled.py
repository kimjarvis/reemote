# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``hardware.SwapEnabled`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/hardware/hardware_memory.py``, it reads a single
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
3. Provision the tool, then gather the fact on **every** inventory host -- no
   ``when`` guard filters the list. ``main`` first awaits ``provision_hardware``
   from the sibling ``provision_hardware.py``, which installs the family's own
   packages idempotently (``util-linux`` plus ``procps`` with ``apt.packages``,
   ``util-linux`` plus ``procps-ng`` with ``dnf.packages``, and the same pair
   with ``apk.packages`` on Alpine, where BusyBox's ``swapon`` applet has no
   ``--show``). The gather then runs on every inventory entry: ``gather_fact``
   takes no ``when`` parameter of its own, and with every host eligible there is
   nothing to skip, so hosts in the ``\"Alpine\"``, ``\"Ubuntu\"`` and
   ``\"RedHat\"`` families all answer the read and no host is named on a
   ``== Skipped ... ==`` line.
4. Gather ``SwapEnabled`` on every inventory host at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's answer with
   ``json.dumps(..., indent=2)``.

``SwapEnabled`` runs ``swapon --show`` and returns whether any swap device
or file is currently active as a bool. pyinfra implements no such fact;
the shape follows the hypothetical ``hardware.SwapEnabled`` sketch in
which any output line means an active swap area. util-linux prints nothing
at all on a swap-less host, and a header row plus one row per active area
otherwise; reemote skips the header and blank lines, so an empty or
header-only listing reads as ``False``. BusyBox carries its own ``swapon``
applet, but that applet knows no ``--show`` and exits 1, and the Alpine base
image installs no util-linux, so the run puts the real ``swapon`` on every
host first: a missing binary exits 127, which the library reports as
``CommandNotFoundError``.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/hardware/hardware_swap_enabled.py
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
    SwapEnabled,
    gather_fact,
    validate_inventory,
)

# The hardware provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_hardware`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_hardware import provision_hardware


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Put a ``--show``-capable ``swapon`` on every host before the gather, so
        # the example runs even on an image whose BusyBox applet rejects the flag
        # (see provision_hardware.py); on the Ubuntu and RedHat demo hosts the
        # request is a no-op.
        print("\n== Provisioning hardware tools (provision_hardware.py) ==")
        await provision_hardware(inventory)

        # Gather every inventory entry: the read needs no family guard, so no
        # host is filtered out of the fan-out and none is skipped. Hosts in the
        # "Alpine", "Ubuntu" and "RedHat" families all answer the command with
        # their own machine's state.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across every inventory host concurrently: gather_fact
        # fans SwapEnabled.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so both SSH round-trips overlap instead of
        # running one host at a time.
        swap_enabled = await gather_fact(hosts, SwapEnabled)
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
        print(f"== {host.name}: hardware.SwapEnabled ==")
        print(json.dumps(swap_enabled[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
