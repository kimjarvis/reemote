# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``gpg.GpgKeyDetails`` fact on every family's real server.

This is a *usage* example, not part of the library. Like
``examples/modules/gpg/gpg_gpg_key.py``, it reads a single **fact**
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
3. Gather on every one of them, with no ``when`` predicate filtering the host
   list: the three families the shared ``inventory.json`` holds --
   ``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"`` -- all run the same ``gpg``
   client once ``main`` has provisioned it (see below). A family-only guard
   would be the wrong shape for this module: the fact command is the same
   ``gpg --list-keys --with-colons`` everywhere, so the read is not
   per-family work but one fan-out over the whole inventory, and every host
   is connected and printed.
4. Gather ``GpgKeyDetails`` for one key id on those hosts at once with the
   driver's ``gather_fact`` helper -- it fans the fact's ``process``
   coroutine out across the inventory with ``asyncio.gather``, forwarding
   the key id, and returns a host-name-keyed mapping -- then print each
   host's metadata dict as JSON.

``GpgKeyDetails`` is a reemote original with no baseline counterpart: it
runs ``gpg --list-keys --with-colons -- <keyid>`` against the *executing
user's* default keychain and parses the records into one
``GpgKeyMetadata`` dict -- id, fingerprint, validity, length, algorithm
number, creation date, capability letters, every user id and the subkeys,
plus an ``expires`` epoch string when the key expires. Dates stay raw
epoch strings so the dict is JSON-printable as-is. A key id matching
nothing reads as ``None`` (printed as JSON ``null``), so the same script
doubles as a presence check. The key id below is the Docker release
signing key; replace it with any key id, long id or fingerprint held in
the login user's keychain on the target hosts.

gpg is *not* part of the Alpine base image, so this script provisions the
tooling first, awaiting ``provision_gpg`` from the sibling
``provision_gpg.py`` (an idempotent install of the family's own package --
``gnupg`` through ``apt.packages``, ``gnupg2`` through ``dnf.packages``,
``gnupg`` through ``apk.packages``) before the gather; the Ubuntu and
RedHat demo hosts already carry gpg and answer the install with no change.
Without it the gather would raise ``CommandNotFoundError`` on the Alpine
host before anything could be read.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/gpg/gpg_gpg_key_details.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    GpgKeyDetails,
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
from provision_gpg import provision_gpg

# The key to inspect: the Docker release signing key's long id. Any key
# id, long id or fingerprint the login user's keychain holds works here.
KEYID = "8D81803C0EBFCD88"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install gpg on every host of the three families before the fact is
        # gathered, so the example reads even on the Alpine host, whose base
        # image ships no gpg (see provision_gpg.py).
        print("\n== Provisioning gpg (provision_gpg.py) ==")
        await provision_gpg(inventory)

        # Materialize every inventory entry up front: nothing is filtered out,
        # so each family's host is connected and gets its own answer.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across the hosts concurrently:
        # gather_fact fans GpgKeyDetails.process out with asyncio.gather,
        # forwarding KEYID to every host, and returns a host-name-keyed
        # mapping, so both SSH round-trips overlap instead of running one
        # host at a time.
        details = await gather_fact(hosts, GpgKeyDetails, KEYID)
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
        # rejected escalation during provisioning as a typed error whose
        # message already names the host. Print that message -- no traceback
        # -- and exit non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    # An absent key reads as None, printed as JSON null.
    for host in hosts:
        print(f"== {host.name}: gpg.GpgKeyDetails({KEYID!r}) ==")
        print(json.dumps(details[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())