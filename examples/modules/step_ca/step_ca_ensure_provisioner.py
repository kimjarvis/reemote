# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure an ACME provisioner exists in an initialized CA.

The inventory is read from ``inventory.json``. ``step_ca.ensure_provisioner``
reads ``ca.json`` and adds the named provisioner only when absent. An existing
name with a different type is an error, never an overwrite. Both host-state
failures -- an unreadable ``ca.json`` and a type collision -- arrive as
``OperationError``, which names what is wrong with the host rather than the
arguments. OIDC client secrets are intentionally not accepted because they
would leak through argv and logs.
The demo hosts may ship no Smallstep binaries, so the harness first awaits
``provision_step_ca`` from the sibling ``provision_step_ca.py``, which installs
the pinned ``step`` and ``step-ca`` release assets before the dry run.

Run it with::

    uv run python examples/modules/step_ca/step_ca_ensure_provisioner.py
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
    OperationError,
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
    for label in ("Ensure ACME provisioner", "Ensure ACME provisioner (again)"):
        yield op(
            step_ca.ensure_provisioner, name=label,
            provisioner_name="acme", provisioner_type="ACME",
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
    except (CommandError, HostConnectionError, OperationError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
