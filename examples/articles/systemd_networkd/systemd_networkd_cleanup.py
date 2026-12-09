# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remove every unit the systemd_networkd article manages.

The deploy loops ``MANAGED_UNITS`` issuing one
``systemd_networkd.network_unit`` request per filename with ``present=False``,
each ``sudo`` and guarded ``when=is_ubuntu_or_redhat``. It removes only the
article's own unit files and runs through the shared preview-first ``execute``.

Run it with::

    uv run python examples/articles/systemd_networkd/systemd_networkd_cleanup.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, systemd_networkd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from systemd_networkd_article_common import (
    MANAGED_UNITS,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    for filename in MANAGED_UNITS:
        yield op(
            systemd_networkd.network_unit,
            name=f"Remove {filename}",
            filename=filename,
            present=False,
            sudo=True,
            when=is_ubuntu_or_redhat,
        )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
