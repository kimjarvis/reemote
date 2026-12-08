# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install the Fluent Bit package on real Ubuntu and RedHat hosts.

``fluent_bit.install`` selects apt or dnf from each host's normalized Linux
family and compares the request with that package manager's installed-package
fact. An already-installed package yields no command; ``present=False`` removes
it, and ``version`` pins an exact distribution package version.

The deploy prints a dry-run plan and then applies it. The target repositories
must provide the ``fluent-bit`` package; this example does not add the upstream
Fluent Bit repository or run an installer script. Every request carries
``when=is_fluent_bit_host``: no apk index carries ``fluent-bit`` on any current
Alpine branch -- main, community and testing all answer ``No matching packages
found`` -- and the vendor publishes no Alpine lane, so there is nothing to install
there. The driver skips such a host as ``[skipped: when guard is_fluent_bit_host]``,
commands and facts alike, and both families this example does target escalate
through ``sudo``. ``run`` closes its SSH connections, and the pytest suite never
executes this script against the network.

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


def is_fluent_bit_host(host: Host) -> bool:
    """``when`` guard: the host is in the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The vendor
    publishes an apt lane and an Enterprise Linux one and no Alpine lane,
    and no apk index carries ``fluent-bit``, so the ``"Alpine"`` family is
    skipped on purpose.
    """
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install ``fluent-bit`` with the distribution package manager."""
    yield op(
        fluent_bit.install,
        name="Install Fluent Bit",
        present=True,
        sudo=True,
        when=is_fluent_bit_host,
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
