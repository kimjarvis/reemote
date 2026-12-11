# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``lxc.LxcContainerInfo`` fact from a real inventory.

The inventory is read from ``inventory.json`` in the current working directory
and validated before any host is materialized. The example inspects a container
named ``web-01`` on each host with ``lxc-info -n web-01`` and prints the normalized
key/value result, or ``null`` when the container is absent.

Classic LXC is not installed out of the box, so this example provisions it
itself before gathering: ``main`` awaits ``provision_lxc`` from the sibling
``provision_lxc.py``, which installs the tools, brings up the ``lxcbr0``
bridge the default container config names, and creates and starts the
``web-01`` whose state is reported. The gather rides under ``sudo=True``,
because a system container's state is read from root-owned runtime files.
The gather is guarded by ``is_lxc_host``: the Alpine demo host fails the
guard -- its kernel carries no ``bridge`` module, so classic LXC has no
network there -- and is named on a
``== Skipped (when guard is_lxc_host): ... ==`` line and never connected.
Every connection is closed with ``aclose`` in a ``finally`` block.

Run it with::

    uv run python examples/modules/lxc/lxc_lxc_container_info.py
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
    LxcContainerInfo,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The classic LXC provisioning helper sits beside this script; add its
# directory to sys.path so ``import provision_lxc`` resolves whether the
# example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_lxc import drop_blocked, provision_lxc


def is_lxc_host(host: Host) -> bool:
    """``when`` guard: the host is in the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows so
    both deploy phases reach the same eligibility decision. The lxc module
    drives the liblxc tools, which ``provision_lxc.py`` installs on both
    systemd families; the ``"Alpine"`` family is skipped on purpose, because
    its demo kernel carries no ``bridge`` module for the containers' network.
    """
    return host.family in ("Ubuntu", "RedHat")


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)

        # Classic LXC is not installed out of the box on either provisioning
        # family, so the example provisions it -- and the web-01 container this
        # fact reads -- before gathering (see provision_lxc.py).
        print("== Provisioning classic LXC (provision_lxc.py) ==")
        blocked = await provision_lxc(inventory)

        # A host whose kernel cannot carry the bridge was set aside before any
        # package was installed, so it is dropped here too. Then materialize
        # every surviving entry up front, and guard the gather below: a skipped
        # host never reaches the fan-out at all, exactly as a skipped request is
        # never materialized by the driver.
        entries = drop_blocked(inventory, blocked)
        if not entries:
            print("== No host can carry the LXC bridge; nothing to do ==")
            return
        all_hosts = [Host.from_inventory(entry) for entry in entries]
        hosts = [host for host in all_hosts if is_lxc_host(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard is_lxc_host): " + ", ".join(skipped) + " =="
            )
        results = await gather_fact(hosts, LxcContainerInfo, "web-01", sudo=True)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: lxc.LxcContainerInfo(web-01) ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
