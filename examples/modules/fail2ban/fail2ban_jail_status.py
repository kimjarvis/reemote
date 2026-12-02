# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather fail2ban failure and ban counters for the sshd jail.

The script reads ``inventory.json``, gathers ``Fail2banJailStatus`` for the
``sshd`` jail with ``sudo=True`` and prints JSON in inventory order. It is
read-only; change the jail name to inspect another configured jail.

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
from fail2ban_example_common import gather_example

if __name__ == "__main__":
    asyncio.run(gather_example(Fail2banJailStatus,
    jail="sshd",
))
