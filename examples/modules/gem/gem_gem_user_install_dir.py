# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``gem.GemUserInstallDir`` fact on real hosts.

This is a *usage* example, not part of the library. Like
``gem_gem_packages.py``, it reads a single **fact** directly over the *real SSH
transport* (asyncssh) instead of driving the two-phase execution model. The
target hosts come from the file named by ``--inventory``:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON, then validate it up front with ``validate_inventory``
   so a malformed entry fails before any host is materialized or connected.
2. Materialize every entry as a plain ``Host`` with ``Host.from_inventory``.
   Each host lazily opens its asyncssh connection when the fact is gathered.
3. Gather ``GemUserInstallDir`` across every host with ``gather_fact`` and print
   each host's resolved directory (or ``null``) as JSON.

``GemUserInstallDir`` answers where a ``--user-install`` command writes the
invoking user's gems. It runs a version-tolerant shell: ``gem env user_gemhome``
first, and -- on a RubyGems before 3.3 that does not know that verb, such as
CentOS Stream 9's 3.2.x -- falls back to the ``USER INSTALLATION DIRECTORY``
line of plain ``gem env``. It returns the resolved path or ``None`` and never
substitutes ``GEM_HOME``. The installed-package fact uses the same resolution
for its user-scope read, and ``gem.packages`` consults this fact when
``override_platform_install_dir=True`` resolves the explicit
``--install-dir``. Pass ``gem_bin`` to name a non-default ``gem`` executable
(an rbenv/rvm shim); the script uses the default on every host.

This example assumes RubyGems is already provisioned on every host: run the
standalone ``provision_gem.py --inventory inventory.json --present True``
first. It does not provision RubyGems itself, is read-only and supports no
``--check`` switch.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/gem/gem_gem_user_install_dir.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    GemUserInstallDir,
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

        # No family guard: every host runs the same version-tolerant resolution
        # shell and reports the invoking user's gem directory.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        user_dirs = await gather_fact(hosts, GemUserInstallDir)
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
        # The fact command exits non-zero when gem is absent or its env query
        # fails; the library reports host and command details in the message.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))

    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: gem.GemUserInstallDir ==")
        print(json.dumps(user_dirs[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
