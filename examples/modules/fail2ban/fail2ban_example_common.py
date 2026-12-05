# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared inventory, guard and reporting helpers for the fail2ban examples.

Every script in this directory runs the same three steps in the same order --
read and validate ``inventory.json``, bring fail2ban up through the sibling
``provision_fail2ban.py``, then gather one fact or apply one deploy and print
what the driver reported -- and every one of them reports a failure the same
way. The steps that never vary live here, so an example contributes only its own
fact, deploy and docstring.

Both drivers take the provisioning step as a keyword argument rather than
awaiting the helper on their own, because the two roles have to be filled at
different points: the *example* names which program brings the tool up --
``run_example(inventory, deploy, provision=provision_fail2ban)`` -- while this
module holds the ``try`` that turns a typed host-level failure into the
``ERROR:`` line and non-zero exit the suite promises. A provisioning step
awaited outside that block would unwind a traceback for a failed install.

The family guard is here too. ``fail2ban`` is provisioned for, and its commands
only make sense on, the ``Ubuntu`` and ``RedHat`` hosts named in
:data:`provision_fail2ban.PROVISIONERS`; an ``Alpine`` entry is not driven at all
(see that module). An operation request states that with ``when=`` and renders
``[skipped: when guard is_ubuntu_or_redhat]`` in the plan, which is why
:func:`is_ubuntu_or_redhat` is one module-level function shared by all six
scripts: a ``when`` predicate must be stable across both deploy phases, and a
single named one is what makes the skip line readable.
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

#: The step every example hands to the two drivers below, imported from the
#: sibling ``provision_fail2ban.py``. Typed here as anything that takes the
#: inventory and awaits, so this module stays importable without its sibling.
Provisioner = Callable[[list[dict[str, Any]]], Awaitable[None]]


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


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"`` key
    of the inventory entry), never a mutable fact, and stays a stable module-level
    function -- the two rules every ``when`` predicate follows so both deploy
    phases reach the same eligibility decision. Fail2ban is what the guard is for:
    ``provision_fail2ban.py`` installs and configures the tool on the two families
    it names, and an Alpine host -- which this suite escalates with ``sudo`` and
    manages through ``systemd.service``, neither of which that host has -- is
    skipped rather than sent a ``fail2ban-client`` command it cannot run.
    """
    return host.family in ("Ubuntu", "RedHat")


async def gather_example(
    inventory: list[dict[str, Any]],
    fact: type,
    *,
    provision: Provisioner | None = None,
    **kwargs: object,
) -> None:
    """Gather one read-only fact elevated and print JSON in inventory order.

    ``fact`` is the fact class and ``kwargs`` its arguments (``jail="sshd"`` for
    two of the three). The read is elevated with ``sudo=True`` because
    ``fail2ban-client`` asks for root, and it runs only on the hosts
    :func:`is_ubuntu_or_redhat` accepts: ``gather_fact`` takes no ``when``
    parameter, so the family guard is applied by filtering the host list instead
    of tagging a request, and an unsupported inventory is skipped without a
    connection. A host whose family is supported but which fails the read raises
    the typed error the ``except`` below prints.
    """
    hosts: list[Host] = []
    try:
        if provision is not None:
            print("== Provisioning fail2ban (provision_fail2ban.py) ==")
            await provision(inventory)
        hosts = [
            host
            for host in (Host.from_inventory(entry) for entry in inventory)
            if is_ubuntu_or_redhat(host)
        ]
        if not hosts:
            print(
                f"\n== Skipped: no Ubuntu or RedHat host in the inventory, so no "
                f"{fact.__name__} read =="
            )
            return
        results = await gather_fact(hosts, fact, sudo=True, **kwargs)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for host in hosts:
        print(f"== {host.name}: {fact.__name__} ==")
        print(json.dumps(results[host.name], indent=2))


async def run_example(
    inventory: list[dict[str, Any]],
    deploy: Callable[[Host], Generator[OperationRequest]],
    *,
    provision: Provisioner | None = None,
) -> None:
    """Provision if asked, dry-run *deploy*, then apply it and print both.

    The plan is printed first and the apply log second, which is the order a
    reader of a mutating example needs: every request in these deploys issues a
    real ``fail2ban-client`` command, so the plan is the review step. A
    provisioning or deploy failure -- an unreachable host, a rejected ``sudo``, a
    failed install or a non-zero ``fail2ban-client`` exit -- is a typed error
    whose message already names the host and the command, so it is printed rather
    than traced.
    """
    try:
        if provision is not None:
            print("== Provisioning fail2ban (provision_fail2ban.py) ==")
            await provision(inventory)
        plans, _, _ = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        _, report, _ = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
