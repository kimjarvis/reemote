# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather ``caddy.CaddyConfigValidation`` from hosts in ``inventory.json``.

The fact runs ``caddy validate`` against the default Caddyfile and returns its
verdict plus warning and error lines. The binary is not shipped by the demo
hosts -- issue #121's ``caddy: command not found`` recorded the fact running on
bare hosts -- so the script first awaits ``provision_caddy`` from the sibling
``provision_caddy.py``, which installs Caddy per family, and the fact then
returns a real verdict everywhere instead of a missing-tool error. Results are
printed as JSON in inventory order; all SSH connections are closed even when
gathering fails.

Run it with::

    uv run python examples/modules/caddy/caddy_config_validation.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import CaddyConfigValidation, Host, gather_fact, validate_inventory

# The Caddy provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_caddy`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_caddy import provision_caddy


async def main() -> None:
    hosts = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Put the caddy binary on every host first, so ``caddy validate``
        # produces a verdict instead of exiting 127 (see provision_caddy.py).
        await provision_caddy(inventory)
        hosts = [Host.from_inventory(entry) for entry in inventory]
        results = await gather_fact(hosts, CaddyConfigValidation)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name} ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
