# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: enable and start the Fluent Bit service on real hosts.

``fluent_bit.service`` selects systemd or OpenRC from the host's init-system
fact. It yields only state changes: this request starts a stopped service and
enables it at boot, while an already-active enabled service yields nothing.
``restarted=True`` can request an explicit restart of an already-running service.

The service unit (or OpenRC script) is owned by the Fluent Bit package, which the
demo hosts do not ship, so the script first awaits ``provision_fluent_bit`` from
the sibling ``provision_fluent_bit.py`` -- which installs the package per family --
before deploying, so there is a real ``fluent-bit`` unit to enable and start
instead of a "unit not found" error (issue #107's tool-path assumption).

The example prints a dry-run plan and then applies it. Review the plan before
running it against real hosts. ``run`` closes its SSH connections, and the pytest
suite never executes this script against the network.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_service.py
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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure Fluent Bit is running and enabled at boot."""
    yield op(
        fluent_bit.service,
        name="Enable and start Fluent Bit",
        service="fluent-bit",
        running=True,
        enabled=True,
        sudo=True,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Install Fluent Bit first, so its package-owned unit exists to enable and
        # start (see provision_fluent_bit.py).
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
        print(f"Fluent Bit service management failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
