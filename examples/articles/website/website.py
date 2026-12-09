# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reusable deploy pieces for the website article's real-host examples.

This module defines no ``main`` and runs nothing on import; it holds the
rendered templates and composable deploys -- ``nginx_base``, the static home
site and deploy, the Flask app site and deploy and ``https_deploy``, plus the
``reload_nginx`` and ``restart_app`` handlers and the ``nginx_changed`` and
``app_changed`` report-freezing helpers. The runnable website scripts import
from it so controller-side rendering stays identical between preview and apply.
"""

import os
import re
import shlex
from collections.abc import Generator

from reemote import Host, OperationRequest, apt, files, op, pip, server, systemd
from reemote.modules.files import FileContents, FileExists, FileLink

INDEX_HTML = """\
<!doctype html>
<html lang="en">
  <head><meta charset="utf-8"><title>Deployed by Reemote</title></head>
  <body><h1>It works!</h1><p>This landing page was installed by Reemote.</p></body>
</html>
"""

APP_SOURCE = """\
import os
from flask import Flask

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ["SECRET_KEY"]


@app.get("/")
def index():
    return "Hello from the Reemote Flask app!"
"""

HOME_TEMPLATE = """\
server {
    listen __LISTEN__;
    server_name __DOMAIN__;
    root /var/www/__DOMAIN__;
    location / {
        try_files $uri $uri/ =404;
    }
    location /.well-known/acme-challenge/ {
        root /var/www/__DOMAIN__;
    }
}
"""

APP_TEMPLATE = """\
server {
    listen __LISTEN__;
    server_name __DOMAIN__;
    location / {
        proxy_pass http://unix:/run/reemote-app/app.sock;
        proxy_set_header Host $host;
    }
    location /.well-known/acme-challenge/ {
        root /var/www/__DOMAIN__;
    }
}
"""

ACME_TEMPLATE = """\
server {
    listen 80;
    server_name __DOMAIN__;
    location /.well-known/acme-challenge/ {
        root /var/www/__DOMAIN__;
    }
}
"""

RENEWAL_HOOK = """\
#!/bin/sh
systemctl reload nginx
"""

# Where that hook is installed. A constant so the directory's teardown names the
# same path the deploy wrote, instead of repeating the literal.
RENEWAL_HOOK_PATH = "/etc/letsencrypt/renewal-hooks/deploy/reload-nginx.sh"

UNIT_TEMPLATE = """\
[Unit]
Description=Reemote example Flask application
After=network.target

[Service]
User=reemote-app
Group=reemote-socket
WorkingDirectory=/opt/reemote-app
EnvironmentFile=/etc/opt/reemote-app/config.py
ExecStart=/opt/reemote-app/venv/bin/gunicorn --workers 2 --bind unix:/run/reemote-app/app.sock app:app
RuntimeDirectory=reemote-app
RuntimeDirectoryMode=0770
UMask=0007
Restart=on-failure

[Install]
WantedBy=multi-user.target
"""


def site_domain(host: Host, override: str | None = None) -> str:
    """Return a validated domain from an override or static inventory data."""
    domain = override or host.extra.get("site_domain") or host.name
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?", domain):
        raise ValueError(f"invalid site domain: {domain!r}")
    return domain


def https_enabled(host: Host, override: str | None = None) -> bool:
    """HTTPS needs both a real domain and an explicit inventory opt-in."""
    return bool(override or host.extra.get("https", False))


def render_site(template: str, domain: str, https: bool = False) -> str:
    """Render nginx configuration on the controller before either phase."""
    rendered = template.replace("__LISTEN__", "443 ssl" if https else "80")
    rendered = rendered.replace("__DOMAIN__", domain)
    if https:
        certificates = (
            "\n    ssl_certificate /etc/letsencrypt/live/"
            f"{domain}/fullchain.pem;"
            "\n    ssl_certificate_key /etc/letsencrypt/live/"
            f"{domain}/privkey.pem;"
        )
        rendered = rendered.replace(
            "    server_name", certificates + "\n    server_name"
        )
    return rendered


def acme_paths(domain: str) -> tuple[str, str]:
    """Keep the HTTP challenge site separate from the final HTTPS site."""
    return (
        f"/etc/nginx/sites-available/{domain}-acme",
        f"/etc/nginx/sites-enabled/{domain}-acme",
    )


def get_secret() -> str:
    """Read the Flask secret from the controller environment, never inventory."""
    return os.environ.get("REEMOTE_APP_SECRET", "change-me-before-production")


def require_secret() -> str:
    """Require an explicitly supplied secret before connecting to a real host."""
    secret = os.environ.get("REEMOTE_APP_SECRET")
    if not secret:
        raise SystemExit("set REEMOTE_APP_SECRET before running the web-app example")
    return secret


def nginx_base(host: Host) -> Generator[OperationRequest]:
    """Install nginx and disable the distribution's default site."""
    yield op(apt.update, name="Refresh apt indexes", sudo=True)
    yield op(
        apt.packages,
        name="Install nginx",
        packages=("nginx",),
        sudo=True,
    )
    yield op(
        files.link,
        name="Disable default site",
        path="/etc/nginx/sites-enabled/default",
        present=False,
        sudo=True,
    )
    yield op(
        systemd.service,
        name="Run nginx",
        service="nginx",
        running=True,
        enabled=True,
        sudo=True,
    )


async def reload_challenge(ctx, domain: str):
    """Enable the ACME link and reload whenever the file or link changes."""
    available, enabled = acme_paths(domain)
    expected = render_site(ACME_TEMPLATE, domain)
    contents = await ctx.facts.get(FileContents, available)
    target = await ctx.facts.get(FileLink, enabled)
    link_changed = target != available
    if link_changed:
        async for command in files.link(ctx, path=enabled, target=available):
            yield command
    if contents == expected and not link_changed:
        ctx.reason = "ACME challenge configuration already active"
        return
    ctx.changed = True
    ctx.reason = "ACME challenge configuration changed, will reload nginx"
    from reemote import StringCommand

    yield StringCommand("systemctl reload nginx")


async def certificate(ctx, domain: str, email: str):
    """Request one certificate through Certbot's webroot challenge."""
    cert_path = f"/etc/letsencrypt/live/{domain}/fullchain.pem"
    if await ctx.facts.get(FileExists, cert_path):
        ctx.reason = f"certificate for {domain} already present"
        return
    ctx.changed = True
    ctx.reason = f"certificate for {domain} missing, will request"
    command = (
        f"certbot certonly --webroot -w /var/www/{shlex.quote(domain)} "
        f"--non-interactive --agree-tos --email {shlex.quote(email)} "
        f"-d {shlex.quote(domain)}"
    )
    from reemote import StringCommand

    yield StringCommand(command)


def nginx_site(
    host: Host,
    template: str,
    domain: str,
    https: bool = False,
) -> Generator[OperationRequest]:
    """Write and enable one site, requesting its certificate first if needed."""
    if https:
        email = host.extra.get("certbot_email")
        if not email:
            raise ValueError("HTTPS requires certbot_email in the inventory entry")
        yield op(
            apt.packages,
            name="Install Certbot",
            packages=("certbot",),
            sudo=True,
        )
        yield op(
            files.directory,
            name="Create challenge webroot",
            path=f"/var/www/{domain}",
            mode="0755",
            sudo=True,
        )
        available, _ = acme_paths(domain)
        yield op(
            files.install,
            name="Write ACME challenge site",
            dest=available,
            content=render_site(ACME_TEMPLATE, domain),
            mode="0644",
            sudo=True,
        )
        yield op(
            reload_challenge, name="Activate ACME challenge", domain=domain, sudo=True
        )
        yield op(
            files.install,
            name="Install certificate renewal hook",
            dest=RENEWAL_HOOK_PATH,
            content=RENEWAL_HOOK,
            mode="0755",
            sudo=True,
        )
        yield op(
            certificate,
            name="Request certificate",
            domain=domain,
            email=email,
            sudo=True,
        )
    yield op(
        files.install,
        name="Write nginx site",
        dest=f"/etc/nginx/sites-available/{domain}",
        content=render_site(template, domain, https),
        mode="0644",
        sudo=True,
    )
    yield op(
        files.link,
        name="Enable nginx site",
        path=f"/etc/nginx/sites-enabled/{domain}",
        target=f"/etc/nginx/sites-available/{domain}",
        sudo=True,
    )


def home_site(
    host: Host,
    domain: str | None = None,
    https: bool = False,
) -> Generator[OperationRequest]:
    """Publish a static landing page and its nginx server block."""
    domain = site_domain(host, domain)
    yield from nginx_site(host, HOME_TEMPLATE, domain, https)
    yield op(
        files.install,
        name="Install landing page",
        dest=f"/var/www/{domain}/index.html",
        content=INDEX_HTML,
        mode="0644",
        sudo=True,
    )


def app_users(host: Host) -> Generator[OperationRequest]:
    """Create the service account and the group shared with nginx."""
    yield op(server.group, name="Create app group", group="reemote-app", sudo=True)
    yield op(
        server.group, name="Create socket group", group="reemote-socket", sudo=True
    )
    yield op(
        server.user,
        name="Create app user",
        user="reemote-app",
        group="reemote-app",
        groups=("reemote-socket",),
        home="/var/lib/reemote-app",
        shell="/usr/sbin/nologin",
        system=True,
        sudo=True,
    )
    yield op(
        server.user,
        name="Allow nginx through socket group",
        user="www-data",
        groups=("reemote-socket",),
        append=True,
        sudo=True,
    )


def app_site(
    host: Host,
    domain: str | None = None,
    https: bool = False,
    secret: str | None = None,
) -> Generator[OperationRequest]:
    """Deploy the Flask source, virtualenv, secret config, unit, and nginx site."""
    domain = site_domain(host, domain)
    yield from app_users(host)
    yield op(
        apt.packages,
        name="Install Python runtime",
        packages=("python3", "python3-venv"),
        sudo=True,
    )
    yield op(
        files.directory,
        name="Create app directory",
        path="/opt/reemote-app",
        user="reemote-app",
        group="reemote-app",
        mode="0755",
        sudo=True,
    )
    yield op(
        pip.venv,
        name="Create app virtualenv",
        path="/opt/reemote-app/venv",
        python="python3",
        sudo=True,
    )
    yield op(
        pip.packages,
        name="Install app dependencies",
        packages=("flask", "gunicorn"),
        pip="/opt/reemote-app/venv/bin/pip",
        sudo=True,
    )
    yield op(
        files.install,
        name="Write app source",
        dest="/opt/reemote-app/app.py",
        content=APP_SOURCE,
        user="reemote-app",
        group="reemote-app",
        mode="0644",
        sudo=True,
    )
    yield op(
        files.install,
        name="Write app config",
        dest="/etc/opt/reemote-app/config.py",
        content=f"SECRET_KEY={secret or get_secret()!r}\n",
        user="reemote-app",
        group="reemote-app",
        mode="0640",
        sudo=True,
    )
    yield op(
        files.install,
        name="Write app unit",
        dest="/etc/systemd/system/reemote-app.service",
        content=UNIT_TEMPLATE,
        mode="0644",
        sudo=True,
    )
    yield op(
        systemd.service,
        name="Run app",
        service="reemote-app",
        running=True,
        enabled=True,
        daemon_reload=True,
        sudo=True,
    )
    yield from nginx_site(host, APP_TEMPLATE, domain, https)


def home_deploy(host: Host) -> Generator[OperationRequest]:
    """The static-site stage: nginx base followed by the landing page."""
    yield from nginx_base(host)
    yield from home_site(host)


def app_deploy(host: Host, secret: str | None = None) -> Generator[OperationRequest]:
    """The application stage: nginx base followed by the Flask deployment."""
    yield from nginx_base(host)
    yield from app_site(host, secret=secret)


def https_deploy(
    host: Host,
    domain: str | None = None,
    secret: str | None = None,
) -> Generator[OperationRequest]:
    """Deploy the selected site with HTTPS when a real domain is supplied."""
    yield from nginx_base(host)
    https = https_enabled(host, domain)
    if host.extra.get("app_domain") or host.extra.get("site_kind") == "app":
        yield from app_site(host, domain=domain, https=https, secret=secret)
    else:
        yield from home_site(host, domain=domain, https=https)


def reload_nginx(
    host: Host, changed: frozenset[str] = frozenset()
) -> Generator[OperationRequest]:
    """Reload nginx only for hosts frozen into the changed set."""
    if host.name in changed:
        yield op(
            systemd.service,
            name="Reload nginx",
            service="nginx",
            running=None,
            reloaded=True,
            sudo=True,
        )


def restart_app(
    host: Host, changed: frozenset[str] = frozenset()
) -> Generator[OperationRequest]:
    """Restart the app only for hosts whose source, config, or unit changed."""
    if host.name in changed:
        yield op(
            systemd.service,
            name="Restart app",
            service="reemote-app",
            running=None,
            restarted=True,
            sudo=True,
        )


def nginx_changed(report) -> frozenset[str]:
    """Freeze the hosts whose nginx installation or configuration changed."""
    return frozenset(
        entry.host
        for entry in report.log
        if entry.changed
        and entry.name
        in {
            "Install nginx",
            "Run nginx",
            "Disable default site",
            "Write ACME challenge site",
            "Activate ACME challenge",
            "Write nginx site",
            "Enable nginx site",
        }
    )


def app_changed(report) -> frozenset[str]:
    """Freeze the hosts whose application source, config, or unit changed."""
    return frozenset(
        entry.host
        for entry in report.log
        if entry.changed
        and entry.name in {"Write app source", "Write app config", "Write app unit"}
    )
