# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Configure SSH and opt-in web/application jails, validate, then activate.

Run fail2ban_install.py first. Pass every desired option again on subsequent
runs: omitted optional jails are explicitly disabled, not left behind.

Run it with::

    uv run python examples/articles/crowdsec/fail2ban_configure.py
"""

import asyncio
import configparser
import io
import ipaddress
import posixpath
import shlex
import sys
from pathlib import Path

from reemote import changed_hosts, fail2ban, files, op, systemd

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from fail2ban_article_common import (
    INSTALL_STEP,
    INVENTORY,
    argument_parser,
    checked_action,
    execute,
    is_ubuntu,
)

JAIL_PATH = "/etc/fail2ban/jail.d/90-reemote.local"
APP_FILTER_PATH = "/etc/fail2ban/filter.d/reemote-app.conf"
NGINX_FILTER_PATH = "/etc/fail2ban/filter.d/reemote-nginx-probe.conf"
APP_FILTER = r"""[Definition]
failregex = ^\s*auth failed client=<HOST> user=\S+$
ignoreregex =
"""
NGINX_FILTER = r"""[Definition]
failregex = ^<HOST> - \S+\s+\[\s*\] "(?:GET|POST|HEAD) /(?:wp-login\.php|xmlrpc\.php|\.env|\.git/)[^"\s]* HTTP/[0-9.]+" (?:403|404)\s
ignoreregex =
"""
CONFIG_NAMES = (
    "Install application filter",
    "Install nginx probe filter",
    "Install jail policy",
)


def render_jails(
    admin_networks=(), ssh_port=22, nginx=False, app_log=None, incremental=False
):
    networks = tuple(
        str(ipaddress.ip_network(value, strict=False)) for value in admin_networks
    )
    if not 1 <= ssh_port <= 65535:
        raise ValueError("SSH port must be between 1 and 65535")
    if app_log is not None and (
        not posixpath.normpath(app_log).startswith("/var/log/")
        or any(char in app_log for char in "\r\n\x00")
    ):
        raise ValueError("application log must be an absolute path under /var/log/")
    config = configparser.RawConfigParser()
    config["DEFAULT"] = {
        "ignoreip": " ".join(("127.0.0.1/8", "::1", *networks)),
        "bantime": "1h",
        "findtime": "10m",
        "maxretry": "5",
        "usedns": "no",
        "banaction": "nftables-multiport",
        "action": "%(action_)s",
        "bantime.increment": str(incremental).lower(),
        "bantime.maxtime": "1w",
    }
    config["sshd"] = {
        "enabled": "true",
        "filter": "sshd",
        "backend": "systemd",
        "port": str(ssh_port),
        "maxretry": "3",
        "bantime": "2h",
    }
    for jail, logpath in (
        ("nginx-http-auth", "/var/log/nginx/error.log"),
        ("nginx-limit-req", "/var/log/nginx/error.log"),
        ("reemote-nginx-probe", "/var/log/nginx/access.log"),
    ):
        config[jail] = {
            "enabled": str(nginx).lower(),
            "filter": jail,
            "backend": "polling",
            "port": "http,https",
            "logpath": logpath,
        }
    config["reemote-app"] = {
        "enabled": str(app_log is not None).lower(),
        "filter": "reemote-app",
        "backend": "polling",
        "port": "http,https",
        "logpath": app_log or "/var/log/reemote-app/auth.log",
    }
    output = io.StringIO()
    config.write(output)
    return output.getvalue()


def deploy(
    host, admin_networks=(), ssh_port=22, nginx=False, app_log=None, incremental=False
):
    content = render_jails(admin_networks, ssh_port, nginx, app_log, incremental)
    for name, dest, text in (
        (CONFIG_NAMES[0], APP_FILTER_PATH, APP_FILTER),
        (CONFIG_NAMES[1], NGINX_FILTER_PATH, NGINX_FILTER),
        (CONFIG_NAMES[2], JAIL_PATH, content),
    ):
        yield op(
            files.install,
            name=name,
            content=text,
            dest=dest,
            user="root",
            group="root",
            mode="0644",
            sudo=True,
            when=is_ubuntu,
        )


def service(host):
    yield op(
        systemd.service,
        name="Start and enable Fail2ban",
        service="fail2ban",
        running=True,
        enabled=True,
        sudo=True,
        when=is_ubuntu,
    )


def reload_changed(host, notified=frozenset()):
    if host.name in notified:
        yield op(
            fail2ban.reload_config,
            name="Reload changed jail policy",
            sudo=True,
            when=is_ubuntu,
        )


async def configure(
    *,
    admin_networks,
    ssh_port=22,
    nginx=False,
    app_log=None,
    incremental=False,
    apply_changes=False,
    force_reload=False,
):
    # Render locally before opening a connection, including input validation.
    render_jails(admin_networks, ssh_port, nginx, app_log, incremental)
    if nginx:
        for path in ("/var/log/nginx/error.log", "/var/log/nginx/access.log"):
            await checked_action(f"test -r {shlex.quote(path)}")
    if app_log is not None:
        await checked_action(f"test -r {shlex.quote(app_log)}")
    report = await execute(
        lambda host: deploy(
            host, admin_networks, ssh_port, nginx, app_log, incremental
        ),
        apply_changes=apply_changes,
    )
    if report is None:
        print(
            "Apply will validate the installed configuration before starting/reloading."
        )
        return
    # Fail2ban validates a directory tree, not an individual spooled jail file.
    await checked_action("fail2ban-client -t", needs=INSTALL_STEP)
    await execute(service, apply_changes=True)
    notified = changed_hosts(report, CONFIG_NAMES)
    if force_reload:
        notified = frozenset(entry["host"] for entry in INVENTORY)
    if notified:
        await execute(lambda host: reload_changed(host, notified), apply_changes=True)
    else:
        print("Jail policy unchanged; no reload needed.")


def parse_args(argv=None):
    parser = argument_parser(__doc__)
    parser.add_argument(
        "--admin-network",
        action="append",
        default=[],
        help="trusted source IP/CIDR; repeat for IPv4 and IPv6 (required with --apply)",
    )
    parser.add_argument("--ssh-port", type=int, default=22)
    parser.add_argument(
        "--nginx", action="store_true", help="enable existing nginx log jails"
    )
    parser.add_argument("--app-log", help="existing application authentication log")
    parser.add_argument(
        "--incremental", action="store_true", help="increase repeat ban durations"
    )
    parser.add_argument(
        "--reload", action="store_true", help="retry activation even if files match"
    )
    args = parser.parse_args(argv)
    if args.apply and not args.admin_network:
        parser.error("--apply requires at least one --admin-network")
    if args.reload and not args.apply:
        parser.error("--reload requires --apply")
    return args


async def main():
    args = parse_args()
    await configure(
        admin_networks=tuple(args.admin_network),
        ssh_port=args.ssh_port,
        nginx=args.nginx,
        app_log=args.app_log,
        incremental=args.incremental,
        apply_changes=args.apply,
        force_reload=args.reload,
    )


if __name__ == "__main__":
    asyncio.run(main())
