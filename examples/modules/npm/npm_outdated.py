# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``npm.NpmOutdated`` on the Ubuntu and RedHat demo hosts.

The inventory comes from the file named by ``--inventory`` (for example
``--inventory inventory.json``), validated up front with
``validate_inventory``. This read-only example assumes npm is already
provisioned -- run the standalone ``provision_npm.py --inventory inventory.json
--present True`` first -- and does not provision it itself. It prints each
eligible host's pending updates as JSON. Every entry reports the installed
``current`` version, the newest version allowed by the manifest's range
(``wanted``), and the newest published version (``latest``). A package is absent
only when ``current``, ``wanted`` and ``latest`` all match. An entry can
therefore have ``wanted`` equal to ``current`` when ``latest`` lies outside the
manifest's range; ``npm.packages(latest=True)`` does not update that package.

The script gathers the fact four times to exercise every scope and command
option: the default global tree, an absent project directory, an absent
relocated prefix, and an explicit ``executable``/``registry`` pair. All four are
read-only (the absent directory and prefix answer ``[]``), so the example needs
no undo pass. ``directory=...`` inspects one project tree instead of the global
prefix, ``prefix=...`` inspects a relocated global prefix, and ``executable`` or
``registry`` select the npm binary and registry. These are the same arguments
``npm.packages(latest=True)`` uses when deciding what to update.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families are skipped by the
``is_ubuntu_or_redhat`` guard and named in a ``== Skipped (when guard
is_ubuntu_or_redhat): ... ==`` line.

Run it with::

    uv run python examples/modules/npm/npm_outdated.py --inventory inventory.json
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
    NpmOutdated,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_npm import inventory_parser

# Read-only scope probes: an absent directory and an absent relocated prefix
# both answer ``[]`` without touching the host, and an explicit executable and
# registry exercise the command options against the host's own npm and
# registry.
ABSENT_DIRECTORY = "/tmp/reemote-npm-example-absent-project"
ABSENT_PREFIX = "/tmp/reemote-npm-example-absent-prefix"
EXPLICIT_EXECUTABLE = "npm"
EXPLICIT_REGISTRY = "https://registry.npmjs.org"


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Keep the gather on the families where ``provision_npm.py`` installs npm."""
    return host.family in ("Ubuntu", "RedHat")


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_ubuntu_or_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard is_ubuntu_or_redhat): "
                + ", ".join(skipped)
                + " =="
            )
        outdated = await gather_fact(hosts, NpmOutdated)
        directory_outdated = await gather_fact(
            hosts, NpmOutdated, directory=ABSENT_DIRECTORY
        )
        prefix_outdated = await gather_fact(
            hosts, NpmOutdated, prefix=ABSENT_PREFIX
        )
        selected_outdated = await gather_fact(
            hosts,
            NpmOutdated,
            executable=EXPLICIT_EXECUTABLE,
            registry=EXPLICIT_REGISTRY,
        )
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: npm.NpmOutdated ==")
        print(json.dumps(outdated[host.name], indent=2))
        print(
            f"== {host.name}: npm.NpmOutdated (directory={ABSENT_DIRECTORY}) =="
        )
        print(json.dumps(directory_outdated[host.name], indent=2))
        print(f"== {host.name}: npm.NpmOutdated (prefix={ABSENT_PREFIX}) ==")
        print(json.dumps(prefix_outdated[host.name], indent=2))
        print(
            f"== {host.name}: npm.NpmOutdated (executable={EXPLICIT_EXECUTABLE}, "
            f"registry={EXPLICIT_REGISTRY}) =="
        )
        print(json.dumps(selected_outdated[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
