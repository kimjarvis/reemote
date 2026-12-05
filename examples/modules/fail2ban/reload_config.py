# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reload the sshd fail2ban jail configuration.

The script dry-runs and then applies one stateless ``reload_config``
request with ``jail="sshd"``. Omit ``jail`` to reload every jail.

A reload needs a server that is running and a jail worth reloading, so ``main``
first awaits ``provision_fail2ban`` from the sibling ``provision_fail2ban.py``:
that helper installs fail2ban with the family's package manager, installs the
``jail.d`` fragment that enables ``sshd``, and starts and enables the service --
reloading once itself, only where it wrote that file. This example is the other
half of the story: the unconditional reload an operator sends after editing a
filter or a jail by hand. Apply configuration changes with the files module
first. Its request carries ``when=is_ubuntu_or_redhat``, the two families the
helper installs for.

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
from fail2ban_example_common import is_ubuntu_or_redhat, load_inventory, run_example
from provision_fail2ban import provision_fail2ban


def deploy(host: Host) -> Generator[OperationRequest]:
    """Describe the fail2ban runtime changes for one host."""
    yield op(
        fail2ban.reload_config,
        name="Reload sshd jail",
        jail="sshd",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main() -> None:
    """Provision fail2ban, then reload the ``sshd`` jail."""
    inventory = load_inventory()
    await run_example(inventory, deploy, provision=provision_fail2ban)


if __name__ == "__main__":
    asyncio.run(main())
