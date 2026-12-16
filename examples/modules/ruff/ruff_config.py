# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write, converge, and remove a Ruff TOML configuration file.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
runs a two-phase deploy; ``--check`` stops after the read-only dry plan and
makes no host changes. Configuration is expressed as hashable tuples: nested
tables are tuples of ``(key, value)`` pairs and arrays are tuples, with string,
boolean, and integer scalar values. ``ruff.config`` renders TOML and delegates
the content write to ``files.install``. The repeated write is a no-op once
content and metadata match; a second write tightens the file mode to ``0600``
to exercise the metadata-only convergence path; the final requests remove the
example file and repeat the removal. A cleanup deploy in ``finally`` removes
the file again if the main cycle stopped early.

This example assumes Ruff is already provisioned on every host only to follow
the directory convention -- it installs nothing and invokes neither ``uv`` nor
``ruff``, writing a TOML file through ``files.install`` under ``/tmp``. It
covers all three supported families and leaves no artifacts behind.

Run it with::

    uv run python examples/modules/ruff/ruff_config.py --inventory inventory.json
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

CONFIG_PATH = "/tmp/reemote-ruff-example.toml"
CONFIG = (
    ("line-length", 100),
    ("target-version", "py312"),
    ("fix", True),
    ("show-fixes", False),
    ("unsafe-fixes", False),
    (
        "lint",
        (
            ("select", ("E", "F", "I", "UP", "B")),
            ("ignore", ("E501",)),
            ("preview", True),
            ("explicit-preview-rules", False),
        ),
    ),
    (
        "format",
        (
            ("quote-style", "double"),
            ("indent-style", "space"),
            ("indent-width", 4),
            ("line-ending", "lf"),
            ("skip-magic-trailing-comma", False),
        ),
    ),
    (
        "per-file-ignores",
        (
            ("tests/*", ("S101",)),
            ("__init__.py", ("F401",)),
        ),
    ),
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Write, re-check, tighten mode, then remove the configuration."""
    yield op(
        ruff.config,
        name="Write Ruff configuration",
        path=CONFIG_PATH,
        config=CONFIG,
        mode="0644",
    )
    yield op(
        ruff.config,
        name="Re-run configuration (no-op)",
        path=CONFIG_PATH,
        config=CONFIG,
        mode="0644",
    )
    yield op(
        ruff.config,
        name="Tighten configuration mode (metadata convergence)",
        path=CONFIG_PATH,
        config=CONFIG,
        mode="0600",
    )
    yield op(
        ruff.config,
        name="Re-run mode convergence (no-op)",
        path=CONFIG_PATH,
        config=CONFIG,
        mode="0600",
    )
    yield op(
        ruff.config,
        name="Remove Ruff configuration",
        path=CONFIG_PATH,
        present=False,
    )
    yield op(
        ruff.config,
        name="Re-run removal (no-op)",
        path=CONFIG_PATH,
        present=False,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example configuration file (idempotent)."""
    yield op(
        ruff.config,
        name="Remove example Ruff configuration",
        path=CONFIG_PATH,
        present=False,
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
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        ok = False
        try:
            _, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            print("\n== Cleaning up the example configuration ==")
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


if __name__ == "__main__":
    asyncio.run(main())
