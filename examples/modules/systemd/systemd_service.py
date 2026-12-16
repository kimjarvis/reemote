# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage a systemd unit's runtime and boot state with ``systemd.service``.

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
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes.

``systemd.service`` is the canonical home of the operation formerly known as
``server.service`` (which remains a deprecated alias). It ports the baseline's
``systemd.service`` and manages one unit -- here the Apache web server, which
RHEL-family hosts ship as ``httpd`` and Debian-family hosts ship as ``apache2``
-- along two independent axes. ``running=True`` compares the
``SystemdServiceState`` fact (a unit counts as running only when its
``ActiveState`` is ``active``) and yields ``systemctl start`` only when it
differs; ``enabled=True`` compares the ``SystemdServiceEnabled`` fact and yields
``systemctl enable`` only when the unit is not already enabled on boot. Either
axis can be opted out of with ``None`` (Ansible's ``state: omit``).

Both per-unit facts are also gathered directly over SSH before either deploy
runs, to exercise their options and scopes: ``SystemdServiceState`` and
``SystemdServiceEnabled`` for each host's web-server unit, the global all-users
``SystemdServiceEnabled`` state of the safe ``systemd-tmpfiles-setup`` unit
(``global_scope=True``), and scoped reads of the static, normally inactive
``systemd-tmpfiles-clean`` unit through ``user_mode=True``, the named user
manager (``user_mode=True`` with ``user_name``, with and without
``machine=".host"``), and the system manager's user-session view
(``machine=".host"`` with ``user_name``, and ``user_name`` alone). The
snapshots are printed, and the global enablement snapshot also drives the
cleanup.

The deploy requests exercise every ``systemd.service`` option the baseline
example did not: a plain ``reloaded=True`` (``systemctl reload``) beside the
``soft_reload=True`` variant (``reload-or-try-restart``); ``restarted=True``
on its own (a single ``systemctl restart``) and with ``sleep=1`` (split into
stop / sleep / start); the state-gated
``daemon_reload=True`` and ``reset_failed=True`` flags; a disable-then-enable
``now=True`` cycle (``--now``); and ``no_block=True``/``force=True``. The same
start-and-enable request is yielded twice to show idempotence across the two
phases: the prepare phase plans both as changes when httpd is not yet running
(nothing is sent in prepare, so both compare against the same pre-deployment
state), while the apply phase starts on the first and reports the second as a
no-op, because the fresh per-step fact cache now sees the state the first step
produced.

The scope flags are exercised as harmless no-op requests on
``systemd-tmpfiles-clean`` (already stopped, and ``static`` counts as enabled)
in the user manager (``user_mode=True``), the named user manager
(``user_mode=True`` with ``user_name``, with and without ``machine=".host"``),
and the system manager's user-session view (``machine=".host"`` with
``user_name``, and ``user_name`` alone). The login-user manager request carries
``when=is_supported``; the scopes that name the user carry
``when=(is_supported, has_login_user)``, so an inventory entry without a login
user skips those.
Machine-only scopes without ``user_name`` (``machine=".host"`` alone, and
``user_mode=True`` with ``machine=".host"`` but no ``user_name``) are
intentionally not exercised: an unprivileged fact read cannot authenticate the
system-manager form and the user-manager form is host-dependent.
``global_scope=True`` enables the all-users ``systemd-tmpfiles-setup`` unit
(``running=None``, with ``no_block=True`` and ``force=True``), changing it only
where the snapshot shows it disabled; the cleanup restores that captured
enablement.

``systemctl`` writes root-owned state, so system-scope requests are flagged
``sudo=True`` and the driver elevates their commands; per-user manager requests
need no escalation.

The web-server requests carry two ``when`` guards, written as the tuple ``op``
accepts (``(is_supported, has_unit)``, both must pass) so the log names
whichever one failed; the scoped no-op requests carry ``is_supported`` or
``(is_supported, has_login_user)`` and the global request carries
``(is_supported, has_prior_global)``.
``is_supported`` is the declarative eligibility guard every example in this directory
uses: it admits only the ``"Ubuntu"`` and ``"RedHat"`` families listed in
``SUPPORTED_FAMILIES`` imported from ``provision_systemd.py``, reading only
**static** inventory data -- ``host.family`` -- never a mutable fact, and it is a
stable module-level function, so the prepare and apply phases reach the same skip
decision. An inventory that also carries an OpenRC Alpine host therefore manages the
Apache unit on the systemd hosts and skips the Alpine one with
``[skipped: when guard is_supported]``.

``has_unit`` is the second half, and it exists because the example installs nothing:
a ``systemctl start`` for a unit no package shipped fails with exit 5 ``Unit ... not
found``, which would make the row measure the demo inventory's package state rather
than ``systemd.service``. It reads the ``LoadState`` of each host's web server unit --
``systemctl show`` answers ``not-found`` for a unit systemd cannot load, against
``loaded`` for an installed one -- but only through the ``UNIT`` snapshot ``main``
gathers with ``gather_fact`` **before** either deploy runs. The predicate itself reads
no fact and never touches a connection, so it stays stable across the two phases and
the determinism guard holds; the snapshot simply fills in what the fleet looked like
when the run started. A host the snapshot does not name -- an OpenRC host, or one the
inventory has grown since the last run -- is skipped, so the row reads ``skipped where
there is no webserver`` instead of failing.

The unit name itself is chosen per OS family by ``web_server_unit``, which
reads only static ``host.family`` (``apache2`` for the ``Ubuntu`` family,
``httpd`` otherwise). Like the ``when`` guard, that branch is stable
across both phases, so each host's request sequence stays deterministic even
though the unit name differs between hosts -- the same shape the
``composed_per_host_roles`` demonstration uses for per-host variation.

**Host prerequisite.** systemd is the baseline init system on Ubuntu and RedHat, so
``provision_systemd.py --inventory inventory.json --present True`` is an explicit
no-op; this example assumes it is present and does not provision it. The Apache unit
is not provisioned either: ``has_unit`` skips hosts where no package installed it.
The example is self-restoring -- a cleanup deploy in ``finally`` stops and disables
the web server unit and restores the snapshotted global enablement of
``systemd-tmpfiles-setup``, even after a failed apply; ``--check`` never runs
the cleanup. The cleanup stops and disables unconditionally rather than
restoring a snapshotted running/enabled state, so a web server that was already
running before the run is left stopped.

Run it with::

    uv run python examples/modules/systemd/systemd_service.py --inventory inventory.json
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
    SystemdServiceEnabled,
    SystemdServiceState,
    SystemdUnitProperties,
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

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function -- the two rules every ``when``
    predicate follows so both deploy phases reach the same eligibility
    decision and the determinism guard holds. These are the families
    ``provision_systemd.py`` supports; the OpenRC Alpine host has no
    ``systemctl``, so the driver skips it instead of failing on a missing
    binary.
    """
    return host.family in SUPPORTED_FAMILIES


def web_server_unit(host: Host) -> str:
    """Return the Apache web server's unit name for the host's OS family.

    RHEL-family hosts (``host.family == "RedHat"``) ship ``httpd``; the
    Debian-family hosts (``host.family == "Ubuntu"``) ship the same server
    under ``apache2``. A bare name gets ``.service`` appended by the
    operation; any other systemd suffix (``logrotate.timer``) would be kept
    as is. The branch reads only static inventory data (``host.family``),
    never a mutable fact, so the
    choice is identical in the prepare and apply phases and the determinism
    guard holds even though the unit name differs per host.
    """
    return "apache2" if host.family == "Ubuntu" else "httpd"


# The unit whose per-user, machine-scoped and global reads / no-op requests are
# exercised: systemd ships it on both supported families as a static oneshot
# that is normally inactive, so the no-op requests never touch runtime state.
SAFE_UNIT = "systemd-tmpfiles-clean"

# The unit managed with ``global_scope=True``: its all-users enablement is
# snapshotted before the deploy and restored by the cleanup.
GLOBAL_UNIT = "systemd-tmpfiles-setup"

# ``host.name`` -> the ``LoadState`` of the unit that host would be asked to manage.
# Filled in control-side by :func:`main`, which reads ``SystemdUnitProperties`` for
# each family's own unit name before either deploy runs; an OpenRC host is never
# probed, so its name stays absent. A module-level dict updated ahead of the deploy
# -- the shape the SELinux autorelabel example uses -- which lets :func:`has_unit`
# stay a stable module-level function that reads no fact and opens no connection.
UNIT: dict[str, str] = {}

# Direct ``SystemdServiceState`` / ``SystemdServiceEnabled`` snapshots printed by
# :func:`main`: the web-server unit's system-scope values, the global all-users
# enablement of ``GLOBAL_UNIT``, and the scoped reads of ``SAFE_UNIT``.
STATE: dict[str, str | None] = {}
ENABLED: dict[str, bool] = {}
GLOBAL_ENABLED: dict[str, bool] = {}
SCOPED_STATE: dict[str, dict[str, str | None]] = {}
SCOPED_ENABLED: dict[str, dict[str, bool]] = {}


def has_unit(host: Host) -> bool:
    """``when`` guard: the snapshot says this host really has the web server unit.

    ``systemctl show`` separates the two states the operation itself cannot:
    ``not-found`` for a unit no package installed, ``loaded`` for one that merely
    sits stopped. Reading the snapshot rather than a fact keeps the predicate
    side-effect-free and equal in both phases, and it is what turns "the demo
    manages a unit it never installs" into a visible skip.
    """
    return UNIT.get(host.name) == "loaded"


def login_user(host: Host) -> str | None:
    """The inventory login user from the static connection data, or None.

    Reads only static inventory fields (never a fact or a connection), so a
    predicate built on it is stable across both deploy phases.
    """
    user = host.connection.get("username") or host.connection.get("user")
    return user if isinstance(user, str) and user else None


def has_login_user(host: Host) -> bool:
    """``when`` guard: the inventory names a login user for the scoped calls."""
    return login_user(host) is not None


def has_prior_global(host: Host) -> bool:
    """``when`` guard: the snapshot recorded the global unit's enablement."""
    return host.name in GLOBAL_ENABLED


def prior_global_enabled(host: Host) -> bool:
    """``enabled`` argument: the global unit's pre-run all-users boot state."""
    return bool(GLOBAL_ENABLED.get(host.name, False))


async def _gather_service_facts(
    inventory: list[dict],
) -> tuple[
    dict[str, str],
    dict[str, str | None],
    dict[str, bool],
    dict[str, bool],
    dict[str, dict[str, str | None]],
    dict[str, dict[str, bool]],
]:
    """Read the service facts for every supported host, control-side.

    Grouped by family so one ``systemctl show`` carries the name that family's
    ``web_server_unit`` branch selects -- the Ubuntu hosts are asked about
    ``apache2``, the Enterprise Linux hosts about ``httpd``. The OpenRC hosts are
    left out entirely (no ``systemctl`` to run). Also reads the global
    all-users enablement of ``GLOBAL_UNIT`` and the scoped reads of
    ``SAFE_UNIT`` (``user_mode``, ``user_name`` and ``machine`` variants).
    ``gather_fact`` closes nothing, so the connections built here are closed
    before returning; a read-only fact sends no mutation, and the only failures
    it can raise are the transport ones ``main`` already reports.
    """
    unit_states: dict[str, str] = {}
    states: dict[str, str | None] = {}
    enabled: dict[str, bool] = {}
    global_enabled: dict[str, bool] = {}
    scoped_states: dict[str, dict[str, str | None]] = {}
    scoped_enabled: dict[str, dict[str, bool]] = {}
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        supported = [host for host in hosts if is_supported(host)]
        if not supported:
            return (
                unit_states,
                states,
                enabled,
                global_enabled,
                scoped_states,
                scoped_enabled,
            )
        for family in ("Ubuntu", "RedHat"):
            group = [host for host in supported if host.family == family]
            if not group:
                continue
            service = web_server_unit(group[0])
            properties = await gather_fact(group, SystemdUnitProperties, service)
            state_by_host = await gather_fact(group, SystemdServiceState, service)
            enabled_by_host = await gather_fact(
                group, SystemdServiceEnabled, service
            )
            for host in group:
                unit_states[host.name] = properties[host.name].get("LoadState", "")
                states[host.name] = state_by_host[host.name]
                enabled[host.name] = enabled_by_host[host.name]
        global_enabled.update(
            await gather_fact(
                supported, SystemdServiceEnabled, GLOBAL_UNIT, global_scope=True
            )
        )
        user_states = await gather_fact(
            supported, SystemdServiceState, SAFE_UNIT, user_mode=True
        )
        user_enabled = await gather_fact(
            supported, SystemdServiceEnabled, SAFE_UNIT, user_mode=True
        )
        for host in supported:
            scoped_states.setdefault(host.name, {})["user_mode"] = user_states[
                host.name
            ]
            scoped_enabled.setdefault(host.name, {})["user_mode"] = user_enabled[
                host.name
            ]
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
                state_by_host = await gather_fact(
                    group, SystemdServiceState, SAFE_UNIT, **scope
                )
                enabled_by_host = await gather_fact(
                    group, SystemdServiceEnabled, SAFE_UNIT, **scope
                )
                for host in group:
                    scoped_states.setdefault(host.name, {})[label] = state_by_host[
                        host.name
                    ]
                    scoped_enabled.setdefault(host.name, {})[label] = enabled_by_host[
                        host.name
                    ]
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return (
        unit_states,
        states,
        enabled,
        global_enabled,
        scoped_states,
        scoped_enabled,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise ``systemd.service`` options and scopes over the Apache unit.

    The only branches read static inventory data (``host.family`` and the
    login user), so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError).
    Eligibility is expressed with the ``when=(is_supported, has_unit)`` guard
    tuple each Apache request carries, not with an ``if``: the first predicate
    drops the unsupported families, the second the systemd hosts where no
    package ever installed the unit. The scoped no-op requests carry
    ``when=is_supported`` for the login-user manager and
    ``when=(is_supported, has_login_user)`` for the scopes that name the user,
    so an entry without a login user skips those; the global request uses
    ``has_prior_global`` so it runs only where the snapshot recorded the
    all-users unit.
    """
    service = web_server_unit(host)
    user = login_user(host)
    yield op(
        systemd.service,
        name="Ensure httpd running and enabled",
        service=service,
        running=True,
        enabled=True,
        sudo=True,
        when=(is_supported, has_unit),
    )
    yield op(
        systemd.service,
        name="Re-ensure httpd (no-op)",
        service=service,
        running=True,
        enabled=True,
        sudo=True,
        when=(is_supported, has_unit),
    )
    yield op(
        systemd.service,
        name="Soft-reload httpd configuration",
        service=service,
        reloaded=True,
        soft_reload=True,
        sudo=True,
        when=(is_supported, has_unit),
    )
    yield op(
        systemd.service,
        name="Reload httpd configuration",
        service=service,
        reloaded=True,
        no_block=True,
        force=True,
        sudo=True,
        when=(is_supported, has_unit),
    )
    yield op(
        systemd.service,
        name="Restart httpd",
        service=service,
        restarted=True,
        sudo=True,
        when=(is_supported, has_unit),
    )
    yield op(
        systemd.service,
        name="Restart httpd with a one-second pause",
        service=service,
        restarted=True,
        sleep=1,
        sudo=True,
        when=(is_supported, has_unit),
    )
    yield op(
        systemd.service,
        name="Reload pending unit files before httpd",
        service=service,
        daemon_reload=True,
        running=None,
        sudo=True,
        when=(is_supported, has_unit),
    )
    yield op(
        systemd.service,
        name="Clear a failed httpd state before starting",
        service=service,
        reset_failed=True,
        running=None,
        sudo=True,
        when=(is_supported, has_unit),
    )
    yield op(
        systemd.service,
        name="Disable httpd on boot and stop it with --now",
        service=service,
        running=None,
        enabled=False,
        now=True,
        sudo=True,
        when=(is_supported, has_unit),
    )
    yield op(
        systemd.service,
        name="Re-enable httpd on boot and start it with --now",
        service=service,
        running=True,
        enabled=True,
        now=True,
        sudo=True,
        when=(is_supported, has_unit),
    )
    yield op(
        systemd.service,
        name="Re-assert httpd boot state only",
        service=service,
        running=None,
        enabled=True,
        sudo=True,
        when=(is_supported, has_unit),
    )
    yield op(
        systemd.service,
        name="No-op safe unit in the login user's manager",
        service=SAFE_UNIT,
        running=None,
        enabled=True,
        user_mode=True,
        when=is_supported,
    )
    yield op(
        systemd.service,
        name="No-op safe unit for the named user manager",
        service=SAFE_UNIT,
        running=None,
        enabled=True,
        user_mode=True,
        user_name=user,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.service,
        name="No-op safe unit for the named user manager on this host",
        service=SAFE_UNIT,
        running=None,
        enabled=True,
        user_mode=True,
        machine=".host",
        user_name=user,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.service,
        name="No-op safe unit for the user session from the system manager",
        service=SAFE_UNIT,
        running=None,
        enabled=True,
        machine=".host",
        user_name=user,
        sudo=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.service,
        name="No-op safe unit selected by user_name alone",
        service=SAFE_UNIT,
        running=None,
        enabled=True,
        user_name=user,
        sudo=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.service,
        name="Enable the all-users tmpfiles setup unit",
        service=GLOBAL_UNIT,
        running=None,
        enabled=True,
        global_scope=True,
        no_block=True,
        force=True,
        sudo=True,
        when=(is_supported, has_prior_global),
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Undo the example's changes: stop/disable httpd and restore global state."""
    yield op(
        systemd.service,
        name="Undo: stop and disable httpd",
        service=web_server_unit(host),
        running=False,
        enabled=False,
        sudo=True,
        when=(is_supported, has_unit),
    )
    yield op(
        systemd.service,
        name="Undo: restore the global tmpfiles setup enablement",
        service=GLOBAL_UNIT,
        running=None,
        enabled=prior_global_enabled(host),
        global_scope=True,
        no_block=True,
        force=True,
        sudo=True,
        when=(is_supported, has_prior_global),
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

        # Snapshot the service facts before either deploy runs: the web server
        # LoadState drives ``has_unit``, the state/enabled reads show the two
        # per-unit facts and their scopes, and the global enablement drives the
        # cleanup restore. The hosts are closed straight away: ``run`` below
        # materializes its own.
        (
            unit_states,
            states,
            enabled,
            global_enabled,
            scoped_states,
            scoped_enabled,
        ) = await _gather_service_facts(inventory)
        UNIT.update(unit_states)
        STATE.update(states)
        ENABLED.update(enabled)
        GLOBAL_ENABLED.update(global_enabled)
        SCOPED_STATE.update(scoped_states)
        SCOPED_ENABLED.update(scoped_enabled)
        print("\n== Unit LoadState (SystemdUnitProperties) ==")
        print(json.dumps(UNIT, indent=2, sort_keys=True))
        print("\n== Service state (SystemdServiceState) ==")
        print(
            json.dumps(
                {"system": STATE, "scoped_safe_unit": SCOPED_STATE},
                indent=2,
                sort_keys=True,
            )
        )
        print("\n== Service enabled (SystemdServiceEnabled) ==")
        print(
            json.dumps(
                {
                    "system": ENABLED,
                    "global": GLOBAL_ENABLED,
                    "scoped_safe_unit": SCOPED_ENABLED,
                },
                indent=2,
                sort_keys=True,
            )
        )
        skipped = sorted(
            entry["host"]
            for entry in inventory
            if UNIT.get(entry["host"]) != "loaded"
        )
        if skipped:
            print(
                "\n== Skipped (no systemd, or the unit is not installed): "
                + ", ".join(skipped)
                + " =="
            )

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent. A request a ``when`` guard rejects is
        # planned as [skipped: when guard is_supported] or
        # [skipped: when guard has_unit] without materializing it.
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
            # Undo the example unit changes whatever happened above -- the shared
            # host must come back as the sweep found it. A cleanup failure must
            # not replace the apply error: print it and exit non-zero only when
            # the apply succeeded.
            print("\n== Cleaning up the example unit changes ==")
            try:
                _, cleanup_report, _ = await run(inventory, cleanup)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
