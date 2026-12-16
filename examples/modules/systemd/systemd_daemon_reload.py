# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Reload the systemd daemon with ``systemd.daemon_reload``.

This is a *usage* example, not part of the library. It shows both halves of
systemd daemon-reload control over a **real SSH transport** (asyncssh), using
reemote's two-phase execution model:

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it with ``validate_inventory``.
2. Build a branch-free deploy generator yielding ``OperationRequest``s,
   guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

``systemd.daemon_reload`` ports the baseline's operation of the same name and
keeps its contract in the no-unit form: it reads no fact and always yields a
single ``systemctl daemon-reload`` -- every run plans the reload as a change.
That is the right call when something *outside* reemote's knowledge touched a
unit file; a config-writing operation such as ``systemd.dropin`` therefore
chains its own reload only when it actually changed a file.

The ``unit`` form makes the reload **state-gated**: it reads
``SystemdNeedDaemonReload`` -- systemd's own ``NeedDaemonReload`` property
unioned with a stat of the unit load roots -- and yields the command only while
a reload is pending for that unit, either because the fragment it loaded went
stale or because a unit file or drop-in now shadows it (issue #75). This is
the idempotent companion of a ``files.install`` of a unit file -- after the
reload runs, a converged pass reports no change, so a handler request built
with ``restart_handler(..., daemon_reload=True)`` never breaks convergence.
The script demonstrates the contrast: the stateless reload is planned as a
change, the gated reload of the (unchanged) web-server unit is planned as no
change.

The script also gathers ``SystemdNeedDaemonReload`` directly over SSH before
either deploy runs, exercising its scope flags: the web-server unit per
family in system scope and the static, normally inactive
``systemd-tmpfiles-clean`` unit through ``user_mode=True``,
``user_mode=True`` with ``user_name`` (with and without ``machine=".host"``),
and the system manager's user-session view (``machine=".host"`` with
``user_name``, and ``user_name`` alone). The snapshot is printed.

The deploy requests exercise the remaining ``systemd.daemon_reload`` options
and scopes: ``no_block=True`` and ``force=True`` beside the stateless system
reload and the state-gated web-server reload, the stateless per-user manager
reload (``user_mode=True``), and the named user manager's reload
(``user_mode=True`` with ``user_name`` and ``no_block``/``force``). The
machine-scoped forms are state-gated on the safe unit: the system-manager
forms (``machine=".host"`` with ``user_name`` and ``user_name`` alone) require
interactive authentication for ``systemctl --machine=... daemon-reload`` even
under ``sudo``, so gating on the unchanged static unit keeps those requests
fact-reading and no-op instead of emitting that command; gating the named
user's manager form (``user_mode=True`` with ``machine=".host"`` and
``user_name``) on the unchanged unit keeps it fact-reading and no-op as well.
Machine-only scopes without ``user_name`` (``machine=".host"`` alone, and
``user_mode=True`` with ``machine=".host"`` but no ``user_name``) are
intentionally not exercised: an unprivileged fact read cannot authenticate the
system-manager form and the user-manager form is host-dependent.

Every request is guarded by ``is_supported`` -- alone or in the tuple
``(is_supported, has_login_user)`` for the named-user scopes -- admitting only
the ``"Ubuntu"`` and ``"RedHat"`` families listed in ``SUPPORTED_FAMILIES``
(imported from ``provision_systemd.py``), so hosts outside them such as the
OpenRC ``alpine`` host are skipped rather than failed. ``has_login_user`` skips
an inventory entry whose static connection data names no login user, and the
gated request's unit comes from ``web_server_unit``, a branch on static
``host.family`` that stays identical across both phases, so the determinism
guard holds. System-scope requests are flagged ``sudo=True``; per-user manager
requests need no escalation.

**Host prerequisite.** systemd is the baseline init system on Ubuntu and RedHat,
so ``provision_systemd.py --inventory inventory.json --present True`` is an
explicit no-op; this example assumes it is present and does not provision it.
A daemon reload leaves no file or service residue to undo, so the example needs
no cleanup pass.

Unlike the pytest suite -- which injects ``SimulatedHost`` via ``run``'s
``host_factory`` -- this example uses the default ``Host.from_inventory`` factory and
connects for real.

Run it with::

    uv run python examples/modules/systemd/systemd_daemon_reload.py --inventory inventory.json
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
    SystemdNeedDaemonReload,
    format_log,
    format_plan,
    gather_fact,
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


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``) and stays a stable
    module-level function, so both deploy phases reach the same decision.
    """
    return host.family in SUPPORTED_FAMILIES


def web_server_unit(host: Host) -> str:
    """The installed web-server unit name, by OS family (static data only).

    ``httpd`` on the RHEL-family hosts, ``apache2`` on the Debian-family
    one -- the same static branch the ``systemd_service`` example makes.
    """
    return "httpd" if host.family == "RedHat" else "apache2"


def login_user(host: Host) -> str | None:
    """The inventory login user from the static connection data, or None."""
    user = host.connection.get("username") or host.connection.get("user")
    return user if isinstance(user, str) and user else None


def has_login_user(host: Host) -> bool:
    """``when`` guard: the inventory names a login user for the scoped calls."""
    return login_user(host) is not None


# The unit whose per-user and machine-scoped reload-pending state is read, and
# whose gated system-manager reload is a no-op: systemd ships it as a static
# oneshot that is normally inactive with no drop-ins.
SAFE_UNIT = "systemd-tmpfiles-clean"

# Direct ``SystemdNeedDaemonReload`` snapshots printed by :func:`main`: the
# web-server unit's system-scope value and the scoped reads of ``SAFE_UNIT``.
PENDING: dict[str, bool] = {}
SCOPED_PENDING: dict[str, dict[str, bool]] = {}


async def _gather_reload_pending(
    inventory: list[dict],
) -> tuple[dict[str, bool], dict[str, dict[str, bool]]]:
    """Read ``SystemdNeedDaemonReload`` for every supported host, control-side.

    Grouped by family for the web-server unit so one gated read carries the
    name ``web_server_unit`` selects, then the safe unit's reload-pending state
    through each supported scope. The OpenRC hosts are left out entirely (no
    ``systemctl`` to run). ``gather_fact`` closes nothing, so the connections
    built here are closed before returning.
    """
    pending: dict[str, bool] = {}
    scoped: dict[str, dict[str, bool]] = {}
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        supported = [host for host in hosts if is_supported(host)]
        if not supported:
            return pending, scoped
        for family in ("Ubuntu", "RedHat"):
            group = [host for host in supported if host.family == family]
            if not group:
                continue
            by_host = await gather_fact(
                group, SystemdNeedDaemonReload, web_server_unit(group[0])
            )
            for host in group:
                pending[host.name] = by_host[host.name]
        user_by_host = await gather_fact(
            supported, SystemdNeedDaemonReload, SAFE_UNIT, user_mode=True
        )
        for host in supported:
            scoped.setdefault(host.name, {})["user_mode"] = user_by_host[host.name]
        by_user: dict[str, list[Host]] = {}
        for host in supported:
            user = login_user(host)
            if user is not None:
                by_user.setdefault(user, []).append(host)
        for user, group in by_user.items():
            scopes = (
                ("user_mode_user_name", {"user_mode": True, "user_name": user}),
                (
                    "user_mode_machine_user_name",
                    {"user_mode": True, "machine": ".host", "user_name": user},
                ),
                ("machine_user_name", {"machine": ".host", "user_name": user}),
                ("user_name", {"user_name": user}),
            )
            for label, scope in scopes:
                by_host = await gather_fact(
                    group, SystemdNeedDaemonReload, SAFE_UNIT, **scope
                )
                for host in group:
                    scoped.setdefault(host.name, {})[label] = by_host[host.name]
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return pending, scoped


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise daemon-reload options and scopes beside the web-server unit."""
    user = login_user(host)
    # The baseline's stateless contract: no fact read, always a change.
    yield op(
        systemd.daemon_reload,
        name="Reload systemd daemon",
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    # The state-gated form: yielded only while a reload is pending for the unit
    # (its loaded fragment went stale, or a new override shadows it), so a
    # converged host plans no change.
    yield op(
        systemd.daemon_reload,
        name="Reload if the web server unit is stale",
        unit=web_server_unit(host),
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    # Per-user manager reloads need no escalation and always succeed; the
    # named-user form is guarded on static inventory data.
    yield op(
        systemd.daemon_reload,
        name="Reload the login user's manager",
        user_mode=True,
        no_block=True,
        force=True,
        when=is_supported,
    )
    yield op(
        systemd.daemon_reload,
        name="Reload the named user's manager",
        user_mode=True,
        user_name=user,
        no_block=True,
        force=True,
        when=(is_supported, has_login_user),
    )
    # The system manager's machine-scoped forms stay state-gated on the safe
    # unit: a machine-scoped system daemon-reload needs interactive
    # authentication even under sudo, and the static safe unit is not pending.
    yield op(
        systemd.daemon_reload,
        name="Reload if the safe unit is stale for the named user session",
        unit=SAFE_UNIT,
        machine=".host",
        user_name=user,
        no_block=True,
        force=True,
        sudo=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.daemon_reload,
        name="Reload if the safe unit is stale for user_name alone",
        unit=SAFE_UNIT,
        user_name=user,
        no_block=True,
        force=True,
        sudo=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.daemon_reload,
        name="Reload if the safe unit is stale in the named user manager",
        unit=SAFE_UNIT,
        user_mode=True,
        machine=".host",
        user_name=user,
        no_block=True,
        force=True,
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

        # Snapshot the reload-pending state (the fact the gated form reads)
        # through each scope before either deploy runs, then close the hosts.
        pending, scoped = await _gather_reload_pending(inventory)
        PENDING.update(pending)
        SCOPED_PENDING.update(scoped)
        print("\n== Need daemon reload (SystemdNeedDaemonReload) ==")
        print(
            json.dumps(
                {"system": PENDING, "scoped_safe_unit": SCOPED_PENDING},
                indent=2,
                sort_keys=True,
            )
        )

        # --dry: prepare phase only; the reloads are planned, nothing is sent.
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
