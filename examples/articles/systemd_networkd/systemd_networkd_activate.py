# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Drive the daemon directly: ``link_state``, ``reload`` and lease renewal.

The write example chains its own reload, so this script is about the three
verbs that stand alone — and about the module's deliberate split between
*converging* and *stateless* operations:

* ``link_state`` reconciles the kernel ``IFF_UP`` flag with ``networkctl
  up``/``down``. It reads ``NetworkdLinks`` and reports a change only when the
  flag differs, so a converged host sends nothing. An interface absent from
  the table raises ``OperationError`` rather than guessing.
* ``reload`` re-reads every ``.network``/``.netdev`` and reconfigures matching
  links. It is **stateless** like ``apt.update``: there is no fact that records
  "these links already have these files", so every pass reports a change and
  runs the command. Convergence belongs to ``network_unit``; run this
  deliberately, after units were staged by something else.
* ``reconfigure_links(renew=True)`` asks for a fresh DHCP lease (``networkctl
  renew``), the remediation step with no file behind it at all. Without
  ``renew`` it runs ``networkctl reconfigure`` — re-apply the already-loaded
  units to the named links, *without* re-reading the files, the distinction
  ``reload`` exists to draw.

**This example commands the running daemon, not just its files, so it
previews by default and its ``--apply`` is meant for a machine you can reach
out of band.** The default interface is ``lo``, which is always up — the
converged answer for it is "send nothing". ``link_state`` also takes a link
down (``up=False``); doing that to the interface carrying your SSH session
drops the connection.

Every request here speaks ``networkctl``, and a default Enterprise Linux install
ships no such command: the row asks the harness to ``probe`` for the CLI and adds
``has_networkctl`` to each ``when`` guard. Both happen ahead of the preview, which is
the phase whose ``NetworkdLinks`` read would otherwise exit 127, so a host without the
command is named (``== Skipped (no networkctl): ... ==``) and its requests plan as
skipped rather than failing the batch. The unit files stay readable there —
``systemd_networkd_inspect.py`` still lists them.

Run it with::

    uv run python examples/articles/systemd_networkd/systemd_networkd_activate.py
    uv run python examples/articles/systemd_networkd/systemd_networkd_activate.py --apply
    uv run python examples/articles/systemd_networkd/systemd_networkd_activate.py --renew --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, systemd_networkd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from systemd_networkd_article_common import (
    execute,
    has_networkctl,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)

DEFAULT_INTERFACE = "lo"


def build_deploy(interface=DEFAULT_INTERFACE, renew=False):
    """Build the remediation requests for one named interface."""
    if not interface:
        raise ValueError("an interface name is required")

    def deploy(host):
        yield op(
            systemd_networkd.link_state,
            name=f"Keep {interface} up",
            interface=interface,
            sudo=True,
            when=(is_ubuntu_or_redhat, has_networkctl),
        )
        if renew:
            yield op(
                systemd_networkd.reconfigure_links,
                name=f"Renew {interface}'s lease",
                interfaces=(interface,),
                renew=True,
                sudo=True,
                when=(is_ubuntu_or_redhat, has_networkctl),
            )
        else:
            yield op(
                systemd_networkd.reload,
                name="Re-read networkd unit files",
                sudo=True,
                when=(is_ubuntu_or_redhat, has_networkctl),
            )

    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument(
        "--interface",
        default=DEFAULT_INTERFACE,
        help="interface the link-state and renew requests name",
    )
    cli.add_argument(
        "--renew",
        action="store_true",
        help="renew the interface's DHCP lease instead of reloading units",
    )
    args = cli.parse_args(argv)
    print(
        "Advisory: reload reconfigures every matching link, and renew asks the "
        "server for a new lease. Read the preview first; keep this off the "
        "interface carrying the session."
    )
    deploy = build_deploy(interface=args.interface, renew=args.renew)
    await execute(
        load_inventory(args.inventory),
        deploy,
        apply_changes=args.apply,
        probe=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
