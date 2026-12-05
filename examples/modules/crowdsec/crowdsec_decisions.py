# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: add and remove one CrowdSec decision.

The deploy is branch-free: ``decision`` reads ``CrowdSecDecisions`` in both
phases and yields a command only when the requested presence differs. This
example adds a temporary manual ban, prints a dry-run plan, applies it, and
prints the log. Change ``present=False`` in the deploy to remove the decision.

Adding a decision runs ``cscli`` against the Local API, so ``main`` first awaits
``provision_crowdsec`` from the sibling ``provision_crowdsec.py``: that helper
adds the vendor repository, installs the engine and brings its service up on the
Ubuntu and RedHat hosts, which is what makes the API reachable with ``sudo``.
The request also carries ``when=is_ubuntu_or_redhat``, because no CrowdSec
package is packaged for Alpine outside that distribution's ``testing``
repository.

Run it with::

    uv run python examples/modules/crowdsec/crowdsec_decisions.py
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


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows so
    both deploy phases reach the same eligibility decision. CrowdSec is what the
    guard is for: ``provision_crowdsec.py`` installs the engine on the two
    families it names, while an Alpine host -- where no CrowdSec package is
    packaged outside ``testing`` -- is skipped rather than asked to ban an
    address through an API it cannot have.
    """
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Request one temporary ban, independent of host state."""
    yield op(
        crowdsec.decision,
        name="Manual CrowdSec ban",
        ip="192.0.2.10",
        duration="4h",
        reason="reemote demonstration",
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
        # the provisioning step, or the ``cscli decisions add`` shell itself.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
