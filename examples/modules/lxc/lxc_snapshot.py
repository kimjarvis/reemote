# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: create a classic LXC container snapshot.

This is a *usage* example, not part of the library. It reads the inventory file
named by ``--inventory`` (e.g. ``inventory.json``) and validates it up front with
``validate_inventory``. The container ``web-01`` is created by the standalone
provisioning helper. Snapshot creation is stateless because ``lxc-snapshot``
generates the snapshot name: every deployment runs ``lxc-snapshot -n web-01``.
Use ``present=False`` with an explicit ``snapshot_name`` for idempotent
deletion.

A directory-backed container has no copy-on-write storage to point a snapshot
at, so ``lxc-snapshot`` makes a copy-clone and refuses a running original unless
``--allowrunning`` is passed -- which reemote's operation deliberately does not.
The deploy therefore stops ``web-01`` with ``lxc.state(running=False)`` first,
an apply-phase no-op on a container an earlier run already stopped, and only
then snapshots it.

**Host prerequisite.** Classic LXC and the shared ``web-01`` fixture are assumed
already provisioned: run the standalone, non-rendered ``provision_lxc.py
--inventory inventory.json --present True`` first. It installs the liblxc tools
(``lxc`` and ``lxc-templates`` on Ubuntu; ``epel-release``, ``lxc``,
``lxc-templates`` and ``dnsmasq`` on RedHat), brings up ``lxc-net`` and the
``lxcbr0`` bridge the default container config names, and creates and starts the
``web-01`` this snapshot is taken of. This example does not provision it, does
not call the provisioning action, and only imports utility functions
(``SUPPORTED_FAMILIES``, ``blocked_hosts``, ``drop_blocked``,
``inventory_parser``).

Both requests ride under ``sudo=True`` because snapshots need host privilege,
and under ``when=is_lxc_host`` against ``SUPPORTED_FAMILIES`` -- Ubuntu and
RedHat only -- because classic LXC has no bridge on the Alpine demo host. The
read-only capability probe ``blocked_hosts`` asks each RedHat host whether its
running kernel can load the modules ``lxc-net`` needs; a host that answers no is
dropped by ``drop_blocked`` and named on its own ``== Skipped ... ==`` line.
``main`` prints a dry-run plan and then the apply log; ``--check`` stops after
the plan and changes nothing.

The example is self-restoring: a cleanup wave in ``finally`` runs even after a
failed apply. Because ``lxc-snapshot`` generates the name, the cleanup cannot
name the snapshot statically: it reads ``Which("lxc-ls")``, ``LxcContainers`` and
``LxcSnapshots`` barriers, deletes every snapshot of ``web-01`` with
``lxc.snapshot(present=False)``, and then starts ``web-01`` again with
``lxc.state(running=True)``, so the shared container is left as provisioned.
``--check`` never runs that cleanup because nothing was applied.

Run it with::

    uv run python examples/modules/lxc/lxc_snapshot.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    LxcContainers,
    LxcSnapshots,
    OperationRequest,
    PrivilegeError,
    StageItem,
    Which,
    fact,
    format_log,
    format_plan,
    format_waves,
    lxc,
    op,
    run,
    run_waves,
    validate_inventory,
)

# The classic LXC provisioning helper sits beside this script; add its
# directory to sys.path so ``import provision_lxc`` resolves whether the
# example is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_lxc import (
    SUPPORTED_FAMILIES,
    blocked_hosts,
    drop_blocked,
    inventory_parser,
)


def is_lxc_host(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact, and
    stays a stable module-level function -- the two rules every ``when``
    predicate follows so both deploy phases reach the same skip decision. These
    are the families ``provision_lxc.py`` provisions classic LXC on; on the
    Alpine demo host the kernel ships no ``bridge`` module, so the driver skips
    every request.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Stop the demo container, then create one automatically named snapshot."""
    yield op(
        lxc.state,
        name="Stop web-01 for the snapshot",
        container_name="web-01",
        running=False,
        sudo=True,
        when=is_lxc_host,
    )
    yield op(
        lxc.snapshot,
        name="Snapshot web-01",
        container_name="web-01",
        sudo=True,
        when=is_lxc_host,
    )


def cleanup(host: Host) -> Generator[StageItem, Any]:
    """Remove the snapshot(s) of ``web-01`` and start it again.

    Leads with fact barriers because the automatically generated snapshot name
    cannot be known before the host is asked: ``Which`` guards a torn-down host
    where the liblxc tools are gone, ``LxcContainers`` guards a host whose
    fixture is absent, and ``LxcSnapshots`` names what ``lxc-snapshot`` created.
    Each deletion and the restart are guarded by ``is_lxc_host`` like the demo
    requests, so every host in the wave ends on the provisioned baseline.
    """
    if not (yield fact(Which, "lxc-ls")):
        return
    containers = yield fact(LxcContainers, sudo=True)
    if "web-01" not in containers:
        return
    snapshots = yield fact(LxcSnapshots, "web-01", sudo=True)
    for snapshot_name in snapshots:
        yield op(
            lxc.snapshot,
            name=f"Remove the {snapshot_name} snapshot of web-01",
            container_name="web-01",
            snapshot_name=snapshot_name,
            present=False,
            sudo=True,
            when=is_lxc_host,
        )
    yield op(
        lxc.state,
        name="Restart web-01 after the snapshot",
        container_name="web-01",
        running=True,
        sudo=True,
        when=is_lxc_host,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        blocked = await blocked_hosts(inventory)
        entries = drop_blocked(inventory, blocked)
        if not entries:
            print("== No host can carry the LXC bridge; nothing to do ==")
            return

        plans, _, _ = await run(entries, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            _, report, _ = await run(entries, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Undo the demo whatever happened above -- the shared container must
            # come back as the sweep found it. A cleanup failure must not
            # replace the apply error: print it and exit non-zero only when the
            # apply succeeded.
            print("\n== Cleaning up the example snapshot ==")
            try:
                cleanup_report, _hosts = await run_waves(entries, cleanup)
                print(format_waves(cleanup_report))
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, ValueError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
