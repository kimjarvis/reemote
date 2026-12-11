# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Exchange public keys over SSH and configure a narrow hub-and-spoke tunnel.

First it gathers each host's ``wireguard.WireguardPublicKey`` and refuses
blank, non-32-byte or duplicate keys, then the deploy writes
``wireguard.configure_interface`` with a hub that peers to all spokes and
spokes that peer only to the hub with a keepalive. A ``checkpoint`` feeds
``changed_hosts`` so ``wireguard.manage_service`` restarts the interface only
where its configuration actually changed.

Run it with::

    uv run python examples/articles/crowdsec/crowdsec_tunnel.py
"""

import asyncio
import base64
import sys
from pathlib import Path

from reemote import Host, changed_hosts, checkpoint, gather_fact, op, wireguard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from crowdsec_article_common import (
    INTERFACE,
    NO_FLEET,
    eligible,
    execute,
    hub_entry,
    load_inventory,
    parser,
)


async def public_keys(inventory):
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        keys = await gather_fact(
            hosts, wireguard.WireguardPublicKey, INTERFACE, sudo=True
        )
        for name, key in keys.items():
            if not key or len(base64.b64decode(key, validate=True)) != 32:
                raise ValueError(
                    f"{name}: missing/invalid public key; apply the provisioner first"
                )
        if len(set(keys.values())) != len(keys):
            raise ValueError(
                "hosts share a WireGuard identity; investigate cloned private keys"
            )
        return keys
    finally:
        for host in hosts:
            await host.aclose()


def build_deploy(inventory, keys):
    hub = hub_entry(inventory)
    entries = {entry["host"]: entry for entry in inventory}

    def deploy(host):
        if not eligible(host) or host.name not in entries:
            return
        local = entries[host.name]
        is_hub = host.name == hub["host"]
        remotes = [entry for entry in inventory if entry != hub] if is_hub else [hub]
        peers = tuple(
            wireguard.WireguardPeerConfig(
                public_key=keys[entry["host"]],
                allowed_ips=(entry["wg_address"],),
                endpoint=None if is_hub else hub["wg_endpoint"],
                persistent_keepalive=None if is_hub else 25,
            )
            for entry in remotes
        )
        yield op(
            wireguard.configure_interface,
            name="Configure private management tunnel",
            interface=INTERFACE,
            address=local["wg_address"],
            listen_port=51820 if is_hub else None,
            peers=peers,
            sudo=True,
        )
        report = yield checkpoint("WireGuard configuration complete")
        yield op(
            wireguard.manage_service,
            name="Run private management tunnel",
            interface=INTERFACE,
            enabled=True,
            running=True,
            restarted=host.name
            in changed_hosts(report, ("Configure private management tunnel",)),
            sudo=True,
        )

    return deploy


async def main(argv=None):
    args = parser(__doc__).parse_args(argv)
    inventory = load_inventory(args.inventory)
    if not inventory:
        print(NO_FLEET)
        return
    keys = await public_keys(inventory)
    await execute(inventory, build_deploy(inventory, keys), apply_changes=args.apply)


if __name__ == "__main__":
    asyncio.run(main())
