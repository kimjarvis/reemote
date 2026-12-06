# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: deploy and validate a classic Fluent Bit pipeline configuration.

The module-level streams are intentional: reemote builds the same operation
request during prepare and apply, and IO arguments are compared by identity.
``fluent_bit.configure`` rewinds each stream before reading, spools the main
configuration, validates it with ``fluent-bit --dry-run`` and only then installs
it. A changed file starts a stopped service or restarts a running one; unchanged
content produces no file or service commands.

The dry-run validator runs the ``fluent-bit`` binary, which the demo hosts do not
ship, so the script first awaits ``provision_fluent_bit`` from the sibling
``provision_fluent_bit.py`` -- which installs the package per family -- before
deploying, so ``fluent-bit --dry-run`` resolves the distribution executable instead
of falling through to the absent upstream tarball path.

The example prints a dry-run plan and then applies it. Review the plan before
running it against real hosts. ``run`` closes its SSH connections.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_configure.py
"""

import asyncio
import io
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
    fluent_bit,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The Fluent Bit provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_fluent_bit`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_fluent_bit import provision_fluent_bit

CONFIG = io.StringIO(
    """[SERVICE]
    Flush 1
    HTTP_Server On
    HTTP_Listen 0.0.0.0
    HTTP_Port 2020
    storage.metrics on

[INPUT]
    Name tail
    Path /var/log/syslog

[OUTPUT]
    Name stdout
    Match *
"""
)
PARSERS = io.StringIO(
    """[PARSER]
    Name docker
    Format json
    Time_Key time
    Time_Format %Y-%m-%dT%H:%M:%S.%L
"""
)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the main configuration and its parser definitions."""
    yield op(
        fluent_bit.configure,
        name="Configure Fluent Bit",
        src=CONFIG,
        parsers=PARSERS,
        validate=True,
        restart_on_change=True,
        sudo=True,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Install Fluent Bit first, so the dry-run validator runs against a real
        # binary instead of the absent /opt tarball path (see provision_fluent_bit.py).
        print("== Provisioning fluent_bit (provision_fluent_bit.py) ==")
        await provision_fluent_bit(inventory)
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
        print(f"Fluent Bit configuration failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
