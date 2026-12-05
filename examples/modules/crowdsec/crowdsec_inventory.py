# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather CrowdSec inventory facts over real SSH connections.

The script reads and validates ``inventory.json``, materializes ordinary
``Host`` objects, and gathers the six CrowdSec facts concurrently. Results are
printed in inventory order as JSON. Every connection is closed in ``finally``;
the gather itself changes nothing -- the only writes are the ones
``provision_crowdsec`` makes to guarantee the engine is there.

CrowdSec is not what the facts read, so ``main`` first awaits
``provision_crowdsec`` from the sibling ``provision_crowdsec.py``: that helper
adds the vendor repository, installs the engine and brings its service up on the
Ubuntu and RedHat hosts, which is what makes ``cscli`` exist and the Local API
answer. ``gather_fact`` takes no ``when`` parameter, so the same guard is applied
by filtering the host list: an Alpine entry is named on a
``== Skipped (when guard is_ubuntu_or_redhat): ... ==`` line and never connected,
because no CrowdSec package is packaged for that distribution outside its
``testing`` repository. Pass ``sudo=True`` to a fact's ``process`` method when
the management identity requires elevation.

Run it with::

    uv run python examples/modules/crowdsec/crowdsec_inventory.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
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

# The CrowdSec provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_crowdsec`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_crowdsec import provision_crowdsec

FACTS = (
    CrowdSecVersion,
    CrowdSecDecisions,
    CrowdSecCollections,
    CrowdSecBouncers,
    CrowdSecMachines,
    CrowdSecHubStatus,
)


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows so
    both deploy phases reach the same eligibility decision. CrowdSec is what the
    guard is for: ``provision_crowdsec.py`` installs the engine on the two
    families it names, while an Alpine host -- where no CrowdSec package is
    packaged outside ``testing`` -- is filtered out of the fan-out rather than
    connected only to fail every ``cscli`` read.
    """
    return host.family in ("Ubuntu", "RedHat")


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install and start CrowdSec before the facts are read, so every
        # ``cscli`` call the gathers run has a binary and a live Local API
        # behind it (see provision_crowdsec.py).
        print("\n== Provisioning CrowdSec (provision_crowdsec.py) ==")
        await provision_crowdsec(inventory)

        # Materialize every inventory entry up front, then guard the gather
        # below -- a skipped host never reaches the fan-out at all.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        # ``gather_fact`` has no ``when`` parameter of its own, so filtering the
        # host list with the predicate is the equivalent of the driver skipping a
        # guarded request: the skipped hosts are never connected.
        hosts = [host for host in all_hosts if is_ubuntu_or_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard is_ubuntu_or_redhat): "
                + ", ".join(skipped)
                + " =="
            )
        for fact in FACTS:
            # Each gather fans the fact's ``process`` out over the guarded hosts
            # concurrently with asyncio.gather, returning a host-name-keyed
            # mapping.
            values = await gather_fact(hosts, fact)
            print(f"== {fact.__name__} ==")
            for host in hosts:
                print(f"{host.name}: {json.dumps(values[host.name], indent=2)}")
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        # The inventory file is missing, unreadable, not valid JSON, or an entry
        # breaks the schema -- all before a host is contacted.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # A typed host-level failure, whose message already names the host: an
        # unreachable host, a rejected ``sudo``, a failed install from the
        # provisioning step, or one of the ``cscli`` fact commands.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection the gathers may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
