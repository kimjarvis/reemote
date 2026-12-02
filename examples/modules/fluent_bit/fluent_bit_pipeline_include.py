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
from collections.abc import Generator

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

INVENTORY = [
    {
        "host": "web1",
        "family": "Ubuntu",
        "connection": {
            "address": "192.168.0.101",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
    {
        "host": "web2",
        "family": "Ubuntu",
        "connection": {
            "address": "192.168.0.102",
            "username": "kjarvis",
            "known_hosts": None,
            "key_path": "~/.ssh/id_ed25519",
        },
    },
]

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
        validate_inventory(INVENTORY)
        plans, report, _hosts = await run(INVENTORY, deploy, dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None

        plans, report, _hosts = await run(INVENTORY, deploy)
        print("\n== Apply log ==")
        assert report is not None
        print(format_log(report))
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"Fluent Bit include management failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
