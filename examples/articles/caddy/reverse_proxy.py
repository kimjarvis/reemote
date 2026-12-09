# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run a small backend and reverse-proxy it through Caddy on Ubuntu/RedHat hosts.

The deploy installs Python per family (``apt.packages`` on Ubuntu,
``dnf.packages`` on RedHat), publishes the bundled HTTP backend and its systemd
unit with ``files.install``, starts it with ``systemd.service`` and
``daemon_reload=True``, then points a ``reverse_proxy 127.0.0.1:8080``
Caddyfile at it through ``caddy.config`` and ``caddy.service``. It shows two
services composed in one deploy with family-guarded package steps.

Run it with::

    uv run python examples/articles/caddy/reverse_proxy.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, apt, caddy, dnf, files, op, systemd

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from caddy_article_common import (
    EPEL_PACKAGES,
    INVENTORY,
    execute,
    is_redhat,
    is_ubuntu,
    is_ubuntu_or_redhat,
    parse_apply_flag,
)

__all__ = [
    "APP_SOURCE",
    "BACKEND_UNIT",
    "CADDYFILE",
    "INVENTORY",
    "deploy",
    "main",
]

APP_SOURCE = """from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"Hello from the backend!\\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", 8080), Handler).serve_forever()
"""

BACKEND_UNIT = """[Unit]
Description=Reemote Caddy demo backend
After=network.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 /opt/reemote-caddy-backend/app.py
DynamicUser=yes
Restart=on-failure

[Install]
WantedBy=multi-user.target
"""

CADDYFILE = """:80 {
    reverse_proxy 127.0.0.1:8080
}
"""


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the backend, run it under systemd and proxy to it with Caddy."""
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
        apt.packages,
        name="Install Python for the demo backend",
        packages=("python3",),
        update=True,
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        dnf.packages,
        name="Install Python for the demo backend",
        packages=("python3",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        files.install,
        name="Publish the backend source",
        content=APP_SOURCE,
        dest="/opt/reemote-caddy-backend/app.py",
        user="root",
        group="root",
        mode="0644",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        files.install,
        name="Publish the backend systemd unit",
        content=BACKEND_UNIT,
        dest="/etc/systemd/system/reemote-caddy-backend.service",
        user="root",
        group="root",
        mode="0644",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        systemd.service,
        name="Run the demo backend",
        service="reemote-caddy-backend",
        running=True,
        enabled=True,
        daemon_reload=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        caddy.config,
        name="Publish the reverse-proxy Caddyfile",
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
