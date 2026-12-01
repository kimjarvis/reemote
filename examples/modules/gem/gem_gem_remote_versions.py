# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``gem.GemRemoteVersions`` fact on real servers.

This is a *usage* example, not part of the library. Like
``gem_gem_packages.py``, it reads a single **fact** directly over the *real SSH
transport* (asyncssh) instead of driving the two-phase execution model. The
target hosts come from ``inventory.json`` in the current working directory:

1. Read and parse the inventory JSON, then validate it up front with
   ``validate_inventory`` so a malformed entry fails before any host is
   materialized or connected.
2. Materialize every entry as a plain ``Host`` with ``Host.from_inventory``.
   Each host lazily opens its asyncssh connection when the fact is gathered.
3. Await ``provision_gem`` so every family has a real gem executable before the
   remote query runs.
4. Gather ``GemRemoteVersions`` for ``rainbow`` across every host with
   ``gather_fact`` and print each host's answer as JSON.

``GemRemoteVersions`` runs ``gem list --remote --all --exact <name> --norc``
and parses the same rows as the installed-package fact. The result is a list of
``GemPackageInfo`` entries in RubyGems' newest-first order, with duplicate
name/version pairs removed and platform tags stripped. The example uses the
default RubyGems source and leaves prereleases out; pass ``repository`` and
``pre_release=True`` to query another source or include prereleases. Repository
and prerelease choices do not alter the exact-name query.

A successful empty answer is ``[]``. A failed remote command raises
``CommandError`` rather than masquerading as an empty repository, which is what
lets ``gem.packages(latest=True)`` fail loudly instead of claiming convergence.
The simulated test host shares one seeded catalog across repository and
prerelease variants; this real-host example queries each host's configured
source independently.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/gem/gem_gem_remote_versions.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    GemRemoteVersions,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The gem provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_gem`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_gem import provision_gem

PACKAGE = "rainbow"


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # The remote command invokes gem directly, so install the family's
        # RubyGems package before gathering rather than answering exit 127.
        print("\n== Provisioning gem (provision_gem.py) ==")
        await provision_gem(inventory)

        # No family guard: after provisioning, every host runs the same exact
        # remote query against its own configured RubyGems source.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # gather_fact fans GemRemoteVersions.process out concurrently and
        # returns a host-name-keyed mapping. The required package argument is
        # forwarded to every host; each answer preserves remote newest-first
        # order as a list of GemPackageInfo entries.
        remote_versions = await gather_fact(hosts, GemRemoteVersions, PACKAGE)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry, before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # A failed remote query is a CommandError, not an empty version list.
        # Host-level failures already name the host and failing command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))

    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: gem.GemRemoteVersions({PACKAGE}) ==")
        print(json.dumps(remote_versions[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
