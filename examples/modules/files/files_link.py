# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``files.Link`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/files/files_directory.py``, it reads a single **fact**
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
4. Gather ``Link`` and ``FileLink`` for ``/etc/os-release`` on every inventory
   host with the driver's ``gather_fact`` helper -- it fans each fact's
   ``process`` coroutine out across the inventory with ``asyncio.gather`` and
   returns host-name-keyed mappings -- then print each host's link metadata
   and raw ``readlink`` target with ``json.dumps(..., indent=2)``.

``Link`` mirrors the baseline's ``files.Link`` -- its ``File`` subclass with
``type = "link"``: the same ``test -e``/``test -L`` guard and GNU
``stat -c`` / ``ls -ld`` chain, but the path's type flag
must be ``l``. The result is a metadata dict -- ``user``, ``group``,
``mode``, ``size``, ``atime``/``mtime``/``ctime`` as *naive UTC*
``datetime``s -- plus ``link_target``: the target path with the stat/ls
quoting stripped, exactly as the link records it. ``/etc/os-release`` is
a symlink into ``/usr`` on every mainstream distro, so its
``link_target`` names the packaged release file the host actually reads
(typically ``../usr/lib/os-release``).
A path that does not exist reads as ``None``; one that exists but is not
a symlink (a regular file, directory, ...) reads as ``False``.
``datetime`` is not JSON-serializable, so the print step renders the
timestamps with ``isoformat()``. ``FileLink`` is the lightweight
``readlink`` probe behind ``files.link``'s target comparison: it returns the
recorded target string or ``None`` when the link does not exist, without the
``stat`` chain ``Link`` runs.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory path is given by ``--inventory`` (e.g. ``inventory.json``); edit
that file to target your machines. This read-only example makes no host changes,
so it has no ``--check`` flag and no cleanup pass.

Run it with::

    uv run python examples/modules/files/files_link.py --inventory inventory.json
"""

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    FileLink,
    Host,
    HostConnectionError,
    InventoryError,
    Link,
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


def jsonable(stats: dict[str, Any] | bool | None) -> dict[str, Any] | bool | None:
    """Render the fact's answer for JSON: datetimes become ISO 8601 strings.

    The False (non-link) and None (absent) answers are already
    JSON-serializable and pass through untouched.
    """
    if not isinstance(stats, dict):
        return stats
    return {
        key: value.isoformat() if isinstance(value, datetime) else value
        for key, value in stats.items()
    }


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
        # fans Link.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so the SSH round-trips overlap instead of
        # running one host at a time. process runs the stat/ls chain and
        # parses the metadata dict plus link_target (False for a non-link,
        # None if absent).
        stats = await gather_fact(hosts, Link, "/etc/os-release")
        targets = await gather_fact(hosts, FileLink, "/etc/os-release")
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
        print(f"== {host.name}: files.Link / FileLink(/etc/os-release) ==")
        print(
            json.dumps(
                {
                    "Link": jsonable(stats[host.name]),
                    "FileLink": targets[host.name],
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())