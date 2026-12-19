# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: run a command inside a classic LXC container.

This is a *usage* example, not part of the library. It reads the inventory file
named by ``--inventory`` (e.g. ``inventory.json``) and validates it up front with
``validate_inventory``. The container ``web-01`` this command runs inside is
created by the standalone provisioning helper. ``lxc.attach`` is stateless:
every deployment runs ``sh -c 'id && cat /etc/os-release'`` inside the
container through ``lxc-attach -n web-01 -- ...``. The command changes nothing
on the host, so the example needs no cleanup pass.

**Host prerequisite.** Classic LXC and the shared ``web-01`` fixture are assumed
already provisioned: run the standalone, non-rendered ``provision_lxc.py
--inventory inventory.json --present True`` first. It installs the liblxc tools
(``lxc`` and ``lxc-templates`` on Ubuntu; ``epel-release``, ``lxc``,
``lxc-templates`` and ``dnsmasq`` on RedHat), brings up ``lxc-net`` and the
``lxcbr0`` bridge the default container config names, and creates and starts
``web-01``. This example does not provision it, does not call the provisioning
action, and only imports utility functions (``SUPPORTED_FAMILIES``,
``blocked_hosts``, ``drop_blocked``, ``inventory_parser``).

Each request carries ``when=is_lxc_host`` against ``SUPPORTED_FAMILIES`` --
Ubuntu and RedHat only -- and rides under ``sudo=True`` because attaching to a
rootful container normally needs host privilege. The Alpine demo host is
skipped: its kernel carries no ``bridge`` module. The read-only capability probe
``blocked_hosts`` asks each RedHat host whether its running kernel can load the
modules ``lxc-net`` needs; a host that answers no is dropped by ``drop_blocked``
and named on its own ``== Skipped ... ==`` line. ``main`` prints a dry-run plan
and then the apply log; ``--check`` stops after the plan and changes nothing.
``run`` closes the connections it opens.

Run it with::

    uv run python examples/modules/lxc/lxc_attach.py --inventory inventory.json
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
    format_log,
    format_plan,
    lxc,
    op,
    run,
    validate_inventory,
)

# The classic LXC provisioning helper sits beside this script; add its
# directory to sys.path so ``import provision_lxc`` resolves whether the
# example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_lxc import (
    SUPPORTED_FAMILIES,
    blocked_hosts,
    drop_blocked,
    inventory_parser,
)


def is_lxc_host(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact, and
    stays a stable module-level function -- the two rules every ``when``
    predicate follows so both deploy phases reach the same skip decision. These
    are the families ``provision_lxc.py`` provisions classic LXC on; on the
    Alpine demo host the kernel ships no ``bridge`` module, so the driver skips
    every request.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Inspect the demo container's identity and operating system."""
    yield op(
        lxc.attach,
        name="Inspect web-01",
        container_name="web-01",
        command="sh -c 'id && cat /etc/os-release'",
        sudo=True,
        when=is_lxc_host,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        blocked = await blocked_hosts(inventory)
        entries = drop_blocked(inventory, blocked)
        if not entries:
            print("== No host can carry the LXC bridge; nothing to do ==")
            return

        plans, _, _ = await run(entries, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        _, report, _ = await run(entries, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, ValueError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
