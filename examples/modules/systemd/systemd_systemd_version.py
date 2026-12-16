# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``systemd.SystemdVersion`` fact on the systemd hosts.

This is a *usage* example, not part of the library. It reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it with ``validate_inventory``.
2. Materialize each entry into a plain ``Host`` and keep only the supported
   hosts -- ``gather_fact`` has no ``when`` guard, so hosts outside
   ``SUPPORTED_FAMILIES`` (``"Ubuntu"`` and ``"RedHat"``, imported from
   ``provision_systemd.py``), such as the OpenRC ``alpine`` host (which has no
   ``systemctl``), are filtered out of the host list before gathering rather
   than failing on a missing binary.
3. Gather ``SystemdVersion`` on every remaining host at once with
   ``gather_fact``, then print each host's version record with ``json.dumps``.

``SystemdVersion`` is a reemote original: it runs ``systemctl --version`` and
parses the banner into a ``SystemdVersionInfo`` entry (``{version, release,
features}``) -- the upstream integer version (e.g. ``255``), the distribution
release in parentheses (e.g. ``255.4-1ubuntu8.6``) and the compiled-in feature
flags line (``+PAM +AUDIT +SELINUX ...``). Empty or unparseable output reads as
``{version: None, release: "", features: ""}``. The version is global to the
machine, so this fact takes no scope flags.

**Host prerequisite.** systemd is the baseline init system on Ubuntu and RedHat,
so ``provision_systemd.py --inventory inventory.json --present True`` is an
explicit no-op; this read-only fact example assumes it is present and does not
provision it or change the host.

Every host's connection is closed with ``aclose`` once the facts are gathered.

Run it with::

    uv run python examples/modules/systemd/systemd_systemd_version.py --inventory inventory.json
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
    SystemdVersion,
    gather_fact,
    validate_inventory,
)

# The systemd provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_systemd`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_systemd import SUPPORTED_FAMILIES, inventory_parser


def is_supported(host: Host) -> bool:
    """Host-list filter: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``); hosts outside the
    supported families (such as OpenRC ``"Alpine"``, where ``systemctl`` is
    absent) are skipped.
    """
    return host.family in SUPPORTED_FAMILIES


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        hosts = [Host.from_inventory(entry) for entry in inventory]
        systemd_hosts = [host for host in hosts if is_supported(host)]
        skipped = [host.name for host in hosts if not is_supported(host)]
        if skipped:
            print(f"== Skipping non-systemd hosts: {', '.join(skipped)} ==")

        version = await gather_fact(systemd_hosts, SystemdVersion)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))

    for host in systemd_hosts:
        print(f"== {host.name}: systemd.SystemdVersion ==")
        print(json.dumps(version[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())