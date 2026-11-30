# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: make a real host a replica, then ensure replication is running.

This is a *usage* example, not part of the library. It drives reemote's
wave execution model end to end over a **real SSH transport** (asyncssh):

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
3. Drive the deploy with ``run_waves``: each request is planned and applied
   in the same step, before the next one is pulled, so a later request reads
   the state an earlier request of the *same* deploy created. The dry pass
   plans one wave and stops at the first barrier.

``mysql.replica`` is a reemote-original operation scoped to
START/STOP/RESET REPLICA (MySQL 8.0.22+ syntax). ``CHANGE REPLICATION
SOURCE TO`` is deliberately not part of it -- it requires
``SOURCE_PASSWORD`` inline and MySQL has no passfile for replication, so
the operation's own note sends the source configuration to ``mysql.sql``
or server tooling. This example follows that note: its first request is a
``mysql.sql`` stage, the documented escape hatch, which is what makes the
deploy self-contained. No host has to arrive pre-configured as a replica,
and the final request (``reset=True``, which statelessly renders
``STOP REPLICA; RESET REPLICA ALL``, discarding every channel's
configuration) throws the demo channel away again, so a second run
starts from the same clean server the first one found.

The same fact read is why this example cannot use the two-phase ``run``
driver. ``mysql.replica`` consults ``MysqlReplication`` -- both threads
``Yes`` means running, both ``No`` means stopped, and a channel that is
NOT configured raises ``OperationError`` (there is nothing to start). A
``run`` prepare reads every fact *before* applying a single command, so
the ``CHANGE REPLICATION SOURCE TO`` of the first request would not have
run yet when the replica request is materialized, and the run would abort
on that error. ``run_waves`` plans and applies one request per step
against a fresh fact cache, so the channel exists by then.

The body then parks on one ``fact(MysqlReplication)`` barrier, which is
the preview boundary as much as the read: a ``dry=True`` pass never runs a
barrier, so the preview stops there and the three replica requests --
whose fact reads would raise against the unconfigured server a preview
always sees -- are never materialized. In the real run the barrier hands
back the channel list the previous request just wrote, which the body
prints, so the ``No``/``No`` state the START is issued against is visible.

Two identical start requests follow to show what that per-step cache
means. The demo source is unreachable on purpose (192.0.2.0/24 is
reserved documentation space), so after the first START the server
reports ``Replica_IO_Running: Connecting`` -- neither ``Yes`` nor ``No``
-- and the second request re-reads the fact, finds the threads not
running, and renders a second ``START REPLICA``, which MySQL accepts
quietly for threads that are already started. On a replica whose source
is genuinely reachable both threads read ``Yes`` and the second request
plans as a true no-op with no command at all.

**Host prerequisite.** This example needs a running MySQL server and
nothing else: it stages its own replication configuration through
``mysql.sql`` and resets it again at the end, and it provisions the server it stages
onto -- before its own logic it awaits ``provision_mysql`` from the sibling
``provision_mysql.py``, which idempotently installs the ``mysql-server`` RPM (with the
``mysql`` client) and brings the ``mysqld`` unit up on the RedHat hosts. The demo Ubuntu
host already runs MySQL 8.4.10 as a snap whose ``root@localhost`` account uses
``auth_socket``, so the helper contacts no other family there; either way the
``sudo=True`` operations connect through the unix socket as root without a password.
Fact reads ride the login user first and are re-read elevated with ``sudo`` when the
server denies them (the ``FileContents`` fallback precedent), so the login OS user needs
no MySQL account of its own. The source host is never contacted, so no second server
and no replication account have to exist anywhere. Replace ``inventory.json`` in the
current working directory with your own file of MySQL machines to run live.

The first request carries ``when=is_mysql_host``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``"family"`` key of the inventory entry -- and is a stable module-level function, so
every pass reaches the same skip decision. The driver skips a rejected
request without materializing it, so on hosts in the ``"Alpine"`` family neither
the commands nor the facts behind them run, and the tree and log render the step as
``[skipped: when guard is_mysql_host]`` in its lockstep slot. Barriers have no ``when``
parameter of their own, which is why the rest of the body sits behind a plain Python
branch on the same predicate -- a host with no MySQL client must never reach the
``MysqlReplication`` read, and an ineligible host finishes its stream right there. The
inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/mysql/mysql_replica.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    MysqlReplication,
    OperationError,
    PrivilegeError,
    StageItem,
    fact,
    format_log,
    mysql,
    op,
    run_waves,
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
    so every pass reaches the same eligibility decision. The same function
    guards the body's barrier, which takes no ``when`` of its own.
    """
    return host.family in ("Ubuntu", "RedHat")


# RFC 5737 documentation space: reserved, never routable, so the replica I/O
# thread sits in ``Connecting`` instead of attaching to a machine that is not a
# MySQL source. START REPLICA still succeeds -- it only starts the threads.
SOURCE_HOST = "192.0.2.10"
SOURCE_USER = "reemote_demo"

# STOP REPLICA leads because MySQL refuses to reconfigure a running channel;
# on a server with no channel it succeeds and changes nothing, and on a channel
# left behind by an interrupted run it is what makes this statement work again.
# No SOURCE_PASSWORD appears: the namespace-wide no-passwords rule holds for SQL
# text too, and the thread never gets as far as authenticating.
CONFIGURE_SOURCE = (
    "STOP REPLICA; CHANGE REPLICATION SOURCE TO "
    f"SOURCE_HOST='{SOURCE_HOST}', SOURCE_PORT=3306, "
    f"SOURCE_USER='{SOURCE_USER}'"
)


def deploy(host: Host) -> Generator[StageItem, Any]:
    """Stage a demo source, then ensure the default channel is running, twice.

    The one branch is on ``host.family`` -- the same static inventory value the
    ``when`` guard reads, so the stream shape is identical in every pass. It is
    there because a ``fact`` barrier has no ``when``: only an eligible host's
    body ever reaches the ``MysqlReplication`` read.

    START/STOP REPLICA needs REPLICATION_SLAVE_ADMIN, so every request is
    flagged ``sudo=True`` and rides under root's socket authentication.
    """
    yield op(
        mysql.sql,
        name="Configure the demo replication source",
        sql=CONFIGURE_SOURCE,
        sudo=True,
        when=is_mysql_host,
    )
    if not is_mysql_host(host):
        # Nothing to read back on a host that was never going to be a replica;
        # the request above is still recorded, as a skipped step.
        return

    # The barrier closes the wave: the source stage is applied on every host
    # before any host reads the channel list it produced.
    channels = yield fact(MysqlReplication, name="Read the replica channels")
    print(f"\n== {host.name}: mysql.MysqlReplication after the source stage ==")
    print(json.dumps(channels, indent=2))

    yield op(
        mysql.replica,
        name="Ensure replication is running",
        running=True,
        sudo=True,
    )
    yield op(
        mysql.replica,
        name="Ensure replication is running (again)",
        running=True,
        sudo=True,
    )
    yield op(
        mysql.replica,
        name="Discard the demo replica configuration",
        reset=True,
        sudo=True,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install and start the MySQL server the deploy talks to on the RedHat
        # hosts before anything is planned, so the example runs against a real
        # server there too (see provision_mysql.py).
        print("\n== Provisioning MySQL (provision_mysql.py) ==")
        await provision_mysql(inventory)

        # Dry preview: requests are planned (their facts still read over SSH,
        # read-only) but nothing is applied and no barrier runs, so the pass
        # stops at the channel read and the replica requests are never built.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave planned and applied in lockstep across hosts
        # over SSH, the source stage first so the replica reads see a channel.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        print("\n== Run log (apply phase) ==")
        print(format_log(report.merged()))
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
        # OperationError ``mysql.replica`` raises when a channel is not
        # configured, which the source stage ahead of it is there to prevent.
        # Print that message -- no traceback -- and exit non-zero so the
        # failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())