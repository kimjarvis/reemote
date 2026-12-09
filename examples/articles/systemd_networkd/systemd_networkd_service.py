# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Keep the networkd daemon itself running and enabled with ``systemd.service``.

A playbook that manages ``.network`` units starts by making sure the daemon
that reads them is actually up, and stops whichever competing manager the
distribution shipped. Reemote deliberately does not wrap that work inside
``systemd_networkd``: ``systemd-networkd.service`` is an ordinary systemd unit,
so the ``systemd`` module already owns it, and re-wrapping
``enabled``/``running`` under a second name would only hide that.

The example asks for two things:

* ``systemd-networkd.service`` running and enabled at boot — the daemon that
  reads ``/etc/systemd/network`` and answers ``networkctl``;
* ``systemd-networkd-wait-online.service`` enabled only
  (``running=None``): it is a oneshot boot waiter, so it is never "running"
  the way a daemon is, and managing its boot membership is the whole job.

Both requests are idempotent reads of ``SystemdServiceState`` /
``SystemdServiceEnabled``: on a converged host each reports ``no change`` and
sends nothing.

**The example never touches NetworkManager.** A host that renders its
networking with NetworkManager is not a host to hand over to networkd from an
SSH session — stopping the current manager can re-address the interface
carrying the session. The lab hosts here already run networkd (Ubuntu server
renders with netplan's networkd backend), so this script only proves the
daemon is up before the unit-file examples run.

Run it with::

    uv run python examples/articles/systemd_networkd/systemd_networkd_service.py
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, systemd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from systemd_networkd_article_common import (
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(
        systemd.service,
        name="Run systemd-networkd",
        service="systemd-networkd",
        running=True,
        enabled=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        systemd.service,
        name="Enable the boot wait-online unit",
        service="systemd-networkd-wait-online",
        running=None,
        enabled=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
