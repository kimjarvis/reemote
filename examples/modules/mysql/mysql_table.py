# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: ensure an application table on real Ubuntu and RedHat hosts.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**
(asyncssh):

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects. Every request is flagged ``sudo=True``, so the ``mysql``
   client rides under root and connects through unix-socket
   authentication -- no password travels through operation arguments,
   plans or logs (the baseline's ``mysql_password`` option is deliberately
   dropped namespace-wide).
3. Run the prepare phase to get a plan, and the apply phase to execute it.

``mysql.table`` is a reemote-original operation: it reads the
``MysqlTables`` fact and is idempotent on EXISTENCE only. An absent table
yields CREATE TABLE with the verbatim ``columns`` definitions plus the
engine/charset/collation/comment clauses; an existing one is left alone --
its structure is never diffed (column definitions are free SQL text, and
inferring ALTERs would be a schema migration engine). ``MysqlColumns`` /
``MysqlIndexes`` provide the visibility and ``mysql.sql`` the migration
escape hatch. Container arguments are tuples: ``op()`` hashes every
request value for deduplication, so a list would raise
``UnhashableArgumentError``. The ``shop`` database must already exist
(the ``mysql_database.py`` operation example creates it).

The deploy yields the same create request twice: in the prepare phase
(where nothing is sent) both plan as changes, but in the apply phase the
second request's fresh per-step fact cache sees the first CREATE TABLE
and reports the table already exists (structure is not compared).

**Host prerequisite.** This example needs a running MySQL server, and the script
provisions it: before its own logic it awaits ``provision_mysql`` from the sibling
``provision_mysql.py``, which idempotently installs the ``mysql-server`` package
(with the ``mysql`` client) and brings the database unit up on both MySQL families --
the RPM and its ``mysqld`` unit on RedHat, the deb and its ``mysql`` unit on Ubuntu --
so a converged host plans no change. The demo Ubuntu host no longer runs the MySQL
snap its earlier baseline assumed, which is exactly why Ubuntu is provisioned through
``apt`` like the other family; where a snap server is still live, its socket and port
collide with the deb's daemon and the snap has to be removed first. The provisioner
also seeds the shared demo schema -- the ``shop`` database, its ``orders`` table, the
``shop_app`` account and the ``shop_readonly`` role -- so an example that expects them
finds them on a fresh host. Either way the ``sudo=True`` operations connect through the
unix socket as root without a password. Fact reads ride the login user first and are
re-read elevated with ``sudo`` when the server denies them (the ``FileContents``
fallback precedent), so the login OS user needs no MySQL account of its own. Replace
``inventory.json`` in the current working directory with your own file of MySQL
machines to run live.

Every request carries ``when=is_mysql_host``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``"family"`` key of the inventory entry -- and is a stable module-level function, so the
prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts in the ``"Alpine"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_mysql_host]`` in its lockstep slot. The inventory is read from
``inventory.json`` in the current working directory; edit it there to target your
machines.

Run it with::

    uv run python examples/modules/mysql/mysql_table.py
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
from provision_mysql import provision_mysql


def is_mysql_host(host: Host) -> bool:
    """``when`` guard: the host is in the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The MySQL
    module rides the ``mysql`` client plus a server package both systemd
    families ship; the ``"Alpine"`` family is skipped on purpose.
    """
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the shop.orders table twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    CREATE/DROP TABLE needs CREATE/DROP on the database, so every request
    is flagged ``sudo=True`` and rides under root's socket authentication.
    """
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
    yield op(
        mysql.table,
        name="Ensure orders table (again)",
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


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install and start the MySQL server the deploy talks to on both MySQL
        # families before anything is planned, so the example runs against a
        # real server there too (see provision_mysql.py).
        print("\n== Provisioning MySQL (provision_mysql.py) ==")
        await provision_mysql(inventory)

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