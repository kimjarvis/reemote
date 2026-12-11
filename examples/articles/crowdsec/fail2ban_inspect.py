# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Read active jails and their counters on real hosts; never change ban state.

After a ``fail2ban-client ping`` precheck -- which names the install step when
the daemon is unavailable -- it gathers ``fail2ban.Fail2banJails``
per host and then ``Fail2banJailStatus`` for each jail, printing the counters
as JSON. It is purely a fact reader -- no operation is deployed -- so it
reports ban state without altering it, and every host is closed in the
``finally``.

Run it with::

    uv run python examples/articles/crowdsec/fail2ban_inspect.py
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from reemote import Host, fail2ban, gather_fact

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from fail2ban_article_common import INSTALL_STEP, INVENTORY, checked_action


async def inspect_hosts():
    await checked_action("fail2ban-client ping", needs=INSTALL_STEP)
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        jails = await gather_fact(hosts, fail2ban.Fail2banJails, sudo=True)
        rows = []
        for host in hosts:
            details = {}
            for jail in jails[host.name]:
                status = await gather_fact(
                    [host], fail2ban.Fail2banJailStatus, jail, sudo=True
                )
                details[jail] = status[host.name]
            rows.append({"host": host.name, "jails": details})
        return rows
    finally:
        for host in hosts:
            await host.aclose()


async def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(json.dumps(await inspect_hosts(), indent=2))


if __name__ == "__main__":
    asyncio.run(main())
