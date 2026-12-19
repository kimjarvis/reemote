# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: cancel a running query that this deploy started itself.

This is a *usage* example, not part of the library. It drives reemote's
wave execution model end to end over a **real SSH transport**
(asyncssh):

1. Read the inventory file named by the required ``-i``/``--inventory`` argument (e.g.
   ``inventory.json``) and parse it as JSON -- an inventory is just a list of
   dictionaries, which is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError`` naming
   the offending entry, *before* any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects. Every request is flagged ``sudo=True``, so the ``mysql``
   client rides under root and connects through unix-socket
   authentication -- no password travels through operation arguments,
   plans or logs (the baseline's ``mysql_password`` option is deliberately
   dropped namespace-wide).
3. Drive the deploy with ``run_waves``: each request is planned and applied
   in the same step, before the next one is pulled, and a parked barrier
   closes the wave -- which is the only way this deploy can be written
   (``--check`` stops after the dry preview).

``mysql.kill`` is a reemote-original operation, the ``server.kill``
shape: STATELESS, always yields -- a connection ID is a snapshot value,
so comparing it against the ``MysqlConnections`` fact inside the
operation would race the server anyway. ``query_only=True`` renders
KILL QUERY (abort the running statement, keep the connection open);
the default renders KILL, closing the connection. Killing an
already-gone ID errors server-side (``Unknown thread id``), surfaced as
``CommandError`` at apply time.

**The connection is the prerequisite, so the deploy creates one.** A hard-coded
``process_id`` can only ever be a placeholder: connection IDs are per-server and
short-lived, and an ID that is not live makes the apply phase fail with
``Unknown thread id``. Instead the body stages its own session and reads its ID
back, in three stages:

1. ``mysql.database`` creates ``reemote_demo`` -- the database the demo session
   opens, and the only column of ``MysqlConnections`` that can identify it. The
   fact deliberately omits the ``INFO`` column (query text can carry
   credentials), so the query being run is not visible to the read; the
   dedicated database is what makes the session findable.
2. ``yield act(Shell, command=SLEEPER, sudo=True)`` -- an action *barrier* starts
   a second ``mysql`` client that runs ``SELECT SLEEP(30)`` and detaches. It is an
   action, not a request, because no operation can leave work running: an
   operation's commands are all applied before its step ends. The driver runs the
   barrier as one elevated shell command, and the ``Result`` it hands back carries
   the launcher's exit status as data -- a non-zero exit never raises, so the body
   checks it.
3. ``yield fact(MysqlConnections)`` -- read in the wave *after* the action, so the
   sleeping session is on the server by then. The body picks the entry whose
   ``database`` is ``reemote_demo`` and builds the final ``mysql.kill`` request
   from that host's own ID: a different number on every run, on every host, which
   is exactly what a barrier-reading body is for. The two-phase ``run`` driver
   cannot express this -- its prepare phase would read the processlist before the
   session existed -- and a mid-run branch like this one is legal on the wave path
   precisely because ``run_waves`` pulls each body once.

The closing ``mysql.database(present=False)`` drops the demo database, so a run
leaves the server as it found it; the killed session is already gone (KILL QUERY
aborts the statement, and a ``mysql -e`` client exits once its statement ends).

**Host prerequisite.** This example assumes a running MySQL server with an
``mysql`` client and does not provision it: run the standalone sibling
``provision_mysql.py`` first with ``--inventory inventory.json --present True``
(the same script with ``--present False`` removes the server again). On Ubuntu
it installs the ``mysql-server`` and ``mysql-client`` debs and starts
``mysql.service``; on RedHat it installs ``mysql-server`` on EL9 or
``mysql8.4-server`` on EL10 and starts ``mysqld.service``; on both it loads
the ``auth_socket`` plugin where the server does not already have it. The
demo Ubuntu host no longer runs the MySQL snap its earlier baseline assumed,
so Ubuntu is provisioned through ``apt`` like RedHat through ``dnf``; a
still-live snap's socket and port collide with the deb's daemon and has to be
removed first. The ``sudo=True`` operations connect through the unix socket as
root without a password -- and so does the staged session, which is why its
action is elevated too -- and ``auth_socket`` admits them on the RedHat hosts
too. Fact reads ride the login user first and are re-read elevated with
``sudo`` when the server denies them (the ``FileContents`` fallback
precedent), so the login OS user needs no MySQL account of its own. The
inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); replace it with your own file of MySQL machines to run
live.

Every request carries ``when=is_mysql_host``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``"family"`` key of the inventory entry -- and is a stable module-level function, so every
pass reaches the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside ``SUPPORTED_FAMILIES``
(Ubuntu and RedHat) neither the commands nor the facts behind them run, and the tree
and log render the step as ``[skipped: when guard is_mysql_host]`` in its lockstep
slot. Barriers have no ``when`` parameter, so the two stages that need a MySQL
client sit inside a plain Python ``if is_mysql_host(host)`` on the same static
value: an ineligible host's body never builds those barriers, and it still reaches
the two guarded requests, which is what keeps its skip lines in the report.

Pass ``--check`` to stop after the dry-preview wave tree without applying
anything: the apply run and its barrier are skipped in that mode. The deploy
undoes its own host changes: the closing ``mysql.database(present=False)``
drops the demo database and the killed session exits on its own once its
statement ends, leaving only the provisioned server behind.

Run it with::

    uv run python examples/modules/mysql/mysql_kill.py --inventory inventory.json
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
    MysqlConnections,
    PrivilegeError,
    Shell,
    StageItem,
    act,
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
from provision_mysql import SUPPORTED_FAMILIES, inventory_parser

# The database the staged session opens. MysqlConnections reports no query text,
# so this name -- not the SQL -- is how the body recognises its own connection.
DEMO_DB = "reemote_demo"

# Long enough that the processlist read and the kill both land well before the
# statement finishes on its own, so a run never waits on it and nothing survives
# a failure in between for longer than this.
SLEEP_SECONDS = 30

# ``nohup`` plus redirected streams so the session outlives the channel the
# action closes, and a trailing foreground sleep so the client has connected by
# the time the next wave reads the processlist. Rendered after ``sudo`` and
# backgrounded by the login shell, which is what makes the query concurrent with
# the rest of the deploy.
SLEEPER = (
    f'nohup mysql -D {DEMO_DB} -e "SELECT SLEEP({SLEEP_SECONDS})" '
    ">/dev/null 2>&1 & sleep 2"
)


def is_mysql_host(host: Host) -> bool:
    """``when`` guard: the host belongs to a supported MySQL OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so every pass reaches the same eligibility decision. The Ubuntu and
    RedHat demo hosts are the ones the standalone ``provision_mysql.py
    --present True`` run installs and starts a server on before this example
    runs (see the module docstring); ``host.family`` must be in
    ``SUPPORTED_FAMILIES``, so any other family is skipped instead. The body
    also calls it directly, because a barrier has no ``when`` to carry.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[StageItem, Any]:
    """Stage a session, find its connection ID, cancel its query, clean up.

    The one Python branch is on ``host.family`` -- static inventory data, so the
    sequence this body yields is the same in every pass. Reading the
    ``MysqlConnections`` barrier and selecting on it is in-stream by design:
    ``run_waves`` pulls each body once, so there is no second pass to disagree
    with about which connection to kill.

    KILL QUERY on another session needs CONNECTION_ADMIN, so every request is
    flagged ``sudo=True`` and rides under root's socket authentication.
    """
    yield op(
        mysql.database,
        name="Create the demo database",
        database=DEMO_DB,
        sudo=True,
        when=is_mysql_host,
    )

    if is_mysql_host(host):
        # Two barriers, two waves: the action lands the session, the fact reads
        # back a processlist that contains it.
        result = yield act(
            Shell, command=SLEEPER, name="Start the demo query", sudo=True
        )
        connections = yield fact(MysqlConnections, name="Read the processlist")
        target = next(
            (c for c in connections if c["database"] == DEMO_DB),
            None,
        )
        if target is None:
            # A non-zero launcher exit is data, never an exception, so say so
            # here instead of killing a connection that was never opened.
            print(
                f"{host.name}: no session on {DEMO_DB} in the processlist "
                f"(launcher exit {result['exit_status']}: "
                f"{result['stderr'].strip()})"
            )
        else:
            print(
                f"{host.name}: connection {target['id']} is "
                f"{target['state']!r} after {target['time']}s"
            )
            yield op(
                mysql.kill,
                name=f"Cancel the query on connection {target['id']}",
                process_id=target["id"],
                query_only=True,
                sudo=True,
                when=is_mysql_host,
            )

    yield op(
        mysql.database,
        name="Drop the demo database",
        database=DEMO_DB,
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

        # Dry preview: requests are planned against each host's real
        # pre-deployment state, but nothing is applied and no barrier runs, so
        # the pass stops at the launcher action -- the kill it would have planned
        # is marked unknown and never built.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        if args.check:
            return

        # Real run: every wave planned and applied in lockstep across hosts.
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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # CommandError a connection ID that is already gone raises at apply time
        # and a missing ``mysql`` client on the staged session's command.
        # Print that message -- no traceback -- and exit non-zero so the
        # failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())