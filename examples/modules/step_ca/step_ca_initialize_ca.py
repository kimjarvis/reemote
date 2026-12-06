# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: initialize a Smallstep CA once, never overwriting an existing CA.

The inventory is read from ``inventory.json``. Provision a password file through
your secret manager before running; this example never creates or prints one.
``step_ca.initialize_ca`` skips initialization whenever ``ca.json`` already
exists. It derives ``STEPPATH`` from that path and assigns the generated PKI to
the service account. The demo hosts may ship no Smallstep binaries, so the
harness first awaits ``provision_step_ca`` from the sibling
``provision_step_ca.py``, which installs the pinned ``step`` and ``step-ca``
release assets -- the password file remains yours to provision, and this
example never creates or prints one. This creates real CA key material on the
targets, so use a dedicated, disposable inventory first.

Run it with::

    uv run python examples/modules/step_ca/step_ca_initialize_ca.py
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


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        step_ca.initialize_ca, name="Initialize CA once", ca_name="Example CA",
        dns_names=("ca.example.com",), address=":443",
        password_file="/etc/step-ca/secrets/password.txt",
        sudo=host.family != "Alpine", doas=host.family == "Alpine",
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
