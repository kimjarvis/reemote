# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather CrowdSec inventory facts over real SSH connections.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
gathers all seven CrowdSec facts with per-family elevation: the version,
decisions, collections, bouncers, machines and Hub status, plus
``CrowdSecAcquisConfigFile`` for the default ``/etc/crowdsec/acquis.yaml`` path
and for an absent non-default path (which must render ``null`` rather than an
empty string). Results are printed in inventory order as JSON. It is read-only:
the gather changes nothing and the connections are closed in ``finally``.

This example assumes CrowdSec is already provisioned on its hosts: run the
standalone ``provision_crowdsec.py --inventory inventory.json --present True``
first. It does not install CrowdSec itself. The fact reads run under the
family's escalator (``sudo`` on Ubuntu and RedHat) because the management
commands read root-owned credentials. Because ``gather_fact`` takes no ``when``
parameter, hosts outside the two supported families are filtered out with
``is_supported``: an Alpine host is named on a
``== Skipped (when guard is_supported): ... ==`` line and never connected,
because CrowdSec has no package in Alpine's stable repositories.

Run it with::

    uv run python examples/modules/crowdsec/crowdsec_inventory.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    CrowdSecAcquisConfigFile,
    CrowdSecBouncers,
    CrowdSecCollections,
    CrowdSecDecisions,
    CrowdSecHubStatus,
    CrowdSecMachines,
    CrowdSecVersion,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_crowdsec`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crowdsec_example_common import SUPPORTED_FAMILIES, is_supported
from provision_crowdsec import inventory_parser, privilege_kwargs

DEFAULT_ACQUIS_PATH = "/etc/crowdsec/acquis.yaml"
ABSENT_ACQUIS_PATH = "/etc/crowdsec/reemote-missing-acquis.yaml"

# Each fact with the path it is gathered for: ``None`` means the default
# ``/etc/crowdsec/acquis.yaml`` argument, while the explicit absent path
# exercises the non-default path and the ``None`` (absent) return together.
FACTS = (
    ("CrowdSecVersion", CrowdSecVersion, None),
    ("CrowdSecDecisions", CrowdSecDecisions, None),
    ("CrowdSecCollections", CrowdSecCollections, None),
    ("CrowdSecBouncers", CrowdSecBouncers, None),
    ("CrowdSecMachines", CrowdSecMachines, None),
    ("CrowdSecHubStatus", CrowdSecHubStatus, None),
    (
        f"CrowdSecAcquisConfigFile[{DEFAULT_ACQUIS_PATH}]",
        CrowdSecAcquisConfigFile,
        None,
    ),
    (
        f"CrowdSecAcquisConfigFile[{ABSENT_ACQUIS_PATH}]",
        CrowdSecAcquisConfigFile,
        ABSENT_ACQUIS_PATH,
    ),
)


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    all_hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front, then guard the gathers
        # below -- a skipped host never reaches the fan-out at all.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        # ``gather_fact`` has no ``when`` parameter of its own, so filtering the
        # host list with the predicate is the equivalent of the driver skipping a
        # guarded request: the skipped hosts are never connected.
        hosts = [host for host in all_hosts if is_supported(host)]
        skipped = [host.name for host in all_hosts if not is_supported(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_supported): "
                + ", ".join(skipped)
                + " =="
            )
        if not hosts:
            print(
                "\n== Skipped: no Ubuntu or RedHat host in the inventory, "
                "so no CrowdSec fact reads =="
            )
            return

        for label, fact, path in FACTS:
            results: dict[str, object] = {}
            for family in SUPPORTED_FAMILIES:
                group = [host for host in hosts if host.family == family]
                if not group:
                    continue
                kwargs = {"path": path} if path is not None else {}
                results.update(
                    await gather_fact(
                        group, fact, **privilege_kwargs(family), **kwargs
                    )
                )
            print(f"== {label} ==")
            for host in hosts:
                print(f"{host.name}: {json.dumps(results[host.name], indent=2)}")
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # A typed host-level failure, whose message already names the host: an
        # unreachable host, a rejected ``sudo``, or one of the ``cscli`` fact
        # commands (including a missing ``cscli`` binary).
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection the gathers may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in all_hosts))


if __name__ == "__main__":
    asyncio.run(main())
