# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: tune a PostgreSQL configuration parameter on real Ubuntu and RedHat hosts.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**
(asyncssh):

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

``postgresql.setting`` is a reemote-original operation modeled on
Ansible's ``postgresql_set``, tuning a GUC through ALTER SYSTEM SET/RESET
-- which writes ``postgresql.auto.conf``, overriding the main
configuration file (the config-file-rewrite apply method is deliberately
dropped). The GUC parameter is named ``setting`` (not Ansible's ``name``,
which ``op()`` consumes as the request's display name). It reads the
``PostgresqlSettings`` fact and compares the
requested value against the parameter's current ``setting`` as text in
the parameter's own unit -- there is no unit normalization, so pass
``262144`` rather than ``2GB`` for ``shared_buffers`` in 8kB blocks.
``present=False`` resets the parameter (a no-op when its source is
already ``default``), and ``reload=True`` follows a change with ``SELECT
pg_reload_conf()`` so reloadable parameters take effect without a
restart; restart-required parameters still carry ``pending_restart`` in
the fact until the server restarts. An unknown parameter name raises
``ValueError`` in prepare.

The script sets ``log_min_duration_statement`` (a reloadable,
superuser-settable logging parameter) and yields the same request twice:
in the prepare phase (where nothing is sent) both plan as changes, but in
the apply phase the second request's fresh per-step fact cache sees the
first ALTER SYSTEM SET and reports the setting already holds the value
-- with no reload command, which only ever follows a change.

**Host prerequisite.** This example needs a running PostgreSQL server, and the script
provisions one: before its own logic it awaits ``provision_postgresql`` from the sibling
``provision_postgresql.py``, which installs the server (the ``postgresql`` deb on
Ubuntu, the ``postgresql-server`` RPM on RedHat -- from the ``postgresql`` module on EL9, the base package on EL10),
initializes the Enterprise Linux cluster with ``postgresql-setup --initdb`` where it has
none, and brings ``postgresql.service`` up on both families. Every step is idempotent,
so a converged host plans no change and sends nothing. Both installs create the
``postgres`` OS user, and a stock ``pg_hba.conf`` admits the ``postgres`` role over the
local socket by peer authentication only -- that is, for that OS user only -- so the
example attaches ``privilege = {"sudo_user": "postgres"}`` to its Ubuntu and RedHat
inventory entries: every ``sudo=True`` request then rides ``sudo -u postgres``, and a
fact read the login user cannot answer is re-run the same way (the ``FileContents``
elevated-fallback precedent). No password is involved anywhere. Replace
``inventory.json`` in the current working directory with your own file of PostgreSQL
machines to run live.

Every request carries ``when=is_postgresql_host``, the declarative eligibility guard:
the predicate reads only **static** inventory data -- ``host.family``, set by the
``"family"`` key of the inventory entry -- and is a stable module-level function, so the
prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"Ubuntu"`` and ``"RedHat"``
families -- the ``"Alpine"`` one -- neither the commands nor the facts behind them run,
and plan and log render the step as ``[skipped: when guard is_postgresql_host]`` in its
lockstep slot. The inventory is read from ``inventory.json`` in the current working
directory; edit it there to target your machines.

The ``sudo=True`` requests ride under the ``postgres`` OS user -- the
``sudo_user`` of the ``privilege`` section ``main`` attaches to the Ubuntu and
RedHat entries -- and every request passes ``psql_user="postgres"``, so
the ``psql`` client reaches the ``postgres`` superuser role through the stock
peer-authenticated local socket. No password travels through operation
arguments, plans or logs (the baseline's ``psql_password`` option is
deliberately dropped namespace-wide).

Run it with::

    uv run python examples/modules/postgresql/postgresql_setting.py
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
    postgresql,
    run,
    validate_inventory,
)

# The PostgreSQL provisioning helper sits beside this script; add its directory
# to sys.path so ``import provision_postgresql`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_postgresql import provision_postgresql

# The privilege section this example attaches to its Ubuntu and RedHat inventory
# entries (the shared inventory.json carries none): ``sudo_user`` is the run-AS
# target, so every ``sudo=True`` request becomes ``sudo -u postgres`` and the
# stock peer-authentication rule admits the ``postgres`` role over the local
# socket without a password.
PRIVILEGE = {"sudo_user": "postgres"}


def is_postgresql_host(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The Ubuntu and
    RedHat demo hosts are the ones ``provision_postgresql.py`` installs and
    initializes a server on before this example runs (see the module
    docstring); on the Alpine host outside them every ``psql`` command would
    fail before doing anything, so the driver skips it instead.
    """
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Set log_min_duration_statement to 500ms twice, reloading on change.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    ALTER SYSTEM needs superuser, so both requests are flagged
    ``sudo=True`` (``postgres``) and connect as the ``postgres`` role through
    ``psql_user="postgres"``.
    """
    yield op(
        postgresql.setting,
        name="Log statements slower than 500ms",
        setting="log_min_duration_statement",
        value="500",
        reload=True,
        sudo=True,
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.setting,
        name="Log statements slower than 500ms (again)",
        setting="log_min_duration_statement",
        value="500",
        reload=True,
        sudo=True,
        psql_user="postgres",
        when=is_postgresql_host,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install, initialize and start the PostgreSQL server every request
        # below talks to, so the example runs on a host that never had one
        # (see provision_postgresql.py). Root's job throughout -- which is why
        # it happens before the privilege section is attached.
        print("\n== Provisioning postgresql (provision_postgresql.py) ==")
        await provision_postgresql(inventory)

        # The shared inventory.json carries no privilege section; attach this
        # example's to the entries the guard admits, before any Host is
        # materialized, so each ``sudo=True`` request runs as
        # ``sudo -u postgres`` and the stock peer rule admits the role.
        for entry in inventory:
            if entry.get("family") in ("Ubuntu", "RedHat"):
                entry["privilege"] = dict(PRIVILEGE)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())