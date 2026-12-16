# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``postgresql.PostgresqlDefaultPrivileges`` fact on real Ubuntu, RedHat and Alpine hosts.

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
3. Guard the gather with a ``when`` predicate: ``is_postgresql_host`` reads
   only **static** inventory data -- ``host.family`` -- and the fact is gathered
   on the hosts that pass it. ``gather_fact`` itself takes no ``when``
   parameter, so the predicate filters the host list before the fan-out --
   the direct equivalent of a driver-side skip. Hosts outside
   ``SUPPORTED_FAMILIES`` (Ubuntu, RedHat and Alpine) are named on a
   ``== Skipped (when guard is_postgresql_host): ... ==`` line and never
   connected.
4. Gather ``PostgresqlDefaultPrivileges`` on the guarded hosts at once with
   the driver's ``gather_fact`` helper -- it fans the fact's ``process``
   coroutine out across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's list of
   ``PostgresqlDefaultPrivilege`` entries (``target_role``, ``schema``,
   ``object_class``, ``grantee``, ``privilege``, ``grantable``) with
   ``json.dumps(..., indent=2)``.

The fact is a reemote-original visibility fact: it expands the
``pg_default_acl`` catalog into one row per recorded ALTER DEFAULT PRIVILEGES
grant -- the defaults applied to objects created in the FUTURE, where
``PostgresqlPrivileges`` reports grants on existing ones -- so
``postgresql.privilege``'s ``default_privs`` object type can grant only what is
missing and revoke only what is held. ``target_role`` is the role whose future
objects the default covers (FOR ROLE), ``schema`` is the IN SCHEMA scope (None
for a database-wide default) and ``object_class`` is the plural ON word
(TABLES, SEQUENCES, FUNCTIONS, TYPES, SCHEMAS). The fact is database-scoped: it
reads the database named by ``psql_database`` (the server's default
``postgres`` when unset); pass e.g. ``psql_database="appdb"`` to
``gather_fact`` to read an application database. It runs ``psql -Ac
'<select>'`` as the login user first and, when the server refuses that login,
retries elevated as ``postgres`` -- ``sudo -u postgres`` on Ubuntu/RedHat or
``doas -n -u postgres`` on Alpine, the ``FileContents`` elevated-fallback
precedent. The gather below therefore passes ``psql_user="postgres"`` and
``psql_database="postgres"``: the unprivileged attempt fails with ``Peer
authentication failed for user postgres`` -- a refusal the fact recognizes --
and the elevated retry reaches the role peer authentication does admit.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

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
Alpine to the supported inventory entries. The fact read retries elevated as
``postgres`` through its own fallback when the login user is refused, and the
script passes ``psql_user="postgres"`` so it reaches the role peer
authentication admits; this example is read-only and leaves no host artifacts
behind, so it needs no cleanup pass. No password is involved anywhere. The
inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); replace it with your own file of PostgreSQL machines to
run live.

Run it with::

    uv run python examples/modules/postgresql/postgresql_postgresql_default_privileges.py --inventory inventory.json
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
from provision_postgresql import (
    SUPPORTED_FAMILIES,
    attach_postgresql_privilege,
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


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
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
            hosts,
            PostgresqlDefaultPrivileges,
            psql_user="postgres",
            psql_database="postgres",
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
        # that the PostgreSQL server is not running or refused the read. Print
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