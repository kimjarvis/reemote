# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: inspect a local root certificate with the Smallstep CLI.

The inventory is read from ``inventory.json``. ``StepCaCertInfo`` returns the
subject, issuer and expiry parsed from ``step certificate inspect --format json``,
or ``None`` when the CLI or certificate is absent. Connections close in a
``finally`` block.

Run it with::

    uv run python examples/modules/step_ca/step_ca_cert_info.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    Host,
    InventoryError,
    StepCaCertInfo,
    gather_fact,
    validate_inventory,
)


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(
            hosts, StepCaCertInfo, cert_path="/etc/step-ca/certs/root_ca.crt"
        )
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: step_ca.StepCaCertInfo ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
