# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``gem.GemRemoteVersions`` fact on real hosts.

This is a *usage* example, not part of the library. Like
``gem_gem_packages.py``, it reads a single **fact** directly over the *real SSH
transport* (asyncssh) instead of driving the two-phase execution model. The
target hosts come from the file named by ``--inventory``:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON, then validate it up front with ``validate_inventory``
   so a malformed entry fails before any host is materialized or connected.
2. Materialize every entry as a plain ``Host`` with ``Host.from_inventory``.
   Each host lazily opens its asyncssh connection when the fact is gathered.
3. Gather ``GemRemoteVersions`` for ``rainbow`` across every host with
   ``gather_fact`` -- once with the default RubyGems source and once with an
   explicit ``repository``, ``pre_release=True`` and ``norc=False`` to exercise
   the optional query flags -- and print each host's answers as JSON.

``GemRemoteVersions`` runs ``gem list --remote --all --exact <name> --norc``
and parses the same rows as the installed-package fact. The result is a list of
``GemPackageInfo`` entries in RubyGems' newest-first order, with duplicate
name/version pairs removed and platform tags stripped. The default query leaves
prereleases out; the second query passes ``repository``,
``pre_release=True`` and ``norc=False``, which render ``--source``,
``--prerelease`` and omit ``--norc``. Repository and prerelease choices do not
alter the exact-name query. ``gem_home``, ``gem_path`` and ``gem_bin`` relocate
the store or name a non-default ``gem`` executable when a host needs them.

A successful empty answer is ``[]``. A failed remote command raises
``CommandError`` rather than masquerading as an empty repository, which is what
lets ``gem.packages(latest=True)`` fail loudly instead of claiming convergence.
The simulated test host shares one seeded catalog across repository and
prerelease variants; this real-host example queries each host's configured
source independently.

This example assumes RubyGems is already provisioned on every host: run the
standalone ``provision_gem.py --inventory inventory.json --present True``
first. It does not provision RubyGems itself, is read-only and supports no
``--check`` switch.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/gem/gem_gem_remote_versions.py --inventory inventory.json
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
from provision_gem import inventory_parser

PACKAGE = "rainbow"

# The explicit query controls exercised by the second gather.
REPOSITORY = "https://rubygems.org"


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # No family guard: every host runs the same exact remote query against
        # its own configured RubyGems source.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # gather_fact fans GemRemoteVersions.process out concurrently and
        # returns a host-name-keyed mapping. The required package argument is
        # forwarded to every host; each answer preserves remote newest-first
        # order as a list of GemPackageInfo entries.
        remote_versions = await gather_fact(hosts, GemRemoteVersions, PACKAGE)
        # The same query with every optional control set: an explicit source
        # (``--source``), prereleases included (``--prerelease``) and the
        # host's ``.gemrc`` honoured (``--norc`` omitted).
        prerelease_versions = await gather_fact(
            hosts,
            GemRemoteVersions,
            PACKAGE,
            repository=REPOSITORY,
            pre_release=True,
            norc=False,
        )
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
        print(
            f"== {host.name}: gem.GemRemoteVersions({PACKAGE}, "
            f"repository={REPOSITORY}, pre_release=True, norc=False) =="
        )
        print(json.dumps(prerelease_versions[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
