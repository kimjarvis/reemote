# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deploy a Flask application behind nginx on the Ubuntu and RedHat hosts.

Guarded by an empty-inventory no-op and a required Flask secret, it runs
``website.app_deploy`` -- the nginx base plus the gunicorn unit, socket, config
and proxy site, with the socket group granted to the family's own nginx account
and the socket path labelled for SELinux on RedHat -- then reloads nginx and
restarts the app only for the hosts the report froze as changed via
``nginx_changed`` and ``app_changed``.

Run it with::

    uv run python examples/articles/website/web_app.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import format_log, run

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from website import (
    app_changed,
    app_deploy,
    nginx_changed,
    reload_nginx,
    require_secret,
    restart_app,
)
from website_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "main"]


async def main() -> None:
    if not INVENTORY:
        print("No Ubuntu or RedHat hosts in the inventory; nothing to do.")
        return
    secret = require_secret()
    deploy = lambda host: app_deploy(host, secret=secret)
    report = await execute(deploy, apply_changes=parse_apply_flag(__doc__))
    if report is None:
        return

    changed_nginx = nginx_changed(report)
    if changed_nginx:
        _, reload_report, _ = await run(
            INVENTORY, lambda host: reload_nginx(host, changed_nginx)
        )
        assert reload_report is not None
        print(format_log(reload_report, show_commands=True))

    changed_app = app_changed(report)
    if changed_app:
        _, restart_report, _ = await run(
            INVENTORY, lambda host: restart_app(host, changed_app)
        )
        assert restart_report is not None
        print(format_log(restart_report, show_commands=True))
    else:
        print("Application unchanged; no restart needed")


if __name__ == "__main__":
    asyncio.run(main())
