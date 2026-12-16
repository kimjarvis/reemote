# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage the Fluent Bit service on real Ubuntu and RedHat hosts.

``fluent_bit.service`` selects systemd or OpenRC from the host's init-system
fact; both families this example targets ship systemd, so its requests take the
``systemctl`` path. It yields only state changes: this request starts a stopped
service and enables it at boot, while an already-active enabled service yields
nothing. ``restarted=True`` can request an explicit restart of an already-running
service, and ``running=False`` with ``enabled=False`` stops and disables it.

The deploy walks the operation through its states: enable and start the service,
repeat the request as a no-op, request an explicit restart of the running
service, stop and disable it, and repeat the stop/disable request as a no-op.

**Host prerequisite.** The example assumes Fluent Bit is already provisioned on
the target hosts: run the standalone
``provision_fluent_bit.py --inventory inventory.json --present True`` first, so
there is a real ``fluent-bit`` unit to reconcile instead of a "unit not found"
error (issue #107's tool-path assumption). It does not provision Fluent Bit
itself and only imports utility constants and functions from the helper.

Every request carries ``when=is_fluent_bit_host``: the guard admits only the
Ubuntu and RedHat families ``SUPPORTED_FAMILIES`` lists -- the two officially
supported Fluent Bit Linux package targets -- and skips other hosts such as
Alpine, which is not officially supported (musl libc, no vendor package lane), so
there is no package-owned unit to reconcile there. An Alpine host renders as
``[skipped: when guard is_fluent_bit_host]`` and is never contacted.

The script snapshots whether the ``fluent-bit`` service was active and enabled at
boot before deploying. A state other than ``active``/``inactive`` fails the
snapshot instead of being treated as stopped. The example is self-restoring: a
cleanup deploy in ``finally`` restores the captured running and enable state,
even after a failed apply, so the shared host is left as found; ``--check`` never
runs it.

The example prints a dry-run plan and then applies it (``--check`` stops after
the plan without changing any host). ``run`` closes its SSH connections, and the
pytest suite never executes this script against the network.

Run it with::

    uv run python examples/modules/fluent_bit/fluent_bit_service.py --inventory inventory.json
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
    SystemdServiceEnabled,
    SystemdServiceState,
    fluent_bit,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The Fluent Bit provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_fluent_bit`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_fluent_bit import SUPPORTED_FAMILIES, inventory_parser

SERVICE_NAME = "fluent-bit"

# Only states whose running half is unambiguous may be snapshotted; anything else
# (None when systemctl cannot be read, failed, activating, ...) fails the
# snapshot closed rather than guessing "not running".
SNAPSHOT_SERVICE_STATES = ("active", "inactive")


class SnapshotError(RuntimeError):
    """Raised when a host's service state cannot be snapshotted safely."""


def is_fluent_bit_host(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact --
    the rule every ``when`` predicate follows so the guard stays stable. The unit
    managed here belongs to a package Fluent Bit publishes for Ubuntu and the Red
    Hat family only, so an Alpine host is skipped on purpose and never contacted.
    """
    return host.family in SUPPORTED_FAMILIES


# Per-host pre-deployment service state: (was active, was enabled). Empty at
# import time so the offline harness can drain ``restore_deploy`` without
# connecting.
ORIGINAL_SERVICE: dict[str, tuple[bool, bool]] = {}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Enable and start, no-op, restart, stop and disable, no-op."""
    yield op(
        fluent_bit.service,
        name="Enable and start Fluent Bit",
        service=SERVICE_NAME,
        running=True,
        enabled=True,
        sudo=True,
        when=is_fluent_bit_host,
    )
    yield op(
        fluent_bit.service,
        name="Enable and start Fluent Bit (no-op)",
        service=SERVICE_NAME,
        running=True,
        enabled=True,
        sudo=True,
        when=is_fluent_bit_host,
    )
    yield op(
        fluent_bit.service,
        name="Restart Fluent Bit",
        service=SERVICE_NAME,
        running=True,
        restarted=True,
        enabled=None,
        sudo=True,
        when=is_fluent_bit_host,
    )
    yield op(
        fluent_bit.service,
        name="Stop and disable Fluent Bit",
        service=SERVICE_NAME,
        running=False,
        enabled=False,
        sudo=True,
        when=is_fluent_bit_host,
    )
    yield op(
        fluent_bit.service,
        name="Stop and disable Fluent Bit (no-op)",
        service=SERVICE_NAME,
        running=False,
        enabled=False,
        sudo=True,
        when=is_fluent_bit_host,
    )


async def _snapshot_original(hosts: list[Host]) -> dict[str, tuple[bool, bool]]:
    """Snapshot the fluent-bit service running and enable state."""
    states = await gather_fact(hosts, SystemdServiceState, SERVICE_NAME)
    enabled_states = await gather_fact(hosts, SystemdServiceEnabled, SERVICE_NAME)
    snapshot: dict[str, tuple[bool, bool]] = {}
    for host in hosts:
        state = states.get(host.name)
        if state not in SNAPSHOT_SERVICE_STATES:
            raise SnapshotError(
                f"{host.name}: cannot determine {SERVICE_NAME} running state: "
                f"{state!r}"
            )
        snapshot[host.name] = (
            state == "active",
            bool(enabled_states.get(host.name)),
        )
    return snapshot


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Restore the captured fluent-bit service running and enable state."""
    state = ORIGINAL_SERVICE.get(host.name)
    if state is None:
        return
    was_running, was_enabled = state
    yield op(
        fluent_bit.service,
        name="Restore the Fluent Bit service state",
        service=SERVICE_NAME,
        running=was_running,
        enabled=was_enabled,
        sudo=True,
        when=is_fluent_bit_host,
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
        hosts = [host for host in all_hosts if is_fluent_bit_host(host)]
        skipped = [host.name for host in all_hosts if not is_fluent_bit_host(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_fluent_bit_host): "
                + ", ".join(skipped)
                + " =="
            )
        snapshot = await _snapshot_original(hosts)
        ORIGINAL_SERVICE.clear()
        ORIGINAL_SERVICE.update(snapshot)

        plans, _, _ = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            _, report, _ = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Restore the service state whatever happened above -- the shared
            # host must come back as the sweep found it. A cleanup failure must
            # not replace the apply error: print it and exit non-zero only when
            # the apply succeeded.
            print("\n== Cleaning up the example Fluent Bit service state ==")
            try:
                _, cleanup_report, _ = await run(inventory, restore_deploy)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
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
    except (CommandError, HostConnectionError, PrivilegeError, SnapshotError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command; SnapshotError reports
        # an ambiguous service state. Print it and exit non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
