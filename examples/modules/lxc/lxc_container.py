# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: create, configure and start a classic LXC container.

The inventory is read from ``inventory.json`` in the current working directory
and validated before deployment. The branch-free deploy yields the same
``lxc.container`` request twice. On a host the provisioning step below has
just brought up, ``web-01`` already exists but not with its ``lxc.environment``
entry, so the first writes that through the raw-config spool-and-install path
and the second is an apply-phase no-op once the container reaches that state;
on a host with no container at all, the first creates it from the
``download`` template and starts it.

Classic LXC is not installed out of the box, so this example provisions it
itself before deploying: ``main`` awaits ``provision_lxc`` from the sibling
``provision_lxc.py``, which installs the tools, brings up the ``lxcbr0``
bridge the default container config names, and creates and starts the same
``web-01`` through this very operation -- idempotently, so a provisioned host
plans no change beyond the config entry. The requests ride under ``sudo=True``
because container creation and root-owned config writes need host privilege,
and under ``when=is_lxc_host`` because classic LXC has no bridge on the Alpine
demo host. ``run`` closes the connections it opens.

Run it with::

    uv run python examples/modules/lxc/lxc_container.py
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
    lxc,
    op,
    run,
    validate_inventory,
)

# The classic LXC provisioning helper sits beside this script; add its
# directory to sys.path so ``import provision_lxc`` resolves whether the
# example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_lxc import drop_blocked, provision_lxc


def is_lxc_host(host: Host) -> bool:
    """``when`` guard: the host is in the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows so
    both deploy phases reach the same eligibility decision. The lxc module
    drives the liblxc tools, which ``provision_lxc.py`` installs on both
    systemd families; the ``"Alpine"`` family is skipped on purpose, because
    its demo kernel carries no ``bridge`` module for the containers' network.
    """
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the demo container exists, is configured and is running, twice."""
    for label in ("Create web-01", "Create web-01 (again)"):
        yield op(
            lxc.container,
            name=label,
            container_name="web-01",
            template="download",
            template_args=("-d", "debian", "-r", "bookworm", "-a", "amd64"),
            config=("lxc.environment=REEMOTE_DEMO=A",),
            running=True,
            sudo=True,
            when=is_lxc_host,
        )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)

        # Classic LXC is not installed out of the box on either provisioning
        # family, so the example provisions it -- and the web-01 container this
        # deploy works on -- before anything is planned (see provision_lxc.py).
        print("== Provisioning classic LXC (provision_lxc.py) ==")
        blocked = await provision_lxc(inventory)
        # A host whose kernel cannot carry the bridge was set aside before any
        # package was installed; drop it from the entries this example drives.
        entries = drop_blocked(inventory, blocked)
        if not entries:
            print("== No host can carry the LXC bridge; nothing to do ==")
            return
        plans, report, _hosts = await run(entries, deploy, dry=True)
        print("== Plan (dry run) ==")
        print(format_plan(plans))
        assert report is None
        plans, report, _hosts = await run(entries, deploy)
        print("\n== Apply log ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError, ValueError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
