# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: grant table privileges to an application role on real Ubuntu, RedHat and Alpine hosts.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**
(asyncssh):

1. Read the inventory file named by the required ``-i``/``--inventory`` argument (e.g.
   ``inventory.json``) and parse it as JSON -- an inventory is just a list of
   dictionaries, which is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError`` naming
   the offending entry, *before* any host is materialized or connected.
2. Build the bootstrap and deploy scripts as generators yielding
   ``OperationRequest`` objects, each guarded by a ``when`` predicate. The
   bootstrap provisions the grantee roles and the ``appdb`` database before
   the guarded deploy reads its PostgreSQL catalogs.
3. Run the bootstrap, then the prepare phase to get a plan, and the apply
   phase to execute it (``--check`` probes the bootstrap read-only and stops
   before any change).

``postgresql.privilege`` is a reemote-original operation modeled on
Ansible's ``postgresql_privs``: it reads the ``PostgresqlPrivileges`` fact
for the grantee's current grants and touches only the difference --
``present=True`` grants just the missing privileges (``ALL`` expands to
the object type's full set), ``present=False`` revokes just the held
ones, and ``grant_option`` upgrades to WITH GRANT OPTION or withdraws
only the option. Objects are named by ``objects`` (bare or
``schema.name``) or by ``all_in_schema``. ``role`` also accepts a tuple
of grantees (Ansible's ``roles`` plural), each reconciled against its own
grants, and the ``default_privs`` object type manages ALTER DEFAULT
PRIVILEGES idempotently against the ``PostgresqlDefaultPrivileges`` fact:
``objects`` names the object classes (tables, sequences, functions,
types, schemas), ``all_in_schema`` scopes IN SCHEMA and ``target_roles``
names the FOR ROLE targets whose future objects the defaults cover.

A separate ``bootstrap`` run first provisions the grantee roles and the
``appdb`` database, then the guarded deploy creates the table (through the
``postgresql.sql`` escape hatch with a naturally idempotent statement) and
yields the same grant requests twice: in the prepare phase (where nothing
is sent) both plan as changes, but in the apply phase the second request's
fresh per-step fact cache sees the first GRANT and reports the roles
already have the privileges.

**Host prerequisite.** This example assumes a running PostgreSQL server and
does not provision it: run the standalone sibling ``provision_postgresql.py``
first with ``--inventory inventory.json --present True`` (the same script with
``--present False`` removes the server again). On Ubuntu it installs the
``postgresql`` and ``postgresql-contrib`` debs and starts
``postgresql.service``; on RedHat it installs ``postgresql-server`` and
``postgresql-contrib`` (from the ``postgresql`` module stream on EL9, the base
packages on EL10), initializes the cluster with ``postgresql-setup --initdb``
where it has none, and starts ``postgresql.service``; on Alpine it installs
``postgresql17`` and ``postgresql17-contrib`` via ``apk`` and starts the OpenRC
``postgresql`` service. Every install creates the ``postgres`` OS user, and a
stock ``pg_hba.conf`` admits the ``postgres`` role over the local socket by
peer authentication only -- that is, for that OS user only -- so ``main`` calls
``attach_postgresql_privilege`` to attach ``privilege = {"sudo_user":
"postgres"}`` on Ubuntu/RedHat and ``privilege = {"doas_user": "postgres"}`` on
Alpine to the supported inventory entries. Every database request carries
``**escalation(host)``, which renders ``sudo -u postgres`` on Ubuntu/RedHat or
``doas -n -u postgres`` on Alpine, and a fact read the login user cannot answer
is re-run elevated the same way (the ``FileContents`` elevated-fallback
precedent). No password is involved anywhere. The inventory is read from the
file named by ``--inventory`` (e.g. ``inventory.json``); replace it with your
own file of PostgreSQL machines to run live.

Every request carries ``when=is_postgresql_host``, the declarative eligibility
guard: the predicate reads only **static** inventory data -- ``host.family``,
set by the ``"family"`` key of the inventory entry -- and is a stable
module-level function, so the prepare and apply phases reach the same skip
decision. The driver skips a rejected request without materializing it, so on
hosts outside ``SUPPORTED_FAMILIES`` (Ubuntu, RedHat and Alpine) neither the
commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_postgresql_host]`` in its lockstep slot.

The requests' ``**escalation(host)`` rides under the ``postgres`` OS user --
the ``sudo_user``/``doas_user`` of the ``privilege`` section
``attach_postgresql_privilege`` attaches to the supported entries -- and every
request passes ``psql_user="postgres"``, so the ``psql`` client reaches the
``postgres`` superuser role through the stock peer-authenticated local socket.
No password travels through operation arguments, plans or logs (the baseline's
``psql_password`` option is deliberately dropped namespace-wide).

Pass ``--check`` for a read-only preview: it probes the bootstrap setup with a
dry plan, reports any host where the grantee roles or ``appdb`` are missing and
skips the guarded plan, and never creates or removes anything. Without
``--check``, after the bootstrap and guarded apply run (including a failed
apply), ``main`` runs a cleanup deploy in a ``finally`` that revokes the table
and default privileges, drops ``appdb`` (which removes the ``public.users``
table), and finally drops both grantee roles with ``present=False``, leaving
only the provisioned server behind. A cleanup failure is printed on its own and
never replaces an apply failure, but exits non-zero after a successful apply.

Run it with::

    uv run python examples/modules/postgresql/postgresql_privilege.py --inventory inventory.json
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
from provision_postgresql import (
    SUPPORTED_FAMILIES,
    attach_postgresql_privilege,
    escalation,
    inventory_parser,
)

# The table the grant targets, created through the sql escape hatch with a
# naturally idempotent statement (postgresql has no typed table operation).
USERS_SQL = (
    "CREATE TABLE IF NOT EXISTS public.users (id integer, email text)"
)


def is_postgresql_host(host: Host) -> bool:
    """``when`` guard: the host belongs to a supported PostgreSQL OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The Ubuntu,
    RedHat and Alpine demo hosts are the ones the standalone
    ``provision_postgresql.py --present True`` run installs and starts a server
    on before this example runs (see the module docstring); ``host.family`` must
    be in ``SUPPORTED_FAMILIES``, so any other family is skipped instead.
    """
    return host.family in SUPPORTED_FAMILIES


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Ensure the grantee roles and ``appdb`` database the grants target."""
    yield op(
        postgresql.role,
        name="Ensure app grantee role",
        role="app_user",
        login=True,
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.role,
        name="Ensure reporting grantee role",
        role="report_user",
        login=True,
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.database,
        name="Ensure app database",
        database="appdb",
        owner="app_user",
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create the users table, then grant to one and two grantees.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    Every request carries ``**escalation(host)`` (``postgres``) and connects as
    the ``postgres`` role through ``psql_user="postgres"``: creating the table
    and granting on a postgres-owned table need its owner.
    """
    yield op(
        postgresql.sql,
        name="Ensure users table",
        sql=USERS_SQL,
        psql_database="appdb",
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.privilege,
        name="Grant SELECT and INSERT on users",
        privileges=("SELECT", "INSERT"),
        role="app_user",
        object_type="table",
        objects=("public.users",),
        psql_database="appdb",
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.privilege,
        name="Grant SELECT and INSERT on users (again)",
        privileges=("SELECT", "INSERT"),
        role="app_user",
        object_type="table",
        objects=("public.users",),
        psql_database="appdb",
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    # Ansible's roles plural: one request reconciles both grantees against
    # their own grants -- app_user already holds SELECT, so only
    # report_user's grant is yielded.
    yield op(
        postgresql.privilege,
        name="Grant SELECT on users to both grantees",
        privileges=("SELECT",),
        role=("app_user", "report_user"),
        object_type="table",
        objects=("public.users",),
        psql_database="appdb",
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.privilege,
        name="Grant SELECT on users to both grantees (again)",
        privileges=("SELECT",),
        role=("app_user", "report_user"),
        object_type="table",
        objects=("public.users",),
        psql_database="appdb",
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    # default_privs: tables app_user creates in the FUTURE carry SELECT for
    # both grantees. target_roles names the FOR ROLE target explicitly (the
    # database owner), so the SQL and the fact comparison address the same
    # role regardless of who connects.
    yield op(
        postgresql.privilege,
        name="Default SELECT on future app_user tables",
        privileges=("SELECT",),
        role=("app_user", "report_user"),
        object_type="default_privs",
        objects=("tables",),
        target_roles="app_user",
        psql_database="appdb",
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.privilege,
        name="Default SELECT on future app_user tables (again)",
        privileges=("SELECT",),
        role=("app_user", "report_user"),
        object_type="default_privs",
        objects=("tables",),
        target_roles="app_user",
        psql_database="appdb",
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Revoke the grants, then drop the database and grantee roles."""
    yield op(
        postgresql.privilege,
        name="Revoke default SELECT on future app_user tables",
        privileges=("SELECT",),
        role=("app_user", "report_user"),
        object_type="default_privs",
        objects=("tables",),
        target_roles="app_user",
        psql_database="appdb",
        present=False,
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.privilege,
        name="Revoke SELECT and INSERT on users",
        privileges=("SELECT", "INSERT"),
        role="app_user",
        object_type="table",
        objects=("public.users",),
        psql_database="appdb",
        present=False,
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.privilege,
        name="Revoke SELECT on users from both grantees",
        privileges=("SELECT",),
        role=("app_user", "report_user"),
        object_type="table",
        objects=("public.users",),
        psql_database="appdb",
        present=False,
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.database,
        name="Drop app database",
        database="appdb",
        present=False,
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.role,
        name="Drop app grantee role",
        role="app_user",
        present=False,
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.role,
        name="Drop reporting grantee role",
        role="report_user",
        present=False,
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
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

        # The shared inventory.json carries no privilege section; attach this
        # example's to the supported entries, before any Host is materialized,
        # so each request escalates to the ``postgres`` OS user (``sudo -u
        # postgres`` on Ubuntu and RedHat, ``doas -n -u postgres`` on Alpine)
        # and the stock peer rule admits the role.
        attach_postgresql_privilege(inventory)

        if args.check:
            # Read-only preview: the setup probe gathers facts for real, but no
            # create, grant or removal command is sent. The guarded plan needs
            # appdb to exist already, so report any host without it.
            print("\n== Check (read-only): probing the example setup ==")
            bootstrap_plans, _, _hosts = await run(inventory, bootstrap, dry=True)
            print("\n== Bootstrap plan (prepare phase, --dry) ==")
            print(format_plan(bootstrap_plans))
            missing = [
                host_name
                for host_name, host_plans in bootstrap_plans.items()
                if any(planned.changed for planned in host_plans)
            ]
            if missing:
                print(
                    "\nExample roles or database appdb are not present on "
                    + ", ".join(missing)
                    + "; skipping the guarded plan "
                    "(run without --check to create them)."
                )
                return

            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Guarded plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        ok = False
        try:
            # Create the roles and appdb before the guarded deploy reads catalogs.
            print("\n== Bootstrapping the example roles and database ==")
            await run(inventory, bootstrap)

            # --dry: prepare phase only. Facts are still gathered over SSH
            # (read-only) so the plan reflects each host's real pre-deployment
            # state; no command that mutates a host is sent.
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Guarded plan (prepare phase, --dry) ==")
            print(format_plan(plans))

            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove this example's artifacts after both success and failure; a
            # cleanup error must not replace the apply failure, but exits
            # non-zero after a successful apply.
            print("\n== Cleaning up example artifacts ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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