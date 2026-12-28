# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Serve a plaintext HTTP response with Caddy on the Ubuntu and RedHat hosts.

The deploy enables EPEL on RedHat, installs Caddy via ``caddy.packages``,
publishes a ``:8084`` respond Caddyfile through ``caddy.config`` with
``reload=True``, and reconciles the service with ``caddy.service``. The port
avoids ``:80``, which the provisioned web server owns. Family predicates keep
the requests on Ubuntu and RedHat only, and ``parse_apply_flag(__doc__)``
previews the plan unless ``--apply`` is passed. Applying snapshots
``/etc/caddy/Caddyfile`` and the service state before changing them and restores
both in a ``finally``.

Run it with::

    uv run python examples/articles/caddy/hello.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, caddy, dnf, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from caddy_article_common import (
    EPEL_PACKAGES,
    INVENTORY,
    execute,
    is_redhat,
    is_ubuntu_or_redhat,
    parse_apply_flag,
    restore_caddy,
    snapshot_caddy,
)

__all__ = ["CADDYFILE", "INVENTORY", "cleanup", "deploy", "main", "snapshot_original"]

CADDYFILE = ':8084 {\n    respond "Hello from Caddy and Reemote!"\n}\n'

# Per-host pre-deploy snapshots, captured before the apply pass. Offline the
# mappings are empty.
ORIGINAL_CONFIG: dict[str, tuple[str, str, str, str] | None] = {}
ORIGINAL_SERVICE: dict[str, tuple[bool, bool]] = {}


async def snapshot_original(hosts: list[Host]) -> None:
    """Record each host's Caddyfile and ``caddy.service`` state."""
    await snapshot_caddy(hosts, ORIGINAL_CONFIG, ORIGINAL_SERVICE)


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Restore the captured Caddyfile and service state."""
    yield from restore_caddy(host, ORIGINAL_CONFIG, ORIGINAL_SERVICE)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install Caddy, publish a validated Caddyfile and reconcile the service."""
    yield op(
        dnf.packages,
        name="Install EPEL repository",
        packages=EPEL_PACKAGES,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        caddy.packages,
        name="Install Caddy",
        update=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        caddy.config,
        name="Publish the hello Caddyfile",
        content=CADDYFILE,
        reload=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        caddy.service,
        name="Ensure Caddy running and enabled",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main() -> None:
    await execute(
        deploy,
        apply_changes=parse_apply_flag(__doc__),
        snapshot=snapshot_original,
        cleanup=cleanup,
    )


if __name__ == "__main__":
    asyncio.run(main())
