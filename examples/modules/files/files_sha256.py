# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``files.Sha256File`` fact on real hosts of every family.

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
4. Gather ``Sha256File`` and ``RemoteFileSha1`` for ``/etc/hostname`` on
   every inventory host with the driver's ``gather_fact`` helper -- it fans
   each fact's ``process`` coroutine out across the inventory with
   ``asyncio.gather`` and returns host-name-keyed mappings -- then print
   each host's digests with ``json.dumps(..., indent=2)``.

``Sha256File`` mirrors the baseline's ``files.Sha256File``: one guarded command
tries the tool spellings in order (``sha256sum``, ``shasum -a 256``,
``sha256``) reading the file through *stdin* (``< path``) so the checksum
tool never sees the filename -- GNU coreutils escapes backslash/newline
bearing names in its argv-form output, which the stdin form avoids. Both
output spellings parse: the GNU/shasum ``<hash>  -`` line and the bare BSD
digest. SHA-256 is the digest Ansible's ``stat`` module defaults to
(``checksum_algorithm: sha256``) and the one repository/keyring
verification recipes compare; the answer is the 64-character hex string,
or ``None`` when the file is absent (or no tool spelling is installed --
the ``|| true`` guard masks both to the same empty answer). ``RemoteFileSha1``
is the older, simpler ``sha1sum <path>`` probe whose 40-character digest backs
``files.put``/``files.get`` content idempotence.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory path is given by ``--inventory`` (e.g. ``inventory.json``); edit
that file to target your machines. This read-only example makes no host changes,
so it has no ``--check`` flag and no cleanup pass.

Run it with::

    uv run python examples/modules/files/files_sha256.py --inventory inventory.json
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
    RemoteFileSha1,
    Sha256File,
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

# A small, always-present text file: the digest differs per host (each
# machine's own hostname), which is the point of the per-host fan-out.
HOSTNAME = "/etc/hostname"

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
        # fans Sha256File.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so the SSH round-trips overlap instead of
        # running one host at a time. process runs the guarded stdin hash
        # chain and parses the digest (None when the file is absent).
        digests = await gather_fact(hosts, Sha256File, HOSTNAME)
        sha1_digests = await gather_fact(hosts, RemoteFileSha1, HOSTNAME)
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
        print(f"== {host.name}: files.Sha256File / RemoteFileSha1({HOSTNAME}) ==")
        print(
            json.dumps(
                {
                    "Sha256File": digests[host.name],
                    "RemoteFileSha1": sha1_digests[host.name],
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())