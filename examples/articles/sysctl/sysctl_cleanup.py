# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove every persistent setting the sysctl article manages.

Teardown mirrors the two write families. The single legacy assignment is dropped
with ``sysctl.setting(present=False)``, which removes only the ``vm.swappiness``
line from ``/etc/sysctl.conf`` and leaves the file's other content (and the
running kernel value) untouched — a loaded parameter cannot be unset. The whole
drop-in files are removed with the file operations' own ``present=False`` mode:
``sysctl.conf`` uninstalls the network profile it wrote, and ``sysctl_d.file``
uninstalls the three it owns. All three reload with ``apply=False`` / removal
mode, because reloading a file that no longer exists would re-apply unrelated
configuration; the removals only change persistence, never the live kernel.

Every request is idempotent: once a line or file is gone the operation reads the
current state, sees nothing to remove, and issues no command — so a second run of
this script is a clean no-op, which is the convergence check the article runs.

Run it with::

    uv run python examples/articles/sysctl/sysctl_cleanup.py
    uv run python examples/articles/sysctl/sysctl_cleanup.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, sysctl, sysctl_d

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sysctl_article_common import (
    LEGACY_CONF,
    SWAPPINESS_KEY,
    execute,
    is_ubuntu,
    load_inventory,
    parser,
)

SYSCTL_D_DROPINS = (
    "/etc/sysctl.d/99-reemote-security.conf",
    "/etc/sysctl.d/99-reemote-fs.conf",
    "/etc/sysctl.d/99-reemote-io.conf",
)


def deploy(host):
    # Drop the one keyed line, leaving /etc/sysctl.conf and its comments in place.
    yield op(
        sysctl.setting,
        name=f"Remove {SWAPPINESS_KEY} from the legacy config",
        key=SWAPPINESS_KEY,
        value=0,
        present=False,
        sysctl_file=LEGACY_CONF,
        reload=False,
        sudo=True,
        when=is_ubuntu,
    )
    # Uninstall the whole-file drop-ins this article wrote.
    yield op(
        sysctl.conf,
        name="Remove the network tuning drop-in",
        settings=(),
        sysctl_file="/etc/sysctl.d/99-reemote-network.conf",
        present=False,
        sudo=True,
        when=is_ubuntu,
    )
    for path in SYSCTL_D_DROPINS:
        yield op(
            sysctl_d.file,
            name=f"Remove {path.rsplit('/', 1)[-1]}",
            path=path,
            settings=(),
            present=False,
            apply=False,
            sudo=True,
            when=is_ubuntu,
        )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
