# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory, guard, escalation and reporting helpers for the nftables examples.

Every script in this directory runs the same steps in the same order -- read and
validate ``inventory.json``, bring ``nft`` up through the sibling
``provision_nftables.py``, then gather one fact or apply one deploy and print
what the driver reported -- and every one of them reports a failure the same
way. The steps that never vary live here, so an example contributes only its own
fact, deploy and docstring.

Both drivers take the provisioning step as a keyword argument rather than
awaiting the helper on their own, because the two roles have to be filled at
different points: the *example* names which program brings the tool up --
``run_example(inventory, deploy, provision=provision_nftables)`` -- while this
module holds the ``try`` that turns a typed host-level failure into the
``ERROR:`` line and non-zero exit the suite promises. A provisioning step
awaited outside that block would unwind a traceback for a failed install.

The namespace targets the families whose demo kernel carries ``nf_tables``; see
``NFTABLES_FAMILIES`` below. Both entry points apply that guard, so an example
run against the demo inventory reconciles a real ruleset on three hosts and
reports the fourth as skipped.
"""

import asyncio
import json
import sys
from collections.abc import Awaitable, Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
    run,
    validate_inventory,
)

# The escalator each family actually ships. Stock Alpine has no ``sudo`` binary
# (``command -v sudo`` is empty there, ``/usr/bin/doas`` is the configured
# escalator), so a literal ``sudo=True`` request dies on that host with exit 127
# before the ``nft`` command it wraps ever runs.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

#: The step every example hands to the two drivers below, imported from the
#: sibling ``provision_nftables.py``. Typed here as anything that takes the
#: inventory and awaits, so this module stays importable without its sibling.
Provisioner = Callable[[list[dict[str, Any]]], Awaitable[None]]


def privilege_kwargs(family: str) -> dict[str, bool]:
    """``op``'s escalation meta-parameters for this family's tool.

    ``op`` takes ``sudo``, ``doas`` and ``su`` and combines them in the fixed
    order doas then sudo then su, so exactly one is ever set here. An unknown
    family falls back to ``sudo``; the run-as user and any password stay in the
    inventory ``privilege`` section, never in the request.
    """
    return {BECOME_METHODS.get(family, "sudo"): True}


# The OS families this namespace reconciles. The demo Alpine host is skipped on
# purpose, and not because of its package manager: it runs Alpine's ``virt``
# kernel, which ships no ``nf_tables`` module (``modprobe nf_tables`` there is
# ``FATAL: Module nf_tables not found in directory /lib/modules/6.18.58-0-virt``),
# so ``nft`` cannot open its Netlink socket even as root --
# ``src/mnl.c:66: Unable to initialize Netlink socket: Protocol not supported``,
# exit 3. Installing ``nftables`` with ``apk`` therefore cannot make any request
# in this namespace converge; the guard below is what keeps the examples passing.
# An Alpine host booted on a kernel that does carry ``nf_tables`` needs only this
# tuple to change -- the escalator table above already speaks ``doas``, and
# ``provision_nftables.PROVISIONERS`` would need the matching third row.
NFTABLES_FAMILIES = ("Ubuntu", "RedHat")


def is_nftables_host(host: Host) -> bool:
    """``when`` guard: the host is in a family with a usable kernel.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows so
    both deploy phases reach the same eligibility decision.
    """
    return host.family in NFTABLES_FAMILIES


def jsonable(value: Any) -> Any:
    """Convert tuple-keyed fact records into JSON-printable values."""
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


def load_inventory() -> list[dict[str, Any]]:
    """Read and validate the project-root inventory before connecting.

    The two typed inventory failures -- an unreadable or malformed file, and a
    schema violation -- are the only ones that can precede a connection, so both
    are reported here as ``ERROR:`` plus a non-zero exit and the examples never
    repeat the handling.
    """
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    return inventory


async def gather(
    inventory: list[dict[str, Any]],
    fact: type,
    *args: Any,
    provision: Provisioner | None = None,
    **kwargs: Any,
) -> None:
    """Provision if asked, gather one fact on every eligible host, print it as JSON."""
    hosts: list[Host] = []
    try:
        if provision is not None:
            print("== Provisioning nftables (provision_nftables.py) ==")
            await provision(inventory)
        # Apply the family guard before the fan-out: gather_fact has no ``when``
        # parameter of its own, so filtering the host list with the predicate is
        # the equivalent of the driver skipping a guarded request.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_nftables_host(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (guard is_nftables_host): " + ", ".join(skipped) + " ==")
        values = await gather_fact(hosts, fact, *args, **kwargs)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: {fact.__name__} ==")
        print(json.dumps(jsonable(values[host.name]), indent=2))


async def run_example(
    inventory: list[dict[str, Any]],
    deploy: Callable[[Host], Generator[OperationRequest]],
    *,
    provision: Provisioner | None = None,
) -> None:
    """Provision if asked, plan and apply one deploy, print both phases.

    The whole inventory stays in play -- each example's own requests carry
    ``when=is_nftables_host``, so an ineligible host's slot renders as skipped in
    both the plan and the log instead of being dropped from it.
    """
    try:
        if provision is not None:
            print("== Provisioning nftables (provision_nftables.py) ==")
            await provision(inventory)
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        plans, report, _ = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
