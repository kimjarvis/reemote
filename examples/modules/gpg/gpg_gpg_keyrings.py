# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``gpg.GpgKeyrings`` fact on every family's real server.

This is a *usage* example, not part of the library. Like
``examples/modules/git/git_git_branch.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which is
   exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather on every one of them, with no ``when`` predicate filtering the host
   list: the three families the shared ``inventory.json`` holds --
   ``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"`` -- all run the same ``gpg``
   client once gpg is provisioned (see below). A family-only guard
   would be the wrong shape for this module: the sweep is the same ``find``
   plus ``gpg --with-colons`` everywhere, so the read is not per-family work
   but one fan-out over the whole inventory, and every host is connected and
   printed.
4. Gather ``GpgKeyrings`` twice on those hosts with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- once with a list of directories and once with
   a single directory string, then print each host's keyring entries as
   JSON.

``GpgKeyrings`` mirrors the baseline's ``gpg.GpgKeyrings``: two ``find`` sweeps
list every ``.gpg``/``.kbx`` binary keyring and every ``.asc`` armored
keyring under ``DIRECTORIES``, read each with ``gpg --with-colons`` behind
a ``KEYRING:`` marker line, and return one ``GpgKeyring`` entry per
readable file -- its ``path``, its ``format`` (the lowercased extension)
and the ``GpgKeyInfo`` keys it holds. This is the general-purpose keyring
inspection fact; ``apt.AptKeys`` is the APT-flavored projection that
flattens the same sweep into one key list and drops the per-keyring paths
and formats. ``directories`` accepts either a sequence of paths (the
``DIRECTORIES`` list below) or one path string (the ``SINGLE_DIRECTORY``
second gather); the example exercises both. A directory with no keyrings
answers ``[]``; a keyring file ``gpg`` cannot read contributes no entry at
all.

This example assumes gpg is already provisioned on every host: run the
standalone ``provision_gpg.py --inventory inventory.json --present True``
first. It does not provision gpg itself -- it only imports the shared
``inventory_parser`` utility from the helper. Each per-file ``gpg`` call is
guarded by ``|| true``, so the sweep also tolerates a missing gpg binary
and an absent keyring directory by answering ``[]``.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); edit it there to target your machines.

Run it with::

    uv run python examples/modules/gpg/gpg_gpg_keyrings.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    GpgKeyrings,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The gpg provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_gpg`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_gpg import inventory_parser

# The directories to sweep on each host: APT's three modern keyring
# locations, the same defaults apt.AptKeys searches -- but any directories
# holding .gpg/.kbx/.asc keyrings work.
DIRECTORIES = [
    "/etc/apt/trusted.gpg.d",
    "/etc/apt/keyrings",
    "/usr/share/keyrings",
]

# One directory as a bare string, exercising the fact's single-path form.
SINGLE_DIRECTORY = "/etc/apt/keyrings"


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front: nothing is filtered out,
        # so each family's host is connected and gets its own sweep.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across the hosts concurrently: gather_fact fans
        # GpgKeyrings.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so the SSH round-trips overlap instead of
        # running one host at a time. First a list of directories, then a
        # single directory string.
        keyrings = await gather_fact(hosts, GpgKeyrings, DIRECTORIES)
        single_keyrings = await gather_fact(hosts, GpgKeyrings, SINGLE_DIRECTORY)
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
        # rejected escalation as a typed error whose message already names the
        # host. Print that message -- no traceback -- and exit non-zero so the
        # failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: gpg.GpgKeyrings({DIRECTORIES}) ==")
        print(json.dumps(keyrings[host.name], indent=2))
        print(f"== {host.name}: gpg.GpgKeyrings({SINGLE_DIRECTORY!r}) ==")
        print(json.dumps(single_keyrings[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())