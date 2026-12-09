# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Bring up a raw WireGuard interface with wg-quick, keys and a peer.

This is the hands-on counterpart to the managed tailnet: the ``wireguard``
module drives the same ``wg``/``wg-quick`` tooling Tailscale builds on, so the
pieces below are what a Tailscale node is doing underneath. Four operations
sequence the whole tunnel.

``wireguard.install_wireguard`` makes the userspace tools present, choosing the
package manager on the target. ``wireguard.ensure_keypair`` writes the interface's
private key once, at ``/etc/wireguard/wg0.key`` with mode ``0600``, and never
replaces a key that already exists. ``wireguard.configure_interface`` owns
``wg0.conf``: it renders the interface address and each ``WireguardPeerConfig``
into a secret-free template, uploads that, and lets an elevated install read the
target's own private key and publish the finished file — so no key material ever
crosses to the controller or lands in a plan. ``wireguard.manage_service`` starts
``wg-quick@wg0`` and enables it at boot.

The addresses and peer key are documentation values from the reserved ranges;
replace ``Endpoint`` with a reachable peer. On a second run every operation
compares its fact and sends nothing, because the tools, the key, the configuration
and the unit all already match.

Run it with::

    uv run python examples/articles/tailscale/wireguard_tunnel.py
    uv run python examples/articles/tailscale/wireguard_tunnel.py --apply
"""

import asyncio
import sys
from pathlib import Path

from reemote import op, wireguard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tailscale_article_common import (
    WG_INTERFACE,
    WG_KEY_DIR,
    execute,
    is_ubuntu_or_redhat,
    load_inventory,
    parser,
)

# The tunnel's own addressing and its single peer. The public key, endpoint and
# allowed IPs are documentation values; the interface address is a /24 from the
# private range the tunnel routes over.
WG_ADDRESS = "10.8.0.1/24"
WG_LISTEN_PORT = 51820
WG_PEERS = (
    wireguard.WireguardPeerConfig(
        public_key="aK0B0k2Zl9t0m4exampleQ7rS5n1Yd3Xg8Pc6Vb0Lm2k=",
        allowed_ips=("10.8.0.2/32",),
        endpoint="203.0.113.5:51820",
        persistent_keepalive=25,
    ),
)


def deploy(host):
    yield op(
        wireguard.install_wireguard,
        name="Install the WireGuard tools",
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        wireguard.ensure_keypair,
        name="Create the wg0 keypair",
        interface=WG_INTERFACE,
        key_dir=WG_KEY_DIR,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        wireguard.configure_interface,
        name="Configure the wg0 interface",
        interface=WG_INTERFACE,
        address=WG_ADDRESS,
        listen_port=WG_LISTEN_PORT,
        peers=WG_PEERS,
        key_dir=WG_KEY_DIR,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        wireguard.manage_service,
        name="Start and enable wg-quick@wg0",
        interface=WG_INTERFACE,
        enabled=True,
        running=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    await execute(load_inventory(args.inventory), deploy, apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
