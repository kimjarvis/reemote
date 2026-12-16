# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather Ruff lint diagnostics with every ``RuffCheckIssues`` filter.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, stages a
disposable user-owned project under ``/tmp``, and gathers ``RuffCheckIssues``
four times so every fact argument is exercised: the default rule set over a
relative path resolved through ``cwd``; an explicit ``select`` of ``F401``; an
``ignore`` of ``F401`` (leaving the module's other default finding, ``F841``);
and the same path resolved through an explicit ``config`` file that selects
``F401``. Ruff exits 1 when it finds diagnostics; the fact accepts that normal
status and parses the JSON array of rule codes, messages, locations, and fix
metadata. The staged config is named ``issues.toml`` rather than ``ruff.toml``
so Ruff does not auto-discover it and the default gather stays default.
Connections and the staged project are cleaned up in ``finally``.

This example assumes Ruff is already provisioned on every host: run the
standalone ``provision_ruff.py --inventory inventory.json --present True``
first. It does not provision Ruff itself and covers all three supported
families. The disposable project is removed again in a ``finally`` cleanup
deploy, leaving the shared host as found.

Run it with::

    uv run python examples/modules/ruff/ruff_check_issues.py --inventory inventory.json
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
    RuffCheckIssues,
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
PROJECT_DIRECTORY = "/tmp/reemote-ruff-example-check-issues"
FIXABLE_PATH = f"{PROJECT_DIRECTORY}/fixable.py"
# Not named ``ruff.toml``: Ruff auto-discovers that name from the working
# directory, which would make the default gather use this config and hide the
# other default findings.
CONFIG_PATH = f"{PROJECT_DIRECTORY}/issues.toml"

# An unused ``sys`` import (F401) and an unused local assignment (F841) are both
# enabled by Ruff's default rules, so the default gather reports both, ``ignore``
# of F401 leaves F841, and ``select``/config of F401 isolate the unused import.
FIXABLE_SOURCE = '''\
"""A demo module carrying fixable findings."""

import json
import os
import sys


def combine(values):
    return json.dumps(values)


def names(folder):
    unused = len(folder)
    return os.listdir(folder)
'''

# Selects only F401, so the config gather reports the unused import without the
# default F841 finding.
CONFIG_SOURCE = '''\
[lint]
select = ["F401"]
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
        name="Stage the fixable demo module",
        content=FIXABLE_SOURCE,
        dest=FIXABLE_PATH,
        mode="0644",
    )
    yield op(
        files.install,
        name="Stage the example Ruff configuration",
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
            default_issues = await gather_fact(
                hosts,
                RuffCheckIssues,
                paths=("fixable.py",),
                cwd=PROJECT_DIRECTORY,
            )
            selected_issues = await gather_fact(
                hosts,
                RuffCheckIssues,
                paths=("fixable.py",),
                select=("F401",),
                cwd=PROJECT_DIRECTORY,
            )
            ignored_issues = await gather_fact(
                hosts,
                RuffCheckIssues,
                paths=("fixable.py",),
                ignore=("F401",),
                cwd=PROJECT_DIRECTORY,
            )
            configured_issues = await gather_fact(
                hosts,
                RuffCheckIssues,
                paths=("fixable.py",),
                config=CONFIG_PATH,
                cwd=PROJECT_DIRECTORY,
            )
            for host in hosts:
                print(f"\n== {host.name}: RuffCheckIssues (default rules) ==")
                print(json.dumps(default_issues[host.name], indent=2))
                print(f"\n== {host.name}: RuffCheckIssues (select F401) ==")
                print(json.dumps(selected_issues[host.name], indent=2))
                print(f"\n== {host.name}: RuffCheckIssues (ignore F401) ==")
                print(json.dumps(ignored_issues[host.name], indent=2))
                print(f"\n== {host.name}: RuffCheckIssues (config F401) ==")
                print(json.dumps(configured_issues[host.name], indent=2))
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
