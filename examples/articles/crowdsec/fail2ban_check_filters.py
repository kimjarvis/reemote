# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install isolated log fixtures and check both filters with real fail2ban-regex.

Run install and configure first. --apply writes only these fixture files; it
never feeds production logs or asks the daemon to ban an address.

Run it with::

    uv run python examples/articles/crowdsec/fail2ban_check_filters.py
"""

import asyncio
import re
import sys
from pathlib import Path

from reemote import files, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from fail2ban_article_common import (
    INVENTORY,
    argument_parser,
    checked_action,
    execute,
    is_ubuntu,
)
from fail2ban_configure import APP_FILTER_PATH, NGINX_FILTER_PATH

__all__ = ["INVENTORY", "deploy", "main", "verify"]
FIXTURE_DIR = "/var/lib/reemote-fail2ban-examples"
APP_LINES = (
    "2026-01-01 12:00:00 auth failed client=192.0.2.123 user=alice",
    "2026-01-01 12:00:01 auth failed client=2001:db8::123 user=bob",
    "2026-01-01 12:00:02 auth ok client=192.0.2.123 user=alice",
    "2026-01-01 12:00:03 message=auth failed client=192.0.2.124 user=alice",
)
NGINX_LINES = (
    '192.0.2.123 - - [01/Jan/2026:12:00:00 +0000] "GET /.env HTTP/1.1" 404 10 "-" "agent"',
    '192.0.2.124 - - [01/Jan/2026:12:00:01 +0000] "POST /wp-login.php HTTP/1.1" 403 10 "-" "agent"',
    '192.0.2.125 - - [01/Jan/2026:12:00:02 +0000] "GET /missing-page HTTP/1.1" 404 10 "-" "agent"',
    '192.0.2.126 - - [01/Jan/2026:12:00:03 +0000] "GET /.env HTTP/1.1" 200 10 "-" "agent"',
)


def deploy(host):
    for filename, lines in (("app.log", APP_LINES), ("nginx.log", NGINX_LINES)):
        yield op(
            files.install,
            name=f"Install isolated {filename} fixture",
            content="\n".join(lines) + "\n",
            dest=f"{FIXTURE_DIR}/{filename}",
            user="root",
            group="root",
            mode="0644",
            sudo=True,
            when=is_ubuntu,
        )


async def verify():
    for filename, filter_path in (
        ("app.log", APP_FILTER_PATH),
        ("nginx.log", NGINX_FILTER_PATH),
    ):
        results = await checked_action(
            f"fail2ban-regex {FIXTURE_DIR}/{filename} {filter_path}"
        )
        for name, result in results.items():
            if not re.search(
                r"Lines:\s+4 lines, 0 ignored, 2 matched, 2 missed", result["stdout"]
            ):
                raise RuntimeError(
                    f"{name}: unexpected filter results: {result['stdout']}"
                )
            print(name, filename, "2 failures matched; 2 non-failures rejected")


async def main():
    args = argument_parser(__doc__).parse_args()
    report = await execute(deploy, apply_changes=args.apply)
    if report is not None:
        await verify()


if __name__ == "__main__":
    asyncio.run(main())
