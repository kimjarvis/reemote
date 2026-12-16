# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Mask a systemd unit so it cannot be started, with ``systemd.mask``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` naming the offending entry before
   any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection, gathers facts and runs commands for real, and ``run`` closes those
connections when it finishes.

``systemd.mask`` is a reemote original (the baseline has no ``systemd.mask``). It
is bidirectional and idempotent through one present-flagged path: it reads the
unit's ``UnitFileState`` from the ``SystemdUnitProperties`` fact and yields
``systemctl mask`` only when the unit is not already masked. Masking symlinks
the unit to ``/dev/null`` so neither a manual start nor a dependency can
activate it -- a stronger guarantee than ``disable``, which only clears the
boot setting. ``masked=False`` would instead yield ``systemctl unmask``.

The script runs a full mask -> no-op -> unmask cycle on httpd, the same shape
the ``selinux.permissive_domain`` example uses to leave the hosts exactly as it
found them. The first request masks httpd and the second carries the same
arguments: the prepare phase plans both as changes when httpd is not yet
masked (nothing is sent in prepare, so both compare against the same
pre-deployment state), while the apply phase masks on the first and reports
the second as a no-op through the fresh per-step fact cache. The third
request (``masked=False``) then unmasks httpd again, restoring the original
state so a later ``systemd.service`` / ``systemd.preset`` deploy is not
blocked by a lingering mask -- in the prepare phase it plans as a no-op
against the unmasked pre-deployment state, while the apply log sees the mask
the first step added and removes it.

The same mask -> unmask cycle is repeated on the nonexistent dummy unit
``reemote-example-mask`` to exercise the remaining scopes: the per-user
manager (``user_mode=True``), the named user manager (``user_mode=True``
with ``user_name``, with and without ``machine=".host"``), and the all-users
unit-file scope (``global_scope=True``). The system manager's machine-scoped
forms (``machine=".host"`` with ``user_name``, and ``user_name`` alone) request
``masked=False`` on the dummy unit: the fact read finds it unmasked, so no
machine-scoped system command is emitted -- that form needs interactive
authentication even under ``sudo``. Machine-only scopes without ``user_name``
(``machine=".host"`` alone, and ``user_mode=True`` with ``machine=".host"`` but
no ``user_name``) are intentionally not exercised: an unprivileged fact read
cannot authenticate the system-manager form and the user-manager form is
host-dependent. Every request sets ``no_block=True`` and ``force=True``.

Masking httpd momentarily prevents it from starting, but the cycle restores the
unit before the deploy finishes, so the script is safe to run live; it is also
compile-checked and exercised by the offline example harness.

``systemctl mask`` writes root-owned state, so the system-scope requests are
flagged ``sudo=True`` while per-user manager requests need no escalation. Every
request carries ``when=is_supported`` -- or ``when=(is_supported,
has_login_user)`` for the named-user scopes -- admitting only the ``"Ubuntu"``
and ``"RedHat"`` families listed in ``SUPPORTED_FAMILIES`` (imported from
``provision_systemd.py``) and reading only static inventory data
(``host.family`` and the static connection login user) so hosts outside them
such as the OpenRC ``alpine`` host are skipped rather than failing on a missing
``systemctl``.

**Host prerequisite.** systemd is the baseline init system on Ubuntu and RedHat,
so ``provision_systemd.py --inventory inventory.json --present True`` is an
explicit no-op; this example assumes it is present and does not provision it.
The deploy itself already includes the unmask steps, and a cleanup deploy in
``finally`` unmasks httpd and the dummy unit in each scope the deploy masks in
(httpd's system scope, the dummy unit's login-user manager, named user manager
with and without ``machine``, and global scope) should the apply fail after
masking, so the units the deploy could have masked are left unmasked; ``--check``
never runs the cleanup. The cleanup unmask is unconditional, so on a host where
a unit was already masked before the run it would unmask it.

Run it with::

    uv run python examples/modules/systemd/systemd_mask.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    op,
    run,
    systemd,
    validate_inventory,
)

# The systemd provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_systemd`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_systemd import SUPPORTED_FAMILIES, inventory_parser

# The unit to mask. A bare name gets ``.service`` appended.
UNIT = "httpd"

# The nonexistent dummy unit used for the scoped mask -> unmask cycles; a bare
# name gets ``.service`` appended.
SCOPED_UNIT = "reemote-example-mask"


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function so both deploy phases reach the
    same eligibility decision and the determinism guard holds.
    """
    return host.family in SUPPORTED_FAMILIES


def login_user(host: Host) -> str | None:
    """The inventory login user from the static connection data, or None."""
    user = host.connection.get("username") or host.connection.get("user")
    return user if isinstance(user, str) and user else None


def has_login_user(host: Host) -> bool:
    """``when`` guard: the inventory names a login user for the scoped calls."""
    return login_user(host) is not None


def deploy(host: Host) -> Generator[OperationRequest]:
    """Mask httpd -- twice, to show idempotence -- then cycle the scoped unit.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError); the
    ``when`` guards express eligibility, not an ``if``. The final
    ``masked=False`` requests restore every original state so the hosts are
    left as they were found and a later service/preset deploy is not blocked.
    """
    user = login_user(host)
    yield op(
        systemd.mask,
        name="Mask httpd",
        unit=UNIT,
        masked=True,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.mask,
        name="Re-mask httpd (no-op)",
        unit=UNIT,
        masked=True,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.mask,
        name="Unmask httpd (restore)",
        unit=UNIT,
        masked=False,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.mask,
        name="Mask the dummy unit in the login user's manager",
        unit=SCOPED_UNIT,
        masked=True,
        user_mode=True,
        no_block=True,
        force=True,
        when=is_supported,
    )
    yield op(
        systemd.mask,
        name="Unmask the dummy unit in the login user's manager",
        unit=SCOPED_UNIT,
        masked=False,
        user_mode=True,
        no_block=True,
        force=True,
        when=is_supported,
    )
    yield op(
        systemd.mask,
        name="Mask the dummy unit in the user manager selected by user_name",
        unit=SCOPED_UNIT,
        masked=True,
        user_mode=True,
        user_name=user,
        no_block=True,
        force=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.mask,
        name="Unmask the dummy unit in the user manager selected by user_name",
        unit=SCOPED_UNIT,
        masked=False,
        user_mode=True,
        user_name=user,
        no_block=True,
        force=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.mask,
        name="Mask the dummy unit in the named user manager",
        unit=SCOPED_UNIT,
        masked=True,
        user_mode=True,
        machine=".host",
        user_name=user,
        no_block=True,
        force=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.mask,
        name="Unmask the dummy unit in the named user manager",
        unit=SCOPED_UNIT,
        masked=False,
        user_mode=True,
        machine=".host",
        user_name=user,
        no_block=True,
        force=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.mask,
        name="Ensure the dummy unit is unmasked in the named user session",
        unit=SCOPED_UNIT,
        masked=False,
        machine=".host",
        user_name=user,
        no_block=True,
        force=True,
        sudo=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.mask,
        name="Ensure the dummy unit is unmasked by user_name alone",
        unit=SCOPED_UNIT,
        masked=False,
        user_name=user,
        no_block=True,
        force=True,
        sudo=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.mask,
        name="Mask the dummy unit in the all-users unit-file scope",
        unit=SCOPED_UNIT,
        masked=True,
        global_scope=True,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.mask,
        name="Unmask the dummy unit in the all-users unit-file scope",
        unit=SCOPED_UNIT,
        masked=False,
        global_scope=True,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Unmask httpd and the dummy unit in each scope the deploy masks in."""
    user = login_user(host)
    yield op(
        systemd.mask,
        name="Undo: ensure httpd is unmasked",
        unit=UNIT,
        masked=False,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.mask,
        name="Undo: ensure the dummy unit is unmasked for the login user",
        unit=SCOPED_UNIT,
        masked=False,
        user_mode=True,
        no_block=True,
        force=True,
        when=is_supported,
    )
    yield op(
        systemd.mask,
        name="Undo: ensure the dummy unit is unmasked in the user manager selected by user_name",
        unit=SCOPED_UNIT,
        masked=False,
        user_mode=True,
        user_name=user,
        no_block=True,
        force=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.mask,
        name="Undo: ensure the dummy unit is unmasked for the named user",
        unit=SCOPED_UNIT,
        masked=False,
        user_mode=True,
        machine=".host",
        user_name=user,
        no_block=True,
        force=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.mask,
        name="Undo: ensure the dummy unit is unmasked globally",
        unit=SCOPED_UNIT,
        masked=False,
        global_scope=True,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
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

        # --dry: prepare phase only. Facts are gathered over SSH (read-only) so
        # the plan reflects each host's real state; no mutating command is sent.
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
            # Undo any lingering mask whatever happened above -- the shared host
            # must come back as the sweep found it. A cleanup failure must not
            # replace the apply error: print it and exit non-zero only when the
            # apply succeeded.
            print("\n== Cleaning up the example mask state ==")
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


if __name__ == "__main__":
    asyncio.run(main())