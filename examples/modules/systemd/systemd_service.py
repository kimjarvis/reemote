# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage a systemd unit's runtime and boot state with ``systemd.service``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from ``inventory.json`` in the current working directory and
   validate it up front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized or
   connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes. The inventory is read from
``inventory.json`` in the current working directory; edit it there to target your
machines.

``systemd.service`` is the canonical home of the operation formerly known as
``server.service`` (which remains a deprecated alias). It ports the baseline's
``systemd.service`` and manages one unit -- here the Apache web server, which
RHEL-family hosts ship as ``httpd`` and Debian-family hosts ship as ``apache2``
-- along two independent axes. ``running=True`` compares the
``SystemdServiceState`` fact
(a unit counts as running only when its ``ActiveState`` is ``active``) and
yields ``systemctl start`` only when it differs; ``enabled=True`` compares the
``SystemdServiceEnabled`` fact and yields ``systemctl enable`` only when the
unit is not already enabled on boot. The first request sets both, converging
runtime *and* boot state in one operation. Either axis can be opted out of with
``None``: the fourth request is ``running=None``, Ansible's ``state: omit`` --
the boot setting alone is managed and the unit's running state is left exactly
as it is.

The script yields the *same* start-and-enable request twice to show
idempotence across the two phases: the prepare phase plans both as changes
when httpd is not yet running (nothing is sent in prepare, so both compare
against the same pre-deployment state), while the apply phase starts on the
first and reports the second as a no-op, because the fresh per-step fact cache
now sees the state the first step produced.

A third request demonstrates the reemote extensions over the baseline's option
set: ``reloaded=True`` with ``soft_reload=True`` issues
``systemctl reload-or-try-restart`` (re-reading configuration without a full
restart, falling back to a restart when the unit has no reload handler),
gated on the unit actually running. ``reset_failed=True`` would first clear a
``failed`` state with ``reset-failed``, and ``now=True`` would add ``--now``
to the enable/disable so the boot change also starts/stops the unit
immediately; both are off here so the reload is the only extra command.

``systemctl`` writes root-owned state, so the requests are flagged
``sudo=True`` and the driver elevates their commands. The scope flags
(``user_mode``/``machine``/``user_name``) are left at their system-scope
defaults; a per-user manager would set ``user_mode=True`` and usually need no
escalation at all.

Every request carries two ``when`` guards, written as the tuple ``op`` accepts
(``(is_systemd, has_unit)``, both must pass) so the log names whichever one failed.
``is_systemd`` is the declarative eligibility guard every example in this directory
uses: it reads only **static** inventory data -- ``host.family`` -- never a mutable
fact, and it is a stable module-level function, so the prepare and apply phases reach
the same skip decision. The shared ``inventory.json`` in the current working directory
holds an ``alpine`` host (which uses OpenRC, not systemd) alongside systemd hosts, so
the run visibly manages the Apache unit on the systemd hosts and skips the Alpine one
with ``[skipped: when guard is_systemd]``.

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

Run it with::

    uv run python examples/modules/systemd/systemd_service.py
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
    SystemdUnitProperties,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    systemd,
    validate_inventory,
)


def is_systemd(host: Host) -> bool:
    """``when`` guard: the host runs systemd rather than OpenRC.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function -- the two rules every ``when``
    predicate follows so both deploy phases reach the same eligibility
    decision and the determinism guard holds. The ``"Alpine"`` family uses
    OpenRC, where ``systemctl`` is absent, so the driver skips it instead of
    failing on a missing binary.
    """
    return host.family != "Alpine"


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


# ``host.name`` -> the ``LoadState`` of the unit that host would be asked to manage.
# Filled in control-side by :func:`main`, which reads ``SystemdUnitProperties`` for
# each family's own unit name before either deploy runs; an OpenRC host is never
# probed, so its name stays absent. A module-level dict updated ahead of the deploy
# -- the shape the SELinux autorelabel example uses -- which lets :func:`has_unit`
# stay a stable module-level function that reads no fact and opens no connection.
UNIT: dict[str, str] = {}


def has_unit(host: Host) -> bool:
    """``when`` guard: the snapshot says this host really has the web server unit.

    ``systemctl show`` separates the two states the operation itself cannot:
    ``not-found`` for a unit no package installed, ``loaded`` for one that merely
    sits stopped. Reading the snapshot rather than a fact keeps the predicate
    side-effect-free and equal in both phases, and it is what turns "the demo
    manages a unit it never installs" into a visible skip.
    """
    return UNIT.get(host.name) == "loaded"


async def _gather_unit_states(inventory: list[dict]) -> dict[str, str]:
    """Read each systemd host's web server unit ``LoadState``, control-side.

    Grouped by family so one ``systemctl show`` carries the name that family's
    ``web_server_unit`` branch selects -- the Ubuntu hosts are asked about
    ``apache2``, the Enterprise Linux hosts about ``httpd``. The OpenRC hosts are
    left out entirely (no ``systemctl`` to run), which is why their names never
    reach :data:`UNIT`. ``gather_fact`` closes nothing, so the connections built
    here are closed before returning; a read-only fact sends no mutation, and the
    only failures it can raise are the transport ones ``main`` already reports.
    """
    states: dict[str, str] = {}
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        for family in ("Ubuntu", "RedHat"):
            group = [host for host in hosts if host.family == family]
            if not group:
                continue
            properties = await gather_fact(
                group, SystemdUnitProperties, web_server_unit(group[0])
            )
            for name, values in properties.items():
                states[name] = values.get("LoadState", "")
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    return states


def deploy(host: Host) -> Generator[OperationRequest]:
    """Start and enable the Apache unit -- twice, to show idempotence -- then soft-reload and re-assert boot state.

    The only branch reads static ``host.family`` (via ``web_server_unit``), so
    the request sequence is identical in the prepare and apply phases (a
    branch on a mutable fact would raise DeterminismError). Eligibility is
    expressed with the ``when=(is_systemd, has_unit)`` guard tuple each request
    carries, not with an ``if``: the first predicate drops the OpenRC hosts, the
    second the systemd hosts where no package ever installed the unit.
    """
    service = web_server_unit(host)
    yield op(
        systemd.service,
        name="Ensure httpd running and enabled",
        service=service,
        running=True,
        enabled=True,
        sudo=True,
        when=(is_systemd, has_unit),
    )
    yield op(
        systemd.service,
        name="Re-ensure httpd (no-op)",
        service=service,
        running=True,
        enabled=True,
        sudo=True,
        when=(is_systemd, has_unit),
    )
    yield op(
        systemd.service,
        name="Soft-reload httpd configuration",
        service=service,
        reloaded=True,
        soft_reload=True,
        sudo=True,
        when=(is_systemd, has_unit),
    )
    yield op(
        systemd.service,
        name="Re-assert httpd boot state only",
        service=service,
        running=None,
        enabled=True,
        sudo=True,
        when=(is_systemd, has_unit),
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Snapshot each host's web server unit before either deploy runs, so
        # ``has_unit`` can guard on it. One ``systemctl show`` per family group --
        # the unit name comes from ``web_server_unit``, the same branch the deploy
        # uses -- and the read is unprivileged and side-effect-free. The hosts are
        # closed straight away: ``run`` below materializes its own.
        UNIT.update(await _gather_unit_states(inventory))
        print("\n== Unit LoadState (SystemdUnitProperties) ==")
        print(json.dumps(UNIT, indent=2, sort_keys=True))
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
        # planned as [skipped: when guard is_systemd] or
        # [skipped: when guard has_unit] without materializing it.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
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
