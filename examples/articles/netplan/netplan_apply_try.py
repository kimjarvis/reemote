# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Activate the configuration with ``netplan apply`` under a rollback window.

``netplan.apply`` is the module's one **stateless** operation: it reads no fact,
always reports a change and always yields its command, because "the running stack
already matches the disk" is not cheap to observe. That is why the namespace
splits writing from applying — ``config`` never applies by itself, and a deploy
expresses the sequencing by yielding ``apply`` as its own request after the
writes it should follow.

``use_try=True`` asks for ``netplan try --timeout <n>`` instead of ``netplan
apply``. netplan stages the configuration and reverts it unless the change is
confirmed before the window closes — by pressing Enter on the host, or by a
``SIGUSR1``/``SIGINT`` sent over a *second*, out-of-band channel. That is the
difference between a risky edit and a lost host: a mistake on the interface
carrying this SSH session heals itself after ``timeout`` seconds rather than
waiting for a console.

**This is the only example in the article that would change the live network, so
it previews by default and its ``--apply`` is meant for a machine you can reach
out of band.** The lab drop-ins name interfaces the host does not have, so even
an applied try re-renders nothing that is carrying the session.

Run it with::

    uv run python examples/articles/netplan/netplan_apply_try.py
    uv run python examples/articles/netplan/netplan_apply_try.py --direct
    uv run python examples/articles/netplan/netplan_apply_try.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import netplan, op

sys.path.insert(0, str(Path(__file__).resolve().parent))
from netplan_article_common import execute, is_ubuntu, load_inventory, parser

DEFAULT_TIMEOUT = 90


def build_deploy(use_try=True, timeout=DEFAULT_TIMEOUT):
    """Build the apply request: a rollback window by default, a direct apply on request."""
    if timeout <= 0:
        raise ValueError(f"netplan try timeout must be a positive integer, got {timeout}")

    def deploy(host):
        yield op(
            netplan.apply,
            name=(
                "Apply netplan with a rollback window"
                if use_try
                else "Apply netplan configuration"
            ),
            use_try=use_try,
            timeout=timeout,
            sudo=True,
            when=is_ubuntu,
        )

    return deploy


async def main(argv=None):
    cli = parser(__doc__)
    cli.add_argument(
        "--direct",
        action="store_true",
        help="run netplan apply instead of netplan try",
    )
    cli.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    args = cli.parse_args(argv)
    deploy = build_deploy(use_try=not args.direct, timeout=args.timeout)
    print(
        "Advisory: applying rewrites addresses, routes and name servers. "
        "Read the preview, and confirm the try window from a second channel."
    )
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
