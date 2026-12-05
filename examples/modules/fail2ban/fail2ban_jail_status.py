# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather fail2ban failure and ban counters for the sshd jail.

The script reads ``inventory.json``, gathers ``Fail2banJailStatus`` for the
``sshd`` jail with ``sudo=True`` and prints JSON in inventory order. It is
read-only; change the jail name to inspect another configured jail.

``Fail2banJailStatus(jail="sshd")`` reads ``fail2ban-client status sshd``, whose
four counters only exist once that jail is running. ``main`` therefore awaits
``provision_fail2ban`` from the sibling ``provision_fail2ban.py`` first: it
installs fail2ban with the family's package manager, enables ``sshd``, and starts
and enables the service. Missing output fields read as zero or an empty list, so
a jail with no failures yet prints a row of zeroes. Because ``gather_fact`` takes
no ``when`` parameter, the two families that helper serves (``Ubuntu`` and
``RedHat``) are selected by filtering the host list, so an Alpine host is never
connected.

Run it with::

    uv run python examples/modules/fail2ban/fail2ban_jail_status.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import Fail2banJailStatus

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from fail2ban_example_common import gather_example, load_inventory
from provision_fail2ban import provision_fail2ban


async def main() -> None:
    """Provision fail2ban, then read the ``sshd`` jail's counters."""
    inventory = load_inventory()
    await gather_example(
        inventory, Fail2banJailStatus, jail="sshd", provision=provision_fail2ban
    )


if __name__ == "__main__":
    asyncio.run(main())
