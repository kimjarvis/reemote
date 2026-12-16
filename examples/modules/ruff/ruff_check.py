# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Enforce read-only Ruff lint gates over staged demo modules.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, stages a
disposable user-owned project under ``/tmp``, and runs a two-phase deploy
containing ``ruff.check``; ``--check`` stops after the read-only dry plan
(probing the setup with a dry bootstrap and never creating or removing it).
The operation gathers diagnostics and raises ``OperationError`` during
preparation when any remain; a clean tree yields no commands and reports
``ruff check passed``. The deploy exercises ``paths``, ``cwd``, ``select``,
``ignore``, and ``config`` with four passing gates: the lint-clean module under
default rules; a long-line module restricted by ``select=("F401",)`` (so its
``E501`` line length is not enabled); the same long-line module under a config
file selecting ``E501`` but with ``ignore=("E501",)`` overriding it; and the
lint-clean module with that config. A cleanup deploy in ``finally`` removes the
staged project tree.

This example assumes Ruff is already provisioned on every host: run the
standalone ``provision_ruff.py --inventory inventory.json --present True``
first. It does not provision Ruff itself and covers all three supported
families. The disposable project is removed again in a ``finally`` cleanup
deploy, leaving the shared host as found.

Run it with::

    uv run python examples/modules/ruff/ruff_check.py --inventory inventory.json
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
    OperationError,
    OperationRequest,
    PrivilegeError,
    files,
    format_log,
    format_plan,
    op,
    ruff,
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
PROJECT_DIRECTORY = "/tmp/reemote-ruff-example-check"
CLEAN_PATH = f"{PROJECT_DIRECTORY}/clean.py"
LONG_LINE_PATH = f"{PROJECT_DIRECTORY}/long_line.py"
CONFIG_PATH = f"{PROJECT_DIRECTORY}/check.toml"

# Clean under Ruff's default rules and under the E501-selecting config.
CLEAN_SOURCE = '''\
"""A lint-clean demo module."""

import json

DATA = json.dumps({})
'''

# Clean under the default rules (E501 is not in them) but violates E501 when a
# config selects it; the ignore gate suppresses it again.
LONG_LINE_SOURCE = (
    '"""A demo module with a line longer than the default limit."""\n'
    "\n"
    'LONG = "' + "x" * 100 + '"\n'
)

# Selects E501 only: combined with ignore=("E501",) it proves ignore wins, and
# on the lint-clean module it exercises the config path without a finding.
CONFIG_SOURCE = '''\
[lint]
select = ["E501"]
'''


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Create the disposable project and stage its sources and config file."""
    yield op(
        files.directory,
        name="Create the example project directory",
        path=PROJECT_DIRECTORY,
        mode="0755",
    )
    yield op(
        files.install,
        name="Stage the lint-clean demo module",
        content=CLEAN_SOURCE,
        dest=CLEAN_PATH,
        mode="0644",
    )
    yield op(
        files.install,
        name="Stage the long-line demo module",
        content=LONG_LINE_SOURCE,
        dest=LONG_LINE_PATH,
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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Run four passing lint gates covering every ``ruff.check`` argument."""
    yield op(
        ruff.check,
        name="Enforce Ruff lint gate",
        paths=("clean.py",),
        cwd=PROJECT_DIRECTORY,
    )
    yield op(
        ruff.check,
        name="Lint with selected rules",
        paths=("long_line.py",),
        select=("F401",),
        cwd=PROJECT_DIRECTORY,
    )
    yield op(
        ruff.check,
        name="Ignore E501 selected by configuration",
        paths=("long_line.py",),
        ignore=("E501",),
        config=CONFIG_PATH,
        cwd=PROJECT_DIRECTORY,
    )
    yield op(
        ruff.check,
        name="Lint with configuration",
        paths=("clean.py",),
        config=CONFIG_PATH,
        cwd=PROJECT_DIRECTORY,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        if args.check:
            # Read-only preview: probe the disposable project with a dry
            # bootstrap and never create or remove it in check mode.
            print("\n== Check (read-only): probing the example setup ==")
            bootstrap_plans, _, _hosts = await run(inventory, bootstrap, dry=True)
            print("\n== Bootstrap plan (prepare phase, --dry) ==")
            print(format_plan(bootstrap_plans))
            missing = [
                host_name
                for host_name, host_plans in bootstrap_plans.items()
                if any(planned.changed for planned in host_plans)
            ]
            if missing:
                print(
                    "\nExample project is absent on "
                    + ", ".join(missing)
                    + "; skipping the check plan (run without --check to stage it)."
                )
                return
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        print("\n== Staging the example project ==")
        await run(inventory, bootstrap)
        ok = False
        try:
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))

            _, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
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
    except (CommandError, HostConnectionError, OperationError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
