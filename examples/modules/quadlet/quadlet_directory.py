# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure a rootless Quadlet source directory exists with the right owner.

``quadlet.directory`` creates the generator source directory when absent and
re-applies only the mode/ownership that differs, so a repeat deploy converges.
For a rootless Quadlet the tree lives under the user's ``~/.config`` and is owned
by that user; because the inventory logs in as a *different* user, the request
carries ``sudo=True`` and the ``sudo_user="admin"`` privilege section runs it as
``sudo -u admin``.

**Host prerequisite.** This example manages the ``admin`` rootless user's own
tree, and the script prepares that principal first: before its deploy it awaits
``provision_quadlet`` from the sibling ``provision_quadlet.py``, which creates the
``admin`` user with its home and enables its lingering (both idempotent) -- the
home is the parent the directory needs, since a request run *as* ``admin`` cannot
create ``/home/admin`` itself. The shared inventory logs in as another user, so
``main`` attaches ``privilege = {"sudo_user": "admin"}`` to every entry and the
request is flagged ``sudo=True``, so the driver runs the whole ``mkdir``/``chmod``
/``chown`` as ``sudo -u admin`` -- writing into ``admin``'s own ``/home/admin`` and
leaving the directory owned by that user.

The directory itself is only half of a rootless Quadlet: the tree exists so
systemd's per-user manager picks the generated units up, and the ``admin``
principal the example prepares is usable for that purpose only once
``loginctl enable-linger`` has kept its manager running -- a tool an OpenRC host
has no equivalent of. The request therefore carries ``when=is_systemd_host``, the
same scope the rest of the quadlet examples use, and ``provision_quadlet``
prepares only those hosts.

Run it with::

    uv run python examples/modules/quadlet/quadlet_directory.py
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
    op,
    quadlet,
    run,
    validate_inventory,
)

# The Quadlet provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_quadlet`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_quadlet import QUADLET_USER, provision_quadlet

# The privilege section this example attaches to every inventory entry (the
# shared inventory.json carries none): ``sudo_user`` is the run-AS target the
# driver applies to the request's ``sudo=True`` elevation, so the directory
# command runs as ``sudo -u admin`` -- the same idiom the postgresql examples use
# for ``postgres``.
PRIVILEGE = {"sudo_user": QUADLET_USER}


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families that boot systemd, Quadlet's generator host.

    Reads only static inventory data (``host.family``), never a mutable fact, so
    the prepare and apply phases reach the same eligibility decision. The
    ``Alpine`` family boots OpenRC: it has no per-user systemd manager to read the
    tree and no ``loginctl`` to keep one up.
    """
    return host.family in {"Ubuntu", "RedHat"}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Prepare ``admin``'s Quadlet tree, run as ``sudo -u admin``."""
    yield op(
        quadlet.directory,
        name="Prepare the user quadlet directory",
        path=f"/home/{QUADLET_USER}/.config/containers/systemd",
        mode="0755",
        owner=QUADLET_USER,
        group=QUADLET_USER,
        sudo=True,
        when=is_systemd_host,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        # Create the admin user, its home and its lingering before the deploy, so
        # the directory has a real, admin-owned parent to write into (see
        # provision_quadlet.py). Root's job, hence before the privilege attach.
        print(f"== Provisioning the '{QUADLET_USER}' quadlet user (provision_quadlet.py) ==")
        await provision_quadlet(inventory)
        # Run the deploy as admin so the unprivileged request writes into that
        # user's own /home/admin tree.
        for entry in inventory:
            entry["privilege"] = dict(PRIVILEGE)
        plans, report, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Apply log ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Could not read inventory.json: {exc}")
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"Invalid inventory: {exc}")
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"Quadlet directory deployment failed: {exc}")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
