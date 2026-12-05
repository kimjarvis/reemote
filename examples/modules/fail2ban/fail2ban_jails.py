# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather the active fail2ban jail names from the real inventory.

The script reads ``inventory.json``, gathers ``Fail2banJails`` with
``sudo=True`` and prints JSON in inventory order. It is read-only.

``Fail2banJails`` parses the ``Jail list:`` row of ``fail2ban-client status``, so
the tool has to be installed and its server running for the read to answer
anything at all -- which is why ``main`` awaits ``provision_fail2ban`` from the
sibling ``provision_fail2ban.py`` before gathering. That helper also enables the
``sshd`` jail, so this example reports a non-empty list. Because ``gather_fact``
takes no ``when`` parameter, the family guard the helper installs for
(``Ubuntu`` and ``RedHat``) is applied by filtering the host list, so an Alpine
host is never connected.

Run it with::

    uv run python examples/modules/fail2ban/fail2ban_jails.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import Fail2banJails

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from fail2ban_example_common import gather_example, load_inventory
from provision_fail2ban import provision_fail2ban


async def main() -> None:
    """Provision fail2ban, then read its jail list."""
    inventory = load_inventory()
    await gather_example(inventory, Fail2banJails, provision=provision_fail2ban)


if __name__ == "__main__":
    asyncio.run(main())
