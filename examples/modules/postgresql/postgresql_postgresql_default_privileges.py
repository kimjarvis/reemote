# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``postgresql.PostgresqlDefaultPrivileges`` fact on real Ubuntu and RedHat hosts.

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
3. Guard the gather with a ``when`` predicate: ``is_postgresql_host`` reads
   only **static** inventory data -- ``host.family`` -- and the fact is gathered
   on the hosts that pass it. ``gather_fact`` itself takes no ``when``
   parameter, so the predicate filters the host list before the fan-out --
   the direct equivalent of a driver-side skip. Hosts in the
   ``"Alpine"`` family are named on a
   ``== Skipped (when guard is_postgresql_host): ... ==`` line and never connected.
4. Gather ``PostgresqlDefaultPrivileges`` on the guarded hosts at once with
   the driver's ``gather_fact`` helper -- it fans the fact's ``process``
   coroutine out across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's list of
   ``PostgresqlDefaultPrivilege`` entries (``target_role``, ``schema``,
   ``object_class``, ``grantee``, ``privilege``, ``grantable``) with
   ``json.dumps(..., indent=2)``.

The fact is a reemote-original visibility fact: it expands the
``pg_default_acl`` catalog into one row per recorded ALTER DEFAULT
PRIVILEGES grant -- the defaults applied to objects created in the FUTURE,
where ``PostgresqlPrivileges`` reports grants on existing ones -- so
``postgresql.privilege``'s ``default_privs`` object type can grant only
what is missing and revoke only what is held. ``target_role`` is the role
whose future objects the default covers (FOR ROLE), ``schema`` is the
IN SCHEMA scope (None for a database-wide default) and ``object_class``
is the plural ON word (TABLES, SEQUENCES, FUNCTIONS, TYPES, SCHEMAS).
The fact is database-scoped: it reads the database named by
``psql_database`` (the server's default ``postgres`` when unset); pass
e.g. ``psql_database="appdb"`` to ``gather_fact`` to read an application
database. It runs ``psql -Ac '<select>'`` as the login user first and, when the
server refuses that login, again as ``sudo -u postgres`` (the ``FileContents``
elevated-fallback precedent). The gather below therefore passes
``psql_user="postgres"``: the unprivileged attempt fails with ``Peer
authentication failed for user postgres`` -- a refusal the fact recognizes --
and the elevated retry reaches the role peer authentication does admit.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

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

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/postgresql/postgresql_postgresql_default_privileges.py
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
    PostgresqlDefaultPrivileges,
    PrivilegeError,
    gather_fact,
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


# examples/modules/postgresql/postgresql_postgresql_default_privileges.py -> the project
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


async def main() -> None:
    hosts: list[Host] = []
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

        # Materialize every inventory entry up front, then guard the gather
        # below -- a skipped host never reaches the fan-out at all.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        # Apply the ``when`` guard before the fan-out: gather_fact has no
        # ``when`` parameter of its own, so filtering the host list with the
        # predicate is the equivalent of the driver skipping a guarded
        # request on ineligible hosts -- the skipped hosts are never
        # connected, exactly as a skipped request is never materialized.
        hosts = [host for host in all_hosts if is_postgresql_host(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard is_postgresql_host): "
                + ", ".join(skipped)
                + " =="
            )
        # Gather the fact across the guarded hosts concurrently: gather_fact
        # fans PostgresqlDefaultPrivileges.process out with asyncio.gather and
        # returns a host-name-keyed mapping, so both SSH round-trips overlap
        # instead of running one host at a time. process runs the
        # pg_default_acl ACL-expansion select and parses the rows into one
        # entry per recorded default grant.
        defaults = await gather_fact(
            hosts, PostgresqlDefaultPrivileges, psql_user="postgres"
        )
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
        # The library reports an unreachable host, a failed fact command or a
        # rejected sudo credential as a typed error whose message already names
        # the host -- a CommandError here means the server refused the read, or
        # that provisioning's install, initdb or service step failed. Print
        # that message -- no traceback -- and exit non-zero so the failure
        # stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: postgresql.PostgresqlDefaultPrivileges ==")
        print(json.dumps(defaults[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())