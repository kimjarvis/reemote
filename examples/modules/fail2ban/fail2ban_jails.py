# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather the active fail2ban jail names from the real inventory.

The script reads ``inventory.json``, gathers ``Fail2banJails`` on every
host with ``sudo=True`` and prints JSON in inventory order. It is read-only;
install fail2ban and start its service first.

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
from fail2ban_example_common import gather_example

if __name__ == "__main__":
    asyncio.run(gather_example(Fail2banJails))
