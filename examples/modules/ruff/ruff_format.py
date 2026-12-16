# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Format staged Python sources with Ruff and check the formatting gate.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, stages a
disposable user-owned project under ``/tmp``, and runs a two-phase deploy;
``--check`` stops after the read-only dry plan (probing the setup with a dry
bootstrap and never creating or removing it). ``ruff.format`` gathers a
formatting diff first and yields ``ruff format`` only when files differ, and
reports a no-op once the formatter has converged. The deploy exercises
``paths``, ``config``, ``cwd``, and ``check_only``: an already-formatted module
passes a ``check_only=True`` gate under the staged single-quote config, and the
unformatted module is rewritten and repeated as a no-op. A separate read-only
gate deploy then re-checks ``check_only=True`` on the newly formatted module
during apply, because a single deploy prepares every operation against
pre-apply state.
A cleanup deploy in ``finally`` removes the staged project tree.

This example assumes Ruff is already provisioned on every host: run the
standalone ``provision_ruff.py --inventory inventory.json --present True``
first. It does not provision Ruff itself and covers all three supported
families. The disposable project is removed again in a ``finally`` cleanup
deploy, leaving the shared host as found.

Run it with::

    uv run python examples/modules/ruff/ruff_format.py --inventory inventory.json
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
PROJECT_DIRECTORY = "/tmp/reemote-ruff-example-format"
FORMATTED_PATH = f"{PROJECT_DIRECTORY}/formatted.py"
UNFORMATTED_PATH = f"{PROJECT_DIRECTORY}/unformatted.py"
CONFIG_PATH = f"{PROJECT_DIRECTORY}/format.toml"

# Already formatted under the staged single-quote style.
FORMATTED_SOURCE = "VALUE = 'single'\n"

# Unformatted spacing and padding: the formatter has a real rewrite even with
# single quotes preserved by the config.
UNFORMATTED_SOURCE = '''\
VALUE = 'single'

def add( a, b ):
    return a+b
'''

CONFIG_SOURCE = '''\
[format]
quote-style = "single"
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
        name="Stage the formatted demo module",
        content=FORMATTED_SOURCE,
        dest=FORMATTED_PATH,
        mode="0644",
    )
    yield op(
        files.install,
        name="Stage the unformatted demo module",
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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Check the gate on a formatted module, format, then repeat as a no-op."""
    yield op(
        ruff.format,
        name="Check formatting gate on an already formatted module",
        paths=("formatted.py",),
        check_only=True,
        config=CONFIG_PATH,
        cwd=PROJECT_DIRECTORY,
    )
    yield op(
        ruff.format,
        name="Format Python sources",
        paths=("unformatted.py",),
        config=CONFIG_PATH,
        cwd=PROJECT_DIRECTORY,
    )
    yield op(
        ruff.format,
        name="Re-run formatter (no-op)",
        paths=("unformatted.py",),
        config=CONFIG_PATH,
        cwd=PROJECT_DIRECTORY,
    )


def gate(host: Host) -> Generator[OperationRequest]:
    """Re-check the ``check_only`` gate after the formatter has applied."""
    yield op(
        ruff.format,
        name="Check formatting gate after formatting",
        paths=("unformatted.py",),
        check_only=True,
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
                    + "; skipping the format plan (run without --check to stage it)."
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

            print("\n== Post-format gate (read-only) ==")
            gate_plans, gate_report, _hosts = await run(inventory, gate)
            print(format_plan(gate_plans))
            if gate_report is not None:
                print(format_log(gate_report))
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
