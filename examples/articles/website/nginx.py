# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install nginx on the real Ubuntu hosts and reload only changed hosts."""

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
        print(format_log(reload_report))
    else:
        print("nginx unchanged; no reload needed")


if __name__ == "__main__":
    asyncio.run(main())
