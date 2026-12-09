# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install the Ubuntu and RedHat userspace tools without enabling a firewall service.

The deploy issues the same ``IPTABLES_PACKAGES`` tuple through ``apt.packages``
(guarded ``when=is_ubuntu``) and ``dnf.packages`` (guarded ``when=is_redhat``),
both ``sudo``, so each host is reached only by its own manager. It runs with
``needs_iptables=False`` and deliberately enables no firewall service, which
the other rows drive over the running tools.

Run it with::

    uv run python examples/articles/iptables/iptables_install.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import apt, dnf, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iptables_article_common import (
    IPTABLES_PACKAGES,
    execute,
    is_redhat,
    is_ubuntu,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(apt.packages, name="Install iptables and kernel inspection tools (apt)",
             packages=IPTABLES_PACKAGES, sudo=True, when=is_ubuntu)
    yield op(dnf.packages, name="Install iptables and kernel inspection tools (dnf)",
             packages=IPTABLES_PACKAGES, sudo=True, when=is_redhat)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    return await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply,
                         needs_iptables=False)


if __name__ == "__main__":
    asyncio.run(main())
