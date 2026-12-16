# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Clear a systemd unit's failed state with ``systemd.reset_failed``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` before any host is connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``), opening real asyncssh connections that
``run`` closes when it finishes.

``systemd.reset_failed`` is a reemote original. The baseline folds reset-failed
into ``systemd.service`` (the enhanced ``service`` keeps a ``reset_failed``
flag); this standalone operation covers the reset-only case. It is idempotent:
it reads the ``SystemdServiceState`` fact and yields ``systemctl reset-failed``
only when the unit's ``ActiveState`` is ``failed`` -- any other state is left
alone, because the real command is a no-op then. A failed unit otherwise
refuses to start until its failure is cleared, so this is the recovery step
before a start.

The script yields the *same* request twice to show idempotence across the two
phases: the prepare phase plans both as changes when httpd is failed (nothing
is sent in prepare), while the apply phase resets on the first and reports the
second as a no-op, because the fresh per-step fact cache now sees the
``inactive`` state the reset produced.

``systemctl reset-failed`` writes root-owned state, so the system-scope requests
are flagged ``sudo=True`` while per-user manager requests need no escalation.
Every request sets ``no_block=True`` and ``force=True``. The deploy adds
harmless scoped requests on the static, normally inactive
``systemd-tmpfiles-clean`` unit through ``user_mode=True``, the named user
manager (``user_mode=True`` with ``user_name``, with and without
``machine=".host"``), and the system manager's user-session view
(``machine=".host"`` with ``user_name``, and ``user_name`` alone); because the
safe unit is not ``failed`` the operation reads the fact and yields no
command. Machine-only scopes without ``user_name`` (``machine=".host"``
alone, and ``user_mode=True`` with ``machine=".host"`` but no ``user_name``)
are intentionally not exercised: an unprivileged fact read cannot authenticate
the system-manager form and the user-manager form is host-dependent. The named-user
requests carry the guard tuple ``when=(is_supported, has_login_user)`` so an
inventory entry without a login user skips them. ``is_supported`` admits only
the ``"Ubuntu"`` and ``"RedHat"`` families listed in ``SUPPORTED_FAMILIES``
(imported from ``provision_systemd.py``) and reads only static inventory data
(``host.family`` and the static login user) so hosts outside them such as the
OpenRC ``alpine`` host are skipped rather than failing on a missing
``systemctl``.

**Host prerequisite.** systemd is the baseline init system on Ubuntu and RedHat,
so ``provision_systemd.py --inventory inventory.json --present True`` is an
explicit no-op; this example assumes it is present and does not provision it.
Clearing a unit's failed state is an irreversible maintenance action -- there is
no meaningful inverse that re-fails a unit -- and it leaves no file or service
artifacts, so the example needs no cleanup pass.

Run it with::

    uv run python examples/modules/systemd/systemd_reset_failed.py --inventory inventory.json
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

# The unit whose failed state to clear. A bare name gets ``.service`` appended.
UNIT = "httpd"

# The unit used for the scoped no-op requests: a static oneshot shipped by
# systemd that is normally inactive, so a reset-failed request reads the state
# and yields no command.
SAFE_UNIT = "systemd-tmpfiles-clean"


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
    """Reset httpd's failed state -- twice -- then exercise the scoped requests.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the ``when`` guards express eligibility, not an ``if``.
    """
    user = login_user(host)
    yield op(
        systemd.reset_failed,
        name="Reset httpd failed state",
        unit=UNIT,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.reset_failed,
        name="Re-reset httpd (no-op)",
        unit=UNIT,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.reset_failed,
        name="No-op reset of the safe unit in the login user's manager",
        unit=SAFE_UNIT,
        user_mode=True,
        no_block=True,
        force=True,
        when=is_supported,
    )
    yield op(
        systemd.reset_failed,
        name="No-op reset of the safe unit in the named user manager",
        unit=SAFE_UNIT,
        user_mode=True,
        user_name=user,
        no_block=True,
        force=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.reset_failed,
        name="No-op reset of the safe unit in the named user manager on this host",
        unit=SAFE_UNIT,
        user_mode=True,
        machine=".host",
        user_name=user,
        no_block=True,
        force=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.reset_failed,
        name="No-op reset of the safe unit for the named user session",
        unit=SAFE_UNIT,
        machine=".host",
        user_name=user,
        no_block=True,
        force=True,
        sudo=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.reset_failed,
        name="No-op reset of the safe unit selected by user_name alone",
        unit=SAFE_UNIT,
        user_name=user,
        no_block=True,
        force=True,
        sudo=True,
        when=(is_supported, has_login_user),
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

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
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