# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Bind the native CrowdSec LAPI to the hub's WireGuard address, then validate.

The whole deploy is the shared ``detection_config`` helper run against the hub
entry only: it points the hub client at the private LAPI, owns the acquisition
directory and SSH journal source, installs the linux and sshd collections,
orders CrowdSec after the tunnel, then a ``checkpoint`` gates the ``crowdsec
-t`` validation and the ``systemd.service`` restart before a final ``cscli lapi
status`` check.

Run it with::

    uv run python examples/articles/crowdsec/crowdsec_hub.py
"""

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
