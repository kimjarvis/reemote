# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage one modular Fluent Bit pipeline include on real hosts.

``fluent_bit.pipeline_include`` installs a classic-format fragment by content or
removes it with ``present=False``. Validation is deliberately disabled by
default because an include fragment is not normally a complete Fluent Bit
pipeline; set ``validate=True`` only for a standalone-valid configuration.

The module-level stream keeps its identity stable across reemote's prepare and
apply phases. This example prints a dry-run plan and then applies it. Review the
plan before running it against real hosts; ``run`` closes its SSH connections.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_pipeline_include.py
"""

import asyncio
import io
import json
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    fluent_bit,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

PIPELINE_INCLUDE = io.StringIO(
    """[INPUT]
    Name tail
    Path /var/log/auth.log
    Tag auth
"""
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install one input fragment under Fluent Bit's include directory."""
    yield op(
        fluent_bit.pipeline_include,
        name="Install Fluent Bit auth-log input",
        src=PIPELINE_INCLUDE,
        dest="/etc/fluent-bit/conf.d/inputs-auth.conf",
        present=True,
        validate=False,
        sudo=True,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        plans, report, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None

        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Apply log ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read inventory.json: {exc}")
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"Fluent Bit include management failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
