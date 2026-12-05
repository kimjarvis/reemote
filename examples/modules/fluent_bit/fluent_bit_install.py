# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install the Fluent Bit distribution package on real hosts.

``fluent_bit.install`` selects apt, dnf or apk from each host's normalized Linux
family and compares the request with that package manager's installed-package
fact. An already-installed package yields no command; ``present=False`` removes
it, and ``version`` pins an exact distribution package version.

The deploy prints a dry-run plan and then applies it. The target repositories
must provide the ``fluent-bit`` package; this example does not add the upstream
Fluent Bit repository or run an installer script. ``run`` closes its SSH
connections, and the pytest suite never executes this script against the network.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_install.py
"""

import asyncio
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


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install ``fluent-bit`` with the distribution package manager."""
    yield op(
        fluent_bit.install,
        name="Install Fluent Bit",
        present=True,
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
        print(f"Fluent Bit installation failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
