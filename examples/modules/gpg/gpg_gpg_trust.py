# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``gpg.GpgTrust`` fact on every family's real server.

This is a *usage* example, not part of the library. Like
``examples/modules/gpg/gpg_gpg_keys.py``, it reads a single **fact**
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
   would be the wrong shape for this module: the fact command is the same
   ``gpg --export-ownertrust`` everywhere, so the read is not per-family
   work but one fan-out over the whole inventory, and every host is
   connected and printed.
4. Gather ``GpgTrust`` on those hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's trust entries as JSON.

``GpgTrust`` is a reemote original with no baseline counterpart: it runs
``gpg --batch --export-ownertrust`` and parses the ``FPR:N:`` lines into
``GpgKeyTrust`` entries -- the key's full ``fingerprint``, the raw numeric
``ownertrust`` (1-6) and its ``level`` name (unknown=1, never=2,
marginal=3, full=4, ultimate=5 or 6; a freshly generated own key exports
6). Comment headers are skipped, and the ``|| true`` guard means an empty
or unreadable trust database reads as ``[]``. The export reflects the
*executing user's* ``GNUPGHOME``, so the answer names the login user's
trust assignments.

This example assumes gpg is already provisioned on every host: run the
standalone ``provision_gpg.py --inventory inventory.json --present True``
first. It does not provision gpg itself -- it only imports the shared
``inventory_parser`` utility from the helper. The ``|| true`` guard
tolerates an absent gpg binary as well as an empty trust database, both
reading as ``[]``.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); edit it there to target your machines.

Run it with::

    uv run python examples/modules/gpg/gpg_gpg_trust.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    GpgTrust,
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
        # so each family's host is connected and gets its own listing.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across the hosts concurrently: gather_fact fans
        # GpgTrust.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so the SSH round-trips overlap instead of
        # running one host at a time.
        trust = await gather_fact(hosts, GpgTrust)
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
        print(f"== {host.name}: gpg.GpgTrust() ==")
        print(json.dumps(trust[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())