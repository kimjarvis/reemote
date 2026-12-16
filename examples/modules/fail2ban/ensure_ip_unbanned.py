# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure an IP address is not banned in the sshd fail2ban jail, twice.

The deploy first seeds the ban on ``192.0.2.1`` with ``ensure_ip_banned`` so the
first ``ensure_ip_unbanned`` request does real work even on a clean host, and
the second unban is a no-op after the first applies. Every request carries
``when=is_supported``, the three families fail2ban serves (``Ubuntu``,
``RedHat`` and ``Alpine``), and elevates with the family's own tool -- ``sudo``
on Ubuntu and RedHat, passwordless ``doas`` on Alpine -- spread from
``privilege_kwargs(host.family)``.

This example assumes fail2ban is already provisioned on its hosts: run the
standalone ``provision_fail2ban.py --inventory inventory.json --present True``
first. It does not install fail2ban, enable the ``sshd`` jail or start the
service itself.

The script undoes its own change. ``main`` reads the banned addresses through
``Fail2banBannedIps`` *before* the demo, and a restore pass driven from a
``finally`` puts each host back in that state: a host where the address was
already banned is banned again, and a host where it was not banned is unbanned
again -- a no-op after a successful demo, and a removal of the seeded ban if
the demo failed midway.

Run the prepare phase to get a plan; ``--check`` stops after the plan and makes
no host changes. Run it with::

    uv run python examples/modules/fail2ban/ensure_ip_unbanned.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    Host,
    InventoryError,
    OperationRequest,
    fail2ban,
    op,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_fail2ban`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from fail2ban_example_common import capture_banned, is_supported, run_example
from provision_fail2ban import inventory_parser, privilege_kwargs

# The jail the provisioner enables and the documentation address the demo
# traffic touches. Both are constants so the deploy and the restore agree.
JAIL_NAME = "sshd"
DEMO_IP = "192.0.2.1"

# Hosts where ``DEMO_IP`` was already banned before the demo; filled by
# ``main``. ``restore_deploy`` reads only this static snapshot, so its two
# phases agree, and offline it is empty -- the restore unbans.
ORIGINALLY_BANNED: frozenset[str] = frozenset()


def deploy(host: Host) -> Generator[OperationRequest]:
    """Seed a ban, then unban the same address twice.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases. The seed ban makes the first unban exercise a real
    ``fail2ban-client set sshd unbanip``; the second unban carries the same
    arguments and is a no-op once the first applied.
    """
    yield op(
        fail2ban.ensure_ip_banned,
        name="Seed the demo ban",
        jail=JAIL_NAME,
        ip=DEMO_IP,
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        fail2ban.ensure_ip_unbanned,
        name="Unban 192.0.2.1 in sshd",
        jail=JAIL_NAME,
        ip=DEMO_IP,
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        fail2ban.ensure_ip_unbanned,
        name="Unban 192.0.2.1 in sshd (again)",
        jail=JAIL_NAME,
        ip=DEMO_IP,
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Put each host's ban state for the demo address back as captured.

    Branches only on ``ORIGINALLY_BANNED`` -- the pre-demo snapshot of
    ``Fail2banBannedIps`` -- so the restore pass stays deterministic across its
    phases. A host that banned the address before the demo gets the ban
    restored; every other host is ensured unbanned, which removes the seeded ban
    if the demo failed before its unban and is a fact-gated no-op after a
    successful run.
    """
    if host.name in ORIGINALLY_BANNED:
        yield op(
            fail2ban.ensure_ip_banned,
            name="Restore the original ban",
            jail=JAIL_NAME,
            ip=DEMO_IP,
            when=is_supported,
            **privilege_kwargs(host.family),
        )
    else:
        yield op(
            fail2ban.ensure_ip_unbanned,
            name="Remove the demo ban",
            jail=JAIL_NAME,
            ip=DEMO_IP,
            when=is_supported,
            **privilege_kwargs(host.family),
        )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    global ORIGINALLY_BANNED
    ORIGINALLY_BANNED = await capture_banned(inventory, JAIL_NAME, DEMO_IP)
    print("\n== Original banned state (captured for the restore pass) ==")
    print(json.dumps(sorted(ORIGINALLY_BANNED)))

    await run_example(inventory, deploy, check=args.check, cleanup=restore_deploy)


if __name__ == "__main__":
    asyncio.run(main())
