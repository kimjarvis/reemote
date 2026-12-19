# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure a secondary index on real Ubuntu and RedHat hosts.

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
   bootstrap ensures the ``shop`` database and its ``orders`` table exist
   before the guarded deploy creates the index on them; every request is
   flagged ``sudo=True``, so the ``mysql`` client rides under root and connects
   through unix-socket authentication -- no password travels through operation
   arguments, plans or logs (the baseline's ``mysql_password`` option is
   deliberately dropped namespace-wide).
3. Run the bootstrap, then the prepare phase to get a plan, and the apply
   phase to execute it (``--check`` probes the bootstrap read-only and stops
   before any change).

``mysql.index`` is a reemote-original operation, the ``postgresql.index``
shape: it reads the ``MysqlIndexes`` fact keyed on the index name within
the table. An absent index yields CREATE INDEX over the ``columns`` list
(``unique=True`` renders CREATE UNIQUE INDEX, FULLTEXT/SPATIAL render as
the CREATE prefix); an existing index whose columns, uniqueness or type
differ raises ``OperationError`` rather than silently rebuilding a
possibly constraint-backing index -- drop it first to rebuild. A bootstrap
run creates the ``shop`` database and its ``orders`` table first, so the index
can be created on a fresh server. Container arguments are tuples: ``op()``
hashes every request value for deduplication.

The deploy yields the same create request twice: in the prepare phase
(where nothing is sent) both plan as changes, but in the apply phase the
second request's fresh per-step fact cache sees the first CREATE INDEX
and reports the index already exists.

**Host prerequisite.** This example assumes a running MySQL server and does
not provision it: run the standalone sibling ``provision_mysql.py`` first with
``--inventory inventory.json --present True`` (the same script with
``--present False`` removes the server again). On Ubuntu it installs the
``mysql-server`` and ``mysql-client`` debs and starts ``mysql.service``; on
RedHat it installs ``mysql-server`` on EL9 or ``mysql8.4-server`` on EL10 and
starts ``mysqld.service``; on both it loads the ``auth_socket`` plugin where
the server does not already have it. The demo Ubuntu host no longer runs the
MySQL snap its earlier baseline assumed, so Ubuntu is provisioned through
``apt`` like RedHat through ``dnf``; a still-live snap's socket and port
collide with the deb's daemon and has to be removed first. The ``sudo=True``
operations connect through the unix socket as root without a password, and
``auth_socket`` admits them on the RedHat hosts too. Fact reads ride the login
user first and are re-read elevated with ``sudo`` when the server denies them
(the ``FileContents`` fallback precedent), so the login OS user needs no MySQL
account of its own. The inventory is read from the file named by
``--inventory`` (e.g. ``inventory.json``); replace it with your own file of
MySQL machines to run live.

Every request carries ``when=is_mysql_host``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``"family"`` key of the inventory entry -- and is a stable module-level function, so the
prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside ``SUPPORTED_FAMILIES``
(Ubuntu and RedHat) neither the commands nor the facts behind them run, and plan
and log render the step as ``[skipped: when guard is_mysql_host]`` in its
lockstep slot.

Pass ``--check`` for a read-only preview: it probes the bootstrap setup with a
dry plan, reports any host where ``shop`` or its ``orders`` table is missing
and skips the guarded plan, and never creates or removes anything. Without
``--check``, after the bootstrap and guarded apply run (including a failed
apply), ``main`` runs a cleanup deploy in a ``finally`` that drops the index,
the ``orders`` table and then ``shop`` with ``present=False``, leaving only
the provisioned server behind. A cleanup failure is printed on its own and
never replaces an apply failure, but exits non-zero after a successful apply.

Run it with::

    uv run python examples/modules/mysql/mysql_index.py --inventory inventory.json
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
    OperationError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    mysql,
    op,
    run,
    validate_inventory,
)

# The MySQL provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_mysql`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_mysql import SUPPORTED_FAMILIES, inventory_parser


def is_mysql_host(host: Host) -> bool:
    """``when`` guard: the host belongs to a supported MySQL OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The Ubuntu and
    RedHat demo hosts are the ones the standalone ``provision_mysql.py
    --present True`` run installs and starts a server on before this example
    runs (see the module docstring); ``host.family`` must be in
    ``SUPPORTED_FAMILIES``, so any other family is skipped instead.
    """
    return host.family in SUPPORTED_FAMILIES


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Ensure the ``shop`` database and its ``orders`` table exist."""
    yield op(
        mysql.database,
        name="Ensure shop database",
        database="shop",
        charset="utf8mb4",
        collate="utf8mb4_0900_ai_ci",
        sudo=True,
        when=is_mysql_host,
    )
    yield op(
        mysql.table,
        name="Ensure orders table",
        database="shop",
        table="orders",
        columns=(
            "id INT PRIMARY KEY AUTO_INCREMENT",
            "total DECIMAL(10,2) NOT NULL",
        ),
        engine="InnoDB",
        charset="utf8mb4",
        comment="Customer orders",
        sudo=True,
        when=is_mysql_host,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the idx_orders_total index twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    CREATE/DROP INDEX needs INDEX on the database, so every request is
    flagged ``sudo=True`` and rides under root's socket authentication.
    """
    yield op(
        mysql.index,
        name="Ensure orders total index",
        database="shop",
        table="orders",
        index="idx_orders_total",
        columns=("total",),
        sudo=True,
        when=is_mysql_host,
    )
    yield op(
        mysql.index,
        name="Ensure orders total index (again)",
        database="shop",
        table="orders",
        index="idx_orders_total",
        columns=("total",),
        sudo=True,
        when=is_mysql_host,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Drop the index, the orders table, then the shop database."""
    yield op(
        mysql.index,
        name="Drop orders total index",
        database="shop",
        table="orders",
        index="idx_orders_total",
        present=False,
        sudo=True,
        when=is_mysql_host,
    )
    yield op(
        mysql.table,
        name="Drop orders table",
        database="shop",
        table="orders",
        present=False,
        sudo=True,
        when=is_mysql_host,
    )
    yield op(
        mysql.database,
        name="Drop shop database",
        database="shop",
        present=False,
        sudo=True,
        when=is_mysql_host,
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

        if args.check:
            # Read-only preview: the bootstrap probe gathers facts for real, but
            # no create or removal command is sent. The guarded plan needs shop
            # and orders to exist already, so report any host without them.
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
                    "\nExample database shop or its orders table is not present on "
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
            # Ensure shop and orders exist before the guarded deploy indexes them.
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
    except (CommandError, HostConnectionError, OperationError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # OperationError an existing index with a differing definition raises
        # in prepare. Print that message -- no traceback -- and exit non-zero
        # so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())