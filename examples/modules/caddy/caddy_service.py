# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reconcile ``caddy.service`` with the ``caddy.service`` operation.

The deploy exercises the operation's parameters: ensure running and enabled, a
repeat request that converges as a no-op, an explicit restart (``restarted=True``),
an explicit reload (``reloaded=True``), then stop and disable (``running=False``,
``enabled=False``) and a repeat that converges. Every request is guarded by
``when=is_systemd_host`` because the ``Alpine`` hosts boot OpenRC, where
``systemctl`` is absent and the unit has no state to compare, so they are planned
as skipped instead of raising ``CommandNotFoundError``.

The example assumes the supporting software is already present: run the
standalone ``provision_caddy.py --inventory inventory.json --present True``
first. It does not provision Caddy itself and only imports utility functions
from that script. It is self-restoring: ``main`` snapshots each systemd host's
running and enabled state before planning, and a cleanup deploy in ``finally``
returns the service to that original state (a cleanup failure never masks the
apply error and exits non-zero only when the apply succeeded). ``--check`` stops
after the dry plan and never runs cleanup.

Run it with::

    uv run python examples/modules/caddy/caddy_service.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CaddyServiceEnabled,
    CaddyServiceState,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    caddy,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_caddy`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_caddy import inventory_parser

# Per-host original ``(running, enabled)`` state, filled by ``main`` before
# either phase and never mutated afterwards. Offline the mapping is empty.
ORIGINAL_SERVICE: dict[str, tuple[bool, bool]] = {}


def is_systemd_host(host: Host) -> bool:
    """Keep the example on the families whose Caddy unit is managed by systemd.

    Reads only static inventory data (``host.family``), never a mutable fact, so
    the prepare and apply phases reach the same eligibility decision. The
    ``Alpine`` family boots OpenRC, where ``systemctl`` -- and therefore
    ``caddy.service`` -- does not exist.
    """
    return host.family in {"Ubuntu", "RedHat"}


async def snapshot_service(hosts: list[Host]) -> None:
    """Record each host's original ``caddy`` running/enabled state."""
    if not hosts:
        return
    states = await gather_fact(hosts, CaddyServiceState)
    enabled = await gather_fact(hosts, CaddyServiceEnabled)
    for host in hosts:
        ORIGINAL_SERVICE[host.name] = (
            states[host.name] == "active",
            bool(enabled[host.name]),
        )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise start/enable, restart, reload and stop/disable."""
    yield op(
        caddy.service,
        name="Ensure Caddy running and enabled",
        sudo=True,
        when=is_systemd_host,
    )
    yield op(
        caddy.service,
        name="Verify running and enabled (no-op)",
        sudo=True,
        when=is_systemd_host,
    )
    yield op(
        caddy.service,
        name="Restart Caddy",
        restarted=True,
        sudo=True,
        when=is_systemd_host,
    )
    yield op(
        caddy.service,
        name="Reload Caddy",
        reloaded=True,
        sudo=True,
        when=is_systemd_host,
    )
    yield op(
        caddy.service,
        name="Stop and disable Caddy",
        running=False,
        enabled=False,
        sudo=True,
        when=is_systemd_host,
    )
    yield op(
        caddy.service,
        name="Verify stopped and disabled (no-op)",
        running=False,
        enabled=False,
        sudo=True,
        when=is_systemd_host,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Restore the captured running/enabled state of ``caddy.service``."""
    original = ORIGINAL_SERVICE.get(host.name)
    if original is None:
        return
    running, enabled = original
    yield op(
        caddy.service,
        name="Restore caddy.service state",
        service="caddy.service",
        running=running,
        enabled=enabled,
        sudo=True,
        when=is_systemd_host,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    all_hosts: list[Host] = []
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
        await snapshot_service(hosts)
        print("\n== Original caddy.service state (captured for cleanup) ==")
        print(
            json.dumps(
                {
                    name: {"running": running, "enabled": enabled_state}
                    for name, (running, enabled_state) in ORIGINAL_SERVICE.items()
                }
            )
        )

        plans, _, _ = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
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
            print("\n== Restoring caddy.service state ==")
            try:
                _, cleanup_report, _ = await run(inventory, cleanup)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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
        await asyncio.gather(*(host.aclose() for host in all_hosts))


if __name__ == "__main__":
    asyncio.run(main())
