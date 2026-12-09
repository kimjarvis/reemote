# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Render and validate a replacement filter table; activation needs separate consent.

``render_rules`` builds a default-drop ``iptables-restore`` filter table,
``files.directory``/``files.install`` stage it as ``CANDIDATE`` (mode
``0600``), and an ``act(Shell)`` runs ``iptables-restore --test`` and raises if
the candidate is invalid. Only ``--activate`` issues ``iptables.restore`` to
replace the live table, and applying that further requires ``--confirm-
firewall-replacement``; all ``sudo``/``when=is_ubuntu_or_redhat``.

Run it with::

    uv run python examples/articles/iptables/iptables_rendered.py
"""

import asyncio
import ipaddress
import shlex
import sys
from pathlib import Path

from reemote import Shell, act, files, iptables, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    CANDIDATE,
    LAB_DIR,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)

VALIDATE = "sh -c " + shlex.quote(f"iptables-restore --test < {CANDIDATE}")


def render_rules(ssh_source="192.0.2.0/24", ssh_port=22):
    network = ipaddress.IPv4Network(ssh_source)
    if not 1 <= ssh_port <= 65535:
        raise ValueError("SSH port must be between 1 and 65535")
    lines = [
        "*filter", ":INPUT DROP [0:0]", ":FORWARD DROP [0:0]", ":OUTPUT ACCEPT [0:0]",
        "-A INPUT -i lo -j ACCEPT",
        "-A INPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
        "-A INPUT -m conntrack --ctstate INVALID -j DROP",
        "-A INPUT -p icmp -j ACCEPT",
        f"-A INPUT -s {network} -p tcp -m tcp --dport {ssh_port} -j ACCEPT",
    ]
    for port in (80, 443):
        lines.append(f"-A INPUT -p tcp -m tcp --dport {port} -j ACCEPT")
    lines.extend((
        "-A INPUT -s 198.51.100.5/32 -p tcp -m tcp --dport 9100 -j ACCEPT",
        '-A INPUT -m limit --limit 6/min --limit-burst 10 -j LOG --log-prefix "RMA DROP: " --log-level 6',
        "COMMIT", "",
    ))
    return "\n".join(lines)


def build_deploy(*, ssh_source="192.0.2.0/24", ssh_port=22, activate=False):
    content = render_rules(ssh_source, ssh_port)

    def deploy(host):
        yield op(files.directory, name="Protect the candidate directory", path=LAB_DIR,
                 user="root", group="root", mode="0700", sudo=True, when=is_ubuntu_or_redhat)
        yield op(files.install, name="Stage the candidate filter table", content=content,
                 dest=CANDIDATE, user="root", group="root", mode="0600",
                 sudo=True, when=is_ubuntu_or_redhat)
        if not is_ubuntu_or_redhat(host):
            return
        result = yield act(Shell, name="Validate without committing rules", command=VALIDATE, sudo=True)
        if result["exit_status"] != 0:
            raise RuntimeError(f"{host.name}: candidate validation failed: {result['stderr']}")
        if activate:
            yield op(iptables.restore, name="Replace the live IPv4 filter table",
                     path=CANDIDATE, wait=5, sudo=True, when=is_ubuntu_or_redhat)
    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--ssh-source", help="actual IPv4 management CIDR as seen by the target")
    cli.add_argument("--ssh-port", type=int, default=22)
    cli.add_argument("--activate", action="store_true", help="replace the entire IPv4 filter table")
    cli.add_argument("--confirm-firewall-replacement", action="store_true",
                     help="confirm console access, reviewed policy and external rollback")
    args = cli.parse_args(argv)
    if args.activate and not args.ssh_source:
        cli.error("--activate requires --ssh-source; documentation addresses are not management access")
    if args.apply and args.activate and not args.confirm_firewall_replacement:
        cli.error("--activate --apply requires --confirm-firewall-replacement")
    return await execute(load_inventory(args.inventory), build_deploy(
        ssh_source=args.ssh_source or "192.0.2.0/24", ssh_port=args.ssh_port,
        activate=args.activate,
    ), apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
