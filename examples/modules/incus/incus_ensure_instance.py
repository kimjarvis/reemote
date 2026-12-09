# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure an Incus container on real SSH hosts.

The inventory is loaded from ``inventory.json`` in the current working directory
and validated before any host is connected. This example
provisions Incus itself first: ``main`` awaits
``provision_incus`` from the sibling ``provision_incus.py``, which installs the
daemon and the client (``incus`` and ``incus-client``), enables and starts the
service, seeds the daemon with the probe-gated ``incus admin init --minimal``
and adds the login user to the admin group, so the daemon is reachable and the
inventory user may drive it. Incus ships in the Ubuntu and Alpine repositories
and, for Enterprise Linux (where neither the base repositories nor EPEL carry an
``incus`` RPM), in the Copr the Incus project documents, and every step is
idempotent: a host that already carries an initialized Incus plans no change.

``incus.ensure_instance`` reads ``IncusInstances``. A missing instance is launched
from the requested image with profiles and config; ``vm=True`` selects a virtual
machine instead of a container. ``running=False`` instead uses ``incus init`` so
the instance is created stopped without a launch-then-stop sequence. For an
existing instance the operation reconciles requested config keys and power state
only: image, container/VM type and profile drift are deliberately not destructive,
and stale config keys are preserved. This example ensures a running
``images:debian/13`` container using the ``default`` profile.

The branch-free deploy yields the same elevated request twice, escalated with
the family's own tool: ``sudo`` on Ubuntu and RedHat, ``doas`` on Alpine, whose
demo image ships no sudo at all, so a literal ``sudo=True`` would die there
with exit 127 before reaching the daemon. During prepare, where nothing is
sent, both requests may plan changes; during apply, the first launch is visible
to the second through the fresh per-step fact cache, so the second reports no
change. ``main`` prints a dry-run plan followed by the real
apply log. The apply downloads an image and creates or updates an instance, so
review the plan first. ``run`` closes every connection it opens.

Run it with::

    uv run python examples/modules/incus/incus_ensure_instance.py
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
    format_log,
    format_plan,
    incus,
    op,
    run,
    validate_inventory,
)

# The Incus provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_incus`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_incus import provision_incus

INSTANCE_NAME = "reemote-example"
IMAGE = "images:debian/13"
PROFILES = ("default",)
CONFIG = (("limits.cpu", "2"),)

# The escalation tool per OS family: the admin socket is root-owned, so the
# requests need elevation -- but a stock Alpine image ships no sudo at all,
# only a passwordless doas, so the sudo-only spelling that works on Ubuntu and
# RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the example container twice without branching on mutable state."""
    become = privilege_kwargs(host.family)
    yield op(
        incus.ensure_instance,
        name="Ensure example instance",
        instance_name=INSTANCE_NAME,
        image=IMAGE,
        profiles=PROFILES,
        config=CONFIG,
        **become,
    )
    yield op(
        incus.ensure_instance,
        name="Ensure example instance (again)",
        instance_name=INSTANCE_NAME,
        image=IMAGE,
        profiles=PROFILES,
        config=CONFIG,
        **become,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)

        # Incus is not installed out of the box on any demo family, so the
        # example provisions it itself before touching any Incus state (see
        # provision_incus.py).
        print("== Provisioning Incus (provision_incus.py) ==")
        await provision_incus(inventory)
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        _, report, _ = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
