# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Enable runtime IP forwarding for Tailscale routing.

The example covers the no-op case without advertised routes or an exit node,
then enables IPv4-only forwarding for exit-node mode (``ipv6=False``) and IPv4
plus IPv6 forwarding for subnet routes, repeating each case to show apply
idempotence. It composes ``sysctl.setting`` to persist both values in a
dedicated drop-in. Read the target hosts from the inventory file named by
``--inventory`` (e.g. ``inventory.json``) and validate it up front with
``validate_inventory``; ``--check`` stops after the dry plan and makes no host
changes. Before planning, the script snapshots each host's runtime ``Sysctl``
values and the prior content of the dedicated drop-in; its restore pass in a
``finally`` puts the runtime values back, removes a drop-in this example created
or restores the prior content, and leaves untouched anything that already
matched. Runtime sysctls have no "unset", so the restore applies only to keys
the host originally reported. A restore failure never replaces the deploy's own
error, and a restore failure after a successful run exits non-zero.

This example assumes Tailscale is already provisioned on the hosts: run the
standalone ``provision_tailscale.py --inventory inventory.json --present True``
first. This example does not provision it; it only imports utility functions
from that script. The subnet advert itself still needs a node that is connected
to its tailnet. Both kinds of requests need root, and the elevation is
family-aware with no ``when`` guard: a stock Alpine image ships no ``sudo`` at
all -- only a passwordless ``doas`` -- so every request spreads
``privilege_kwargs(host.family)`` from the sibling ``provision_tailscale.py``.
The routing values are documentation examples; replace them with the routes
managed by your tailnet before applying.

Run it with::

    uv run python examples/modules/tailscale/tailscale_configure_ip_forwarding.py --inventory inventory.json
"""

import asyncio
import json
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
    Sysctl,
    SysctlFile,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    sysctl,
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

# The documentation route and the forwarding keys, module-level tuples so the
# request kwargs stay hashable, plus the dedicated drop-in the example persists.
ROUTES = ("192.0.2.0/24",)
SYSCTL_KEYS = ("net.ipv4.ip_forward", "net.ipv6.conf.all.forwarding")
SYSCTL_DROPIN = "/etc/sysctl.d/99-tailscale.conf"

async def snapshot_original(
    entries: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, str | None]]:
    """Return runtime forwarding values and the prior drop-in content per host."""
    sysctls: dict[str, dict[str, Any]] = {}
    dropins: dict[str, str | None] = {}
    if not entries:
        return sysctls, dropins
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        live = await gather_fact(hosts, Sysctl)
        prior_dropins = await gather_fact(hosts, SysctlFile, SYSCTL_DROPIN)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for entry in entries:
        name = entry["host"]
        values = live.get(name, {})
        sysctls[name] = {key: values[key] for key in SYSCTL_KEYS if key in values}
        dropins[name] = prior_dropins.get(name)
    return sysctls, dropins


def _restore_value(value: Any) -> str | int:
    """Render a snapshotted sysctl value for ``sysctl.setting``."""
    if isinstance(value, list):
        return " ".join(str(item) for item in value)
    return value


def deploy(host: Host) -> Generator[OperationRequest]:
    """Cover the no-op, IPv4-only exit-node and IPv4+IPv6 route cases."""
    become = privilege_kwargs(host.family)
    yield op(
        tailscale.configure_ip_forwarding,
        name="No forwarding without routes or exit node",
        **become,
    )
    for name in (
        "Enable exit-node forwarding (IPv4 only)",
        "Enable exit-node forwarding again",
    ):
        yield op(
            tailscale.configure_ip_forwarding,
            name=name,
            advertise_exit_node=True,
            ipv6=False,
            **become,
        )
    for name in (
        "Enable subnet-route forwarding (IPv4 and IPv6)",
        "Enable subnet-route forwarding again",
    ):
        yield op(
            tailscale.configure_ip_forwarding,
            name=name,
            advertise_routes=ROUTES,
            **become,
        )
    for key in SYSCTL_KEYS:
        yield op(
            sysctl.setting,
            name=f"Persist {key}",
            key=key,
            value=1,
            sysctl_file=SYSCTL_DROPIN,
            **become,
        )


def build_restore_deploy(
    snapshot: tuple[dict[str, dict[str, Any]], dict[str, str | None]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the restore deploy from the forwarding state captured before planning.

    Both phases close over the same frozen snapshot, so the requests they build
    agree by construction; a host the snapshot skipped yields nothing.
    """
    sysctls, dropins = snapshot

    def restore_deploy(host: Host) -> Generator[OperationRequest]:
        become = privilege_kwargs(host.family)
        original = sysctls.get(host.name)
        if original is not None:
            for key in SYSCTL_KEYS:
                if key in original and original[key] != 1:
                    yield op(
                        sysctl.setting,
                        name=f"Restore {key}",
                        key=key,
                        value=_restore_value(original[key]),
                        persist=False,
                        reload=False,
                        **become,
                    )
        if host.name in dropins:
            prior = dropins[host.name]
            if prior is None:
                yield op(
                    files.file,
                    name="Remove the example sysctl drop-in",
                    path=SYSCTL_DROPIN,
                    present=False,
                    **become,
                )
            else:
                yield op(
                    files.install,
                    name="Restore the prior sysctl drop-in",
                    content=prior,
                    dest=SYSCTL_DROPIN,
                    mode="0644",
                    **become,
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

        snapshot = await snapshot_original(inventory)
        sysctls, dropins = snapshot
        print("\n== Original forwarding state (captured for the restore pass) ==")
        print(json.dumps({"sysctls": sysctls, "dropin": dropins}, indent=2))
        restore = build_restore_deploy(snapshot)

        # --dry: prepare phase only. Facts are gathered over SSH (read-only) so
        # the plan reflects each host's real pre-deployment state; no mutating
        # command is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Restore the forwarding state whatever happened above. A restore
            # failure must not replace the deploy's own error: print it and exit
            # non-zero only when the deploy itself succeeded.
            print("\n== Restore pass (undo the example) ==")
            try:
                await run(inventory, restore)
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
