# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Serve a static website with Caddy on the Ubuntu and RedHat hosts.

Between the EPEL and Caddy installs, the deploy writes ``index.html`` to
``/var/www/reemote-caddy`` with a root-owned ``files.install`` and publishes a
``root *``/``file_server`` Caddyfile on ``:80``. The config carries
``reload=True`` so a changed Caddyfile is validated and reloaded, and
``caddy.service`` keeps the daemon running and enabled.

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
)

__all__ = ["CADDYFILE", "INDEX_HTML", "INVENTORY", "deploy", "main"]

INDEX_HTML = """<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Reemote + Caddy</title></head>
  <body><h1>Hello from a static Caddy website</h1></body>
</html>
"""

CADDYFILE = """:80 {
    root * /var/www/reemote-caddy
    file_server
}
"""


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
        dest="/var/www/reemote-caddy/index.html",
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
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
