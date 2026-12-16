# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a tablespace on real Ubuntu, RedHat and Alpine hosts.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**
(asyncssh):

1. Read the inventory file named by the required ``-i``/``--inventory`` argument (e.g.
   ``inventory.json``) and parse it as JSON -- an inventory is just a list of
   dictionaries, which is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError`` naming
   the offending entry, *before* any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

``postgresql.tablespace`` is a reemote-original operation modeled on
Ansible's ``postgresql_tablespace``: it reads the ``PostgresqlTablespaces``
fact -- an absent tablespace yields CREATE TABLESPACE ... LOCATION (with
OWNER when given), an existing one is re-owned only when the owner
differs, and ``present=False`` drops it (which fails server-side while
any object still lives there). A location change on an existing
tablespace raises ``OperationError`` -- PostgreSQL cannot move one; drop
it first.

Prerequisite: PostgreSQL only creates a tablespace inside an existing,
empty directory owned by the server user. This example prepares that
directory itself -- a leading ``files.directory`` request, riding the same
per-family escalation as the SQL requests (``sudo -u postgres`` on
Ubuntu/RedHat, ``doas -n -u postgres`` on Alpine), creates it with mode
``700`` and ``postgres`` ownership and plans no change once it is there --
so nothing has to be mkdir'd out of band on a fresh host. The location
follows the server home and so differs by family: ``/var/lib/postgresql``
on Ubuntu and Alpine, ``/var/lib/pgsql`` on Enterprise Linux, with
``tbs_fast`` inside each.

The deploy yields the tablespace request twice: in the prepare phase
(where nothing is sent) both plan as changes, but in the apply phase the
second request's fresh per-step fact cache sees the first CREATE
TABLESPACE and reports the tablespace already exists.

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

Pass ``--check`` to stop after the dry-run plan without applying anything: the
apply run and the cleanup pass are skipped in that mode. After the apply run
(including a failed apply), ``main`` runs a cleanup deploy in a ``finally``
that drops the ``fast`` tablespace and removes its location directory with
``present=False``, leaving only the provisioned server behind. A cleanup
failure is printed on its own and never replaces an apply failure, but exits
non-zero after a successful apply.

Run it with::

    uv run python examples/modules/postgresql/postgresql_tablespace.py --inventory inventory.json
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
    files,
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


def pg_home(host: Host) -> str:
    """The directory the tablespace location is created under on ``host``.

    Each family keeps the server user's home under its own name: Ubuntu
    and Alpine use ``/var/lib/postgresql``, Enterprise Linux
    ``/var/lib/pgsql``. The path is derived from ``host.family`` -- static
    inventory data again -- so both deploy phases plan the same location.
    All three homes belong to the ``postgres`` OS user the install creates,
    so the directory prepared below and the tablespace created in it are
    both visible to the server.
    """
    return "/var/lib/pgsql" if host.family == "RedHat" else "/var/lib/postgresql"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Prepare the location, then ensure the fast tablespace twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    CREATE TABLESPACE needs superuser, so all three requests carry
    ``**escalation(host)`` (``postgres``) and connect as the ``postgres`` role
    through ``psql_user="postgres"``. The location must exist, be empty and be
    owned by the server user before the first CREATE can succeed, which is what
    the leading ``files.directory`` request arranges; the lockstep apply phase
    runs it first.
    """
    location = f"{pg_home(host)}/tbs_fast"
    yield op(
        files.directory,
        name="Prepare the tablespace location",
        path=location,
        user="postgres",
        group="postgres",
        mode="700",
        **escalation(host),
        when=is_postgresql_host,
    )
    yield op(
        postgresql.tablespace,
        name="Ensure fast tablespace",
        tablespace="fast",
        location=location,
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        postgresql.tablespace,
        name="Ensure fast tablespace (again)",
        tablespace="fast",
        location=location,
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Drop the fast tablespace and remove its location directory."""
    location = f"{pg_home(host)}/tbs_fast"
    yield op(
        postgresql.tablespace,
        name="Drop fast tablespace",
        tablespace="fast",
        present=False,
        **escalation(host),
        psql_user="postgres",
        when=is_postgresql_host,
    )
    yield op(
        files.directory,
        name="Remove the tablespace location",
        path=location,
        present=False,
        **escalation(host),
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

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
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