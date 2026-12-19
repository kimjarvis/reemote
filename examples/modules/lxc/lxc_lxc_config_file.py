# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``lxc.LxcConfigFile`` fact from a real inventory.

This is a *usage* example, not part of the library. It reads the inventory file
named by ``--inventory`` (e.g. ``inventory.json``) and validates it up front with
``validate_inventory`` before any host is materialized. The example first
gathers ``LxcConfigPath`` so it reads each host's configured container
directory, then prints the raw config text for a container named ``web-01``. The
raw-content fact distinguishes an absent file (``null``) from an empty file
(``""``) and preserves comments and newlines for spool-and-install edits.

**Host prerequisite.** Classic LXC and the shared ``web-01`` fixture are assumed
already provisioned: run the standalone, non-rendered ``provision_lxc.py
--inventory inventory.json --present True`` first. It installs the liblxc tools
(``lxc`` and ``lxc-templates`` on Ubuntu; ``epel-release``, ``lxc``,
``lxc-templates`` and ``dnsmasq`` on RedHat), brings up ``lxc-net`` and the
``lxcbr0`` bridge the default container config names, and creates and starts
``web-01``. This example does not provision it, does not call the provisioning
action, and only imports utility functions (``SUPPORTED_FAMILIES``,
``blocked_hosts``, ``drop_blocked``, ``inventory_parser``).

Both gathers ride under ``sudo=True``, because the container directory and its
config file are root-owned. The gather is guarded by ``is_lxc_host`` against
``SUPPORTED_FAMILIES``: the Alpine demo host fails the guard -- its kernel
carries no ``bridge`` module, so classic LXC has no network there -- and is
named on a ``== Skipped (when guard is_lxc_host): ... ==`` line and never
connected. The read-only capability probe ``blocked_hosts`` asks each RedHat
host whether its running kernel can load the modules ``lxc-net`` needs; a host
that answers no is dropped by ``drop_blocked`` and named on its own
``== Skipped ... ==`` line. Every connection is closed with ``aclose`` in a
``finally`` block. The example is read-only, so it takes no ``--check`` switch
and has no cleanup pass.

Run it with::

    uv run python examples/modules/lxc/lxc_lxc_config_file.py --inventory inventory.json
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
    LxcConfigFile,
    LxcConfigPath,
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


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        blocked = await blocked_hosts(inventory)
        # A host whose kernel cannot carry the bridge is dropped here too,
        # before any host is materialized. Then materialize every surviving
        # entry up front, and guard the gather below: a skipped host never
        # reaches the fan-out at all, exactly as a skipped request is never
        # materialized by the driver.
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
        paths = await gather_fact(hosts, LxcConfigPath, sudo=True)
        # gather_fact's positional arguments are shared across hosts, while
        # lxc.lxcpath is host-specific, so read each raw file with its own path.
        results = {
            host.name: await LxcConfigFile.process(
                host, "web-01", paths[host.name], sudo=True
            )
            for host in hosts
        }
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: lxc.LxcConfigFile(web-01) ==")
        print(json.dumps(results[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
