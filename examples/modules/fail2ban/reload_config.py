# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reload the sshd fail2ban jail configuration.

The script dry-runs and then applies one stateless ``reload_config``
request with ``jail="sshd"``. Reload runs every time; omit ``jail`` to reload
all jails. Apply configuration changes with the files module first.

Run it with::

    uv run python examples/modules/fail2ban/reload_config.py
"""

import asyncio
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import Host, OperationRequest, fail2ban, op

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from fail2ban_example_common import run_example


def deploy(host: Host) -> Generator[OperationRequest]:
    """Describe the fail2ban runtime changes for one host."""
    yield op(
        fail2ban.reload_config,
        name="Reload sshd jail",
        jail="sshd",
        sudo=True,
    )


if __name__ == "__main__":
    asyncio.run(run_example(deploy))
