# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Bind the native CrowdSec LAPI to the hub's WireGuard address, then validate."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from crowdsec_article_common import (
    NO_FLEET,
    detection_config,
    execute,
    hub_entry,
    load_inventory,
    parser,
)


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print(NO_FLEET)
        return
    hub = hub_entry(inventory)

    def deploy(host):
        yield from detection_config(host, hub)

    await execute([hub], deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
