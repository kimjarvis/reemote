# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install nginx on the real Ubuntu and RedHat hosts and reload changed hosts.

It runs ``website.nginx_base`` -- the package install (an apt index refresh and
``apt.packages`` on Ubuntu, ``dnf.packages`` on RedHat), removing the default-site
symlink on the family that ships one, then starting the service -- and only for
hosts the report froze as changed via ``nginx_changed`` issues a second ``run``
that reloads nginx through ``reload_nginx``; otherwise it prints that nginx is
unchanged.

Run it with::

    uv run python examples/articles/website/nginx.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import format_log, run

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from website import nginx_base, nginx_changed, reload_nginx
from website_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "main"]


async def main() -> None:
    report = await execute(nginx_base, apply_changes=parse_apply_flag(__doc__))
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
