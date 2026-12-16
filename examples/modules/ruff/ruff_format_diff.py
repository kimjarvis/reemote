# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather Ruff's formatting diff with default and configured formatter settings.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, stages a
disposable user-owned project under ``/tmp``, and gathers ``RuffFormatDiff``
twice over a relative path resolved through ``cwd``: once with Ruff's default
settings, which rewrites the single-quoted string to double quotes and returns
the unified diff, and once with an explicit ``config`` file setting
``quote-style = "single"``, which reports the file already formatted (an empty
string). Connections and the staged project are cleaned up in ``finally``.

This example assumes Ruff is already provisioned on every host: run the
standalone ``provision_ruff.py --inventory inventory.json --present True``
first. It does not provision Ruff itself and covers all three supported
families. The disposable project is removed again in a ``finally`` cleanup
deploy, leaving the shared host as found.

Run it with::

    uv run python examples/modules/ruff/ruff_format_diff.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    RuffFormatDiff,
    files,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_ruff`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_ruff import inventory_parser

# The disposable project this example stages and removes again. Under the
# connecting user's /tmp so the whole cycle is unprivileged on every family.
PROJECT_DIRECTORY = "/tmp/reemote-ruff-example-format-diff"
UNFORMATTED_PATH = f"{PROJECT_DIRECTORY}/unformatted.py"
CONFIG_PATH = f"{PROJECT_DIRECTORY}/format.toml"

# Already correctly spaced, but single-quoted: Ruff's default double-quote style
# reports a diff while the staged config preserves single quotes.
UNFORMATTED_SOURCE = "VALUE = 'single'\n"
CONFIG_SOURCE = '''\
[format]
quote-style = "single"
'''


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Create the disposable project and stage its source and config files."""
    yield op(
        files.directory,
        name="Create the example project directory",
        path=PROJECT_DIRECTORY,
        mode="0755",
    )
    yield op(
        files.install,
        name="Stage the single-quoted demo module",
        content=UNFORMATTED_SOURCE,
        dest=UNFORMATTED_PATH,
        mode="0644",
    )
    yield op(
        files.install,
        name="Stage the example formatter configuration",
        content=CONFIG_SOURCE,
        dest=CONFIG_PATH,
        mode="0644",
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the disposable project tree (``rm -rf``, idempotent)."""
    yield op(
        files.directory,
        name="Remove the example project directory",
        path=PROJECT_DIRECTORY,
        present=False,
    )


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))
        hosts = [Host.from_inventory(entry) for entry in inventory]

        print("\n== Staging the example project ==")
        await run(inventory, bootstrap)
        ok = False
        try:
            default_diffs = await gather_fact(
                hosts,
                RuffFormatDiff,
                paths=("unformatted.py",),
                cwd=PROJECT_DIRECTORY,
            )
            configured_diffs = await gather_fact(
                hosts,
                RuffFormatDiff,
                paths=("unformatted.py",),
                config=CONFIG_PATH,
                cwd=PROJECT_DIRECTORY,
            )
            for host in hosts:
                print(f"\n== {host.name}: RuffFormatDiff (default settings) ==")
                print(default_diffs[host.name] or "<already formatted>")
                print(f"\n== {host.name}: RuffFormatDiff (config quote-style=single) ==")
                print(configured_diffs[host.name] or "<already formatted>")
            ok = True
        finally:
            print("\n== Cleaning up the example project ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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


if __name__ == "__main__":
    asyncio.run(main())
