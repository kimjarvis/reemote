# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deploy Caddy from its official APT repository on Debian/Ubuntu hosts.

The deploy adds prerequisites, the Cloudsmith key and repository, installs
Caddy, writes a validated Caddyfile and reconciles ``caddy.service``. Configuration
validation runs against the staged bytes before the live file changes; the
service reload is gated on a real content or metadata change. DNS and firewall
configuration remain the operator's responsibility.

``apt.key`` takes a controller-side stream and a required ``dest`` keyring
name, not a URL, so the key bytes, key id and repository line are imported
from the sibling ``provision_caddy.py`` -- whose older-Ubuntu deploy writes
the identical ``apt.key`` + ``apt.repo`` pair -- instead of being restated
here. Each request is fact-gated (``AptKeys``, ``AptSources``, the package
fact), so re-running the deploy over a provisioned host plans no change.

Run it with::

    uv run python examples/modules/caddy/deploy_caddy.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, apt, caddy, format_log, format_plan, op, run

# The Cloudsmith key stream and repository artifacts live beside this script in
# provision_caddy.py; add its directory to sys.path so the import resolves
# whether the example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_caddy import (
    CADDY_KEY,
    CADDY_KEY_DEST,
    CADDY_KEYID,
    CADDY_REPO_FILENAME,
    CADDY_REPO_SRC,
)

CADDYFILE = ":80 {\n\trespond \"Caddy is running\"\n}\n"


def is_debian(host: Host) -> bool:
    return host.family == "Ubuntu"


def deploy(host: Host) -> Generator[OperationRequest]:
    yield op(
        apt.packages,
        name="Install Caddy repository prerequisites",
        packages=("debian-keyring", "debian-archive-keyring", "apt-transport-https", "curl"),
        update=True,
        sudo=True,
        when=is_debian,
    )
    yield op(
        apt.key,
        name="Add Caddy signing key",
        src=CADDY_KEY,
        dest=CADDY_KEY_DEST,
        keyid=CADDY_KEYID,
        sudo=True,
        when=is_debian,
    )
    yield op(
        apt.repo,
        name="Add Caddy APT repository",
        src=CADDY_REPO_SRC,
        filename=CADDY_REPO_FILENAME,
        sudo=True,
        when=is_debian,
    )
    yield op(caddy.packages, name="Install Caddy", update=True, sudo=True, when=is_debian)
    yield op(
        caddy.config,
        name="Install validated Caddyfile",
        content=CADDYFILE,
        reload=True,
        sudo=True,
        when=is_debian,
    )
    yield op(caddy.service, name="Ensure Caddy running and enabled", sudo=True, when=is_debian)


async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    plans, _, _ = await run(inventory, deploy, dry=True)
    print(format_plan(plans))
    plans, report, _ = await run(inventory, deploy)
    assert report is not None
    print(format_log(report))


if __name__ == "__main__":
    asyncio.run(main())
