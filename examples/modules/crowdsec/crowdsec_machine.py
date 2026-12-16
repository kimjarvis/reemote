# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: enroll a CrowdSec Log Processor with its Local API.

``machine`` checks ``CrowdSecMachines`` before registration. On creation it sends
the password through a private temporary spool, reads it inside the remote
command, and removes the spool afterward; the password is absent from rendered
plans and logs. The generated credentials file is suppressed from stdout. The
example exercises the non-default ``credentials_path`` and ``api_url`` arguments
too, writing to its own file rather than the host's
``/etc/crowdsec/local_api_credentials.yaml``.

The example uses a demonstration password. Replace it with a value from your
secret manager before targeting real hosts.

This example assumes CrowdSec is already provisioned on its hosts: run the
standalone ``provision_crowdsec.py --inventory inventory.json --present True``
first. It does not install CrowdSec itself. Every request carries
``when=is_supported`` (the ``Ubuntu`` and ``RedHat`` families the standalone
provisioner serves) and elevates with the family's own tool through
``privilege_kwargs(host.family)``.

The script reads the inventory file named by ``--inventory`` (e.g.
``inventory.json``), validates it up front with ``validate_inventory``, and
snapshots ``CrowdSecMachines`` before planning so it can undo its own change.
The restore pass runs from a ``finally`` after the apply attempt; it deletes the
enrollment and removes the demo credentials file with ``files.file`` on every
host that did not already carry the machine. A pre-existing machine of the same
name is left untouched.

Run the prepare phase to get a plan; ``--check`` stops after the plan and makes
no host changes. Run it with::

    uv run python examples/modules/crowdsec/crowdsec_machine.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CrowdSecMachines,
    Host,
    InventoryError,
    OperationRequest,
    crowdsec,
    files,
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

DEMO_PASSWORD = "replace-this-demonstration-password"
MACHINE_NAME = "reemote-worker"

# A demo-scoped credentials path and an explicit Local API URL exercise the
# operation's non-default arguments without overwriting the host's own
# ``local_api_credentials.yaml``.
CREDENTIALS_PATH = "/etc/crowdsec/reemote-demo-credentials.yaml"
API_URL = "http://127.0.0.1:8080"

# Hosts where the demo machine was already enrolled before the demo; filled by
# ``main``. ``restore_deploy`` reads only this static snapshot, so its two
# phases agree, and offline it is empty -- the restore removes machine and file.
ORIGINALLY_PRESENT: frozenset[str] = frozenset()


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the worker machine enrollment exists."""
    yield op(
        crowdsec.machine,
        name="Enroll Log Processor",
        machine_name=MACHINE_NAME,
        password=DEMO_PASSWORD,
        credentials_path=CREDENTIALS_PATH,
        api_url=API_URL,
        when=is_supported,
        **privilege_kwargs(host.family),
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Remove the demo machine and its credentials file where the demo added them.

    Branches only on ``ORIGINALLY_PRESENT`` -- the pre-demo snapshot of
    ``CrowdSecMachines`` -- so the restore pass stays deterministic across its
    phases. A host that already enrolled the machine keeps it; every other host
    has the enrollment deleted and the demo-only credentials file removed, each
    fact-gated so a host where the demo failed before creating them plans no
    change.
    """
    if host.name in ORIGINALLY_PRESENT:
        return
    yield op(
        crowdsec.machine,
        name="Remove the demo Log Processor",
        machine_name=MACHINE_NAME,
        present=False,
        when=is_supported,
        **privilege_kwargs(host.family),
    )
    yield op(
        files.file,
        name="Remove the demo credentials file",
        path=CREDENTIALS_PATH,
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

    global ORIGINALLY_PRESENT
    machines = await gather_values(inventory, CrowdSecMachines)
    ORIGINALLY_PRESENT = frozenset(
        host for host, rows in machines.items() if MACHINE_NAME in rows
    )
    print("\n== Original machine enrollments (captured for the restore pass) ==")
    print(json.dumps(sorted(ORIGINALLY_PRESENT)))

    await run_example(inventory, deploy, check=args.check, cleanup=restore_deploy)


if __name__ == "__main__":
    asyncio.run(main())
