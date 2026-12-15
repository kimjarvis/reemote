# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage the logrotate systemd timer in both directions.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``.
2. Build the deploy script as a generator yielding ``logrotate.service``
   requests, each guarded by ``when=is_systemd_host``. The operation is systemd
   only: on the ``Alpine`` hosts, which boot OpenRC and rotate through a cron
   job the ``openrc``/``crontab`` modules manage instead, every request is
   planned as skipped rather than failing with ``doas: systemctl: command not
   found``. Privileged execution therefore uses ``sudo=True`` on every host the
   deploy actually reaches.
3. Snapshot each systemd host's prior ``logrotate.timer`` running and enabled
   state before planning; a running state other than ``active``/``inactive`` or
   an enabled state other than ``enabled``/``disabled`` fails the snapshot
   instead of being guessed.
4. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan, so it previews without changing the
   timer). A cleanup deploy in a ``finally`` block restores the captured
   running and enabled state; ``--check`` never runs that cleanup.

``logrotate.service`` reconciles the running and enabled state of
``logrotate.timer``. The deploy first requests ``running=True, enabled=True``
twice, so the start/enable commands run only when the timer differs from the
desired state and the repeat is a no-op. It then requests ``running=False,
enabled=False`` twice, exercising the stop/disable branch and its no-op repeat.
The cleanup deploy restores the snapshotted state, so a host whose timer was
stopped or disabled before the example also comes back stopped or disabled.

This example assumes logrotate is already provisioned on every host: run the
standalone ``provision_logrotate.py --inventory inventory.json --present True``
first -- the package brings the ``logrotate.timer`` unit this operation
reconciles. The module never installs its tool, so this example does not
provision it.

Run it with::

    uv run python examples/modules/logrotate/logrotate_service.py --inventory inventory.json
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
    SystemdUnitProperties,
    format_log,
    format_plan,
    gather_fact,
    logrotate,
    op,
    run,
    validate_inventory,
)

# The logrotate provisioning helper sits beside this script; add its directory
# to sys.path so ``import provision_logrotate`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_logrotate import inventory_parser


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families whose logrotate timer is a systemd unit.

    Reads only static inventory data (``host.family``), never a mutable fact, so
    the prepare and apply phases reach the same eligibility decision. The
    ``Alpine`` family boots OpenRC and rotates through cron, where
    ``systemctl`` -- and therefore ``logrotate.timer`` -- does not exist.
    """
    return host.family in {"Ubuntu", "RedHat"}


SERVICE_NAME = "logrotate.timer"

# Only states whose running half is unambiguous may be snapshotted; anything
# else (None when systemctl cannot be read, failed, activating, ...) fails the
# snapshot closed rather than guessing "not running".
SNAPSHOT_SERVICE_STATES = ("active", "inactive")

# Only boot states the operation's ``is-enabled`` probe can round-trip through
# its boolean ``enabled`` argument are accepted; anything else fails closed.
SNAPSHOT_ENABLED_STATES = ("enabled", "disabled")


class SnapshotError(RuntimeError):
    """Raised when a host's timer state cannot be snapshotted safely."""


# Per-host pre-deployment timer state: (was active, was enabled). Empty at
# import time so the offline harness can drain ``cleanup`` without connecting.
ORIGINAL_SERVICE: dict[str, tuple[bool, bool]] = {}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the timer runs and is enabled, then stop and disable it.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases. The first pair shows convergence of the start/enable direction (the
    repeat is a no-op); the second pair exercises the stop/disable direction and
    its no-op repeat. ``cleanup`` restores the snapshotted state afterwards.
    """
    for label in ("Ensure logrotate timer", "Ensure logrotate timer (again)"):
        yield op(
            logrotate.service,
            name=label,
            running=True,
            enabled=True,
            sudo=True,
            when=is_systemd_host,
        )
    for label in (
        "Stop and disable logrotate timer",
        "Stop and disable logrotate timer (again)",
    ):
        yield op(
            logrotate.service,
            name=label,
            running=False,
            enabled=False,
            sudo=True,
            when=is_systemd_host,
        )


async def _snapshot_original(hosts: list[Host]) -> dict[str, tuple[bool, bool]]:
    """Snapshot the logrotate.timer running and enable state."""
    if not hosts:
        return {}
    properties = await gather_fact(hosts, SystemdUnitProperties, SERVICE_NAME)
    snapshot: dict[str, tuple[bool, bool]] = {}
    for host in hosts:
        values = properties.get(host.name) or {}
        state = values.get("ActiveState")
        if state not in SNAPSHOT_SERVICE_STATES:
            raise SnapshotError(
                f"{host.name}: cannot determine {SERVICE_NAME} running state: "
                f"{state!r}"
            )
        unit_file_state = values.get("UnitFileState")
        if unit_file_state not in SNAPSHOT_ENABLED_STATES:
            raise SnapshotError(
                f"{host.name}: cannot determine {SERVICE_NAME} enabled state: "
                f"{unit_file_state!r}"
            )
        snapshot[host.name] = (
            state == "active",
            unit_file_state == "enabled",
        )
    return snapshot


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Restore the snapshotted logrotate timer running and enabled state."""
    state = ORIGINAL_SERVICE.get(host.name)
    if state is None:
        return
    was_running, was_enabled = state
    yield op(
        logrotate.service,
        name="Restore logrotate timer state",
        running=was_running,
        enabled=was_enabled,
        sudo=True,
        when=is_systemd_host,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_systemd_host(host)]
        skipped = [host.name for host in all_hosts if not is_systemd_host(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_systemd_host): "
                + ", ".join(skipped)
                + " =="
            )
        ORIGINAL_SERVICE.clear()
        snapshot = await _snapshot_original(hosts)
        ORIGINAL_SERVICE.update(snapshot)

        # --dry: prepare phase only. The timer state probes are read-only, so
        # the plan reflects each systemd host's real state; Alpine hosts are
        # planned as skipped by the when guard.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        ok = False
        try:
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Restore the timer whatever happened above -- the shared host must
            # come back as the sweep found it. A cleanup failure must not
            # replace the deploy's own error: print it and exit non-zero only
            # when the deploy itself succeeded.
            print("\n== Restoring the logrotate timer ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError, SnapshotError) as exc:
        # Host-level failures are typed errors naming the host and command;
        # SnapshotError reports an ambiguous timer state. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
