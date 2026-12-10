# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Add/remove one short-lived documentation-address ban on the shared LAPI.

A single ``crowdsec.decision`` request on the hub manages the TEST-NET address
``192.0.2.123`` for two minutes with a reason string, ``present=True`` by
default and ``present=False`` under ``--remove``. It is the smallest
demonstration of the decision operation and only ever touches the documentation
address, never a real client.

Run it with::

    uv run python examples/articles/crowdsec/crowdsec_decisions.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import crowdsec, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from crowdsec_article_common import (
    NO_FLEET,
    eligible,
    execute,
    hub_entry,
    load_inventory,
    parser,
)

TEST_IP = "192.0.2.123"


def build_deploy(hub, present):
    def deploy(host):
        if eligible(host) and host.name == hub["host"]:
            yield op(
                crowdsec.decision,
                name="Manage article test decision",
                ip=TEST_IP,
                duration="2m",
                reason="reemote-article-test",
                present=present,
                sudo=True,
            )

    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument("--remove", action="store_true")
    args = cli.parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print(NO_FLEET)
        return
    hub = hub_entry(inventory)
    await execute([hub], build_deploy(hub, not args.remove), apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
