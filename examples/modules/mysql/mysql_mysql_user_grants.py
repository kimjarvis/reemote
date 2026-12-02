# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``mysql.MysqlUserGrants`` fact on real Ubuntu and RedHat hosts.

This is a *usage* example, not part of the library. It reads a single
**fact** directly over the *real SSH transport* (asyncssh) instead of
driving the two-phase execution model:

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Guard the gather with a ``when`` predicate: ``is_mysql_host`` reads only
   **static** inventory data -- ``host.family`` -- and the fact is gathered
   on the hosts that pass it. ``gather_fact`` itself takes no ``when``
   parameter, so the predicate filters the host list before the fan-out --
   the direct equivalent of a driver-side skip. Hosts in the
   ``"Alpine"`` family are named on a
   ``== Skipped (when guard is_mysql_host): ... ==`` line and never connected.
4. Gather ``MysqlUserGrants`` for one account on the guarded hosts at once with
   the driver's ``gather_fact`` helper -- the account is a positional
   argument (``user``, then ``hostname``) -- and print each host's
   target-keyed privilege lists with ``json.dumps(..., indent=2)``.

The fact runs ``mysql -Be 'SHOW GRANTS FOR "shop_app"@"localhost"' ||
true`` as the login user -- the baseline ``mysql.MysqlUserGrants`` query,
with the guard standing in for the baseline's ``ignore_errors``: an account
that does not exist reads as ``{}`` instead of failing. Edit the account
below to one that exists on your hosts (the ``mysql_user.py`` operation
example creates ``shop_app@localhost``). ``WITH GRANT OPTION`` is folded
in as a ``GRANT OPTION`` privilege, and role-grant lines are captured
under their backticked ``role``@``host`` key with the single privilege
``ROLE``. Keep the credentials in a host-side ``~/.my.cnf``, or pass
``mysql_user`` / ``mysql_host`` / ``mysql_defaults_file`` to
``gather_fact`` for a TCP login backed by an option file. No password
option exists -- credentials never travel through fact arguments.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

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

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/mysql/mysql_mysql_user_grants.py
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    MysqlUserGrants,
    PrivilegeError,
    gather_fact,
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


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install and start the MySQL server the fact reads come from on both
        # MySQL families before the gather, so the example reads a real server
        # on each of them too (see provision_mysql.py).
        print("\n== Provisioning MySQL (provision_mysql.py) ==")
        await provision_mysql(inventory)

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
        # Gather the fact across the guarded hosts concurrently: gather_fact
        # fans MysqlUserGrants.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so both SSH round-trips overlap instead of
        # running one host at a time. process runs SHOW GRANTS FOR the account
        # and parses the lines into a dict keyed `db`.`table` -- the baseline
        # mysql.MysqlUserGrants shape, with sorted privilege lists.
        grants = await gather_fact(hosts, MysqlUserGrants, "shop_app", "localhost")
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
        print(f"== {host.name}: mysql.MysqlUserGrants ==")
        print(json.dumps(grants[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())