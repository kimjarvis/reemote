# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Join a tailnet: authenticate a node and bring its connection up.

Two operations do the whole job. ``tailscale.ensure_authenticated`` reads
the node status and, only when the daemon is not already running, transfers the
auth key to a private temporary file, runs ``tailscale up --authkey=file:...``
and removes the spool. The key never appears in a plan, a log or a rendered
command. ``tailscale.ensure_connection_state``
then reconciles the connected state on its own, so a node that is installed and
authenticated but sitting ``tailscale down`` is brought back with a single
``tailscale up``.

Read the auth key from the controller environment so it stays out of the deploy
source::

    export TAILSCALE_AUTH_KEY=tskey-auth-...

Re-running the script on a connected node sends nothing: the first operation is a
no-op once the backend state is ``Running``, and the second agrees the node is
already connected. The node also needs Tailscale installed and ``tailscaled``
running, so this row passes ``provision=True`` instead of assuming the package is
ambient: the harness applies the tailscale provisioner ahead of the preview,
because the preview's own status read is a ``tailscale status --json`` that exits
127 on a host with no client.

Run it with::

    uv run python examples/articles/tailscale/tailscale_connect.py
    TAILSCALE_AUTH_KEY=tskey-auth-... uv run python examples/articles/tailscale/tailscale_connect.py --apply
"""

import asyncio
import os
import sys
from pathlib import Path

from reemote import op, tailscale

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tailscale_article_common import (
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)


def deploy(host):
    yield op(
        tailscale.ensure_authenticated,
        name="Authenticate the Tailscale node",
        auth_key=os.environ.get("TAILSCALE_AUTH_KEY"),
        hostname=host.name,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        tailscale.ensure_connection_state,
        name="Connect the Tailscale node",
        present=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(
        load_inventory(args.inventory),
        deploy,
        apply_changes=args.apply,
        provision=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
