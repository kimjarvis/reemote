# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: enroll a CrowdSec Log Processor with its Local API.

``machine`` checks ``CrowdSecMachines`` before registration. On creation it sends
the password through a private temporary spool, reads it inside the remote
command, and removes the spool afterward; the password is absent from rendered
plans and logs. The generated credentials file is suppressed from stdout.

The example uses a demonstration password. Replace it with a value from your
secret manager before targeting real hosts. The deploy prints a dry-run plan and
then applies it.

Enrolling a machine runs ``cscli`` against the Local API, so ``main`` first
awaits ``provision_crowdsec`` from the sibling ``provision_crowdsec.py``: that
helper adds the vendor repository, installs the engine and brings its service up
on the Ubuntu and RedHat hosts, which is the API the registration is sent to.
The request also carries ``when=is_ubuntu_or_redhat``, because no CrowdSec
package is packaged for Alpine outside that distribution's ``testing``
repository.

Run it with::

    uv run python examples/modules/crowdsec/crowdsec_machine.py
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
    crowdsec,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The CrowdSec provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_crowdsec`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_crowdsec import provision_crowdsec

DEMO_PASSWORD = "replace-this-demonstration-password"


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows so
    both deploy phases reach the same eligibility decision. CrowdSec is what the
    guard is for: ``provision_crowdsec.py`` installs the engine on the two
    families it names, while an Alpine host -- where no CrowdSec package is
    packaged outside ``testing`` -- is skipped rather than handed a password
    spool for an API it cannot have.
    """
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the worker machine enrollment exists."""
    yield op(
        crowdsec.machine,
        name="Enroll Log Processor",
        machine_name="reemote-worker",
        password=DEMO_PASSWORD,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Install and start CrowdSec before anything shells out to ``cscli``, so
        # the example runs on a host where the engine was never installed (see
        # provision_crowdsec.py).
        await provision_crowdsec(inventory)
        plans, _, _ = await run(inventory, deploy, dry=True)
        print(format_plan(plans))
        _, report, _ = await run(inventory, deploy)
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        # The inventory file is missing, unreadable, not valid JSON, or an entry
        # breaks the schema -- all before a host is contacted.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # A typed host-level failure, whose message already names the host and the
        # command: an unreachable host, a rejected ``sudo``, a failed install from
        # the provisioning step, or the ``cscli machines add`` shell itself.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
