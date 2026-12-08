# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Write an ordered network tuning profile with ``sysctl.conf``.

The example owns ``/etc/sysctl.d/99-reemote-network.conf`` as a whole file from
one tuple of ``(key, value)`` pairs. ``sysctl.conf`` is the file-oriented
counterpart of ``setting``: it renders the entire content from the settings and
compares that text against ``SysctlFile``, so a changed write is one spool
transfer plus one elevated install, followed by a scoped ``sysctl -p``. An
unchanged file is reloaded only when a managed runtime value still differs,
which is how a reboot or a hand-edit is pulled back into line without ever
touching a key the file does not own.

The settings are a tuple, not a dict, because ``op()`` arguments must be
hashable, and their order is the order written to the file. A multi-word value
such as the local port range is written verbatim. The default ``reload`` applies
the profile on a changed write; every value here is safe on a host you are
logged into, and none of it changes routing or the address carrying the session.

Run it with::

    uv run python examples/articles/sysctl/sysctl_network_profile.py
    uv run python examples/articles/sysctl/sysctl_network_profile.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, sysctl

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sysctl_article_common import (
    NETWORK_DROPIN,
    execute,
    load_inventory,
    parser,
    privilege_kwargs,
)

NETWORK_PROFILE = (
    ("net.core.somaxconn", 65535),
    ("net.core.netdev_max_backlog", 65535),
    ("net.ipv4.tcp_fastopen", 3),
    ("net.ipv4.ip_local_port_range", "10240 65535"),
    ("net.ipv4.tcp_fin_timeout", 15),
    ("net.ipv4.tcp_window_scaling", 1),
    ("net.core.rmem_max", 16777216),
    ("net.core.wmem_max", 16777216),
)


def deploy(host):
    yield op(
        sysctl.conf,
        name="Apply the network tuning profile",
        settings=NETWORK_PROFILE,
        sysctl_file=NETWORK_DROPIN,
        **privilege_kwargs(host.family),
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
