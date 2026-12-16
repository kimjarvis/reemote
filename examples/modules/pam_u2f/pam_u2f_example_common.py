# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Shared guard, snapshot and reporting helpers for the pam_u2f examples.

Every script in this directory assumes pam-u2f and ``pamu2fcfg`` are already
provisioned on its hosts -- run the standalone
``provision_pam_u2f.py --inventory inventory.json --present True`` first --
parses the inventory file named by ``--inventory``, validates it up front with
``validate_inventory``, then gathers facts or applies one deploy and prints what
the driver reported. The steps that never vary live here, so an example
contributes only its own facts, deploy, undo pass and docstring.

The family guard is here too. These examples target the ``Ubuntu`` and
``RedHat`` families named in :data:`provision_pam_u2f.SUPPORTED_FAMILIES`; an
inventory entry of any other family is skipped rather than sent a pam-u2f
command. The library's ``install_pam_u2f`` operation still retains its ``apk``
branch. An operation request states that with ``when=`` and renders
``[skipped: when guard <predicate>]`` in the plan -- ``is_supported`` for most
operation examples and ``can_protect`` (which includes ``is_supported``) for
``enable_service`` -- which is why :func:`is_supported` is one module-level
function shared by all eight scripts:
a ``when`` predicate must be stable across both deploy phases, and a single
named one is what makes the skip line readable. The fact scripts filter their
host list with the same predicate because ``gather_fact`` takes no ``when``
parameter.

Escalation is resolved per family through
:func:`provision_pam_u2f.privilege_kwargs`; both supported families use
passwordless ``sudo``, and the gather helpers group the hosts by family so each
family's read carries its own tool. Facts whose ``process`` takes no escalation
arguments (``PamU2fInstalled``, ``FileExists``, ``FileContents`` and ``File``)
are gathered un-elevated through ``elevated=False``; the protected-file facts
still re-read hidden or unreadable paths with automatic elevation internally.
"""

import asyncio
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    File,
    FileContents,
    Host,
    HostConnectionError,
    OperationError,
    OperationRequest,
    PrivilegeError,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_pam_u2f`` resolves whether the helper is
# imported directly or via an example script.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_pam_u2f import SUPPORTED_FAMILIES, privilege_kwargs

# Typed host-level errors the examples report as an ``ERROR:`` line: transport
# failures, rejected escalation, non-zero commands and missing prerequisites.
_HOST_ERRORS = (CommandError, HostConnectionError, OperationError, PrivilegeError)


class SnapshotError(RuntimeError):
    """A file snapshot could not be captured consistently for the undo pass."""


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family these examples serve.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows so
    both deploy phases reach the same eligibility decision. These pam_u2f examples
    target the Ubuntu and RedHat families; an Alpine host is skipped rather than
    sent a pam-u2f command by the example suite.
    """
    return host.family in SUPPORTED_FAMILIES


async def gather_values(
    inventory: list[dict[str, Any]],
    fact: type,
    *,
    elevated: bool = True,
    families: tuple[str, ...] = SUPPORTED_FAMILIES,
    **kwargs: object,
) -> dict[str, Any]:
    """Gather one read-only fact and return host-name keyed results.

    ``fact`` is the fact class and ``kwargs`` its arguments (``path=...`` for
    ``PamU2fConfig``). Unless ``elevated=False`` the read is elevated per family
    with that family's tool -- ``sudo`` on Ubuntu and RedHat -- because several
    of the facts read root-owned files and their ``process`` accepts the
    escalation meta-parameters. Facts without those parameters pass
    ``elevated=False``. It runs only on the hosts whose family is listed in
    ``families`` (by default :data:`SUPPORTED_FAMILIES`): ``gather_fact`` takes
    no ``when`` parameter, so the family guard is applied by filtering the host
    list instead of tagging a request, and an unsupported inventory is skipped
    without a connection. Each family's hosts are gathered in one call because
    the escalation keyword is per call, and the results are merged back into
    inventory order. The connections it opened are closed before returning; a
    typed host failure is printed as ``ERROR:`` and exits 1.
    """
    all_hosts = [Host.from_inventory(entry) for entry in inventory]
    results: dict[str, Any] = {}
    try:
        hosts = [host for host in all_hosts if host.family in families]
        for family in families:
            group = [host for host in hosts if host.family == family]
            if not group:
                continue
            if elevated:
                results.update(
                    await gather_fact(
                        group, fact, **privilege_kwargs(family), **kwargs
                    )
                )
            else:
                results.update(await gather_fact(group, fact, **kwargs))
    except _HOST_ERRORS as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in all_hosts))
    return {host.name: results[host.name] for host in hosts}


async def snapshot_file(
    inventory: list[dict[str, Any]],
    path: str,
) -> dict[str, tuple[str, str, str, str] | None]:
    """Capture *path* on every supported host for the restore pass.

    Reads the file's content through ``FileContents`` and its ownership and
    mode through ``File``, both un-elevated (the facts re-read hidden or
    unreadable paths with automatic elevation internally). A host where the
    path is absent maps to ``None`` -- restore removes it again. A host where it
    is present maps to ``(content, mode, user, group)``; ``mode`` is the integer
    mode rendered as a three- or four-digit string (``File`` reports ``644`` for
    ``0644``), which is the form ``files.install`` validates and applies as
    ``chmod``. Inconsistent or unreadable states raise :class:`SnapshotError`
    rather than guessing. Only the path's metadata is ever printed by callers;
    content never reaches the console.
    """
    contents = await gather_values(
        inventory, FileContents, elevated=False, path=path
    )
    metadata = await gather_values(inventory, File, elevated=False, path=path)
    snapshots: dict[str, tuple[str, str, str, str] | None] = {}
    for name, content in contents.items():
        meta = metadata.get(name)
        if content is None:
            if meta is None:
                snapshots[name] = None
                continue
            raise SnapshotError(
                f"file {path} on {name} exists but its content could not be read"
            )
        if not isinstance(meta, dict):
            raise SnapshotError(
                f"file {path} on {name} has content but no regular-file metadata"
            )
        snapshots[name] = (
            content,
            str(meta["mode"]),
            str(meta["user"]),
            str(meta["group"]),
        )
    return snapshots


def describe_snapshot(
    snapshot: tuple[str, str, str, str] | None,
) -> str:
    """Render a snapshot's presence and metadata without its content."""
    if snapshot is None:
        return "absent"
    _content, mode, user, group = snapshot
    return f"present mode={mode} user={user} group={group}"


def restore_file(
    host: Host,
    path: str,
    state: tuple[str, str, str, str] | None,
) -> Generator[OperationRequest]:
    """Undo the example's change to *path* from a pre-demo snapshot.

    A path that was absent before the demo is removed with ``files.file``; a
    path that existed is restored with its original content, mode, user and
    group through ``files.install``. Both requests carry ``when=is_supported``
    and the family's escalation so an unsupported host is skipped. This helper
    takes more than one positional argument, so the offline example harness
    does not treat it as a deploy entrypoint of its own.
    """
    if state is None:
        yield op(
            files.file,
            name=f"Remove {path}",
            path=path,
            present=False,
            when=is_supported,
            **privilege_kwargs(host.family),
        )
        return
    content, mode, user, group_name = state
    yield op(
        files.install,
        name=f"Restore {path}",
        content=content,
        dest=path,
        mode=mode,
        user=user,
        group=group_name,
        when=is_supported,
        **privilege_kwargs(host.family),
    )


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
    real package or protected-file write, so the plan is the review step.
    ``check`` stops after the plan and makes no host changes -- no apply and no
    cleanup. When *cleanup* is supplied it runs in a ``finally`` after the apply
    attempt, even if the apply failed midway, and its log is printed on its own.
    A cleanup failure after a successful apply exits non-zero; a cleanup failure
    after a failed apply is reported without masking the original error. A
    deploy or cleanup failure -- an unreachable host, a rejected escalation, a
    missing prerequisite or a non-zero command exit -- is a typed error whose
    message already names the host and the command, so it is printed rather
    than traced.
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
                except _HOST_ERRORS as exc:
                    print(
                        f"\nERROR: cleanup pass failed: {exc}",
                        file=sys.stderr,
                    )
                    if applied:
                        raise SystemExit(1) from exc
    except _HOST_ERRORS as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
