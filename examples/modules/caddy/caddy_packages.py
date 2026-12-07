# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install the Caddy distro package with ``caddy.packages``.

Read hosts from ``inventory.json``, print a dry-run plan and then apply it.
``update=True`` intentionally refreshes apt indexes on every run; installation
itself is fact-gated and becomes a no-op once the package is present. The
operation picks apt or dnf from the host's Linux family and raises
``ValueError`` on any other family -- issue #121's ``unsupported distribution
for caddy.packages: Alpine`` -- so the request is guarded to Ubuntu/RedHat
hosts and Alpine is skipped. The script first awaits ``provision_caddy``, which
enables EPEL on Enterprise Linux and adds Caddy's Cloudsmith repository on
Ubuntu releases whose own archive carries no ``caddy``, so the package
resolves everywhere the operation supports instead of failing to locate it.

Run it with::

    uv run python examples/modules/caddy/caddy_packages.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, caddy, format_log, format_plan, op, run

# The Caddy provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_caddy`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_caddy import provision_caddy


def is_ubuntu_or_redhat(host: Host) -> bool:
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        caddy.packages, name="Install Caddy", update=True, sudo=True, when=is_ubuntu_or_redhat
    )


async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    # Ensure the package resolves per family (EPEL on EL, vendor repo on older
    # Ubuntu) before the operation runs; see provision_caddy.py.
    print("\n== Provisioning caddy (provision_caddy.py) ==")
    await provision_caddy(inventory)
    plans, _, _ = await run(inventory, deploy, dry=True)
    print(format_plan(plans))
    plans, report, _ = await run(inventory, deploy)
    assert report is not None
    print(format_log(report))


if __name__ == "__main__":
    asyncio.run(main())
