# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run a small backend and reverse-proxy it through Caddy on Ubuntu/RedHat hosts.

The deploy installs Python per family (``apt.packages`` on Ubuntu,
``dnf.packages`` on RedHat), publishes the bundled HTTP backend and its systemd
unit with ``files.install``, starts it with ``systemd.service`` and
``daemon_reload=True``, then points a ``reverse_proxy 127.0.0.1:8080``
Caddyfile on ``:8084`` at it through ``caddy.config`` and ``caddy.service``.
The site port avoids ``:80``, which the provisioned web server owns, while the
backend stays on ``127.0.0.1:8080``, which the CrowdSec override frees. Applying
snapshots ``/etc/caddy/Caddyfile`` and the service state before changing them
and restores both, stops and removes the demo backend unit and source, and
reloads systemd in a ``finally``. It shows two services composed in one deploy
with family-guarded package steps.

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
    restore_caddy,
    snapshot_caddy,
)

__all__ = [
    "APP_SOURCE",
    "BACKEND_APP_PATH",
    "BACKEND_SERVICE",
    "BACKEND_UNIT",
    "BACKEND_UNIT_PATH",
    "CADDYFILE",
    "INVENTORY",
    "cleanup",
    "deploy",
    "main",
    "snapshot_original",
]

BACKEND_SERVICE = "reemote-caddy-backend"
BACKEND_UNIT_PATH = "/etc/systemd/system/reemote-caddy-backend.service"
BACKEND_APP_PATH = "/opt/reemote-caddy-backend/app.py"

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

CADDYFILE = """:8084 {
    reverse_proxy 127.0.0.1:8080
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
    """Restore Caddy and remove the demo backend unit and source."""
    yield from restore_caddy(host, ORIGINAL_CONFIG, ORIGINAL_SERVICE)
    yield op(
        systemd.service,
        name="Stop and disable the demo backend",
        service=BACKEND_SERVICE,
        running=False,
        enabled=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        files.file,
        name="Remove the backend systemd unit",
        path=BACKEND_UNIT_PATH,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        files.file,
        name="Remove the backend source",
        path=BACKEND_APP_PATH,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        systemd.daemon_reload,
        name="Reload systemd after removing the backend unit",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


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
        dest=BACKEND_APP_PATH,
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
        dest=BACKEND_UNIT_PATH,
        user="root",
        group="root",
        mode="0644",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        systemd.service,
        name="Run the demo backend",
        service=BACKEND_SERVICE,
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
    await execute(
        deploy,
        apply_changes=parse_apply_flag(__doc__),
        snapshot=snapshot_original,
        cleanup=cleanup,
    )


if __name__ == "__main__":
    asyncio.run(main())
