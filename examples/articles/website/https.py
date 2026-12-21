# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deploy the selected website with optional HTTPS on Ubuntu and RedHat hosts.

It accepts a ``--domain`` and, when any inventory entry is an app site,
requires an explicit Flask secret before contacting a host, then runs
``https_deploy``, which renders nginx with TLS only when HTTPS is opted in.
After applying, it reloads nginx and restarts the app only for the hosts whose
respective requests changed, and previews without ``--apply``.

Run it with::

    uv run python examples/articles/website/https.py
"""

import argparse
import asyncio
import sys
from pathlib import Path

from reemote import format_log, run

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from website import (
    app_changed,
    https_deploy,
    nginx_changed,
    reload_nginx,
    require_secret,
    restart_app,
)
from website_article_common import INVENTORY, execute

__all__ = ["INVENTORY", "main", "parse_args"]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Require ``--apply`` and accept an explicit domain for HTTPS."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply", action="store_true", help="apply the previewed changes"
    )
    parser.add_argument("--domain", help="real DNS name pointing at the selected hosts")
    return parser.parse_args(argv)


async def main() -> None:
    args = parse_args()
    if any(
        entry.get("app_domain") or entry.get("site_kind") == "app"
        for entry in INVENTORY
    ):
        secret = require_secret()
        deploy = lambda host: https_deploy(host, domain=args.domain, secret=secret)
    else:
        deploy = lambda host: https_deploy(host, domain=args.domain)
    report = await execute(deploy, apply_changes=args.apply)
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


if __name__ == "__main__":
    asyncio.run(main())
