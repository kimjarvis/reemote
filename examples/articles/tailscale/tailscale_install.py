# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install the Tailscale package and start its daemon on Ubuntu and RedHat hosts.

Installing a daemon is ordinary package and service work, so it is composed
from the modules that already own those jobs rather than a dedicated installer.
The family's own package manager -- ``apt.packages`` on Ubuntu, ``dnf.packages``
on RedHat -- installs the ``tailscale`` package and the ``systemd`` module
brings up its ``tailscaled`` unit and enables it at boot. This example keeps the
two requests that carry the state the article's later examples depend on: the
installed package and a running, enabled daemon.

When the host's default sources do not carry ``tailscale``, add the vendor
signing key and repository ahead of the package; on Ubuntu the composition is two
extra ``apt.key``/``apt.repo`` requests before the package, and on RedHat the
``dnf`` module's ``dnf.repo`` takes the vendor repository. Both are shown here
rather than run because a repository fetch touches the network the offline test
suite must avoid::

    yield op(apt.key, name="Add the Tailscale signing key", src=KEY_URL, sudo=True)
    yield op(
        apt.repo,
        name="Add the Tailscale APT repository",
        src="deb https://pkgs.tailscale.com/stable/ubuntu noble main",
        filename="tailscale-stable",
        sudo=True,
    )

Everything else is what the two requests below already do: install the package
if it is absent, then make sure the daemon is running and starts at boot. Running
the script again sends nothing, because both facts report the wanted state.

Run it with::

    uv run python examples/articles/tailscale/tailscale_install.py
    uv run python examples/articles/tailscale/tailscale_install.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, systemd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tailscale_article_common import (
    TAILSCALE_PACKAGE,
    TAILSCALED_UNIT,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    package_manager,
    parser,
)


def deploy(host):
    yield op(
        package_manager(host),
        name="Install the Tailscale package",
        packages=(TAILSCALE_PACKAGE,),
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        systemd.service,
        name="Run the Tailscale daemon",
        service=TAILSCALED_UNIT,
        running=True,
        enabled=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
