# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``quadlet.UserLingerEnabled`` fact over SSH.

This is a *usage* example, not part of the library. It asks ``loginctl show-user
<user> -p Linger --value`` on every host and returns a bool per host -- whether
that user's systemd ``--user`` manager survives logout. A rootless Quadlet service
runs in that manager, so lingering must be enabled (``loginctl enable-linger``)
for the containers to keep running without an active SSH session; check this
before writing units to a rootless path. The user name is passed as the fact's
``process`` argument through ``gather_fact``. The script queries both the
``admin`` rootless principal (enabled by the provisioner) and ``root`` (normally
disabled), exercising true and false answers.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); connections are closed with ``aclose`` once gathered.

**Host prerequisite.** The supporting software and the ``admin`` principal are
installed separately: run ``provision_quadlet.py --inventory inventory.json
--present True`` first. It creates the ``admin`` user and enables its lingering;
without the account ``loginctl show-user admin`` exits non-zero. This script
assumes it is already present, does not provision it, and only imports utility
functions from that script. The check itself is unprivileged (any user may query
linger state over ``loginctl``), so no privilege section is attached here.

**Systemd only.** ``loginctl`` is a ``systemd-logind`` tool and linger is a
systemd setting, so the ``Alpine`` hosts in the shared inventory -- which boot
OpenRC and carry no ``loginctl`` binary -- have nothing to answer: ``gather_fact``
has no ``when`` guard, so the host list is filtered through ``is_systemd_host``
and the others are reported as skipped.

Run it with::

    uv run python examples/modules/quadlet/quadlet_user_linger_enabled.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    UserLingerEnabled,
    gather_fact,
    validate_inventory,
)

# The Quadlet provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_quadlet`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_quadlet import QUADLET_USER, inventory_parser

# The user whose linger state to check (the rootless-Quadlet principal the
# provisioner creates) and the always-present root account for the false branch.
LINGER_USER = QUADLET_USER
OTHER_USER = "root"


def is_systemd_host(host: Host) -> bool:
    """Keep the gather on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``); the ``Alpine`` family
    boots OpenRC, where there is no ``loginctl`` to ask about linger.
    """
    return host.family in {"Ubuntu", "RedHat"}


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    all_hosts: list[Host] = []
    hosts: list[Host] = []
    linger: dict[str, bool] = {}
    other_linger: dict[str, bool] = {}
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_systemd_host(host)]
        skipped = [host.name for host in all_hosts if not is_systemd_host(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_systemd_host): "
                + ", ".join(skipped)
                + " =="
            )

        linger = await gather_fact(hosts, UserLingerEnabled, LINGER_USER)
        other_linger = await gather_fact(hosts, UserLingerEnabled, OTHER_USER)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in all_hosts))

    for host in hosts:
        state = "enabled" if linger[host.name] else "disabled"
        print(f"== {host.name}: quadlet.UserLingerEnabled({LINGER_USER}) ==")
        print(f"linger {state}")
        other_state = "enabled" if other_linger[host.name] else "disabled"
        print(f"== {host.name}: quadlet.UserLingerEnabled({OTHER_USER}) ==")
        print(f"linger {other_state}")


if __name__ == "__main__":
    asyncio.run(main())
