# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Serve the static site over HTTPS on the Ubuntu and RedHat hosts.

``render_caddyfile`` builds an ``https://<domain>:8444`` site block with
``tls internal`` after rejecting Caddyfile metacharacters, so the demo binds
neither ``:80`` nor ``:443`` (owned by the provisioned web server and left free
of public certificates). The deploy installs Caddy, publishes ``index.html``
under ``/var/www/reemote-caddy`` with ``files.install``, then the config and
service. A domain is optional for a preview but ``--apply`` requires
``--domain``. Applying snapshots ``/etc/caddy/Caddyfile`` and the service state
before changing them and restores both, and removes the
``/var/www/reemote-caddy`` tree, in a ``finally``.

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
    restore_caddy,
    snapshot_caddy,
)

__all__ = [
    "DOC_ROOT",
    "INDEX_HTML",
    "INVENTORY",
    "cleanup",
    "deploy",
    "main",
    "parse_args",
    "render_caddyfile",
    "snapshot_original",
]

DOC_ROOT = "/var/www/reemote-caddy"

INDEX_HTML = """<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Reemote + Caddy</title></head>
  <body><h1>Hello from a static Caddy website</h1></body>
</html>
"""

_DOMAIN = re.compile(r"[A-Za-z0-9.-]+")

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


def render_caddyfile(domain: str) -> str:
    """Render a hostname site block after rejecting Caddyfile metacharacters."""
    if not _DOMAIN.fullmatch(domain):
        raise ValueError(f"invalid site domain: {domain!r}")
    return f"""https://{domain}:8444 {{
    tls internal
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
        dest=f"{DOC_ROOT}/index.html",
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
    await execute(
        lambda host: deploy(host, args.domain),
        apply_changes=args.apply,
        snapshot=snapshot_original,
        cleanup=cleanup,
    )


if __name__ == "__main__":
    asyncio.run(main())
