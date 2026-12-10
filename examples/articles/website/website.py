# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reusable deploy pieces for the website article's real-host examples.

This module defines no ``main`` and runs nothing on import; it holds the
rendered templates and composable deploys -- ``nginx_base``, the static home
site and deploy, the Flask app site and deploy and ``https_deploy``, plus the
``reload_nginx`` and ``restart_app`` handlers and the ``nginx_changed`` and
``app_changed`` report-freezing helpers. Where the two served OS families differ
-- apt versus dnf, the Debian ``sites-available``/``sites-enabled`` pair versus
the Enterprise Linux ``conf.d`` drop-in, ``www-data`` versus ``nginx``, SELinux
labelling -- the deploy carries one request per family with a ``when=`` guard, so
the same generator converges on an ``Ubuntu`` and on a ``RedHat`` host. The
runnable website scripts import from it so controller-side rendering stays
identical between preview and apply.
"""

import os
import re
import shlex
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    Host,
    OperationRequest,
    apt,
    dnf,
    files,
    op,
    pip,
    selinux,
    server,
    systemd,
)
from reemote.modules.files import FileContents, FileExists, FileLink

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from website_article_common import is_redhat, is_ubuntu, is_ubuntu_or_redhat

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

# The package names are identical on both families -- nginx is in the distribution
# repositories of each (apt on Debian/Ubuntu, AppStream on Enterprise Linux), as
# is ``python3``. Certbot is the exception: it lives in EPEL on Enterprise Linux,
# so that install is led by the repository-release package, the same lead
# ``examples/modules/caddy/provision_caddy.py`` and the Caddy article use, because
# one dnf transaction cannot see the repofile it installs.
NGINX_PACKAGES = ("nginx",)
CERTBOT_PACKAGES = ("certbot",)
EPEL_PACKAGES = ("epel-release",)

# The interpreter packages a stdlib ``venv`` needs: Debian/Ubuntu split ``venv``
# out of the interpreter package, Enterprise Linux splits ``ensurepip`` out of it,
# which is what ``python3 -m venv`` calls to seed the virtualenv with pip.
UBUNTU_PYTHON_PACKAGES = ("python3", "python3-venv")
REDHAT_PYTHON_PACKAGES = ("python3", "python3-pip")

# Where each family keeps nginx server blocks. Debian/Ubuntu ships the
# ``sites-available`` tree plus an enabling symlink per site, and a packaged
# default site as a symlink; the Enterprise Linux package has no such layer -- its
# ``nginx.conf`` includes ``conf.d/*.conf`` *before* the packaged default server
# block, so a drop-in there is complete on its own and becomes the implicit
# default server for port 80 without anything needing to be disabled.
SITES_AVAILABLE_DIR = "/etc/nginx/sites-available"
SITES_ENABLED_DIR = "/etc/nginx/sites-enabled"
CONF_D_DIR = "/etc/nginx/conf.d"
UBUNTU_DEFAULT_SITE_LINK = f"{SITES_ENABLED_DIR}/default"

# The account the nginx workers run as, so the account that needs membership of
# the application's socket group: ``www-data`` on Debian/Ubuntu, ``nginx`` on
# Enterprise Linux (the RPM's own ``nginx.conf`` carries ``user nginx;``).
NGINX_USERS = {"Ubuntu": "www-data", "RedHat": "nginx"}

# gunicorn binds the socket inside the unit's ``RuntimeDirectory``. On Enterprise
# Linux the confined nginx domain may only reach an upstream socket labelled
# ``httpd_var_run_t`` -- the type the stock policy already gives nginx's own
# runtime files -- so the directory is mapped to it and relabelled there.
# ``restorecon`` ships with the base ``policycoreutils``, but the ``semanage`` the
# mapping needs comes from the policy tooling package.
APP_RUNTIME_DIR = "/run/reemote-app"
APP_SOCKET_MAPPING = f"{APP_RUNTIME_DIR}(/.*)?"
APP_SOCKET_TYPE = "httpd_var_run_t"
SELINUX_TOOLS_PACKAGES = ("policycoreutils-python-utils",)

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


def site_file(family: str, domain: str) -> str:
    """The path holding ``domain``'s server block on this family.

    Debian/Ubuntu keeps writable files under ``sites-available``, Enterprise Linux
    reads ``conf.d/*.conf``, and the ``.conf`` suffix is what that include glob
    matches -- a bare ``/etc/nginx/conf.d/example.com`` would never be read.
    """
    if family == "Ubuntu":
        return f"{SITES_AVAILABLE_DIR}/{domain}"
    return f"{CONF_D_DIR}/{domain}.conf"


def site_link(family: str, domain: str) -> str | None:
    """The enabling symlink, or ``None`` where the family has no such layer."""
    if family == "Ubuntu":
        return f"{SITES_ENABLED_DIR}/{domain}"
    return None


def acme_paths(family: str, domain: str) -> tuple[str, str | None]:
    """Keep the HTTP challenge site separate from the final HTTPS site."""
    return site_file(family, f"{domain}-acme"), site_link(family, f"{domain}-acme")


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
    """Install nginx and retire the distribution's default site."""
    yield op(
        apt.update,
        name="Refresh apt indexes",
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        apt.packages,
        name="Install nginx",
        packages=NGINX_PACKAGES,
        sudo=True,
        when=is_ubuntu,
    )
    # One request per package manager, sharing a name so the plan reads the same
    # on either family; only the eligible one runs.
    yield op(
        dnf.packages,
        name="Install nginx",
        packages=NGINX_PACKAGES,
        sudo=True,
        when=is_redhat,
    )
    # Debian/Ubuntu ships the default site as a symlink to remove. The Enterprise
    # Linux package carries its default server inline in ``nginx.conf`` and
    # includes ``conf.d`` ahead of it, so the drop-in below is already the
    # implicit default and there is no symlink to unlink.
    yield op(
        files.link,
        name="Disable default site",
        path=UBUNTU_DEFAULT_SITE_LINK,
        present=False,
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        systemd.service,
        name="Run nginx",
        service="nginx",
        running=True,
        enabled=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def reload_challenge(ctx, domain: str):
    """Activate the challenge site and reload whenever its configuration changes.

    Debian/Ubuntu activates a site through the ``sites-enabled`` symlink, so the
    probe watches both the file's text and the link's target; the Enterprise Linux
    package includes ``conf.d/*.conf`` directly, where the written file is the
    whole activation and no link is read.
    """
    available, enabled = acme_paths(ctx.host.family, domain)
    expected = render_site(ACME_TEMPLATE, domain)
    contents = await ctx.facts.get(FileContents, available)
    link_changed = False
    if enabled is not None:
        link_changed = await ctx.facts.get(FileLink, enabled) != available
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
    family = host.family
    if https:
        email = host.extra.get("certbot_email")
        if not email:
            raise ValueError("HTTPS requires certbot_email in the inventory entry")
        # Certbot comes from the distribution on Debian/Ubuntu and from EPEL on
        # Enterprise Linux, where the repository-release package has to be a
        # transaction of its own before dnf can see the project's packages.
        yield op(
            dnf.packages,
            name="Install EPEL repository",
            packages=EPEL_PACKAGES,
            sudo=True,
            when=is_redhat,
        )
        yield op(
            apt.packages,
            name="Install Certbot",
            packages=CERTBOT_PACKAGES,
            sudo=True,
            when=is_ubuntu,
        )
        yield op(
            dnf.packages,
            name="Install Certbot",
            packages=CERTBOT_PACKAGES,
            sudo=True,
            when=is_redhat,
        )
        yield op(
            files.directory,
            name="Create challenge webroot",
            path=f"/var/www/{domain}",
            mode="0755",
            sudo=True,
            when=is_ubuntu_or_redhat,
        )
        available, _ = acme_paths(family, domain)
        yield op(
            files.install,
            name="Write ACME challenge site",
            dest=available,
            content=render_site(ACME_TEMPLATE, domain),
            mode="0644",
            sudo=True,
            when=is_ubuntu_or_redhat,
        )
        yield op(
            reload_challenge,
            name="Activate ACME challenge",
            domain=domain,
            sudo=True,
            when=is_ubuntu_or_redhat,
        )
        yield op(
            files.install,
            name="Install certificate renewal hook",
            dest=RENEWAL_HOOK_PATH,
            content=RENEWAL_HOOK,
            mode="0755",
            sudo=True,
            when=is_ubuntu_or_redhat,
        )
        yield op(
            certificate,
            name="Request certificate",
            domain=domain,
            email=email,
            sudo=True,
            when=is_ubuntu_or_redhat,
        )
    yield op(
        files.install,
        name="Write nginx site",
        dest=site_file(family, domain),
        content=render_site(template, domain, https),
        mode="0644",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    # A structural, not a behavioural, difference: on a family with no enabling
    # symlink there is no such request to plan at all, so this branches on the
    # static inventory family instead of carrying a ``when=`` guard.
    enabled = site_link(family, domain)
    if enabled is not None:
        yield op(
            files.link,
            name="Enable nginx site",
            path=enabled,
            target=site_file(family, domain),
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
        when=is_ubuntu_or_redhat,
    )


def app_users(host: Host) -> Generator[OperationRequest]:
    """Create the service account and the group shared with nginx."""
    yield op(
        server.group,
        name="Create app group",
        group="reemote-app",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        server.group,
        name="Create socket group",
        group="reemote-socket",
        sudo=True,
        when=is_ubuntu_or_redhat,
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
        when=is_ubuntu_or_redhat,
    )
    # The unprivileged nginx worker needs to reach the group-owned socket, and each
    # family ships a different worker account: ``www-data`` on Debian/Ubuntu,
    # ``nginx`` on Enterprise Linux.
    yield op(
        server.user,
        name="Allow nginx through socket group",
        user=NGINX_USERS["Ubuntu"],
        groups=("reemote-socket",),
        append=True,
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        server.user,
        name="Allow nginx through socket group",
        user=NGINX_USERS["RedHat"],
        groups=("reemote-socket",),
        append=True,
        sudo=True,
        when=is_redhat,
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
        packages=UBUNTU_PYTHON_PACKAGES,
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        dnf.packages,
        name="Install Python runtime",
        packages=REDHAT_PYTHON_PACKAGES,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        files.directory,
        name="Create app directory",
        path="/opt/reemote-app",
        user="reemote-app",
        group="reemote-app",
        mode="0755",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.venv,
        name="Create app virtualenv",
        path="/opt/reemote-app/venv",
        python="python3",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Install app dependencies",
        packages=("flask", "gunicorn"),
        pip="/opt/reemote-app/venv/bin/pip",
        sudo=True,
        when=is_ubuntu_or_redhat,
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
        when=is_ubuntu_or_redhat,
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
        when=is_ubuntu_or_redhat,
    )
    yield op(
        files.install,
        name="Write app unit",
        dest="/etc/systemd/system/reemote-app.service",
        content=UNIT_TEMPLATE,
        mode="0644",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        systemd.service,
        name="Run app",
        service="reemote-app",
        running=True,
        enabled=True,
        daemon_reload=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    # ``semanage`` ships with the policy tooling, which a stock Enterprise Linux
    # host does not always carry; the requests below need it.
    yield op(
        dnf.packages,
        name="Install SELinux policy tools",
        packages=SELINUX_TOOLS_PACKAGES,
        sudo=True,
        when=is_redhat,
    )
    # These follow the unit start on purpose: starting it is what creates the
    # runtime directory and binds the socket, and ``restorecon`` can only relabel
    # paths that exist. The mapping alone would leave the running socket in
    # ``var_run_t``, which the confined nginx domain may not connect to.
    yield op(
        selinux.file_context_mapping,
        name="Map the app socket to the httpd type",
        target=APP_SOCKET_MAPPING,
        se_type=APP_SOCKET_TYPE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.restorecon,
        name="Relabel the app socket directory",
        path=APP_RUNTIME_DIR,
        sudo=True,
        when=is_redhat,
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
            when=is_ubuntu_or_redhat,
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
            when=is_ubuntu_or_redhat,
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
