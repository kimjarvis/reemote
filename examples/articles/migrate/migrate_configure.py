# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Step 4: edit the listen port, render a vhost, enable it, and start Apache.

``build_configure`` closes over immutable content so planning and applying
agree: a pure ``listen_transform`` rewrites the last ``Listen`` line via
``files.transform``, ``files.file`` fixes ``ports.conf`` mode,
``files.install`` writes the rendered ``render_vhost`` config, ``files.link``
enables the site, and ``systemd.service`` starts and enables apache2. Every
request is ``sudo``.

Run it with::

    uv run python examples/articles/migrate/migrate_configure.py
"""

import asyncio
import re
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import Host, OperationRequest, files, op, systemd

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from migrate_article_common import execute, parse_apply_flag
from migrate_page import DOCUMENT_ROOT

__all__ = [
    "PORTS_CONF",
    "VHOSTS_CONF",
    "VHOST_NAME",
    "build_configure",
    "deploy",
    "listen_transform",
    "main",
    "render_vhost",
]

PORTS_CONF = "/etc/apache2/ports.conf"
VHOSTS_CONF = "/etc/apache2/sites-available/migrate-example.conf"
VHOST_NAME = "migrate.example.test"


def listen_transform(current: str | None) -> str:
    """Replace the last active Listen line, or append one when absent."""
    text = current if current is not None else ""
    lines = text.splitlines()
    replacement = "Listen 8080"
    last = None
    for index, line in enumerate(lines):
        if re.match(r"^Listen\s+", line):
            last = index
    if last is not None:
        lines[last] = replacement
    else:
        lines.append(replacement)
    return "\n".join(lines) + "\n"


def render_vhost(name: str, document_root: str) -> str:
    """A small pure renderer: the same inputs always produce the same text."""
    return (
        f"<VirtualHost *:8080>\n"
        f"  ServerName {name}\n"
        f"  DocumentRoot \"{document_root}\"\n"
        f"  <Directory \"{document_root}\">\n"
        f"    AllowOverride All\n"
        f"    Options -Indexes +FollowSymLinks\n"
        f"    Require all granted\n"
        f"  </Directory>\n"
        f"</VirtualHost>\n"
    )


def build_configure(
    mods: tuple[str, ...] = (),
) -> Callable[[Host], Generator[OperationRequest]]:
    """Close over immutable settings so planning and applying agree."""
    content = render_vhost(VHOST_NAME, DOCUMENT_ROOT)

    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(
            files.transform,
            name="Set Apache listen port",
            path=PORTS_CONF,
            transform=listen_transform,
            mode="0644",
            sudo=True,
        )
        yield op(
            files.file,
            name="Set ports.conf mode",
            path=PORTS_CONF,
            mode="0644",
            sudo=True,
        )
        for mod in mods:
            yield op(
                files.link,
                name=f"Enable Apache mod {mod}",
                path=f"/etc/apache2/mods-enabled/{mod}.load",
                target=f"/etc/apache2/mods-available/{mod}.load",
                sudo=True,
            )
        yield op(
            files.install,
            name="Install Apache vhost",
            content=content,
            dest=VHOSTS_CONF,
            mode="0644",
            user="root",
            group="root",
            sudo=True,
        )
        yield op(
            files.link,
            name="Enable Apache vhost",
            path="/etc/apache2/sites-enabled/migrate-example.conf",
            target=VHOSTS_CONF,
            sudo=True,
        )
        yield op(
            systemd.service,
            name="Start and enable Apache",
            service="apache2",
            running=True,
            enabled=True,
            sudo=True,
        )

    return deploy


def deploy(host: Host) -> Generator[OperationRequest]:
    yield from build_configure()(host)


async def main() -> None:
    await execute(deploy, apply_changes=parse_apply_flag(__doc__))


if __name__ == "__main__":
    asyncio.run(main())
