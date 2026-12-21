# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Publish a static website on the real Ubuntu and RedHat inventory hosts.

It runs ``website.home_deploy`` -- the nginx base followed by the rendered
landing-page site -- then reloads nginx only for the hosts ``nginx_changed``
froze as changed, otherwise reporting nginx unchanged. Everything previews over
SSH and applies only under ``--apply``.

Run it with::

    uv run python examples/articles/website/static_site.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import format_log, run

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from website import home_deploy, nginx_changed, reload_nginx
from website_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "main"]


async def main() -> None:
    report = await execute(home_deploy, apply_changes=parse_apply_flag(__doc__))
    if report is None:
        return
    changed = nginx_changed(report)
    if changed:
        _, reload_report, _ = await run(
            INVENTORY, lambda host: reload_nginx(host, changed)
        )
        assert reload_report is not None
        print(format_log(reload_report, show_commands=True))
    else:
        print("nginx unchanged; no reload needed")


if __name__ == "__main__":
    asyncio.run(main())
