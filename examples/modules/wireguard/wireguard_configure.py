# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: render wg-quick configuration with ``wireguard.configure_interface``.

The script reads and validates ``inventory.json``, builds a branch-free deploy
that writes ``/etc/wireguard/wg0.conf``, and runs reemote's two-phase model over
real SSH. The desired configuration contains an address, listen port, MTU and
one peer. Replace ``PEER_PUBLIC_KEY``, the peer endpoint and the allowed IPs
with values for your own tunnel before applying the example.

The operation compares a secret-free template with the root-owned file and
checks its key against the target's key file. An unprivileged SCP transfer spools
only the template under ``/tmp``; the elevated installer inserts the actual
base64 private key on the target and atomically publishes ``root:root`` mode
``0600`` configuration. Missing or invalid keys fail without replacing the old
configuration. Private keys never appear in uploads, plans or logs. The example
ensures tools and a persistent key first, guards on Ubuntu and RedHat, and uses
``sudo=True``.

Run it with::

    uv run python examples/modules/wireguard/wireguard_configure.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    WireguardPeerConfig,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
    wireguard,
)

# A syntactically valid placeholder: replace it with the peer's real public key.
PEER_PUBLIC_KEY = "A" * 43 + "="
PEER = WireguardPeerConfig(
    public_key=PEER_PUBLIC_KEY,
    allowed_ips=("10.0.0.2/32",),
    endpoint="203.0.113.10:51820",
    persistent_keepalive=25,
)


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families whose wg-quick unit uses systemd."""
    return host.family in {"Ubuntu", "RedHat"}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Render the same wg0 settings with each eligible host's own private key."""
    yield op(wireguard.install_wireguard, name="Install WireGuard", sudo=True, when=is_systemd_host)
    yield op(wireguard.ensure_keypair, name="Ensure keypair", sudo=True, when=is_systemd_host)
    yield op(
        wireguard.configure_interface,
        name="Configure wg0",
        interface="wg0",
        address="10.0.0.1/24",
        listen_port=51820,
        mtu=1420,
        peers=(PEER,),
        sudo=True,
        when=is_systemd_host,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
