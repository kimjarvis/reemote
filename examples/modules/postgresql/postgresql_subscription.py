# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a logical-replication subscription on real Ubuntu, RedHat and Alpine hosts.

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
   bootstrap ensures the ``appdb`` database exists before the guarded deploy
   reads its PostgreSQL catalogs.
3. Run the bootstrap, then the prepare phase to get a plan, and the apply
   phase to execute it (``--check`` probes the bootstrap read-only and stops
   before any change).

``postgresql.subscription`` is a reemote-original operation managing
logical-replication subscriptions: it reads the
``PostgresqlSubscriptions`` fact for the database named by
``psql_database`` -- an absent subscription yields CREATE SUBSCRIPTION
... CONNECTION '<dsn>' PUBLICATION <names> (with WITH (enabled = false)
when ``enabled=False``, or WITH (connect = false, enabled = false) when
``connect=False``), and an existing one reconciles its publication
list and enabled flag through ALTER SUBSCRIPTION only where they differ.
The connection string is never compared -- the fact deliberately hides
``subconninfo`` because it can embed credentials -- so changing the DSN
needs a drop and re-create. ``present=False`` drops it.

The script pre-provisions the subscription with ``connect=False`` and
``enabled=False``: CREATE SUBSCRIPTION dials no publisher, creates no
replication slot and starts no apply worker, so the publisher need not
exist (or be reachable) yet. The DSN below is a placeholder for the
future publisher and carries no password. Starting replication later
needs ``wal_level=logical`` plus a ``pg_hba.conf`` replication entry on
the publisher, the replication slot created there manually, and
``enabled=True`` here (which reconciles through ALTER SUBSCRIPTION ...
ENABLE).

A separate ``bootstrap`` run first ensures the local ``appdb`` database
exists, then the guarded deploy yields the same subscription request
twice: in the prepare phase (where nothing is sent) both plan as changes,
but in the apply phase the second request's fresh per-step fact cache sees
the first CREATE SUBSCRIPTION and reports nothing to update.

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
dry plan, reports any host where ``appdb`` is missing and skips the guarded
plan, and never creates or removes anything. Without ``--check``, after the
bootstrap and guarded apply run (including a failed apply), ``main`` probes
``appdb`` read-only in a ``finally`` and runs a cleanup deploy only on hosts
that have it -- if bootstrap failed before creating ``appdb``, no subscription
can exist and nothing is sent to a missing database. The cleanup detaches
``app_sub`` from its remote slot through ``postgresql.sql`` (DROP SUBSCRIPTION
contacts the publisher to drop the named slot even for a disabled subscription,
and the placeholder publisher is unreachable), drops ``app_sub`` and then
``appdb`` with ``present=False``, leaving only the provisioned server behind. A
cleanup failure is printed on its own and never replaces an apply failure, but
exits non-zero after a successful apply.

Run it with::

    uv run python examples/modules/postgresql/postgresql_subscription.py --inventory inventory.json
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

# The future publisher's DSN: a placeholder, never dialed at creation
# (connect=False). No password embedded -- the fact never reads conninfo
# back, and credentials stay out of plans and logs.
PUBLISHER_DSN = "host=192.168.0.240 dbname=appdb user=postgres"

# DROP SUBSCRIPTION tries to drop the named remote replication slot even when
# the subscription was created with connect=False and never enabled; the
# placeholder publisher is unreachable, so cleanup detaches the slot name first
# through the sql escape hatch. Cleanup probes appdb read-only first and skips
# hosts without it, and the DO block is a no-op when app_sub is absent.
DETACH_SUBSCRIPTION_SQL = (
    "DO $$ BEGIN "
    "IF EXISTS (SELECT 1 FROM pg_catalog.pg_subscription "
    "WHERE subname = 'app_sub') THEN "
    "ALTER SUBSCRIPTION app_sub SET (slot_name = NONE); "
    "END IF; END $$"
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
    """Ensure the ``appdb`` database exists before the guarded deploy."""
    yield op(
        postgresql.database,
        name="Ensure app database",
        database="appdb",
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create the disabled app_sub subscription twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    Every request carries ``**escalation(host)`` (``postgres``) and connects as
    the ``postgres`` role through ``psql_user="postgres"``: CREATE SUBSCRIPTION
    needs superuser.
    """
    yield op(
        postgresql.subscription,
        name="Ensure app subscription (disabled)",
        subscription="app_sub",
        connection=PUBLISHER_DSN,
        publications=("app_pub",),
        enabled=False,
        connect=False,
        psql_database="appdb",
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.subscription,
        name="Ensure app subscription (disabled, again)",
        subscription="app_sub",
        connection=PUBLISHER_DSN,
        publications=("app_pub",),
        enabled=False,
        connect=False,
        psql_database="appdb",
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Detach app_sub from its remote slot, drop it, then drop appdb.

    ``main`` runs this only on hosts where a read-only probe found ``appdb``,
    so the stateless detach statement never connects to a missing database.
    """
    yield op(
        postgresql.sql,
        name="Detach app_sub from its remote slot",
        sql=DETACH_SUBSCRIPTION_SQL,
        psql_database="appdb",
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.subscription,
        name="Drop app subscription",
        subscription="app_sub",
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
            # Read-only preview: the database probe gathers facts for real, but
            # no create, grant or removal command is sent. The guarded plan
            # needs appdb to exist already, so report any host without it.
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
                    "\nExample database appdb is not present on "
                    + ", ".join(missing)
                    + "; skipping the guarded plan "
                    "(run without --check to create it)."
                )
                return

            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Guarded plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        ok = False
        try:
            # Create appdb before the guarded deploy can read its catalogs.
            print("\n== Bootstrapping the example database ==")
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
                # Probe appdb read-only; only hosts that have it need cleanup,
                # and the stateless detach statement must not connect to a
                # missing database.
                probe_plans, _, _hosts = await run(inventory, bootstrap, dry=True)
                cleanup_inventory = [
                    entry
                    for entry in inventory
                    if entry["host"] in probe_plans
                    and not any(
                        planned.changed for planned in probe_plans[entry["host"]]
                    )
                ]
                if cleanup_inventory:
                    await run(cleanup_inventory, cleanup)
                else:
                    print("Example database appdb is absent; nothing to clean.")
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