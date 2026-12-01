# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Invert a zone's ICMP block list with ``firewalld.icmp_block_inversion``.

This is a *usage* example, not part of the library. It drives reemote's
prepare/apply model over a **real SSH transport** (asyncssh), reading and
validating ``inventory.json`` from the current working directory. Unlike the
pytest suite, it uses ``Host.from_inventory`` rather than ``SimulatedHost``.

Normally firewalld's ICMP block list names types to block. With
``icmp_block_inversion`` enabled, the same list becomes an **allow list**:
every unlisted ICMP type is blocked. The example enables inversion on the
built-in ``drop`` zone, which is normally unbound. ``firewalld.icmp_block``
manages the entries; this operation manages only their interpretation.
Idempotence reads ``FirewalldZones.icmp_block_inversion`` in each configuration
scope. The default ``permanent=True`` dual-applies, permanent first;
``enabled=False`` restores the normal block-list interpretation. The script
yields the same request twice so the apply phase shows a change followed by a
no-op through its fresh fact cache.

Every request carries the static ``when=is_redhat`` guard and the mutating
requests use ``sudo=True``. The demo hosts ship without firewalld, so an
idempotent prerequisite deploy installs the package and starts/enables the
daemon first.

The script restores the captured inversion state in both scopes and returns
the daemon to its original running/enabled state from a ``finally`` block.
The firewalld package stays installed as a prerequisite. **Do not bind traffic
you need to the ``drop`` zone while inversion is enabled**: its normally empty
list then blocks all ICMP types for that traffic.

Run it with::

    uv run python examples/modules/firewalld/firewalld_icmp_block_inversion.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    FirewalldZones,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    dnf,
    firewalld,
    format_log,
    format_plan,
    gather_action,
    gather_fact,
    op,
    run,
    systemd,
    validate_inventory,
)

ZONE = "drop"
ENABLED = True

# Static snapshots make the restore generator deterministic across phases.
ORIGINAL_DAEMON: dict[str, tuple[bool, bool]] = {}
ORIGINAL_INVERSION: dict[str, dict[bool, bool]] = {}


def is_redhat(host: Host) -> bool:
    """Eligibility reads only static inventory data, never mutable facts."""
    return host.family == "RedHat"


async def probe_daemon(hosts: list[Host]) -> None:
    """Capture the daemon state before the prerequisite install starts it."""
    results = await gather_action(
        hosts,
        Shell,
        command=(
            "systemctl is-active firewalld 2>/dev/null; "
            "systemctl is-enabled firewalld 2>/dev/null; true"
        ),
    )
    for name, result in results.items():
        lines = result["stdout"].splitlines()
        ORIGINAL_DAEMON[name] = ("active" in lines, "enabled" in lines)


def install(host: Host) -> Generator[OperationRequest]:
    """Install firewalld and start/enable the daemon the deploy needs."""
    yield op(
        dnf.packages,
        name="Install firewalld",
        packages=("firewalld",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        systemd.service,
        name="Start and enable firewalld",
        service="firewalld",
        running=True,
        enabled=True,
        sudo=True,
        when=is_redhat,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Enable inversion twice, demonstrating change-then-no-op on apply."""
    yield op(
        firewalld.icmp_block_inversion,
        name=f"Invert the ICMP list on {ZONE}",
        zone=ZONE,
        enabled=ENABLED,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        firewalld.icmp_block_inversion,
        name=f"Re-ensure ICMP inversion on {ZONE} (no-op)",
        zone=ZONE,
        enabled=ENABLED,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Restore only captured state; hosts never captured build nothing."""
    scopes = ORIGINAL_INVERSION.get(host.name, {})
    for permanent in (True, False):
        if permanent in scopes and scopes[permanent] != ENABLED:
            scope = "permanent" if permanent else "runtime"
            yield op(
                firewalld.icmp_block_inversion,
                name=f"Restore {scope} ICMP inversion on {ZONE}",
                zone=ZONE,
                enabled=scopes[permanent],
                permanent=permanent,
                sudo=True,
                when=is_redhat,
            )
    daemon = ORIGINAL_DAEMON.get(host.name)
    if daemon is not None and daemon != (True, True):
        running, enabled = daemon
        yield op(
            systemd.service,
            name="Restore the firewalld daemon state",
            service="firewalld",
            running=running,
            enabled=enabled,
            sudo=True,
            when=is_redhat,
        )


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
        await probe_daemon(hosts)
        print("\n== Original daemon state ==")
        print(json.dumps({name: list(state) for name, state in ORIGINAL_DAEMON.items()}))

        await run(inventory, install)

        # Capture both scopes after the daemon is available, before the demo.
        for permanent in (True, False):
            captured = await gather_fact(hosts, FirewalldZones, permanent=permanent)
            for name, records in captured.items():
                record = records.get(ZONE)
                if record is not None:
                    ORIGINAL_INVERSION.setdefault(name, {})[permanent] = record[
                        "icmp_block_inversion"
                    ]
        print("\n== Original ICMP inversion state ==")
        print(json.dumps(ORIGINAL_INVERSION))

        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
        if ORIGINAL_DAEMON:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
