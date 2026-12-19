# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reconcile Tailscale routing, exit-node, DNS, shields and SSH preferences.

The deploy exercises each ``tailscale.configure_node`` preference against
``TailscalePrefs`` and uses ``tailscale set`` for only the changed flags,
repeating every transition so the second request is a no-op during apply. It
covers subnet routes, exit-node mode with its implicit default routes
(``0.0.0.0/0`` and ``::/0``), explicit route clearing while exit-node mode stays
enabled, ``accept_dns``, ``shields_up``, ``accept_routes`` and Tailscale SSH,
then disables exit-node mode and clears the default routes again. Read the target
hosts from the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
and validate it up front with ``validate_inventory``; ``--check`` stops after
the dry plan and makes no host changes. Before planning, the script snapshots
each host's ``TailscalePrefs``, and its restore pass puts back every preference
this example touches whatever happened above. A restore failure never replaces
the deploy's own error, and a restore failure after a successful run exits
non-zero.

This example assumes Tailscale is already provisioned on the hosts: run the
standalone ``provision_tailscale.py --inventory inventory.json --present True``
first. This example does not provision it; it only imports utility functions
from that script. The daemon being present is not enough: nodes must already be
members of the tailnet, because ``tailscale set`` refuses on a node that is not
``Running``. When a node is not ``Running`` and ``TAILSCALE_AUTH_KEY`` is set,
the example authenticates it first; without a key those hosts are skipped.
Enabling Tailscale SSH can interrupt a management connection carried over
Tailscale.

Run it with::

    uv run python examples/modules/tailscale/tailscale_configure_node.py --inventory inventory.json
"""

import asyncio
import json
import os
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationError,
    OperationRequest,
    PrivilegeError,
    TailscalePrefs,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    tailscale,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_tailscale`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_tailscale import inventory_parser, privilege_kwargs

# The documentation subnet route, a module-level tuple so the request kwargs
# stay hashable.
ROUTES = ("192.0.2.0/24",)

AUTH_KEY: str | None = os.environ.get("TAILSCALE_AUTH_KEY") or None
HOSTNAME: str | None = os.environ.get("TAILSCALE_HOSTNAME") or None
LOGIN_SERVER: str | None = os.environ.get("TAILSCALE_LOGIN_SERVER") or None
ADVERTISE_TAGS: tuple[str, ...] = tuple(
    tag.strip()
    for tag in os.environ.get("TAILSCALE_ADVERTISE_TAGS", "").split(",")
    if tag.strip()
)


def authenticate(host: Host) -> Generator[OperationRequest]:
    """Enroll a node that is not yet Running, when an auth key is available."""
    yield op(
        tailscale.ensure_authenticated,
        name="Authenticate Tailscale node",
        auth_key=AUTH_KEY,
        hostname=HOSTNAME,
        login_server=LOGIN_SERVER,
        advertise_tags=ADVERTISE_TAGS,
        **privilege_kwargs(host.family),
    )


async def snapshot_backend_states(
    inventory: list[dict[str, Any]],
) -> dict[str, str]:
    """Return each host's Tailscale backend state before configuring it."""
    states: dict[str, str] = {}
    by_family: dict[str, list[dict[str, Any]]] = {}
    for entry in inventory:
        by_family.setdefault(entry["family"], []).append(entry)
    for family, entries in by_family.items():
        hosts = [Host.from_inventory(entry) for entry in entries]
        try:
            results = await gather_fact(
                hosts, tailscale.TailscaleStatus, **privilege_kwargs(family)
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for entry in entries:
            status = results[entry["host"]]
            states[entry["host"]] = str(status.get("backend_state", "Unknown"))
    return states


async def snapshot_prefs(
    inventory: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Return every host's Tailscale preferences before anything changes."""
    snapshot: dict[str, dict[str, Any]] = {}
    by_family: dict[str, list[dict[str, Any]]] = {}
    for entry in inventory:
        by_family.setdefault(entry["family"], []).append(entry)
    for family, entries in by_family.items():
        hosts = [Host.from_inventory(entry) for entry in entries]
        try:
            results = await gather_fact(
                hosts, TailscalePrefs, **privilege_kwargs(family)
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for entry in entries:
            snapshot[entry["host"]] = results[entry["host"]]
    return snapshot


def deploy(host: Host) -> Generator[OperationRequest]:
    """Walk each preference transition twice to show apply idempotence."""
    become = privilege_kwargs(host.family)
    for name in ("Configure Tailscale node", "Configure Tailscale node again"):
        yield op(
            tailscale.configure_node,
            name=name,
            advertise_routes=ROUTES,
            accept_routes=True,
            ssh=True,
            **become,
        )
    for name in (
        "Advertise Tailscale exit node",
        "Advertise Tailscale exit node again",
    ):
        yield op(
            tailscale.configure_node,
            name=name,
            advertise_routes=ROUTES,
            advertise_exit_node=True,
            **become,
        )
    for name in (
        "Clear explicit routes with exit node",
        "Clear explicit routes with exit node again",
    ):
        yield op(
            tailscale.configure_node,
            name=name,
            advertise_routes=(),
            advertise_exit_node=True,
            **become,
        )
    for name in (
        "Configure Tailscale DNS and shields",
        "Configure Tailscale DNS and shields again",
    ):
        yield op(
            tailscale.configure_node,
            name=name,
            accept_dns=False,
            shields_up=True,
            **become,
        )
    for name in (
        "Disable exit node and clear routes",
        "Disable exit node and clear routes again",
    ):
        yield op(
            tailscale.configure_node,
            name=name,
            advertise_routes=(),
            advertise_exit_node=False,
            **become,
        )


def build_restore_deploy(
    snapshot: dict[str, dict[str, Any]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the restore deploy from the preferences captured before planning.

    Both phases close over the same frozen snapshot, so the requests they build
    agree by construction; a host the snapshot skipped yields nothing.
    """

    def restore_deploy(host: Host) -> Generator[OperationRequest]:
        prior = snapshot.get(host.name)
        if prior is None:
            return
        yield op(
            tailscale.configure_node,
            name="Restore Tailscale preferences",
            advertise_routes=tuple(prior.get("advertise_routes") or ()),
            advertise_exit_node=bool(prior.get("advertise_exit_node", False)),
            accept_routes=bool(prior.get("accept_routes", False)),
            accept_dns=bool(prior.get("accept_dns", False)),
            shields_up=bool(prior.get("shields_up", False)),
            ssh=bool(prior.get("ssh_enabled", False)),
            **privilege_kwargs(host.family),
        )

    return restore_deploy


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

        original_prefs = await snapshot_prefs(inventory)
        print("\n== Original preferences (captured for the restore pass) ==")
        print(json.dumps(original_prefs, indent=2))

        states = await snapshot_backend_states(inventory)
        not_running = [
            entry for entry in inventory if states.get(entry["host"]) != "Running"
        ]
        if not_running and AUTH_KEY and not args.check:
            print("\n== Authenticate Tailscale nodes not yet Running ==")
            auth_plans, _, _auth_hosts = await run(not_running, authenticate, dry=True)
            print(format_plan(auth_plans))
            auth_plans, auth_report, _auth_hosts = await run(not_running, authenticate)
            assert auth_report is not None
            print(format_log(auth_report))
            not_running = []

        eligible = inventory
        if not_running:
            skipped = ", ".join(entry["host"] for entry in not_running)
            print(
                f"\n== Skipping unauthenticated hosts (not Running): {skipped} =="
            )
            skip_names = {entry["host"] for entry in not_running}
            eligible = [
                entry for entry in inventory if entry["host"] not in skip_names
            ]

        restore = build_restore_deploy(original_prefs)

        # --dry: prepare phase only. Facts are gathered over SSH (read-only) so
        # the plan reflects each host's real pre-deployment state; no mutating
        # command is sent.
        plans, _, _hosts = await run(eligible, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(eligible, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Restore the touched preferences whatever happened above. A restore
            # failure must not replace the deploy's own error: print it and exit
            # non-zero only when the deploy itself succeeded.
            print("\n== Restore pass (undo the example) ==")
            try:
                await run(eligible, restore)
            except Exception as exc:
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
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
    except (
        CommandError,
        HostConnectionError,
        OperationError,
        PrivilegeError,
    ) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
