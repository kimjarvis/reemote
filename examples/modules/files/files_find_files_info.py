# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``files.FindFilesInfo`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/files/files_find_files.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which
   is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather the fact on **every** inventory host -- no ``when`` guard filters the
   list. ``gather_fact`` takes no ``when`` parameter of its own, and with every
   host eligible there is nothing to skip: the read is family-neutral shell
   text (``stat``/``ls``/``find``/``grep``/a digest tool), so hosts in the
   ``\"Alpine\"``, ``\"Ubuntu\"`` and ``\"RedHat\"`` families all answer it and
   no host is named on a ``== Skipped ... ==`` line.
4. Gather ``FindFilesInfo`` for the regular files directly under
   ``/var/log`` (``maxdepth=1`` -- the top level, where the unrotated logs
   live) on every inventory host at once with the driver's ``gather_fact``
   helper, which forwards the filter kwargs to every host's ``process``
   -- then print each host's metadata rows with
   ``json.dumps(..., indent=2)``.

``FindFilesInfo`` is a reemote *original* -- the baseline ships no
counterpart: its ``FindFiles`` returns bare paths, so branching on a
hit's size, owner or age (Ansible's ``find`` module returns that metadata
per hit, and roles use it: "delete logs older than X") would need one
stat-level ``File`` read per hit, N sequential shell round-trips. One
GNU ``find <path> -type f [filters] -printf '%p\\t%s\\t%m\\t%u\\t%g\\t%T@\\n'``
gathers everything in a single command: each hit becomes a ``FoundFile``
dict with ``path``, ``size`` (bytes), ``mode`` (the octal-looking int,
``File``'s convention), ``user``, ``group`` and ``mtime`` (a *naive UTC*
``datetime``, or ``None`` when find printed no parseable timestamp). The
filters are the find family's shared set, entries come back sorted by
path (find's traversal order is filesystem-dependent), and the
``|| true`` guard masks a missing start path -- or a BSD find without
``-printf``, the fact is GNU-only -- to ``[]``. ``datetime`` is not
JSON-serializable, so the print step renders each row's ``mtime`` with
``isoformat()``. The bare-path sibling is ``FindFiles``
(``files_find_files.py``); the shallow name/type listing is
``DirectoryEntries`` (``files_directory_entries.py``).

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory path is given by ``--inventory`` (e.g. ``inventory.json``); edit
that file to target your machines. This read-only example makes no host changes,
so it has no ``--check`` flag and no cleanup pass.

Run it with::

    uv run python examples/modules/files/files_find_files_info.py --inventory inventory.json
"""

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    FindFilesInfo,
    FoundFile,
    Host,
    HostConnectionError,
    InventoryError,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_files`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_files import inventory_parser

# The system log root: maxdepth=1 addresses the unrotated top-level logs
# (messages, secure, dnf.log, ...), the size/age audit's usual target.
VAR_LOG = "/var/log"

def jsonable(entries: list[FoundFile]) -> list[dict[str, Any]]:
    """Render the fact's rows for JSON: each mtime becomes ISO 8601.

    A None mtime (no parseable timestamp) stays None -- already
    JSON-serializable, like every other field.
    """
    return [
        {
            key: value.isoformat() if isinstance(value, datetime) else value
            for key, value in entry.items()
        }
        for entry in entries
    ]


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Gather every inventory entry: the read needs no family guard, so no
        # host is filtered out of the fan-out and none is skipped. Hosts in the
        # "Alpine", "Ubuntu" and "RedHat" families all answer the command with
        # their own metadata (or their own absent/empty answer).
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across every inventory host concurrently: gather_fact
        # fans FindFilesInfo.process out with asyncio.gather, forwarding the
        # filter kwargs to every host, and returns a host-name-keyed mapping.
        # process runs the guarded -printf find and parses the metadata rows
        # sorted by path ([] when the start path is absent).
        found = await gather_fact(hosts, FindFilesInfo, VAR_LOG, maxdepth=1)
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
    for host in hosts:
        print(f"== {host.name}: files.FindFilesInfo({VAR_LOG}, maxdepth=1) ==")
        print(json.dumps(jsonable(found[host.name]), indent=2))


if __name__ == "__main__":
    asyncio.run(main())