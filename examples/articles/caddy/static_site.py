# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Serve a static website with Caddy on the Ubuntu and RedHat hosts.

Between the EPEL and Caddy installs, the deploy writes ``index.html`` to
``/var/www/reemote-caddy`` with a root-owned ``files.install`` and publishes a
``root *``/``file_server`` Caddyfile on ``:8084`` (avoiding ``:80``, which the
provisioned web server owns). The config carries ``reload=True`` so a changed
Caddyfile is validated and reloaded, and ``caddy.service`` keeps the daemon
running and enabled. Applying snapshots ``/etc/caddy/Caddyfile`` and the service
state before changing them and restores both, and removes the
``/var/www/reemote-caddy`` tree, in a ``finally``.

Run it with::

    uv run python examples/articles/caddy/static_site.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, caddy, dnf, files, op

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

__all__ = ["CADDYFILE", "DOC_ROOT", "INDEX_HTML", "INVENTORY", "cleanup", "deploy", "main", "snapshot_original"]

DOC_ROOT = "/var/www/reemote-caddy"

INDEX_HTML = """<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Reemote + Caddy</title></head>
  <body><h1>Hello from a static Caddy website</h1></body>
</html>
"""

CADDYFILE = """:8084 {
    root * /var/www/reemote-caddy
    file_server
}
"""

# Per-host pre-deploy snapshots, captured before the apply pass. Offline the
# mappings are empty.
ORIGINAL_CONFIG: dict[str, tuple[str, str, str, str] | None] = {}
ORIGINAL_SERVICE: dict[str, tuple[bool, bool]] = {}


async def snapshot_original(hosts: list[Host]) -> None:
    """Record each host's Caddyfile and ``caddy.service`` state."""
    await snapshot_caddy(hosts, ORIGINAL_CONFIG, ORIGINAL_SERVICE)


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Restore the captured Caddyfile and service state and drop the site tree."""
    yield from restore_caddy(host, ORIGINAL_CONFIG, ORIGINAL_SERVICE)
    yield op(
        files.directory,
        name="Remove the example document root",
        path=DOC_ROOT,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install Caddy, publish the site and serve its document root."""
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
        files.install,
        name="Publish the static index page",
        content=INDEX_HTML,
        dest=f"{DOC_ROOT}/index.html",
        user="root",
        group="root",
        mode="0644",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        caddy.config,
        name="Publish the static-site Caddyfile",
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
