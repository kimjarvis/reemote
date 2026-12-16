# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: register a CrowdSec remediation bouncer.

``bouncer`` checks ``CrowdSecBouncers`` before adding the registration, so a
second run is a no-op. Set ``CROWDSEC_BOUNCER_API_KEY`` to the key to register;
creation requires a caller-supplied key because CrowdSec's generated key is
printed only once and reemote does not expose apply stdout. The key is uploaded
through a private temporary spool and is absent from plans and logs. Without
the environment variable the script prints a message and returns without
contacting a host.

This example assumes CrowdSec is already provisioned on its hosts: run the
standalone ``provision_crowdsec.py --inventory inventory.json --present True``
first. It does not install CrowdSec itself. Every request carries
``when=is_supported`` (the ``Ubuntu`` and ``RedHat`` families the standalone
provisioner serves) and elevates with the family's own tool through
``privilege_kwargs(host.family)``.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
snapshots ``CrowdSecBouncers`` before planning so it can undo its own change.
The restore pass runs from a ``finally`` after the apply attempt and removes
the registration on hosts that did not already carry it; deletion needs no API
key. A pre-existing registration of the same name is left untouched.

Review the plan before running. Run the prepare phase to get a plan;
``--check`` stops after the plan and makes no host changes. Run it with::

    CROWDSEC_BOUNCER_API_KEY=... uv run python examples/modules/crowdsec/crowdsec_bouncer.py --inventory inventory.json
"""

import asyncio
import json
import os
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CrowdSecBouncers,
    Host,
    InventoryError,
    OperationRequest,
    crowdsec,
    op,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_crowdsec`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from crowdsec_example_common import gather_values, is_supported, run_example
from provision_crowdsec import inventory_parser, privilege_kwargs

API_KEY = os.environ.get("CROWDSEC_BOUNCER_API_KEY")

# The registration the demo creates; a constant so the deploy and the restore
# pass name one identity.
BOUNCER_NAME = "reemote-firewall"

# Hosts where the demo bouncer was already registered before the demo; filled by
# ``main``. ``restore_deploy`` reads only this static snapshot, so its two
# phases agree, and offline it is empty -- the restore deletes the bouncer.
ORIGINALLY_PRESENT: frozenset[str] = frozenset()


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the example bouncer registration exists."""
    yield op(
        crowdsec.bouncer,
        name="Register firewall bouncer",
        bouncer_name=BOUNCER_NAME,
        api_key=API_KEY,
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Remove the demo bouncer on hosts where the demo added it.

    Branches only on ``ORIGINALLY_PRESENT`` -- the pre-demo snapshot of
    ``CrowdSecBouncers`` -- so the restore pass stays deterministic across its
    phases. A host that already registered the bouncer keeps it; every other
    host has the registration removed again, and the delete is fact-gated, so a
    registration that never landed plans no change.
    """
    if host.name in ORIGINALLY_PRESENT:
        return
    yield op(
        crowdsec.bouncer,
        name="Remove the demo bouncer",
        bouncer_name=BOUNCER_NAME,
        present=False,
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

    if not API_KEY:
        print(
            "CROWDSEC_BOUNCER_API_KEY is not set; nothing to register. "
            "Set the key to run this example."
        )
        return

    global ORIGINALLY_PRESENT
    bouncers = await gather_values(inventory, CrowdSecBouncers)
    ORIGINALLY_PRESENT = frozenset(
        host for host, rows in bouncers.items() if BOUNCER_NAME in rows
    )
    print("\n== Original bouncer registrations (captured for the restore pass) ==")
    print(json.dumps(sorted(ORIGINALLY_PRESENT)))

    await run_example(inventory, deploy, check=args.check, cleanup=restore_deploy)


if __name__ == "__main__":
    asyncio.run(main())
