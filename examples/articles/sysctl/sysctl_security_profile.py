# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Harden the kernel with one whole-file drop-in from ``sysctl_d.file``.

The example owns ``/etc/sysctl.d/99-reemote-security.conf`` through the
`sysctl_d` namespace's file-oriented operation: the settings tuple is the file.
``sysctl_d.file`` parses the existing drop-in and compares *assignments*, so a
changed comment or a reordered line never provokes a rewrite, and the rendered
content is deterministic — a ``# Managed by reemote`` header followed by the
settings sorted by key. A changed write spools the text to ``/tmp``, installs it
``0644`` in one elevated step, and follows it with a scoped ``sysctl -p`` of
exactly this file.

Anti-spoofing and ICMP-hardening parameters are safe to set on a host you are
logged into: none of them changes routing, disables a protocol, or touches the
address carrying the session. Writing under ``/etc`` and reloading need root, so
the request elevates -- ``sudo`` on the apt/dnf families, ``doas`` on Alpine,
chosen from the host's family.

Run it with::

    uv run python examples/articles/sysctl/sysctl_security_profile.py
    uv run python examples/articles/sysctl/sysctl_security_profile.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, sysctl_d

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sysctl_article_common import (
    SECURITY_DROPIN,
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)

# (key, value) pairs for the hardening drop-in; ``sysctl_d.file`` sorts them and
# renders one ``key = value`` line each.
HARDENING = (
    ("net.ipv4.conf.all.log_martians", 1),
    ("net.ipv4.conf.all.accept_source_route", 0),
    ("net.ipv4.conf.default.accept_source_route", 0),
    ("net.ipv4.conf.all.rp_filter", 1),
    ("net.ipv4.conf.default.rp_filter", 1),
    ("net.ipv4.conf.all.accept_redirects", 0),
    ("net.ipv4.conf.default.accept_redirects", 0),
    ("net.ipv4.conf.all.send_redirects", 0),
    ("net.ipv4.conf.default.send_redirects", 0),
    ("net.ipv4.icmp_echo_ignore_broadcasts", 1),
    ("net.ipv4.tcp_syncookies", 1),
    ("kernel.dmesg_restrict", 1),
    ("kernel.kptr_restrict", 2),
)


def deploy(host):
    yield op(
        sysctl_d.file,
        name="Apply the security hardening drop-in",
        path=SECURITY_DROPIN,
        settings=HARDENING,
        **privilege_kwargs(host.family),
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
