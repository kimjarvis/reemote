# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``files.FindInFile`` fact on real hosts of every family.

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
4. Gather ``FindInFile`` for the lines of ``/etc/os-release`` matching
   ``^ID=`` and ``FileContents`` for the whole file on every inventory host
   with the driver's ``gather_fact`` helper -- it fans each fact's
   ``process`` coroutine out across the inventory with ``asyncio.gather``
   and returns host-name-keyed mappings -- then print each host's matching
   lines and the full file text with ``json.dumps(..., indent=2)``.

``FindInFile`` mirrors the baseline's ``files.FindInFile`` -- the targeted
grep read the whole-file ``FileContents`` fact would force you to
transfer and scan locally: one ``grep -e <pattern> <path>`` returns just
the matching lines, and a fallback arm distinguishes the two failure
modes grep alone cannot tell apart -- an existing file with no matches
reads as ``[]`` (the fallback echoes a sentinel the parser recognises),
an absent file reads as ``None``. Here the question is the distro
identity each host carries: the ``ID=`` line of ``/etc/os-release``
(the machine-readable release file every systemd distro ships; its other
keys can be read the same way). The pattern is a
grep BRE by default; ``extended_regex=True`` selects ``grep -E``, and
``interpolate_variables=True`` lets the remote shell expand ``$VAR``
references in the pattern instead of quoting it literally. This is the
read half of Ansible's ``lineinfile`` check-mode question -- "is the
line already there?" -- that a branch-free ``files.edit`` transform can
then converge without a second gather.
``FileContents`` is the whole-file read alongside it: one marker-guarded
``cat`` returns the file's text, or ``None`` when the path is absent (or
unreadable), which is the raw read behind a ``files.edit`` transform when the
targeted grep isn't enough. Here it shows the complete ``/etc/os-release``
whose ``ID=`` line ``FindInFile`` extracted.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory path is given by ``--inventory`` (e.g. ``inventory.json``); edit
that file to target your machines. This read-only example makes no host changes,
so it has no ``--check`` flag and no cleanup pass.

Run it with::

    uv run python examples/modules/files/files_find_in_file.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    FileContents,
    FindInFile,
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

# The machine-readable distro identity file every systemd distro ships,
# and the key the read audits: the ``ID=`` line naming the distribution.
OS_RELEASE = "/etc/os-release"
PATTERN = "^ID="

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
        # fans FindInFile.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so the SSH round-trips overlap instead of
        # running one host at a time. process runs the grep-plus-sentinel
        # shell: matching lines, [] when the file exists but nothing
        # matches, None when the file is absent.
        matches = await gather_fact(hosts, FindInFile, OS_RELEASE, PATTERN)
        contents = await gather_fact(hosts, FileContents, OS_RELEASE)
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
        print(
            f"== {host.name}: files.FindInFile({OS_RELEASE}, {PATTERN!r}) / FileContents =="
        )
        print(
            json.dumps(
                {
                    "FindInFile": matches[host.name],
                    "FileContents": contents[host.name],
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())