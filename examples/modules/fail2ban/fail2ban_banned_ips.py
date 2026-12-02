# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather the IP addresses banned in the sshd fail2ban jail.

The script reads ``inventory.json``, gathers ``Fail2banBannedIps`` for the
``sshd`` jail with ``sudo=True`` and prints JSON in inventory order. It is
read-only; change the jail name to inspect another configured jail.

Run it with::

    uv run python examples/modules/fail2ban/fail2ban_banned_ips.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import Fail2banBannedIps

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from fail2ban_example_common import gather_example

if __name__ == "__main__":
    asyncio.run(gather_example(Fail2banBannedIps,
    jail="sshd",
))
