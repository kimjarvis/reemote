# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared guard and reporting helpers for the fail2ban examples.

Every script in this directory assumes fail2ban is already provisioned on its
hosts -- run the standalone ``provision_fail2ban.py --inventory inventory.json
--present True`` first -- parses the inventory file named by ``--inventory``,
validates it up front with ``validate_inventory``, then gathers one fact or
applies one deploy and prints what the driver reported. The steps that never
vary live here, so an example contributes only its own fact, deploy, undo pass
and docstring.

The family guard is here too. ``fail2ban`` runs on the ``Ubuntu``, ``RedHat``
and ``Alpine`` families named in
:data:`provision_fail2ban.SUPPORTED_FAMILIES`; an inventory entry of any other
family is skipped rather than sent a ``fail2ban-client`` command. An operation
request states that with ``when=`` and renders ``[skipped: when guard
is_supported]`` in the plan, which is why :func:`is_supported` is one
module-level function shared by all six scripts: a ``when`` predicate must be
stable across both deploy phases, and a single named one is what makes the skip
line readable. The fact scripts filter their host list with the same predicate
because ``gather_fact`` takes no ``when`` parameter.

Escalation also varies by family: Ubuntu and RedHat ship passwordless ``sudo``,
while a stock Alpine image ships only passwordless ``doas`` and no ``sudo``.
:func:`provision_fail2ban.privilege_kwargs` maps a family to its escalation
keyword, and the gather helpers group the hosts by family so each family's
read carries its own tool.
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Fail2banBannedIps,
    Host,
    HostConnectionError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
    run,
)

# The fail2ban provisioning helper sits beside this script; add its directory
# to sys.path so ``import provision_fail2ban`` resolves whether the helper is
# imported directly or via an example script.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_fail2ban import SUPPORTED_FAMILIES, privilege_kwargs


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family fail2ban serves.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows so
    both deploy phases reach the same eligibility decision. Fail2ban runs on
    Ubuntu, RedHat and Alpine; a host outside those families is skipped rather
    than sent a ``fail2ban-client`` command it cannot run.
    """
    return host.family in SUPPORTED_FAMILIES


async def gather_example(
    inventory: list[dict[str, Any]],
    fact: type,
    **kwargs: object,
) -> None:
    """Gather one read-only fact elevated and print JSON in inventory order.

    ``fact`` is the fact class and ``kwargs`` its arguments (``jail="sshd"``
    for two of the three). The read is elevated per family with that family's
    tool -- ``sudo`` on Ubuntu and RedHat, ``doas`` on Alpine -- because
    ``fail2ban-client`` asks for root. It runs only on the hosts
    :func:`is_supported` accepts: ``gather_fact`` takes no ``when`` parameter,
    so the family guard is applied by filtering the host list instead of
    tagging a request, and an unsupported inventory is skipped without a
    connection. Each family's hosts are gathered in one call because the
    escalation keyword is per call, and the results are merged back into
    inventory order.
    """
    all_hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        hosts = [host for host in all_hosts if is_supported(host)]
        skipped = [host.name for host in all_hosts if not is_supported(host)]
        if skipped:
            print(
                "\n== Skipped (when guard is_supported): " + ", ".join(skipped) + " =="
            )
        if not hosts:
            print(
                f"\n== Skipped: no Ubuntu, RedHat or Alpine host in the inventory, "
                f"so no {fact.__name__} read =="
            )
            return
        results: dict[str, Any] = {}
        for family in SUPPORTED_FAMILIES:
            group = [host for host in hosts if host.family == family]
            if not group:
                continue
            results.update(
                await gather_fact(group, fact, **privilege_kwargs(family), **kwargs)
            )
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in all_hosts))
    for host in hosts:
        print(f"== {host.name}: {fact.__name__} ==")
        print(json.dumps(results[host.name], indent=2))


async def capture_banned(
    inventory: list[dict[str, Any]],
    jail: str,
    ip: str,
) -> frozenset[str]:
    """Read ``Fail2banBannedIps`` and freeze the hosts where *ip* is banned.

    The pre-demo snapshot an operation example uses to build its restore pass:
    a host whose jail already banned *ip* must be left banned, while a host
    where the demo added the ban must have it removed again. It reads the same
    fact the operations compare against, elevated per family through
    :func:`privilege_kwargs`, and closes the connections it opened. A typed
    host failure is printed as ``ERROR:`` and exits 1.
    """
    all_hosts = [Host.from_inventory(entry) for entry in inventory]
    banned: set[str] = set()
    try:
        hosts = [host for host in all_hosts if is_supported(host)]
        for family in SUPPORTED_FAMILIES:
            group = [host for host in hosts if host.family == family]
            if not group:
                continue
            results = await gather_fact(
                group,
                Fail2banBannedIps,
                jail=jail,
                **privilege_kwargs(family),
            )
            for host in group:
                if ip in results[host.name]:
                    banned.add(host.name)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in all_hosts))
    return frozenset(banned)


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
    real ``fail2ban-client`` command, so the plan is the review step. ``check``
    stops after the plan and makes no host changes -- no apply and no cleanup.
    When *cleanup* is supplied it runs in a ``finally`` after the apply attempt,
    even if the apply failed midway, and its log is printed on its own. A
    cleanup failure after a successful apply exits non-zero; a cleanup failure
    after a failed apply is reported without masking the original error. A
    deploy or cleanup failure -- an unreachable host, a rejected escalation, or
    a non-zero ``fail2ban-client`` exit -- is a typed error whose message
    already names the host and the command, so it is printed rather than
    traced.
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
