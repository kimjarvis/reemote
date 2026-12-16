# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure Incus containers on real SSH hosts.

The inventory is loaded from the file named by ``--inventory`` (e.g.
``inventory.json``) and validated before any host is connected. This example
assumes Incus is already provisioned on the hosts: run the standalone
``provision_incus.py --inventory inventory.json --present True`` first. This
example does not provision Incus itself and only imports utility functions from
that script.

``incus.ensure_instance`` reads ``IncusInstances``. A missing instance is
launched from the requested image with profiles and config; ``vm=True``
selects a virtual machine instead of a container. ``running=False`` instead
uses ``incus init`` so the instance is created stopped without a
launch-then-stop sequence. For an existing instance the operation reconciles
requested config keys and power state only: image, container/VM type and
profile drift are deliberately not destructive, and stale config keys are
preserved.

The branch-free deploy exercises every non-VM path against two containers
launched from ``images:debian/13`` with the ``default`` profile: it launches the
running example instance, repeats the request to show convergence, stops it,
re-checks the stopped state with the explicit default project, reconciles its
CPU limit downward while stopped with ``incus config set`` under that project,
starts it again with the new limit, repeats that request to show convergence,
creates a second instance stopped through the ``incus init`` branch, and repeats
that request under the explicit project to show convergence. Requests are
escalated with the family's own tool: ``sudo`` on Ubuntu and RedHat, ``doas`` on
Alpine, whose demo image ships no sudo at all, so a literal ``sudo=True`` would
die there with exit 127 before reaching the daemon. During prepare, where
nothing is sent, requests may plan changes; during apply each mutation is
visible to the next request through the fresh per-step fact cache.

``main`` prints a dry-run plan followed by the real apply log (``--check`` stops
after the plan and makes no host changes). The apply downloads an image and
creates, updates and starts instances, so review the plan first. The script is
self-restoring: its ``finally`` pass force-deletes both example instances
through an elevated ``Shell`` action (the module has no delete operation) after
a real apply, never under ``--check``. ``run`` closes every connection it opens.

Run it with::

    uv run python examples/modules/incus/incus_ensure_instance.py --inventory inventory.json
"""

import asyncio
import json
import shlex
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    format_log,
    format_plan,
    gather_action,
    incus,
    op,
    run,
    validate_inventory,
)

# The Incus provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_incus`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_incus import inventory_parser

INSTANCE_NAME = "reemote-example"
STOPPED_INSTANCE_NAME = "reemote-example-stopped"
IMAGE = "images:debian/13"
PROFILES = ("default",)
CONFIG = (("limits.cpu", "2"),)
UPDATED_CONFIG = (("limits.cpu", "1"),)
CLEANUP_SCRIPT = (
    "command -v incus >/dev/null 2>&1 || exit 0; "
    f"for name in {shlex.quote(INSTANCE_NAME)} {shlex.quote(STOPPED_INSTANCE_NAME)}; do "
    'if incus info "$name" >/dev/null 2>&1; then incus delete -f "$name" || exit $?; fi; '
    "done"
)
CLEANUP_COMMAND = f"sh -c {shlex.quote(CLEANUP_SCRIPT)}"

# The escalation tool per OS family: the admin socket is root-owned, so the
# requests need elevation -- but a stock Alpine image ships no sudo at all,
# only a passwordless doas, so the sudo-only spelling that works on Ubuntu and
# RedHat cannot elevate there.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise launch, stop, reconcile, start, init and no-op paths."""
    become = privilege_kwargs(host.family)
    yield op(
        incus.ensure_instance,
        name="Launch the example instance",
        instance_name=INSTANCE_NAME,
        image=IMAGE,
        profiles=PROFILES,
        config=CONFIG,
        running=True,
        **become,
    )
    yield op(
        incus.ensure_instance,
        name="Re-run the running instance request (no-op)",
        instance_name=INSTANCE_NAME,
        image=IMAGE,
        profiles=PROFILES,
        config=CONFIG,
        running=True,
        **become,
    )
    yield op(
        incus.ensure_instance,
        name="Stop the example instance",
        instance_name=INSTANCE_NAME,
        image=IMAGE,
        profiles=PROFILES,
        config=CONFIG,
        running=False,
        **become,
    )
    yield op(
        incus.ensure_instance,
        name="Re-check the stopped instance under the default project",
        instance_name=INSTANCE_NAME,
        image=IMAGE,
        profiles=PROFILES,
        config=CONFIG,
        running=False,
        project="default",
        **become,
    )
    yield op(
        incus.ensure_instance,
        name="Reconcile the stopped instance config",
        instance_name=INSTANCE_NAME,
        image=IMAGE,
        profiles=PROFILES,
        config=UPDATED_CONFIG,
        running=False,
        project="default",
        **become,
    )
    yield op(
        incus.ensure_instance,
        name="Start the reconciled example instance",
        instance_name=INSTANCE_NAME,
        image=IMAGE,
        profiles=PROFILES,
        config=UPDATED_CONFIG,
        running=True,
        project="default",
        **become,
    )
    yield op(
        incus.ensure_instance,
        name="Re-run the started instance request (no-op)",
        instance_name=INSTANCE_NAME,
        image=IMAGE,
        profiles=PROFILES,
        config=UPDATED_CONFIG,
        running=True,
        project="default",
        **become,
    )
    yield op(
        incus.ensure_instance,
        name="Create the stopped example instance",
        instance_name=STOPPED_INSTANCE_NAME,
        image=IMAGE,
        profiles=PROFILES,
        config=CONFIG,
        running=False,
        **become,
    )
    yield op(
        incus.ensure_instance,
        name="Re-check the stopped instance under the default project (no-op)",
        instance_name=STOPPED_INSTANCE_NAME,
        image=IMAGE,
        profiles=PROFILES,
        config=CONFIG,
        running=False,
        project="default",
        **become,
    )


async def _cleanup(entries: list[dict[str, Any]]) -> None:
    """Delete the example instances on every host, elevated per family."""
    for family, method in BECOME_METHODS.items():
        group = [entry for entry in entries if entry.get("family") == family]
        if not group:
            continue
        hosts = [Host.from_inventory(entry) for entry in group]
        try:
            results = await gather_action(
                hosts, Shell, command=CLEANUP_COMMAND, **{method: True}
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name,
                    CLEANUP_COMMAND,
                    result["exit_status"],
                    result["stderr"],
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
            print("\n== Restore pass (delete the example instances) ==")
            try:
                await _cleanup(inventory)
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
