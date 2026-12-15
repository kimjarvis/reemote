# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``gem.GemPackages`` fact on every family's real host.

This is a *usage* example, not part of the library. Like
``examples/modules/npm/npm_npm_packages.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model -- the target hosts are not hard-coded: the inventory
comes from the file named by ``--inventory``:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which
   is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather on every one of them, with no ``when`` predicate filtering the host
   list: the three families the shared inventory holds -- ``"Alpine"``,
   ``"Ubuntu"`` and ``"RedHat"`` -- each ship a RubyGems the provisioning helper
   can install. A family-only guard would be the wrong shape for this module:
   the fact command is the same ``gem list --local`` everywhere, so the read is
   not per-family work but one fan-out over the whole inventory, and every host
   is connected and printed.
4. Gather ``GemPackages`` on those hosts at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out across
   the inventory with ``asyncio.gather`` and returns a host-name-keyed mapping --
   once for the default system store and once with ``user_install=True`` for
   the invoking user's gem directory, then print each host's list of
   ``GemPackageInfo`` entries with ``json.dumps(..., indent=2)``.

``GemPackages`` runs ``gem list --local`` and parses the ``name (versions)``
rows, so the listing reports exactly the tree ``gem install``/``gem uninstall``
mutate. Unlike the baseline's ``^([a-zA-Z0-9\\-\\+\\_]+)\\s\\(([0-9\\.]+)\\)$``
regex -- which matches only a single bare-numeric version and so silently drops a
multi-version row (``json (2.6.3, 2.6.1)``), a platform-suffixed one
(``nokogiri (1.16.5 x86_64-linux)``), a default-gem annotation
(``stringio (default: 3.0.1)``) and a name carrying a ``.`` -- reemote keeps
every row gem prints: the parenthesized versions are split on ``,``, a
``default:``/``default`` annotation is dropped from the version list and kept
as the entry's ``default`` flag (a default gem IS installed at that version),
and a platform tag is dropped by taking each version's first whitespace token.
One entry is reported per name/version pair, because gem keeps every installed
version side by side -- the counterpart of the baseline's
``dict[str, list[str]]``. Names are reported and compared verbatim (RubyGems
names are case-sensitive, so there is no normalization to share, unlike pip's
PEP 503 folding); the entries come back sorted and de-duplicated. The
``*** LOCAL GEMS ***`` header and blank lines contribute nothing.

The second gather exercises the fact's ``user_install=True`` scope. ``gem list``
has no ``--user-install`` flag, so the fact pins ``GEM_HOME`` and ``GEM_PATH``
to the user tree a ``--user-install`` install writes -- resolved through
``gem env user_gemhome``, or, on a RubyGems too old to know that verb (before
3.3), through the ``USER INSTALLATION DIRECTORY`` line of plain ``gem env``.
The other optional arguments (``gem_home``, ``gem_path`` and ``gem_bin``)
relocate the store or name a non-default ``gem`` (an rbenv/rvm shim); they are
the same arguments ``gem.packages`` passes when it reads the fact, so an
operation and this gather always describe the same store.

This example assumes RubyGems is already provisioned on every host: run the
standalone ``provision_gem.py --inventory inventory.json --present True``
first. The baseline's ``requires_command`` gating is deliberately dropped, so a
bare ``gem`` that is missing exits 127 and raises ``CommandNotFoundError``
rather than silently answering an empty fact. This example does not provision
RubyGems itself. It is read-only and supports no ``--check`` switch.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/gem/gem_gem_packages.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    GemPackages,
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
        # Gather the fact across the hosts concurrently: gather_fact
        # fans GemPackages.process out with asyncio.gather and returns a
        # host-name-keyed mapping. process runs ``gem list --local`` over SSH
        # and parses its rows into a sorted list of GemPackageInfo entries.
        gem_packages = await gather_fact(hosts, GemPackages)
        # The same read scoped to the invoking user's gem directory, pinning
        # GEM_HOME/GEM_PATH the way a ``--user-install`` command writes.
        user_gem_packages = await gather_fact(
            hosts, GemPackages, user_install=True
        )
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, and it fails
        # before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports an unreachable host, a failed fact command or a
        # rejected sudo credential as a typed error whose message already names
        # the host (a missing gem binary surfaces as CommandNotFoundError, a
        # CommandError subclass, since the baseline's requires_command gating is
        # dropped). Print that message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: gem.GemPackages ==")
        print(json.dumps(gem_packages[host.name], indent=2))
        print(f"== {host.name}: gem.GemPackages(user_install=True) ==")
        print(json.dumps(user_gem_packages[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
