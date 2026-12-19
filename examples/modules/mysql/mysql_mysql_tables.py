# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``mysql.MysqlTables`` fact on real Ubuntu and RedHat hosts.

This is a *usage* example, not part of the library. It reads a single
**fact** directly over the *real SSH transport* (asyncssh) instead of
driving the two-phase execution model:

1. Read the inventory file named by the required ``-i``/``--inventory`` argument (e.g.
   ``inventory.json``) and parse it as JSON -- an inventory is just a list of
   dictionaries, which is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError`` naming
   the offending entry, *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Guard the gather with a ``when`` predicate: ``is_mysql_host`` reads only
   **static** inventory data -- ``host.family`` -- and the fact is gathered
   on the hosts that pass it. ``gather_fact`` itself takes no ``when``
   parameter, so the predicate filters the host list before the fan-out --
   the direct equivalent of a driver-side skip. Hosts outside
   ``SUPPORTED_FAMILIES`` (Ubuntu and RedHat) are named on a
   ``== Skipped (when guard is_mysql_host): ... ==`` line and never connected.
4. Gather ``MysqlTables`` for one database on the guarded hosts at once with the
   driver's ``gather_fact`` helper -- the database is a positional
   argument -- and print each host's table entry list (name, engine, row
   estimate, data/index sizes, collation, comment) with
   ``json.dumps(..., indent=2)``.

The fact runs ``mysql -Be "SELECT TABLE_NAME, ENGINE, TABLE_ROWS,
DATA_LENGTH, INDEX_LENGTH, TABLE_COLLATION, TABLE_COMMENT FROM
information_schema.TABLES WHERE TABLE_SCHEMA = 'shop' ORDER BY
TABLE_NAME"`` as the login user. ``TABLE_ROWS`` is the engine's estimate
(exact for MyISAM, approximate for InnoDB), and views appear with None
engine/collation. The ``shop`` database (with an ``orders`` table) is
created by a bootstrap run before the gather. Keep the credentials in a
host-side ``~/.my.cnf``, or pass ``mysql_user``
/ ``mysql_host`` / ``mysql_defaults_file`` to ``gather_fact`` for a TCP
login backed by an option file. No password option exists -- credentials
never travel through fact arguments.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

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

The fixture the fact reads does not exist on a fresh server, so ``main`` runs
a ``bootstrap`` deploy that creates the ``shop`` database and its ``orders``
table before the gather, then a cleanup deploy in a ``finally`` that drops
``orders`` and then ``shop`` with ``present=False``. A cleanup failure is
printed on its own and never replaces a gather failure, but exits non-zero
after a successful gather.

Run it with::

    uv run python examples/modules/mysql/mysql_mysql_tables.py --inventory inventory.json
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
    MysqlTables,
    OperationRequest,
    PrivilegeError,
    gather_fact,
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


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Drop the orders table, then the shop database this example created."""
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
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front, then guard the gather
        # below -- a skipped host never reaches the fan-out at all.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        # Apply the ``when`` guard before the fan-out: gather_fact has no
        # ``when`` parameter of its own, so filtering the host list with the
        # predicate is the equivalent of the driver skipping a guarded
        # request on ineligible hosts -- the skipped hosts are never
        # connected, exactly as a skipped request is never materialized.
        hosts = [host for host in all_hosts if is_mysql_host(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_mysql_host): " + ", ".join(skipped) + " ==")

        ok = False
        try:
            # Create the fixture the fact reads before the gather.
            print("\n== Bootstrapping the example fixture ==")
            await run(inventory, bootstrap)
            # Gather the fact across the guarded hosts concurrently: gather_fact
            # fans MysqlTables.process out with asyncio.gather and returns a
            # host-name-keyed mapping, so both SSH round-trips overlap instead of
            # running one host at a time. process runs the TABLES select and
            # parses the rows into table entries ordered by name.
            tables = await gather_fact(hosts, MysqlTables, "shop")
            ok = True
        finally:
            # Remove this example's artifacts after both success and failure; a
            # cleanup error must not replace the gather failure, but exits
            # non-zero after a successful gather.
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
        # The library reports an unreachable host or a failed fact command as a
        # typed error whose message already names the host. Print that message
        # -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: mysql.MysqlTables ==")
        print(json.dumps(tables[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())