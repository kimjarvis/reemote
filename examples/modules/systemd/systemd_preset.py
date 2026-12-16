# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Apply a unit's vendor preset policy with ``systemd.preset``.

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

``systemd.preset`` is a reemote original. A distribution ships *preset*
policies (``/usr/lib/systemd/system-preset``) saying which units should be
enabled or disabled by default; ``systemctl preset <unit>`` applies that policy
rather than an operator's explicit choice. The operation reads the
``SystemdUnitFiles`` fact and yields ``systemctl preset <unit>`` only when the
unit's current ``state`` differs from its ``preset`` policy -- a unit already
matching its preset, or one with no policy at all, is a no-op, and a unit absent
from the table is reported rather than preset blindly. ``all_units=True`` would
instead issue a stateless ``systemctl preset-all`` for every unit.

The script yields the *same* request twice to show idempotence across the two
phases: the prepare phase plans both as changes when httpd's state differs from
its preset (nothing is sent in prepare), while the apply phase presets on the
first and reports the second as a no-op, because the fresh per-step fact cache
now sees the state the preset produced.

``systemctl preset`` writes root-owned boot state, so the system-scope requests
are flagged ``sudo=True`` while per-user manager requests need no escalation.
Every request sets ``no_block=True`` and ``force=True``. The deploy also
exercises the scope options as harmless no-op requests on the static,
preset-less ``systemd-tmpfiles-clean`` unit: ``user_mode=True``, the named user
manager (``user_mode=True`` with ``user_name``, with and without
``machine=".host"``), and the system manager's user-session view
(``machine=".host"`` with ``user_name``, and ``user_name`` alone); a static
unit whose preset column is empty yields no command in any scope. Machine-only
scopes without ``user_name`` (``machine=".host"`` alone, and ``user_mode=True``
with ``machine=".host"`` but no ``user_name``) are intentionally not exercised:
an unprivileged fact read cannot authenticate the system-manager form and the
user-manager form is host-dependent. It then applies the all-users scope: a
single-unit preset of ``systemd-tmpfiles-setup`` with ``global_scope=True`` and
a ``preset-all`` with ``all_units=True`` and ``global_scope=True``. The deploy
requests carry ``when=is_supported`` -- or ``when=(is_supported,
has_login_user)`` for the named-user scopes -- while the cleanup restores httpd
under ``when=(is_supported, has_prior_state)`` and each recorded global restore
under ``when=is_supported``; ``is_supported`` admits only the ``"Ubuntu"`` and
``"RedHat"`` families listed in ``SUPPORTED_FAMILIES`` (imported from
``provision_systemd.py``) and reads only static inventory data (``host.family``
and the static login user) so hosts outside them such as the OpenRC ``alpine``
host are skipped rather than failing on a missing ``systemctl``, while
``has_prior_state`` restricts the httpd cleanup to hosts whose snapshot
recorded an enableable ``httpd`` unit.

**Host prerequisite.** systemd is the baseline init system on Ubuntu and RedHat,
so ``provision_systemd.py --inventory inventory.json --present True`` is an
explicit no-op; this example assumes it is present and does not provision it.
``systemctl preset`` writes root-owned boot state, so the example snapshots each
supported host's ``httpd`` unit-file state (``SystemdUnitFiles``) and the
global all-users entries whose state differs from their preset policy before
either deploy runs. It is self-restoring: a cleanup deploy in ``finally``
restores that captured enablement with ``systemd.service`` (``running=None``) --
re-enabling a unit the preset disabled or disabling one it enabled -- for httpd
and for every recorded global unit (``global_scope=True``), even after a failed
apply, so the shared host is left as found; ``--check`` never runs the cleanup.
Hosts where httpd was absent or in a state other than ``enabled`` or
``disabled`` before the run are skipped by the httpd cleanup guard, since there
is no enablement axis to restore there.

Run it with::

    uv run python examples/modules/systemd/systemd_preset.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    SystemdUnitFiles,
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

# The unit to preset. A bare name gets ``.service`` appended.
UNIT = "httpd"

# The static, preset-less unit used for the scoped no-op requests.
SAFE_UNIT = "systemd-tmpfiles-clean"

# The all-users unit managed with ``global_scope=True``.
GLOBAL_UNIT = "systemd-tmpfiles-setup"


def login_user(host: Host) -> str | None:
    """The inventory login user from the static connection data, or None."""
    user = host.connection.get("username") or host.connection.get("user")
    return user if isinstance(user, str) and user else None


def has_login_user(host: Host) -> bool:
    """``when`` guard: the inventory names a login user for the scoped calls."""
    return login_user(host) is not None



def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family in ``SUPPORTED_FAMILIES``.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function so both deploy phases reach the
    same eligibility decision and the determinism guard holds.
    """
    return host.family in SUPPORTED_FAMILIES


# ``host.name`` -> httpd's unit-file state before the example ran. Filled in
# control-side by :func:`main`, which reads ``SystemdUnitFiles`` before either
# deploy runs; a host outside ``SUPPORTED_FAMILIES`` or without the unit stays
# absent. A module-level snapshot dict updated ahead of the deploy -- the shape
# ``systemd_service.py`` uses for its ``UNIT`` LoadState snapshot -- so the
# cleanup predicates stay stable module-level functions that read no fact and
# open no connection.
PRIOR_STATE: dict[str, str] = {}


def has_prior_state(host: Host) -> bool:
    """``when`` guard: the snapshot recorded httpd as ``enabled`` or ``disabled``."""
    return PRIOR_STATE.get(host.name) in ("enabled", "disabled")


def prior_enabled(host: Host) -> bool:
    """``enabled`` argument: whether httpd was enabled before the preset run."""
    return PRIOR_STATE.get(host.name) == "enabled"


async def _snapshot_enablement(
    inventory: list[dict],
) -> tuple[dict[str, str], dict[str, tuple[tuple[str, bool], ...]]]:
    """Read the systemd hosts' httpd and global unit-file states, control-side.

    One system ``SystemdUnitFiles`` read for httpd -- the same fact
    ``systemd.preset`` compares against the vendor policy -- and one
    ``global_scope=True`` read recording every global unit whose enable/disable
    state differs from its preset policy, so the cleanup can restore it after
    the global preset requests. Non-systemd hosts are left out entirely (no
    ``systemctl`` to run) and a host where httpd is absent from the table stays
    absent from the snapshot. ``gather_fact`` closes nothing, so the connections
    built here are closed before returning.
    """
    states: dict[str, str] = {}
    restores: dict[str, tuple[tuple[str, bool], ...]] = {}
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        supported = [host for host in hosts if is_supported(host)]
        if not supported:
            return states, restores
        files_by_host = await gather_fact(supported, SystemdUnitFiles)
        unit = systemd.unit_name(UNIT)
        for host in supported:
            entry = files_by_host.get(host.name, {}).get(unit)
            if entry is None:
                continue
            state = str(entry.get("state", ""))
            if state:
                states[host.name] = state
        global_by_host = await gather_fact(
            supported, SystemdUnitFiles, global_scope=True
        )
        for host in supported:
            entries: list[tuple[str, bool]] = []
            files = global_by_host.get(host.name, {})
            for name in sorted(files):
                entry = files[name]
                state = str(entry.get("state", ""))
                policy = str(entry.get("preset", ""))
                if (
                    state in ("enabled", "disabled")
                    and policy in ("enabled", "disabled")
                    and state != policy
                ):
                    entries.append((name, state == "enabled"))
            if entries:
                restores[host.name] = tuple(entries)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return states, restores


def deploy(host: Host) -> Generator[OperationRequest]:
    """Apply httpd's preset -- twice -- then exercise the scopes and global form."""
    user = login_user(host)
    yield op(
        systemd.preset,
        name="Apply httpd preset",
        unit=UNIT,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.preset,
        name="Re-apply httpd preset (no-op)",
        unit=UNIT,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.preset,
        name="No-op preset of the safe unit in the login user's manager",
        unit=SAFE_UNIT,
        user_mode=True,
        no_block=True,
        force=True,
        when=is_supported,
    )
    yield op(
        systemd.preset,
        name="No-op preset of the safe unit in the named user manager",
        unit=SAFE_UNIT,
        user_mode=True,
        user_name=user,
        no_block=True,
        force=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.preset,
        name="No-op preset of the safe unit in the named user manager on this host",
        unit=SAFE_UNIT,
        user_mode=True,
        machine=".host",
        user_name=user,
        no_block=True,
        force=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.preset,
        name="No-op preset of the safe unit for the named user session",
        unit=SAFE_UNIT,
        machine=".host",
        user_name=user,
        no_block=True,
        force=True,
        sudo=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.preset,
        name="No-op preset of the safe unit selected by user_name alone",
        unit=SAFE_UNIT,
        user_name=user,
        no_block=True,
        force=True,
        sudo=True,
        when=(is_supported, has_login_user),
    )
    yield op(
        systemd.preset,
        name="Apply the all-users preset for the tmpfiles setup unit",
        unit=GLOBAL_UNIT,
        global_scope=True,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )
    yield op(
        systemd.preset,
        name="Apply the all-users preset to every unit",
        all_units=True,
        global_scope=True,
        no_block=True,
        force=True,
        sudo=True,
        when=is_supported,
    )


def build_cleanup(
    restores: dict[str, tuple[tuple[str, bool], ...]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Build the restore deploy from the frozen pre-deploy snapshot.

    ``restores`` maps each host to the ``(unit, prior_enabled)`` pairs whose
    global all-users enablement differed from its preset policy before the run.
    """

    def cleanup(host: Host) -> Generator[OperationRequest]:
        """Restore httpd and the global units' pre-run enablement, not run state."""
        yield op(
            systemd.service,
            name="Undo: restore httpd boot state",
            service=UNIT,
            running=None,
            enabled=prior_enabled(host),
            no_block=True,
            force=True,
            sudo=True,
            when=(is_supported, has_prior_state),
        )
        for unit, enabled in restores.get(host.name, ()):
            yield op(
                systemd.service,
                name=f"Undo: restore global boot state of {unit}",
                service=unit,
                running=None,
                enabled=enabled,
                global_scope=True,
                no_block=True,
                force=True,
                sudo=True,
                when=is_supported,
            )

    return cleanup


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

        # Snapshot each host's httpd unit-file state and the global entries
        # whose state differs from their preset policy before either deploy
        # runs, so the cleanup can restore the enablement the preset changed.
        # The hosts are closed straight away: ``run`` below materializes its own.
        prior_state, global_restore = await _snapshot_enablement(inventory)
        PRIOR_STATE.update(prior_state)
        cleanup_deploy = build_cleanup(global_restore)
        print("\n== Unit enablement (SystemdUnitFiles) ==")
        print(json.dumps(PRIOR_STATE, indent=2, sort_keys=True))
        print("\n== Global unit enablement to restore (SystemdUnitFiles) ==")
        print(
            json.dumps(
                {
                    host_name: [
                        {"unit": unit, "enabled": enabled}
                        for unit, enabled in entries
                    ]
                    for host_name, entries in global_restore.items()
                },
                indent=2,
                sort_keys=True,
            )
        )
        skipped = sorted(
            entry["host"]
            for entry in inventory
            if PRIOR_STATE.get(entry["host"]) not in ("enabled", "disabled")
        )
        if skipped:
            print(
                "\n== Skipped by cleanup (no systemd, httpd absent, or no "
                "enable/disable state): "
                + ", ".join(skipped)
                + " =="
            )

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
            # Restore the captured enablement whatever happened above -- the
            # shared host must come back as the sweep found it. A cleanup failure
            # must not replace the apply error: print it and exit non-zero only
            # when the apply succeeded.
            print("\n== Cleaning up the example boot-state change ==")
            try:
                _, cleanup_report, _ = await run(inventory, cleanup_deploy)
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