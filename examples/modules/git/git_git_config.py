# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``git.GitConfig`` fact on real hosts of all three families.

This is a *usage* example, not part of the library. Like
``examples/modules/hardware/hardware_block_devices.py``, it reads a single
**fact** directly over the *real SSH transport* (asyncssh) instead of
driving the two-phase execution model:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
   parse it as JSON -- an inventory is just a list of dictionaries, which is exactly
   what JSON expresses -- then validate it up front with ``validate_inventory`` so a
   malformed file fails with an ``InventoryError`` naming the offending entry, *before*
   any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather ``GitConfig`` on every inventory host at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's config item list with
   ``json.dumps(..., indent=2)``.

``GitConfig`` mirrors the baseline's ``git.GitConfig``. This script reads all
three scopes: the login user's *global* scope -- no ``repo`` argument -- by
running ``git config --global -l || true``, the machine-wide scope with
``system=True`` (``git config --system -l || true``), and the ``--local``
scope of ``REPO`` with ``repo=REPO``. Each ``key=value`` row is parsed into a
list of ``GitConfigItem`` entries (``key`` plus its ``values`` list), so a
multi-valued key (``safe.directory``) keeps every value. The global and system
reads end in ``|| true``, so a missing git or config file maps to ``[]``; the
repository read guards on the directory instead, mapping a missing repository
to ``[]`` while a present directory without git still fails.

This example assumes git is already provisioned on every host: run the
standalone ``provision_git.py --inventory inventory.json --present True``
first. The module drops the baseline's ``requires_command`` gating: the global
and system reads tolerate a missing git as ``[]`` through ``|| true``, while
the repository-local read exits 127 and raises ``CommandNotFoundError`` when
``REPO`` exists but git is missing. This example does not provision git itself,
and as a read-only fact gather it changes nothing on the hosts.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); edit that file to target your machines.

Run it with::

    uv run python examples/modules/git/git_git_config.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    GitConfig,
    Host,
    HostConnectionError,
    InventoryError,
    gather_fact,
    validate_inventory,
)

# The git provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_git`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_git import inventory_parser

# The repository whose local config to inspect; the guard maps a missing
# repository to an empty item list rather than failing the read.
REPO = "/tmp/reemote-app"


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front: no ``when`` guard
        # filters the host list, so every host of the inventory -- Alpine,
        # Ubuntu and RedHat alike -- has its fact gathered.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather all three config scopes across every inventory host: no repo
        # argument reads each login user's global config, system=True reads the
        # machine-wide config, and repo=REPO reads that checkout's --local
        # config. Each call fans GitConfig.process out with asyncio.gather and
        # returns a host-name-keyed mapping.
        configs = await gather_fact(hosts, GitConfig)
        system_configs = await gather_fact(hosts, GitConfig, system=True)
        repo_configs = await gather_fact(hosts, GitConfig, repo=REPO)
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
        # The library reports an unreachable host or a failed fact command
        # as a typed error whose message already names the host. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: git.GitConfig (global) ==")
        print(json.dumps(configs[host.name], indent=2))
        print(f"== {host.name}: git.GitConfig (system) ==")
        print(json.dumps(system_configs[host.name], indent=2))
        print(f"== {host.name}: git.GitConfig({REPO}) ==")
        print(json.dumps(repo_configs[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
