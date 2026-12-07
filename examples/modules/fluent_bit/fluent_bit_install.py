# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install the Fluent Bit distribution package on real hosts.

``fluent_bit.install`` selects apt, dnf or apk from each host's normalized Linux
family and compares the request with that package manager's installed-package
fact. An already-installed package yields no command; ``present=False`` removes
it, and ``version`` pins an exact distribution package version.

The deploy prints a dry-run plan and then applies it. The target repositories
must provide the ``fluent-bit`` package; this example does not add the upstream
Fluent Bit repository or run an installer script. The elevation is family-aware,
with no ``when`` guard: a stock Alpine image ships no ``sudo`` at all -- only a
passwordless ``doas`` -- so the request spreads ``privilege_kwargs(host.family)``
from the table below, the spelling ``files_download.py`` establishes. ``run``
closes its SSH connections, and the pytest suite never executes this script
against the network.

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

# The escalation tool per OS family: the package transaction needs root, but a
# stock Alpine image ships no sudo at all, only a passwordless doas, so the
# sudo-only spelling that works on Ubuntu and RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """The escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install ``fluent-bit`` with the distribution package manager."""
    yield op(
        fluent_bit.install,
        name="Install Fluent Bit",
        present=True,
        **privilege_kwargs(host.family),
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
