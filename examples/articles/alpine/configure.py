# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Configure packages, OpenRC, files, sysctl and cron on the real Alpine host.

This is the SSH counterpart of the article's container ``configure.py``. It
uses ``doas`` for root-owned state and keeps firewall mutations in
``firewall.py`` so a host without netfilter can still run the rest of the
baseline. The deploy spans ``apk`` upgrade and package installs, timezone and
hostname files, chrony configuration, OpenRC service enablement, a pure
``files.transform`` that hardens sshd, ``sysctl.setting`` entries and a weekly
``crontab`` job; the ``--network`` and ``--dns`` flags gate the two risky file
replacements independently.

Run it with::

    uv run python examples/articles/alpine/configure.py
"""

import argparse
import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    Host,
    OperationRequest,
    apk,
    crontab,
    files,
    op,
    openrc,
    server,
    sysctl,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from alpine_article_common import INVENTORY, execute

__all__ = [
    "INVENTORY",
    "build_deploy",
    "deploy",
    "harden_ssh",
    "main",
    "parse_configure_args",
    "set_ssh_option",
]

BASELINE_PACKAGES = (
    "htop",
    "tmux",
    "bind-tools",
    "net-tools",
    "tcpdump",
    "sysstat",
    "chrony",
    "fail2ban",
    "iptables",
    "rsyslog",
    "bash-completion",
    "tzdata",
    "dcron",
    "dcron-openrc",
    "python3",
    "py3-pip",
    "openssh",
    "openssl",
    "ca-certificates",
    "procps-ng",
)

CHRONY_CONFIG = (
    "server 0.pool.ntp.org iburst\n"
    "server 1.pool.ntp.org iburst\n"
    "driftfile /var/lib/chrony/chrony.drift\n"
    "makestep 1.0 3\n"
    "rtcsync\n"
)

NETWORK_INTERFACES = (
    "auto lo\niface lo inet loopback\n\nauto eth0\niface eth0 inet dhcp\n"
)

SYSCTL_SETTINGS = (
    ("Enable reverse path filtering", "net.ipv4.conf.all.rp_filter", 1),
    ("Disable accepting redirects", "net.ipv4.conf.all.accept_redirects", 0),
    ("Increase listen backlog", "net.core.somaxconn", 65535),
    ("Increase file handle limit", "fs.file-max", 2097152),
)


def set_ssh_option(current: str | None, option: str, value: str) -> str:
    """Replace one active or commented SSH directive, or append it when absent."""
    lines = (current or "").splitlines()
    prefix = option.lower() + " "
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("#"):
            commented = stripped[1:].lstrip()
            if commented.lower().startswith(prefix):
                lines[index] = f"{option} {value}"
                break
            if commented.lower() == option.lower():
                lines[index] = f"{option} {value}"
                break
        elif stripped.lower().startswith(prefix):
            lines[index] = f"{option} {value}"
            break
    else:
        lines.append(f"{option} {value}")
    return "\n".join(lines) + "\n"


def harden_ssh(current: str | None) -> str:
    """Apply the article's three pure, idempotent SSH hardening transforms."""
    text = set_ssh_option(current, "PermitRootLogin", "no")
    text = set_ssh_option(text, "PasswordAuthentication", "no")
    return set_ssh_option(text, "MaxAuthTries", "3")


def parse_configure_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse preview/apply plus the destructive network and DNS opt-ins."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="apply the previewed changes (default: preview only)",
    )
    parser.add_argument(
        "--network",
        action="store_true",
        help=(
            "include replacement of /etc/network/interfaces with eth0 DHCP; "
            "only use when that matches the host"
        ),
    )
    parser.add_argument(
        "--dns",
        action="store_true",
        help=(
            "include replacement of /etc/resolv.conf with public Cloudflare and "
            "Google resolvers"
        ),
    )
    return parser.parse_args(argv)


def build_deploy(
    host: Host,
    *,
    network: bool = False,
    dns: bool = False,
) -> Generator[OperationRequest]:
    """Yield the SSH baseline, optionally including risky network/DNS writes."""
    yield op(
        apk.update,
        name="Refresh apk indexes",
        no_cache=True,
        doas=True,
    )
    yield op(
        apk.upgrade,
        name="Upgrade installed packages",
        no_cache=True,
        doas=True,
    )
    yield op(
        apk.packages,
        name="Install baseline packages",
        packages=BASELINE_PACKAGES,
        no_cache=True,
        doas=True,
    )

    yield op(
        files.install,
        name="Set timezone",
        content="UTC\n",
        dest="/etc/timezone",
        mode="0644",
        doas=True,
    )
    yield op(
        files.link,
        name="Link timezone data",
        path="/etc/localtime",
        target="/usr/share/zoneinfo/UTC",
        doas=True,
    )
    yield op(
        files.install,
        name="Set persistent hostname",
        content=host.name + "\n",
        dest="/etc/hostname",
        mode="0644",
        doas=True,
    )
    yield op(
        server.hostname,
        name="Set runtime hostname",
        hostname=host.name,
        doas=True,
    )

    yield op(
        files.install,
        name="Configure chrony",
        content=CHRONY_CONFIG,
        dest="/etc/chrony/chrony.conf",
        mode="0644",
        doas=True,
    )
    for service in ("sshd", "chronyd", "dcron"):
        yield op(
            openrc.service,
            name=f"Ensure {service} running and enabled",
            service=service,
            running=True,
            enabled=True,
            doas=True,
        )
    yield op(
        openrc.service,
        name="Enable networking at boot",
        service="networking",
        running=None,
        enabled=True,
        runlevel="boot",
        doas=True,
    )

    if network:
        yield op(
            files.install,
            name="Configure network interfaces",
            content=NETWORK_INTERFACES,
            dest="/etc/network/interfaces",
            mode="0644",
            doas=True,
        )
    if dns:
        yield op(
            files.install,
            name="Configure DNS",
            content="nameserver 1.1.1.1\nnameserver 8.8.8.8\n",
            dest="/etc/resolv.conf",
            mode="0644",
            doas=True,
        )
    yield op(
        files.transform,
        name="Harden SSH",
        path="/etc/ssh/sshd_config",
        transform=harden_ssh,
        mode="0644",
        doas=True,
    )

    for name, key, value in SYSCTL_SETTINGS:
        yield op(
            sysctl.setting,
            name=name,
            key=key,
            value=value,
            sysctl_file="/etc/sysctl.d/99-security.conf",
            doas=True,
        )

    yield op(
        crontab.crontab,
        name="Schedule weekly compliance scan",
        command="/usr/local/bin/compliance-scan.sh",
        cron_name="weekly-compliance",
        minute=0,
        hour=3,
        day_of_week=1,
        doas=True,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Yield the default baseline without network or DNS replacement."""
    yield from build_deploy(host)


async def main() -> None:
    args = parse_configure_args()
    await execute(
        lambda host: build_deploy(host, network=args.network, dns=args.dns),
        apply_changes=args.apply,
    )


if __name__ == "__main__":
    asyncio.run(main())
