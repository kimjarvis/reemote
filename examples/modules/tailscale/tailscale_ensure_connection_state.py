# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Ensure Tailscale nodes connect and disconnect, twice each.

The first pair of requests runs ``tailscale up`` only for nodes that are not
running; the second request in the pair is a no-op after the first applies. The
second pair then runs ``tailscale down`` for running nodes and repeats it as a
no-op, so both ``present=True`` and ``present=False`` are demonstrated. This
manages connection state only. Read the target hosts from the inventory file
named by ``--inventory`` (e.g. ``inventory.json``) and validate it up front with
``validate_inventory``; ``--check`` stops after the dry plan and makes no host
changes.

This example assumes Tailscale is already provisioned on the hosts: run the
standalone ``provision_tailscale.py --inventory inventory.json --present True``
first. This example does not provision it; it only imports utility functions
from that script. Provisioning installs the client for each host's family and
starts the daemon but does not authenticate -- on a logged-out node ``tailscale
up`` prints a login URL and waits, so run ``tailscale_ensure_authenticated.py``
with a key for unattended first-time setup. That wait is why the script also
awaits ``refuse_interactive_login`` below: it reads ``TailscaleStatus`` once and
exits naming the nodes that have never enrolled, rather than sending an ``up``
that sits until the caller's budget expires. The same status read records each
host's starting backend state, so the restore pass after a real apply puts every
node back in its original connected state: ``present=True`` for a node that was
originally ``Running`` and ``present=False`` for any other state. A restore
failure never replaces the deploy's own error, and a restore failure after a
successful run exits non-zero. The elevation is family-aware, with no ``when``
guard: a stock Alpine image ships no ``sudo`` at all -- only a passwordless
``doas`` -- so every request spreads ``privilege_kwargs(host.family)`` from the
sibling ``provision_tailscale.py``.

Run it with::

    uv run python examples/modules/tailscale/tailscale_ensure_connection_state.py --inventory inventory.json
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

# The one backend state whose ``up`` cannot complete on its own. A node that has
# never joined a tailnet has nothing to bring up: the CLI prints a login URL and
# waits for someone to open it in a browser, which over a non-interactive
# connection means the command neither exits nor returns. ``Stopped`` -- the
# state of a node that authenticated and was taken down -- is deliberately not
# in here: ``tailscale up`` reconnects that node by itself.
INTERACTIVE_LOGIN_STATE = "NeedsLogin"

AUTH_KEY: str | None = os.environ.get("TAILSCALE_AUTH_KEY") or None
HOSTNAME: str | None = os.environ.get("TAILSCALE_HOSTNAME") or None
LOGIN_SERVER: str | None = os.environ.get("TAILSCALE_LOGIN_SERVER") or None
ADVERTISE_TAGS: tuple[str, ...] = tuple(
    tag.strip()
    for tag in os.environ.get("TAILSCALE_ADVERTISE_TAGS", "").split(",")
    if tag.strip()
)


def authenticate(host: Host) -> Generator[OperationRequest]:
    """Enroll a node that has not yet joined a tailnet, when a key is available."""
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
    """Return each host's Tailscale backend state before connecting it."""
    hosts = [Host.from_inventory(entry) for entry in inventory]
    if not hosts:
        return {}
    try:
        statuses = await gather_fact(hosts, tailscale.TailscaleStatus)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return {
        name: str(status.get("backend_state", "Unknown"))
        for name, status in statuses.items()
    }


async def refuse_interactive_login(
    inventory: list[dict[str, Any]],
) -> dict[str, str]:
    """Stop before the deploy on a node that has never enrolled in a tailnet.

    The gate runs after the inventory is loaded and before the dry plan. It
    reads ``TailscaleStatus`` unprivileged -- the same read the sibling
    ``tailscale_tailscale_status.py`` example makes, which answers with the
    logged-out backend state on every supported family -- returns each host's
    backend state so ``main`` can build the restore pass, and refuses when a
    host reports the ``INTERACTIVE_LOGIN_STATE`` backend state above, naming
    those hosts and the example that enrolls them. Without it the request below
    is planned, sent, and blocks in ``tailscale up`` for as long as the caller's
    own budget allows, so the run reports a timeout rather than the absent
    enrolment the row actually needs; a logged-out fleet therefore fails here in
    the time one status read takes, the way ``tailscale_ensure_authenticated.py``
    exits at once when ``TAILSCALE_AUTH_KEY`` is unset.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        statuses = await gather_fact(hosts, tailscale.TailscaleStatus)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    states = {
        name: str(status.get("backend_state", "Unknown"))
        for name, status in statuses.items()
    }
    logged_out = sorted(
        name
        for name, status in statuses.items()
        if status.get("backend_state") == INTERACTIVE_LOGIN_STATE
    )
    if logged_out:
        raise SystemExit(
            f"Tailscale state is {INTERACTIVE_LOGIN_STATE!r} on "
            f"{', '.join(logged_out)}; ``tailscale up`` would wait for a browser "
            "login. Set TAILSCALE_AUTH_KEY and run "
            "tailscale_ensure_authenticated.py first, or enroll the node by hand."
        )
    return states


def deploy(host: Host) -> Generator[OperationRequest]:
    """Connect and then disconnect twice to show both present values converge."""
    become = privilege_kwargs(host.family)
    for name in ("Connect Tailscale node", "Connect Tailscale node again"):
        yield op(
            tailscale.ensure_connection_state,
            name=name,
            present=True,
            **become,
        )
    for name in ("Disconnect Tailscale node", "Disconnect Tailscale node again"):
        yield op(
            tailscale.ensure_connection_state,
            name=name,
            present=False,
            **become,
        )


def build_restore_deploy(
    states: dict[str, str],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the restore deploy from the backend states read by the gate.

    Both phases close over the same frozen mapping, so the requests agree by
    construction; a host the gate did not read yields nothing.
    """

    def restore_deploy(host: Host) -> Generator[OperationRequest]:
        state = states.get(host.name)
        if state is None:
            return
        yield op(
            tailscale.ensure_connection_state,
            name="Restore Tailscale connection state",
            present=state == "Running",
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

        original_states = await snapshot_backend_states(inventory)
        logged_out = [
            entry
            for entry in inventory
            if original_states.get(entry["host"]) == INTERACTIVE_LOGIN_STATE
        ]
        eligible = inventory
        if logged_out:
            if args.check:
                original_states = await refuse_interactive_login(inventory)
            elif AUTH_KEY is None:
                skipped = ", ".join(entry["host"] for entry in logged_out)
                print(
                    "\n== Skipping unauthenticated hosts "
                    f"(no TAILSCALE_AUTH_KEY): {skipped} =="
                )
                skip_names = {entry["host"] for entry in logged_out}
                eligible = [
                    entry for entry in inventory if entry["host"] not in skip_names
                ]
                original_states = {
                    entry["host"]: original_states[entry["host"]]
                    for entry in eligible
                }
            else:
                print("\n== Authenticate Tailscale nodes not yet enrolled ==")
                auth_plans, _, _ = await run(logged_out, authenticate, dry=True)
                print(format_plan(auth_plans))
                auth_plans, auth_report, _ = await run(logged_out, authenticate)
                assert auth_report is not None
                print(format_log(auth_report))
                original_states = await snapshot_backend_states(inventory)
                if any(
                    state == INTERACTIVE_LOGIN_STATE
                    for state in original_states.values()
                ):
                    original_states = await refuse_interactive_login(inventory)
        restore = build_restore_deploy(original_states)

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
            # Disconnect the nodes this example connected, whatever happened
            # above. A restore failure must not replace the deploy's own error:
            # print it and exit non-zero only when the deploy itself succeeded.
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
