# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install the Smallstep binaries and service account on the lab hosts.

Three operations, in dependency order: the family's package manager --
``apt.packages`` on Ubuntu, ``dnf.packages`` on RedHat -- makes the download
prerequisites present, ``step_ca.ensure_user`` reconciles the ``step`` system
group and user, and ``step_ca.install_binaries`` fetches the two pinned,
checksum-verified release archives. Rerunning against converged hosts yields
no changes: the package manager sees the packages installed, the account exists
with the ``nologin`` shell, and both binaries already report the pinned version.

Run it with::

    uv run python examples/articles/step_ca/step_ca_install.py
    uv run python examples/articles/step_ca/step_ca_install.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, step_ca

sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_ca_article_common import (
    CA_SHA256,
    CA_URL,
    CLI_SHA256,
    CLI_URL,
    STEP_VERSION,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    package_manager,
    parser,
)


def deploy(host):
    yield op(
        package_manager(host),
        name="Install download prerequisites",
        packages=("ca-certificates", "curl"),
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        step_ca.ensure_user,
        name="Create the step service account",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        step_ca.install_binaries,
        name="Install pinned Smallstep binaries",
        version=STEP_VERSION,
        cli_source_url=CLI_URL,
        cli_sha256=CLI_SHA256,
        ca_source_url=CA_URL,
        ca_sha256=CA_SHA256,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
