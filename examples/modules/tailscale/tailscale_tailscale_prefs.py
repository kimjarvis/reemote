# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Gather normalized Tailscale node preferences from the real inventory.

The script reads ``inventory.json``, gathers ``TailscalePrefs`` on every host,
and prints JSON in inventory order. The read uses ``tailscale debug prefs
--json`` and changes nothing.

The demo hosts may ship no Tailscale, so the harness first awaits
``provision_tailscale`` from the sibling ``provision_tailscale.py``, which
installs the client for each host's family and starts the daemon, before
gathering -- the fact command itself then runs unprivileged as the inventory
user.

Run it with::

    uv run python examples/modules/tailscale/tailscale_tailscale_prefs.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import TailscalePrefs

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_tailscale import provision_tailscale
from tailscale_example_common import gather_example

if __name__ == "__main__":
    asyncio.run(gather_example(TailscalePrefs, provision=provision_tailscale))
