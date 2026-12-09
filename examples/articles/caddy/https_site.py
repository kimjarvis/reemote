# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Serve the static site over automatic HTTPS on the Ubuntu and RedHat hosts.

``render_caddyfile`` builds a hostname site block after rejecting Caddyfile
metacharacters, and the deploy installs Caddy, publishes ``index.html`` under
``/var/www/reemote-caddy`` with ``files.install``, then the config and service
so Caddy obtains certificates for the name. A DNS name is optional for a
preview but ``--apply`` requires ``--domain``, since automatic HTTPS needs a
real address to resolve.

Run it with::

    uv run python examples/articles/caddy/https_site.py
"""

import argparse
import asyncio
import re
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
)

__all__ = [
    "INDEX_HTML",
    "INVENTORY",
    "deploy",
    "main",
    "parse_args",
    "render_caddyfile",
]

INDEX_HTML = """<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Reemote + Caddy</title></head>
  <body><h1>Hello from a static Caddy website</h1></body>
</html>
"""

_DOMAIN = re.compile(r"[A-Za-z0-9.-]+(?::[0-9]+)?")


def render_caddyfile(domain: str) -> str:
    """Render a hostname site block after rejecting Caddyfile metacharacters."""
    if not _DOMAIN.fullmatch(domain):
        raise ValueError(f"invalid site domain: {domain!r}")
    return f"""{domain} {{
    root * /var/www/reemote-caddy
    file_server
}}
"""


def deploy(host: Host, domain: str | None = None) -> Generator[OperationRequest]:
    """Publish the static site and let Caddy obtain certificates for its name."""
    site_domain = domain or host.extra.get("site_domain") or "localhost"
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
        name="Publish the HTTPS index page",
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
        name="Publish the HTTPS Caddyfile",
        content=render_caddyfile(site_domain),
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


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Preview by default; a real DNS name is required to apply the HTTPS site."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply", action="store_true", help="apply the previewed changes"
    )
    parser.add_argument("--domain", help="DNS name pointing at the host")
    args = parser.parse_args(argv)
    if args.apply and not args.domain:
        parser.error("--apply requires --domain; HTTPS needs a real DNS name")
    return args


async def main() -> None:
    args = parse_args()
    await execute(lambda host: deploy(host, args.domain), apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
