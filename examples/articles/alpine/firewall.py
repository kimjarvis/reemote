# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Configure and persist the article's firewall rules on a netfilter-capable host.

The inventory Alpine VM currently boots a kernel without netfilter. This script
probes ``iptables-save`` first and exits successfully with an explanation when
the kernel cannot support the rules, instead of failing halfway through a
deploy. When netfilter is present it yields ``iptables.rule`` requests for
loopback, established, TCP 22/80/443, ICMP and the final DROP, then
``iptables.save`` persists them under ``/etc``, all marked ``doas=True``.

Run it with::

    uv run python examples/articles/alpine/firewall.py
"""

import asyncio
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
    Shell,
    files,
    gather_action,
    iptables,
    op,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from alpine_article_common import INVENTORY, execute, parse_apply_flag

__all__ = ["INVENTORY", "deploy", "main"]


def deploy(host: Host) -> Generator[OperationRequest]:
    """Yield the article's IPv4 rules and persist them under ``/etc``."""
    yield op(
        files.directory,
        name="Create firewall persistence directory",
        path="/etc/iptables",
        mode="0755",
        doas=True,
    )
    yield op(
        iptables.rule,
        name="Accept established connections",
        chain="INPUT",
        jump="ACCEPT",
        ctstate=("ESTABLISHED", "RELATED"),
        append=False,
        doas=True,
    )
    yield op(
        iptables.rule,
        name="Accept loopback",
        chain="INPUT",
        jump="ACCEPT",
        in_interface="lo",
        append=False,
        doas=True,
    )
    for port in (22, 80, 443):
        yield op(
            iptables.rule,
            name=f"Allow TCP port {port}",
            chain="INPUT",
            jump="ACCEPT",
            protocol="tcp",
            destination_port=port,
            doas=True,
        )
    yield op(
        iptables.rule,
        name="Allow ICMP",
        chain="INPUT",
        jump="ACCEPT",
        protocol="icmp",
        extras="--icmp-type any",
        append=False,
        doas=True,
    )
    yield op(
        iptables.rule,
        name="Drop other input",
        chain="INPUT",
        jump="DROP",
        doas=True,
    )
    yield op(
        iptables.rule,
        name="Drop forwarded traffic",
        chain="FORWARD",
        jump="DROP",
        doas=True,
    )
    yield op(
        iptables.save,
        name="Persist firewall rules",
        path="/etc/iptables/rules-save",
        doas=True,
    )


async def main() -> None:
    apply_changes = parse_apply_flag(__doc__)
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    try:
        probe = await gather_action(
            hosts,
            Shell,
            command="iptables-save >/dev/null 2>&1",
            doas=True,
        )
    except (InventoryError, CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    unavailable = [name for name, result in probe.items() if result["exit_status"] != 0]
    if unavailable:
        print(
            "Skipping firewall example: netfilter is unavailable on "
            + ", ".join(unavailable)
            + " (iptables-save failed)."
        )
        return

    await execute(deploy, apply_changes=apply_changes)


if __name__ == "__main__":
    asyncio.run(main())
