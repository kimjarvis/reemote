# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Turn a node into a subnet router that advertises a route to the tailnet.

A subnet router does two independent jobs, and the module keeps them separate.
``tailscale.configure_node`` reconciles the node's advertised routes with a
single ``tailscale set``, comparing each requested preference against
``TailscalePrefs`` first so a router already advertising the route is left
untouched. ``tailscale.configure_ip_forwarding`` then makes sure the Linux kernel
will actually forward the traffic, reconciling the running ``sysctl`` values only.

Persisting forwarding across a reboot is the ``sysctl`` module's job, composed
in the deploy as two ``sysctl.setting`` requests writing
``/etc/sysctl.d/99-tailscale.conf``; it is left out here so the example changes
only runtime state it can safely converge, exactly as the router needs when the
host already carries the drop-in.

The node must already be authenticated — ``configure_node`` refuses to run when
the backend state is not ``Running``, and ``tailscale_connect.py`` gets it there.
The client itself is provisioned: this row passes ``provision=True``, so the
harness installs the package and starts ``tailscaled`` ahead of the preview rather
than assuming a binary that the tailscale examples' own teardown removed. Routes
such as ``192.0.2.0/24`` are documentation examples from the reserved example
range; replace them with the subnet your tailnet manages, and enable it in the
admin console before the routes carry traffic.

Run it with::

    uv run python examples/articles/tailscale/tailscale_subnet_router.py
    uv run python examples/articles/tailscale/tailscale_subnet_router.py --apply
"""

import asyncio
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

# The subnet this node advertises to the rest of the tailnet.
ADVERTISED_ROUTES = ("192.0.2.0/24",)


def deploy(host):
    yield op(
        tailscale.configure_node,
        name="Advertise the subnet route",
        advertise_routes=ADVERTISED_ROUTES,
        accept_routes=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        tailscale.configure_ip_forwarding,
        name="Enable kernel forwarding",
        advertise_routes=ADVERTISED_ROUTES,
        ipv6=True,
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
