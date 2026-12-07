# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install and start a hardened Smallstep systemd service.

The inventory is read from ``inventory.json``. The generated unit runs as the
unprivileged step account with a strict read-only filesystem, writable data and
certificate directories, and CAP_NET_BIND_SERVICE for port 443. Unit changes
trigger daemon-reload and restart; unchanged repeats report no change. The demo
hosts may ship no Smallstep binaries, so the harness first awaits
``provision_step_ca`` from the sibling ``provision_step_ca.py``, which installs
the pinned ``step`` and ``step-ca`` release assets -- the unit's
``ExecStart`` target -- before the dry run.

The operation writes a systemd unit and reads the unit's state with
``systemctl``, so both requests carry ``when=is_systemd_host``: the ``Alpine``
hosts in the shared inventory boot OpenRC, where ``step-ca.service`` has no
manager, and are planned as skipped instead of failing the apply with
``systemctl: not found``. Privileged execution therefore uses sudo on every host
the deploy reaches.

Run it with::

    uv run python examples/modules/step_ca/step_ca_configure_service.py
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
    run,
    step_ca,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_step_ca import provision_step_ca


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families whose step-ca unit is managed by systemd.

    Reads only static inventory data (``host.family``), never a mutable fact, so
    the prepare and apply phases reach the same eligibility decision. The
    ``Alpine`` family boots OpenRC, where ``systemctl`` -- and therefore the
    hardened unit this operation installs -- does not exist.
    """
    return host.family in {"Ubuntu", "RedHat"}


def deploy(host: Host) -> Generator[OperationRequest]:
    for label in ("Configure CA service", "Configure CA service (again)"):
        yield op(
            step_ca.configure_service,
            name=label,
            bind_capability=True,
            sudo=True,
            when=is_systemd_host,
        )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("\n== Provisioning step_ca (provision_step_ca.py) ==")
        await provision_step_ca(inventory)
        plans, report, _ = await run(inventory, deploy, dry=True)
        print(format_plan(plans))
        assert report is None
        _, report, _ = await run(inventory, deploy)
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError, ValueError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
