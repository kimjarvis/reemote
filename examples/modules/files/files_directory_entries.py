# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``files.DirectoryEntries`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/files/files_find_files.py``, it reads a single **fact**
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
3. Gather the fact on **every** inventory host -- no ``when`` guard filters the
   list. ``gather_fact`` takes no ``when`` parameter of its own, and with every
   host eligible there is nothing to skip: the read is family-neutral shell
   text (``stat``/``ls``/``find``/``grep``/a digest tool), so hosts in the
   ``\"Alpine\"``, ``\"Ubuntu\"`` and ``\"RedHat\"`` families all answer it and
   no host is named on a ``== Skipped ... ==`` line.
4. Gather ``DirectoryEntries`` for ``/etc`` on every inventory host at
   once with the driver's ``gather_fact`` helper -- it fans the
   fact's ``process`` coroutine out across the inventory with
   ``asyncio.gather`` and returns a host-name-keyed mapping -- then print
   each host's entry rows with ``json.dumps(..., indent=2)``.

``DirectoryEntries`` is a reemote *original* -- the baseline ships no
counterpart, and the stat-only ``Directory`` fact cannot answer this: it
describes the directory *itself* (owner, mode, timestamps), never the
names inside it. One shallow ``find <path> -mindepth 1 -maxdepth 1
-printf '%f\\t%y\\n'`` sweep reports each immediate entry's basename and
type without recursing (Ansible's ``find`` with ``recurse: false``, the
``with_fileglob`` parent-dir pattern): a ``DirectoryEntry`` dict with
``name`` and ``type`` -- "file", "directory", "link", "socket", "fifo",
"block" or "character", the File family's type vocabulary. Dotfiles are
included, the directory itself is not, entries come back sorted by name,
and the ``|| true`` guard masks a missing start path -- or a BSD find
without ``-printf``, the fact is GNU-only -- to ``[]``. Here the question
is the plain what-lives-there read: which entries -- config files,
drop-in directories, symlinks -- sit directly in ``/etc`` at all? The
name-and-type listing is where an audit or cleanup deploy starts --
entries the deploy author does not know, discovered in one read. For
recursive enumeration with the same type distinction see the find
family (``files_find_files.py`` and siblings); for per-file metadata
``FindFilesInfo`` (``files_find_files_info.py``).

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/files/files_directory_entries.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    DirectoryEntries,
    Host,
    HostConnectionError,
    InventoryError,
    gather_fact,
    validate_inventory,
)

# The system configuration directory: every installed package owns entries
# here, and the shallow listing enumerates them -- files, directories and
# links alike -- in one read.
ETC = "/etc"

async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Gather every inventory entry: the read needs no family guard, so no
        # host is filtered out of the fan-out and none is skipped. Hosts in the
        # "Alpine", "Ubuntu" and "RedHat" families all answer the command with
        # their own metadata (or their own absent/empty answer).
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across every inventory host concurrently: gather_fact
        # fans DirectoryEntries.process out with asyncio.gather and returns
        # a host-name-keyed mapping, so the SSH round-trips overlap instead
        # of running one host at a time. process runs the guarded shallow
        # -printf find and parses the name/type rows sorted by name.
        entries = await gather_fact(hosts, DirectoryEntries, ETC)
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
        print(f"== {host.name}: files.DirectoryEntries({ETC}) ==")
        print(json.dumps(entries[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())