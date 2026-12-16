# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory and reporting helpers for the nftables examples.

Every script in this directory assumes nftables is already provisioned on its
hosts -- run the standalone ``provision_nftables.py --inventory inventory.json
--present True`` first -- parses the inventory file named by ``--inventory``,
validates it up front with ``validate_inventory``, then gathers one fact or
applies one deploy and prints what the driver reported. The steps that never
vary live here, so an example contributes only its own fact, deploy, undo pass
and docstring.

The namespace covers all three reemote families -- Ubuntu, RedHat and Alpine --
so no family guard is needed: every inventory host is managed. Each mutating
example spreads ``privilege_kwargs(host.family)`` from the sibling provisioner
into its requests -- ``sudo`` on Ubuntu and RedHat, passwordless ``doas`` on
stock Alpine, which ships no ``sudo`` binary. The read-only nftables facts
elevate internally (a passwordless sudo probe followed by the
inventory-selected privileged transport), so :func:`gather_example` passes only
the fact's own filter arguments and never a privilege keyword.
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
    run,
)


def jsonable(value: Any) -> Any:
    """Convert tuple-keyed fact records into JSON-printable values."""
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


async def gather_example(
    inventory: list[dict[str, Any]],
    fact: type,
    *args: Any,
    **kwargs: Any,
) -> None:
    """Gather one read-only nftables fact and print JSON in inventory order.

    ``fact`` is the fact class and ``args``/``kwargs`` its optional scope
    filters (``family="ip"`` for the tables example, or ``table=...``/``chain=``
    for the projections). The facts run ``nft -j list ruleset`` and elevate
    themselves, so no privilege keyword is passed here. Every inventory host is
    contacted; the connections are closed in a ``finally``.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    if not hosts:
        print(f"\n== No host in the inventory, so no {fact.__name__} read ==")
        return
    try:
        results = await gather_fact(hosts, fact, *args, **kwargs)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: {fact.__name__} ==")
        print(json.dumps(jsonable(results[host.name]), indent=2))


async def run_example(
    inventory: list[dict[str, Any]],
    deploy: Callable[[Host], Generator[OperationRequest]],
    *,
    check: bool = False,
    cleanup: Callable[[Host], Generator[OperationRequest]] | None = None,
) -> None:
    """Dry-run *deploy*, then apply it, optionally undo it and print both.

    The plan is printed first and the apply log second, which is the order a
    reader of a mutating example needs: every request in these deploys issues a
    real ``nft`` command, so the plan is the review step. ``check`` stops after
    the plan and makes no host changes -- no apply and no cleanup. When
    *cleanup* is supplied it runs in a ``finally`` after the apply attempt, even
    if the apply failed midway, and its log is printed on its own. A cleanup
    failure after a successful apply exits non-zero; a cleanup failure after a
    failed apply is reported without masking the original error. A deploy or
    cleanup failure -- an unreachable host, a rejected escalation, or a non-zero
    ``nft`` exit -- is a typed error whose message already names the host and
    the command, so it is printed rather than traced.
    """
    try:
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if check:
            return

        applied = False
        try:
            _, report, _ = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            applied = True
        finally:
            if cleanup is not None:
                print("\n== Cleanup pass (undo the example) ==")
                try:
                    _, cleanup_report, _ = await run(inventory, cleanup)
                    assert cleanup_report is not None
                    print(format_log(cleanup_report))
                except (CommandError, HostConnectionError, PrivilegeError) as exc:
                    print(f"\nERROR: cleanup pass failed: {exc}", file=sys.stderr)
                    if applied:
                        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
