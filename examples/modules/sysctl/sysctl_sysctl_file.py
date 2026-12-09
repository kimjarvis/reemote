# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``sysctl.SysctlFile`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/sysctl/sysctl_sysctl.py``, it reads a single **fact**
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
3. Gather the fact on **every** inventory host -- the read needs no ``when``
   guard. ``SysctlFile`` only ``test -e``/``cat``s a single config path, both
   of which exist on every family, so all three answer the same read.
   ``gather_fact`` takes no ``when`` parameter of its own, so a predicate
   could only ever have narrowed the host list before the fan-out; with
   nothing to exclude, every materialized host is connected and gathered, and
   no name appears on a ``== Skipped ... ==`` line.
4. Gather ``SysctlFile`` on every inventory host at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's file text.

``SysctlFile`` is a reemote original: it returns the **raw text** of one
sysctl config file, or ``None`` when the file is absent. The shell prints
a marker line before the ``cat``'d content only when ``test -e`` passes,
so an existing-but-empty file reads as ``""`` rather than being confused
with a missing one. This is the same fact the ``sysctl.setting`` and
``sysctl.conf`` operations compare their desired content against, and a
public debugging/templating read for any single sysctl config path -- the
path is a plain argument, not restricted to the standard locations. For
the parsed settings across *every* standard file at once, see the
companion ``sysctl_sysctl_files.py`` example.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/sysctl/sysctl_sysctl_file.py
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
    SysctlFile,
    gather_fact,
    validate_inventory,
)

# The legacy persistence file. A /etc/sysctl.d/*.conf drop-in path works the
# same way -- the fact takes any single path.
SYSCTL_FILE = "/etc/sysctl.conf"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry: the read needs no family guard,
        # so no host is filtered out of the fan-out below and none is skipped.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across every inventory host concurrently: gather_fact
        # fans SysctlFile.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so the SSH round-trips overlap. The path
        # argument is forwarded to process verbatim (and shell-quoted there).
        contents = await gather_fact(hosts, SysctlFile, SYSCTL_FILE)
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
        # typed error whose message already names the host. Print that message
        # -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    # The raw text is printed as-is; None means the file does not exist.
    for host in hosts:
        print(f"== {host.name}: sysctl.SysctlFile({SYSCTL_FILE}) ==")
        content = contents[host.name]
        print("<absent>" if content is None else content, end="")


if __name__ == "__main__":
    asyncio.run(main())