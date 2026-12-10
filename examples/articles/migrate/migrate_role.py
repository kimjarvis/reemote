# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Step 7: run the migrated Apache role already shipped by Reemote.

Instead of hand-written ops, ``build_deploy`` calls ``resolve_vars(ApacheVars,
"apache", inventory, overrides=OVERRIDES)`` -- validating the listen port,
default-vhost removal and vhost overrides before any host is contacted -- and
returns the shipped ``apache`` role's deploy, run through
``execute_waves_factory``. It is the endpoint of the migration: the role
replaces the translated steps.

Run it with::

    uv run python examples/articles/migrate/migrate_role.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import resolve_vars
from reemote.roles import ApacheVars, apache

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from migrate_article_common import execute_waves_factory, parse_apply_flag

__all__ = ["build_deploy", "main"]

OVERRIDES = {
    "listen_port": 8080,
    "remove_default_vhost": True,
    "vhosts": (
        {
            "servername": "migrate.example.test",
            "documentroot": "/var/www/migrate-example",
        },
    ),
}


def build_deploy(inventory: list[dict]):
    """Validate inventory values before any host is contacted."""
    vars_set = resolve_vars(ApacheVars, "apache", inventory, overrides=OVERRIDES)
    return apache(vars_set)


async def main() -> None:
    await execute_waves_factory(
        build_deploy, apply_changes=parse_apply_flag(__doc__)
    )


if __name__ == "__main__":
    asyncio.run(main())
