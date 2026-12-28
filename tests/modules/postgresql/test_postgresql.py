# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Residual tests for the postgresql module that the YAML fixture harness
cannot model.

Fixture-expressible behaviour (fact command rendering, canned ``psql -Ac``
parsing, empty output, operation command lists, explicit reasons, validation
errors and elevated sudo/doas rendering) lives in
``tests/fixtures/modules/postgresql``. This module keeps the parts that need
in-process hosts or catalog mutation:

- pure parsing helpers (``_parse_rows``, ``_parse_array``) and the shared
  ``psql`` command renderer's flag order/quoting;
- every fact's ``SimulatedHost`` seam read, copy-on-read semantics and
  database-keyed lookup, plus ``gather_fact`` fan-out;
- the two-tier real-transport read (peer-auth denied reads re-read elevated,
  non-auth statement errors staying put, missing-client errors) and elevated
  read outcomes;
- namespace exports of operations and descriptors;
- absorption of unknown and deliberately dropped ``**kwargs``;
- ``send_command`` seam mutators for every descriptor family;
- multi-step ``run``/``run_prepare``+``run_apply`` convergence, dry-run and
  determinism enforcement.
"""

from types import SimpleNamespace
from typing import Any

import pytest

import reemote
from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    DeterminismError,
    format_log,
    format_plan,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import CommandNotFoundError, Host
from reemote.modules import postgresql
from reemote.modules.postgresql.postgresql import (
    PostgresqlConnections,
    PostgresqlDatabaseCommand,
    PostgresqlDatabases,
    PostgresqlDefaultPrivilegeCommand,
    PostgresqlDefaultPrivileges,
    PostgresqlDumpCommand,
    PostgresqlExtensionCommand,
    PostgresqlExtensions,
    PostgresqlIndexCommand,
    PostgresqlIndexes,
    PostgresqlLoadCommand,
    PostgresqlMembershipCommand,
    PostgresqlPrivilegeCommand,
    PostgresqlPrivileges,
    PostgresqlPublicationCommand,
    PostgresqlPublications,
    PostgresqlReplication,
    PostgresqlRoleCommand,
    PostgresqlRoleMemberships,
    PostgresqlRoles,
    PostgresqlSchemaCommand,
    PostgresqlSchemas,
    PostgresqlSettingCommand,
    PostgresqlSettings,
    PostgresqlSubscriptionCommand,
    PostgresqlSubscriptions,
    PostgresqlTables,
    PostgresqlTablespaceCommand,
    PostgresqlTablespaces,
    _parse_array,
    _parse_rows,
    _psql_sql,
    _quote_ident,
    _quote_literal,
    _quote_qualified,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Answers the transport seam with canned results instead of connecting.

    The login-user read answers ``stdout`` with ``exit_status``/``stderr``;
    a ``sudo``-wrapped re-read answers ``elevated_stdout`` when one is set
    (the peer-auth denied-read fallback shape).
    """

    def __init__(
        self,
        stdout: str,
        *,
        exit_status: int = 0,
        stderr: str = "",
        elevated_stdout: str | None = None,
    ):
        super().__init__(name="canned")
        self._stdout = stdout
        self._exit_status = exit_status
        self._stderr = stderr
        self._elevated_stdout = elevated_stdout
        self.shells: list[str] = []

    async def _run_shell(self, shell: str) -> Any:
        self.shells.append(shell)
        if shell.startswith("sudo ") and self._elevated_stdout is not None:
            return SimpleNamespace(
                exit_status=0, stdout=self._elevated_stdout, stderr=""
            )
        return SimpleNamespace(
            exit_status=self._exit_status,
            stdout=self._stdout,
            stderr=self._stderr,
        )


# --- shared helpers ----------------------------------------------------------


def test_parse_rows_empty_output_is_empty_list():
    # The hardened deviation from the baseline: empty stdout parses to [] rather
    # than raising on an unconditional last-line chop.
    assert _parse_rows([]) == []
    # A lone blank line is a header with no rows, still [].
    assert _parse_rows([""]) == []


def test_parse_rows_drops_the_row_count_trailer():
    # Both the plural ``(N rows)`` and singular ``(1 row)`` trailers are
    # dropped by pattern, not by chopping the last line unconditionally.
    lines = ["name|oid", "alice|10", "(1 row)"]
    assert _parse_rows(lines) == [{"name": "alice", "oid": "10"}]
    lines = ["name|oid", "alice|10", "bob|11", "(2 rows)"]
    assert _parse_rows(lines) == [
        {"name": "alice", "oid": "10"},
        {"name": "bob", "oid": "11"},
    ]


def test_parse_rows_strips_the_column_prefix():
    lines = ["rolname|rolsuper", "postgres|t", "(1 row)"]
    assert _parse_rows(lines, remove_prefix="rol") == [
        {"name": "postgres", "super": "t"}
    ]


def test_parse_rows_empty_field_reads_none():
    lines = ["a|b|c", "x||z"]
    assert _parse_rows(lines) == [{"a": "x", "b": None, "c": "z"}]


def test_parse_array_literals():
    assert _parse_array(None) == []
    assert _parse_array("{}") == []
    assert _parse_array("{a}") == ["a"]
    assert _parse_array("{a,b,c}") == ["a", "b", "c"]


def test_quote_ident_doubles_embedded_quotes():
    assert _quote_ident("plain") == '"plain"'
    assert _quote_ident('we"ird') == '"we""ird"'


def test_quote_qualified_splits_on_dots():
    assert _quote_qualified("public.mytable") == '"public"."mytable"'
    assert _quote_qualified("bare") == '"bare"'


def test_quote_literal_doubles_single_quotes():
    assert _quote_literal("plain") == "'plain'"
    assert _quote_literal("it's") == "'it''s'"


def test_psql_sql_flag_order_and_quoting():
    # The baseline's flag order: -d database, -U user, -h host, -p port. Plain
    # values quote to themselves, so ordinary names keep command parity.
    assert _psql_sql("SELECT 1") == "psql -Ac 'SELECT 1'"
    assert _psql_sql(
        "SELECT 1",
        psql_database="mydb",
        psql_user="myuser",
        psql_host="myhost",
        psql_port=5432,
    ) == "psql -d mydb -U myuser -h myhost -p 5432 -Ac 'SELECT 1'"
    # A value carrying shell metacharacters is quoted literally.
    assert _psql_sql("SELECT 1", psql_database="my db") == (
        "psql -d 'my db' -Ac 'SELECT 1'"
    )


# --- PostgresqlRoles (baseline parity) ----------------------------------------


ROLES_OUTPUT = """\
rolname|rolsuper|rolinherit|rolcreaterole|rolcreatedb|rolcanlogin|rolreplication|rolconnlimit|rolpassword|rolvaliduntil|rolbypassrls|rolconfig|oid
postgres|t|t|t|t|t|t|-1|********||t||10
reemote|t|t|f|f|t|f|-1|********||f||16384
(7 rows)
"""

ROLES_FACT = {
    "reemote": {
        "super": True,
        "inherit": True,
        "createrole": False,
        "createdb": False,
        "canlogin": True,
        "replication": False,
        "connlimit": -1,
        "password": "********",
        "validuntil": None,
        "bypassrls": False,
        "config": None,
        "oid": 16384,
    },
    "postgres": {
        "super": True,
        "inherit": True,
        "createrole": True,
        "createdb": True,
        "canlogin": True,
        "replication": True,
        "connlimit": -1,
        "password": "********",
        "validuntil": None,
        "bypassrls": True,
        "config": None,
        "oid": 10,
    },
}


async def test_roles_reads_the_simulated_seam():
    host = SimulatedHost(name="h", postgres_roles=ROLES_FACT)
    assert await PostgresqlRoles.process(host) == ROLES_FACT
    # Copy-on-read: mutating the returned entry does not touch the seam.
    result = await PostgresqlRoles.process(host)
    result["postgres"]["super"] = False
    assert host.postgres_roles["postgres"]["super"] is True
    # The default seam is {} -- a simulated cluster with no roles listed.
    assert await PostgresqlRoles.process(SimulatedHost(name="h")) == {}


async def test_roles_gathers_across_hosts():
    hosts = [
        SimulatedHost(name="web1", postgres_roles={"a": ROLES_FACT["postgres"]}),
        SimulatedHost(name="web2", postgres_roles={"b": ROLES_FACT["reemote"]}),
    ]
    result = await gather_fact(hosts, PostgresqlRoles)
    assert set(result) == {"web1", "web2"}
    assert result["web1"] == {"a": ROLES_FACT["postgres"]}


# --- PostgresqlDatabases (baseline parity) ------------------------------------


DATABASES_OUTPUT = """\
pg_encoding_to_char|datname|datdba|encoding|datcollate|datctype|datistemplate|datallowconn|datconnlimit|datlastsysoid|datfrozenxid|datminmxid|dattablespace|datacl|owner
UTF8|postgres|10|6|en_US.UTF-8|en_US.UTF-8|f|t|-1|13052|548|1|1663||postgres
UTF8|baseline_stuff|16384|6|en_US.UTF-8|en_US.UTF-8|f|t|-1|13052|548|1|1663||reemote
(4 rows)
"""

DATABASES_FACT = {
    "postgres": {
        "dba": 10,
        "encoding": "UTF8",
        "collate": "en_US.UTF-8",
        "ctype": "en_US.UTF-8",
        "istemplate": False,
        "allowconn": True,
        "connlimit": -1,
        "lastsysoid": 13052,
        "frozenxid": 548,
        "minmxid": 1,
        "tablespace": 1663,
        "acl": None,
        "owner": "postgres",
    },
    "baseline_stuff": {
        "dba": 16384,
        "encoding": "UTF8",
        "collate": "en_US.UTF-8",
        "ctype": "en_US.UTF-8",
        "istemplate": False,
        "allowconn": True,
        "connlimit": -1,
        "lastsysoid": 13052,
        "frozenxid": 548,
        "minmxid": 1,
        "tablespace": 1663,
        "acl": None,
        "owner": "reemote",
    },
}


async def test_databases_reads_the_simulated_seam():
    host = SimulatedHost(name="h", postgres_databases=DATABASES_FACT)
    assert await PostgresqlDatabases.process(host) == DATABASES_FACT
    result = await PostgresqlDatabases.process(host)
    result["postgres"]["owner"] = "someone"
    assert host.postgres_databases["postgres"]["owner"] == "postgres"
    assert await PostgresqlDatabases.process(SimulatedHost(name="h")) == {}


# --- PostgresqlConnections ---------------------------------------------------


async def test_connections_reads_the_simulated_seam():
    entries = [
        {
            "pid": 1,
            "database": "mydb",
            "username": "alice",
            "client_addr": None,
            "state": "active",
        }
    ]
    host = SimulatedHost(name="h", postgres_connections=entries)
    assert await PostgresqlConnections.process(host) == entries
    result = await PostgresqlConnections.process(host)
    result[0]["state"] = "idle"
    assert host.postgres_connections[0]["state"] == "active"
    assert await PostgresqlConnections.process(SimulatedHost(name="h")) == []


# --- PostgresqlExtensions ----------------------------------------------------


async def test_extensions_seam_is_database_keyed():
    # Database-scoped: the seam keys on psql_database, defaulting to
    # "postgres" when unset.
    host = SimulatedHost(
        name="h",
        postgres_extensions={
            "postgres": [{"name": "plpgsql", "version": "1.0", "schema": "pg_catalog"}],
            "mydb": [{"name": "uuid-ossp", "version": "1.1", "schema": "public"}],
        },
    )
    assert await PostgresqlExtensions.process(host) == [
        {"name": "plpgsql", "version": "1.0", "schema": "pg_catalog"}
    ]
    assert await PostgresqlExtensions.process(host, psql_database="mydb") == [
        {"name": "uuid-ossp", "version": "1.1", "schema": "public"}
    ]
    # An absent database key reads as [].
    assert await PostgresqlExtensions.process(host, psql_database="other") == []


# --- PostgresqlIndexes -------------------------------------------------------


async def test_indexes_seam_is_database_keyed():
    entry = {
        "schema": "public",
        "name": "idx",
        "table": "t",
        "owner": "alice",
        "tablespace": None,
        "unique": True,
        "method": "btree",
    }
    host = SimulatedHost(name="h", postgres_indexes={"mydb": [entry]})
    assert await PostgresqlIndexes.process(host, psql_database="mydb") == [entry]
    assert await PostgresqlIndexes.process(host) == []


# --- PostgresqlDefaultPrivileges ---------------------------------------------


async def test_default_privileges_seam_is_database_keyed():
    entry = {
        "target_role": "postgres",
        "schema": None,
        "object_class": "TABLES",
        "grantee": "alice",
        "privilege": "SELECT",
        "grantable": False,
    }
    host = SimulatedHost(name="h", postgres_default_privileges={"mydb": [entry]})
    assert await PostgresqlDefaultPrivileges.process(host, psql_database="mydb") == [
        entry
    ]
    assert await PostgresqlDefaultPrivileges.process(host) == []


# --- PostgresqlPrivileges ----------------------------------------------------


async def test_privileges_seam_is_database_keyed():
    entry = {
        "object_type": "table",
        "schema": "public",
        "name": "t",
        "grantee": "alice",
        "privilege": "SELECT",
        "grantable": False,
    }
    host = SimulatedHost(name="h", postgres_privileges={"mydb": [entry]})
    assert await PostgresqlPrivileges.process(host, psql_database="mydb") == [entry]
    assert await PostgresqlPrivileges.process(host) == []


# --- PostgresqlPublications --------------------------------------------------


async def test_publications_seam_copies_the_tables_list():
    entry = {
        "name": "p",
        "owner": "alice",
        "all_tables": False,
        "tables": ["public.t"],
    }
    host = SimulatedHost(name="h", postgres_publications={"mydb": [entry]})
    result = await PostgresqlPublications.process(host, psql_database="mydb")
    assert result == [entry]
    # The inner tables list is copied too, not just the entry dict.
    result[0]["tables"].append("public.other")
    assert host.postgres_publications["mydb"][0]["tables"] == ["public.t"]


# --- PostgresqlReplication ---------------------------------------------------


async def test_replication_reads_the_simulated_seam():
    entry = {
        "application_name": "s",
        "client_addr": None,
        "state": "streaming",
        "sync_state": "async",
        "replay_lag": None,
    }
    host = SimulatedHost(name="h", postgres_replication=[entry])
    assert await PostgresqlReplication.process(host) == [entry]
    assert await PostgresqlReplication.process(SimulatedHost(name="h")) == []


# --- PostgresqlRoleMemberships -----------------------------------------------


async def test_role_memberships_reads_the_simulated_seam():
    entry = {"role": "g", "member": "m", "admin_option": False}
    host = SimulatedHost(name="h", postgres_role_memberships=[entry])
    assert await PostgresqlRoleMemberships.process(host) == [entry]
    assert await PostgresqlRoleMemberships.process(SimulatedHost(name="h")) == []


# --- PostgresqlSchemas -------------------------------------------------------


async def test_schemas_seam_is_database_keyed():
    entry = {"name": "app", "owner": "alice"}
    host = SimulatedHost(name="h", postgres_schemas={"mydb": [entry]})
    assert await PostgresqlSchemas.process(host, psql_database="mydb") == [entry]
    assert await PostgresqlSchemas.process(host) == []


# --- PostgresqlSettings ------------------------------------------------------


async def test_settings_reads_the_simulated_seam():
    entry = {
        "name": "max_connections",
        "setting": "100",
        "unit": None,
        "source": "default",
        "pending_restart": False,
    }
    host = SimulatedHost(name="h", postgres_settings=[entry])
    assert await PostgresqlSettings.process(host) == [entry]
    result = await PostgresqlSettings.process(host)
    result[0]["setting"] = "200"
    assert host.postgres_settings[0]["setting"] == "100"
    assert await PostgresqlSettings.process(SimulatedHost(name="h")) == []


# --- PostgresqlSubscriptions -------------------------------------------------


async def test_subscriptions_seam_copies_the_publications_list():
    entry = {
        "name": "s",
        "owner": "alice",
        "enabled": True,
        "publications": ["pub_a"],
    }
    host = SimulatedHost(name="h", postgres_subscriptions={"mydb": [entry]})
    result = await PostgresqlSubscriptions.process(host, psql_database="mydb")
    assert result == [entry]
    result[0]["publications"].append("pub_b")
    assert host.postgres_subscriptions["mydb"][0]["publications"] == ["pub_a"]


# --- PostgresqlTables --------------------------------------------------------


async def test_tables_seam_is_database_keyed():
    entry = {
        "schema": "public",
        "name": "t",
        "owner": "alice",
        "tablespace": None,
        "rows": 0,
    }
    host = SimulatedHost(name="h", postgres_tables={"mydb": [entry]})
    assert await PostgresqlTables.process(host, psql_database="mydb") == [entry]
    assert await PostgresqlTables.process(host) == []


# --- PostgresqlTablespaces ---------------------------------------------------


async def test_tablespaces_reads_the_simulated_seam():
    entry = {"oid": 16385, "name": "fast", "owner": "alice", "location": "/mnt/fast"}
    host = SimulatedHost(name="h", postgres_tablespaces=[entry])
    assert await PostgresqlTablespaces.process(host) == [entry]
    result = await PostgresqlTablespaces.process(host)
    result[0]["location"] = "/elsewhere"
    assert host.postgres_tablespaces[0]["location"] == "/mnt/fast"
    assert await PostgresqlTablespaces.process(SimulatedHost(name="h")) == []


# --- elevated fallback (peer-auth denied login-user reads) --------------------


PEER_AUTH_STDERR = (
    "psql: error: connection to server on socket "
    '"/var/run/postgresql/.s.PGSQL.5432" failed: FATAL:  Peer authentication '
    'failed for user "postgres"'
)

NO_HBA_STDERR = (
    'psql: error: connection to server at "127.0.0.1", port 5432 failed: '
    'FATAL:  no pg_hba.conf entry for host "127.0.0.1", user "supervisor", '
    'database "postgres", no encryption'
)


async def test_roles_peer_auth_read_rereads_elevated():
    # The geerlingguy.postgresql shape: peer auth denies the login user
    # (empty stdout), so the fact re-reads elevated -- the _MysqlFact._run
    # precedent -- and parses the sudo read instead of an empty cluster.
    # The elevated tier first asks the host which tool it has (issue #78),
    # which is the ``sudo -n true`` probe between the two reads.
    host = CannedShellHost(
        "", exit_status=2, stderr=PEER_AUTH_STDERR, elevated_stdout=ROLES_OUTPUT
    )
    assert await PostgresqlRoles.process(host) == ROLES_FACT
    assert host.shells == [
        "psql -Ac 'SELECT * FROM pg_catalog.pg_roles'",
        "sudo -n true",
        "sudo psql -Ac 'SELECT * FROM pg_catalog.pg_roles'",
    ]


async def test_databases_no_hba_entry_read_rereads_elevated():
    # The TCP shape: no pg_hba.conf entry for the login user triggers the
    # same elevated re-read, connection flags intact on both tiers.
    host = CannedShellHost(
        "", exit_status=2, stderr=NO_HBA_STDERR, elevated_stdout=DATABASES_OUTPUT
    )
    assert (
        await PostgresqlDatabases.process(host, psql_host="127.0.0.1")
        == DATABASES_FACT
    )
    shell = PostgresqlDatabases.command(psql_host="127.0.0.1")
    assert host.shells == [shell, "sudo -n true", f"sudo {shell}"]


async def test_roles_missing_client_raises_without_elevation():
    # Exit 127 stays CommandNotFoundError: a missing psql must never
    # parse as an empty fact, and elevating cannot install it.
    host = CannedShellHost("", exit_status=127, stderr="sh: psql: not found")
    with pytest.raises(CommandNotFoundError):
        await PostgresqlRoles.process(host)
    assert host.shells == ["psql -Ac 'SELECT * FROM pg_catalog.pg_roles'"]


async def test_tables_statement_error_does_not_elevate():
    # A non-auth failure keeps the tolerant empty parse: the fallback is
    # for denied reads only, so a host without sudo is never asked.
    host = CannedShellHost(
        "", exit_status=1, stderr='psql: error: FATAL:  database "nope" does not exist'
    )
    assert await PostgresqlTables.process(host, psql_database="nope") == []
    assert host.shells == [PostgresqlTables.command(psql_database="nope")]


async def test_database_noop_when_elevated_read_sees_existing_database():
    # The reported failure: the database already exists, the login-user
    # read is peer-auth denied, and a blind fact would plan a CREATE that
    # dies server-side. The elevated fallback sees it, so the operation
    # no-ops.
    host = CannedShellHost(
        "", exit_status=2, stderr=PEER_AUTH_STDERR, elevated_stdout=DATABASES_OUTPUT
    )
    ctx, commands = await materialize(
        host, postgresql.database, database="baseline_stuff"
    )
    assert not ctx.changed
    assert commands == []
    assert ctx.reason == (
        "postgresql database baseline_stuff already exists with the same parameters"
    )


async def test_database_creates_when_elevated_read_lacks_database():
    # The fallback cuts both ways: a database the elevated read does not
    # see is still created, with the fact read riding sudo exactly once.
    host = CannedShellHost(
        "", exit_status=2, stderr=PEER_AUTH_STDERR, elevated_stdout=DATABASES_OUTPUT
    )
    ctx, commands = await materialize(host, postgresql.database, database="shop")
    assert ctx.changed
    assert [cmd.shell() for cmd in commands] == [
        "psql -Ac 'CREATE DATABASE \"shop\"'"
    ]
    shell = PostgresqlDatabases.command()
    assert host.shells == [shell, "sudo -n true", f"sudo {shell}"]


# --- operation helpers -------------------------------------------------------


async def materialize(host: Host, operation, **kwargs):
    """Run an operation against a fresh cache; return ``(ctx, commands)``."""
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [cmd async for cmd in operation(ctx, **kwargs)]
    return ctx, commands


# The built-in tablespaces a stock cluster reports (location None), plus a
# custom one the database/tablespace tests resolve names through.
PG_DEFAULT_SPACE = {"oid": 1663, "name": "pg_default", "owner": "postgres", "location": None}
FAST_SPACE = {"oid": 16385, "name": "fast", "owner": "postgres", "location": "/mnt/fast"}


def test_postgresql_namespace_exports_operations_and_descriptors():
    # The fourteen operations are reached through the namespace and the
    # package, never the top level; the fifteen descriptors are
    # re-exported at all three sites like every other descriptor.
    for name in (
        "database",
        "dump",
        "extension",
        "index",
        "load",
        "membership",
        "privilege",
        "publication",
        "role",
        "schema",
        "setting",
        "sql",
        "subscription",
        "tablespace",
    ):
        assert getattr(postgresql, name) is getattr(postgresql.postgresql, name)
        assert not hasattr(reemote, name)
    for name in (
        "PostgresqlDatabaseCommand",
        "PostgresqlDefaultPrivilegeCommand",
        "PostgresqlDumpCommand",
        "PostgresqlExtensionCommand",
        "PostgresqlIndexCommand",
        "PostgresqlLoadCommand",
        "PostgresqlMembershipCommand",
        "PostgresqlPrivilegeCommand",
        "PostgresqlPublicationCommand",
        "PostgresqlRoleCommand",
        "PostgresqlSchemaCommand",
        "PostgresqlSettingCommand",
        "PostgresqlSqlCommand",
        "PostgresqlSubscriptionCommand",
        "PostgresqlTablespaceCommand",
    ):
        module_cls = getattr(postgresql.postgresql, name)
        assert getattr(postgresql, name) is module_cls
        assert getattr(reemote, name) is module_cls


# --- database operation (baseline parity, extended) ---------------------------


async def test_database_absorbs_unknown_kwargs():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host, postgresql.database, database="somedb", future_flag=True
    )
    assert commands == [PostgresqlDatabaseCommand(database="somedb")]


async def test_database_seam_create_alter_drop():
    # send_command maintains postgres_databases: the create seeds the full
    # catalog shape (tablespace resolved to pg_default's OID), the alter
    # applies only its non-None fields, the drop pops the entry -- and a
    # repeat materialize against the mutated seam is a no-op.
    host = SimulatedHost(name="h", postgres_tablespaces=[PG_DEFAULT_SPACE, FAST_SPACE])
    await send_command(
        host, PostgresqlDatabaseCommand(database="somedb", tablespace="fast")
    )
    entry = host.postgres_databases["somedb"]
    assert entry["owner"] == "postgres"
    assert entry["dba"] == 10
    assert entry["tablespace"] == 16385
    assert entry["encoding"] == "UTF8"
    assert entry["allowconn"] is True
    assert entry["connlimit"] == -1
    ctx, commands = await materialize(
        host, postgresql.database, database="somedb", tablespace="fast"
    )
    assert not ctx.changed
    assert commands == []
    await send_command(
        host,
        PostgresqlDatabaseCommand(
            database="somedb", alter=True, owner="alice", connection_limit=5
        ),
    )
    assert host.postgres_databases["somedb"]["owner"] == "alice"
    assert host.postgres_databases["somedb"]["connlimit"] == 5
    await send_command(host, PostgresqlDatabaseCommand(database="somedb", present=False))
    assert host.postgres_databases == {}


# --- role operation (baseline parity, reworked) -------------------------------


async def test_role_absorbs_the_dropped_password_option():
    # The baseline's ``password`` is deliberately dropped (the namespace
    # credentials decision); passed anyway it lands in **kwargs and is
    # ignored -- no PASSWORD clause ever renders.
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host, postgresql.role, role="testuser", password="abc"
    )
    (cmd,) = commands
    assert "PASSWORD" not in cmd.shell()


async def test_role_absorbs_the_excluded_valid_until_option():
    # VALID UNTIL is deliberately excluded (password-expiry metadata, the
    # same no-credentials boundary as password); passed anyway it lands in
    # **kwargs and is ignored -- no VALID UNTIL clause ever renders. Set it
    # out of band through postgresql.sql.
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host, postgresql.role, role="testuser", valid_until="2027-01-01"
    )
    (cmd,) = commands
    assert "VALID UNTIL" not in cmd.shell()


async def test_role_seam_create_alter_drop():
    host = SimulatedHost(name="h")
    await send_command(
        host,
        PostgresqlRoleCommand(
            role="testuser",
            login=True,
            superuser=False,
            inherit=True,
            createdb=False,
            createrole=False,
            replication=False,
        ),
    )
    entry = host.postgres_roles["testuser"]
    assert entry["canlogin"] is True
    assert entry["super"] is False
    assert entry["connlimit"] == -1
    assert entry["password"] is None
    assert entry["oid"] == 16384
    # A repeat create request reads the mutated seam and is a no-op.
    ctx, commands = await materialize(host, postgresql.role, role="testuser")
    assert not ctx.changed
    assert commands == []
    await send_command(
        host, PostgresqlRoleCommand(role="testuser", alter=True, login=False)
    )
    assert host.postgres_roles["testuser"]["canlogin"] is False
    await send_command(host, PostgresqlRoleCommand(role="testuser", present=False))
    assert host.postgres_roles == {}


async def test_role_seam_applies_bypassrls():
    # The seam models rolbypassrls both ways: a create seeds it from the
    # descriptor, an alter flips it, and a repeat request reads the mutated
    # seam as a no-op.
    host = SimulatedHost(name="h")
    await send_command(
        host, PostgresqlRoleCommand(role="testuser", bypassrls=True)
    )
    assert host.postgres_roles["testuser"]["bypassrls"] is True
    ctx, commands = await materialize(
        host, postgresql.role, role="testuser", bypassrls=True
    )
    assert not ctx.changed
    assert commands == []
    await send_command(
        host, PostgresqlRoleCommand(role="testuser", alter=True, bypassrls=False)
    )
    assert host.postgres_roles["testuser"]["bypassrls"] is False


# --- sql / dump / load operations (stateless baseline parity) -----------------


async def test_dump_seam_writes_the_marker_file():
    host = SimulatedHost(name="h")
    await send_command(
        host, PostgresqlDumpCommand(dest="/tmp/db.sql", psql_database="somedb")
    )
    assert host.remote_files["/tmp/db.sql"] == b"-- simulated pg_dump of somedb\n"


async def test_load_seam_changes_no_catalog_state():
    # The simulation executes no SQL, so a load is observable only in the
    # log -- the seam arm is a deliberate no-op.
    host = SimulatedHost(name="h", remote_files={"/tmp/db.sql": b"SELECT 1;"})
    await send_command(host, PostgresqlLoadCommand(src="/tmp/db.sql"))
    assert host.remote_files == {"/tmp/db.sql": b"SELECT 1;"}
    assert host.postgres_databases == {}


# --- privilege operation (reemote-original) ---------------------------------


def _grant_entry(
    privilege: str,
    *,
    name: str = "users",
    schema: str | None = "public",
    object_type: str = "table",
    grantee: str = "alice",
    grantable: bool = False,
) -> dict:
    """One PostgresqlPrivileges entry (the fact's ACL-row shape)."""
    return {
        "object_type": object_type,
        "schema": schema,
        "name": name,
        "grantee": grantee,
        "privilege": privilege,
        "grantable": grantable,
    }


async def test_privilege_absorbs_unknown_kwargs():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host,
        postgresql.privilege,
        privileges="SELECT",
        role="alice",
        objects=["users"],
        future_flag=True,
    )
    assert commands == [
        PostgresqlPrivilegeCommand(
            privileges=("SELECT",), role="alice", objects=("public.users",)
        )
    ]


async def test_privilege_seam_grant_upgrade_and_revoke():
    # send_command maintains postgres_privileges: a grant upserts one entry
    # per (object, privilege), a re-grant ORs the grant option in, REVOKE
    # GRANT OPTION FOR only clears grantable, a plain revoke removes -- and
    # a repeat materialize against the mutated seam is a no-op.
    host = SimulatedHost(name="h")
    await send_command(
        host,
        PostgresqlPrivilegeCommand(
            privileges=("SELECT",), role="alice", objects=("users",)
        ),
    )
    assert host.postgres_privileges == {"postgres": [_grant_entry("SELECT")]}
    ctx, commands = await materialize(
        host,
        postgresql.privilege,
        privileges="SELECT",
        role="alice",
        objects=["users"],
    )
    assert not ctx.changed
    assert commands == []
    await send_command(
        host,
        PostgresqlPrivilegeCommand(
            privileges=("SELECT",), role="alice", objects=("users",),
            grant_option=True,
        ),
    )
    assert host.postgres_privileges["postgres"][0]["grantable"] is True
    await send_command(
        host,
        PostgresqlPrivilegeCommand(
            privileges=("SELECT",), role="alice", objects=("users",),
            present=False, revoke_grant_option=True,
        ),
    )
    assert host.postgres_privileges == {"postgres": [_grant_entry("SELECT")]}
    await send_command(
        host,
        PostgresqlPrivilegeCommand(
            privileges=("SELECT",), role="alice", objects=("users",), present=False
        ),
    )
    assert host.postgres_privileges == {"postgres": []}


# --- privilege operation: issue-29 parity extensions -------------------------


def _default_grant_entry(
    privilege: str,
    *,
    target_role: str = "postgres",
    schema: str | None = None,
    object_class: str = "TABLES",
    grantee: str = "alice",
    grantable: bool = False,
) -> dict:
    """One PostgresqlDefaultPrivileges entry (the pg_default_acl row shape)."""
    return {
        "target_role": target_role,
        "schema": schema,
        "object_class": object_class,
        "grantee": grantee,
        "privilege": privilege,
        "grantable": grantable,
    }


async def test_default_privs_seam_grant_upgrade_and_revoke():
    # send_command maintains postgres_default_privileges: a grant upserts
    # one entry per privilege, a re-grant ORs the grant option in, REVOKE
    # GRANT OPTION FOR only clears grantable, a plain revoke removes --
    # and a repeat materialize against the mutated seam is a no-op.
    host = SimulatedHost(name="h")
    await send_command(
        host,
        PostgresqlDefaultPrivilegeCommand(
            privileges=("SELECT",), role="alice", target_role="postgres"
        ),
    )
    assert host.postgres_default_privileges == {
        "postgres": [_default_grant_entry("SELECT")]
    }
    ctx, commands = await materialize(
        host,
        postgresql.privilege,
        privileges="SELECT",
        role="alice",
        object_type="default_privs",
    )
    assert not ctx.changed
    assert commands == []
    await send_command(
        host,
        PostgresqlDefaultPrivilegeCommand(
            privileges=("SELECT",), role="alice", target_role="postgres",
            grant_option=True,
        ),
    )
    assert host.postgres_default_privileges["postgres"][0]["grantable"] is True
    await send_command(
        host,
        PostgresqlDefaultPrivilegeCommand(
            privileges=("SELECT",), role="alice", target_role="postgres",
            present=False, revoke_grant_option=True,
        ),
    )
    assert host.postgres_default_privileges == {
        "postgres": [_default_grant_entry("SELECT")]
    }
    await send_command(
        host,
        PostgresqlDefaultPrivilegeCommand(
            privileges=("SELECT",), role="alice", target_role="postgres",
            present=False,
        ),
    )
    assert host.postgres_default_privileges == {"postgres": []}


# --- membership operation (reemote-original) --------------------------------


async def test_membership_absorbs_unknown_kwargs():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host, postgresql.membership, role="alice", target_role="readonly",
        future_flag=True,
    )
    assert commands == [PostgresqlMembershipCommand(member="alice", role="readonly")]


async def test_membership_seam_grant_upgrade_downgrade_remove():
    host = SimulatedHost(name="h")
    await send_command(
        host, PostgresqlMembershipCommand(member="alice", role="readonly")
    )
    assert host.postgres_role_memberships == [
        {"role": "readonly", "member": "alice", "admin_option": False}
    ]
    await send_command(
        host,
        PostgresqlMembershipCommand(member="alice", role="readonly", admin_option=True),
    )
    assert host.postgres_role_memberships[0]["admin_option"] is True
    await send_command(
        host,
        PostgresqlMembershipCommand(
            member="alice", role="readonly", present=False, admin_only=True
        ),
    )
    assert host.postgres_role_memberships == [
        {"role": "readonly", "member": "alice", "admin_option": False}
    ]
    await send_command(
        host,
        PostgresqlMembershipCommand(member="alice", role="readonly", present=False),
    )
    assert host.postgres_role_memberships == []


# --- schema operation (reemote-original) ------------------------------------


async def test_schema_seam_create_reown_drop():
    host = SimulatedHost(name="h")
    await send_command(host, PostgresqlSchemaCommand(schema="app"))
    assert host.postgres_schemas == {"postgres": [{"name": "app", "owner": "postgres"}]}
    ctx, commands = await materialize(host, postgresql.schema, schema="app")
    assert not ctx.changed
    assert commands == []
    await send_command(
        host, PostgresqlSchemaCommand(schema="app", owner="bob", alter=True)
    )
    assert host.postgres_schemas["postgres"][0]["owner"] == "bob"
    await send_command(host, PostgresqlSchemaCommand(schema="app", present=False))
    assert host.postgres_schemas == {"postgres": []}


# --- extension operation (reemote-original) ---------------------------------


async def test_extension_seam_create_update_move_drop():
    host = SimulatedHost(name="h")
    await send_command(host, PostgresqlExtensionCommand(extension="uuid-ossp"))
    # An unset version gets the "" placeholder -- the simulation has no
    # control files to resolve a default version from.
    assert host.postgres_extensions == {
        "postgres": [{"name": "uuid-ossp", "version": "", "schema": "public"}]
    }
    await send_command(
        host,
        PostgresqlExtensionCommand(
            extension="uuid-ossp", version="1.2", alter_version=True
        ),
    )
    assert host.postgres_extensions["postgres"][0]["version"] == "1.2"
    await send_command(
        host,
        PostgresqlExtensionCommand(extension="uuid-ossp", schema="ext", alter_schema=True),
    )
    assert host.postgres_extensions["postgres"][0]["schema"] == "ext"
    ctx, commands = await materialize(
        host, postgresql.extension, extension="uuid-ossp", schema="ext", version="1.2"
    )
    assert not ctx.changed
    assert commands == []
    await send_command(
        host, PostgresqlExtensionCommand(extension="uuid-ossp", present=False)
    )
    assert host.postgres_extensions == {"postgres": []}


# --- index operation (reemote-original) -------------------------------------


async def test_index_seam_create_then_noop_then_drop():
    host = SimulatedHost(name="h")
    await send_command(
        host,
        PostgresqlIndexCommand(
            index="app.users_email_idx", table="public.users", columns=("email",),
            unique=True,
        ),
    )
    assert host.postgres_indexes == {
        "postgres": [
            {
                "schema": "app",
                "name": "users_email_idx",
                "table": "users",
                "owner": "postgres",
                "tablespace": None,
                "unique": True,
                "method": "btree",
            }
        ]
    }
    ctx, commands = await materialize(
        host, postgresql.index, index="app.users_email_idx", table="users",
        columns=["email"], unique=True,
    )
    assert not ctx.changed
    assert commands == []
    await send_command(
        host, PostgresqlIndexCommand(index="app.users_email_idx", present=False)
    )
    assert host.postgres_indexes == {"postgres": []}


# --- setting operation (reemote-original) -----------------------------------


MAX_CONNECTIONS_ENTRY = {
    "name": "max_connections",
    "setting": "100",
    "unit": None,
    "source": "configuration file",
    "pending_restart": False,
}


async def test_setting_absorbs_unknown_kwargs():
    host = SimulatedHost(name="h", postgres_settings=[MAX_CONNECTIONS_ENTRY])
    _ctx, commands = await materialize(
        host, postgresql.setting, setting="max_connections", value="200", future_flag=True
    )
    assert commands == [PostgresqlSettingCommand(name="max_connections", value="200")]


async def test_setting_seam_set_then_noop_then_reset():
    host = SimulatedHost(name="h", postgres_settings=[MAX_CONNECTIONS_ENTRY])
    await send_command(
        host, PostgresqlSettingCommand(name="max_connections", value="200")
    )
    entry = host.postgres_settings[0]
    assert entry["setting"] == "200"
    assert entry["source"] == "configuration file"
    ctx, commands = await materialize(
        host, postgresql.setting, setting="max_connections", value="200"
    )
    assert not ctx.changed
    assert commands == []
    await send_command(
        host, PostgresqlSettingCommand(name="max_connections", present=False)
    )
    assert host.postgres_settings[0]["source"] == "default"
    ctx, commands = await materialize(
        host, postgresql.setting, setting="max_connections", present=False
    )
    assert not ctx.changed
    assert commands == []


# --- tablespace operation (reemote-original) --------------------------------


async def test_tablespace_seam_create_reown_drop():
    host = SimulatedHost(name="h")
    await send_command(
        host, PostgresqlTablespaceCommand(tablespace="fast", location="/mnt/fast")
    )
    # A synthetic OID one past the highest seeded one (none -> 16385).
    assert host.postgres_tablespaces == [
        {"oid": 16385, "name": "fast", "owner": "postgres", "location": "/mnt/fast"}
    ]
    ctx, commands = await materialize(
        host, postgresql.tablespace, tablespace="fast", location="/mnt/fast"
    )
    assert not ctx.changed
    assert commands == []
    await send_command(
        host, PostgresqlTablespaceCommand(tablespace="fast", owner="bob", alter=True)
    )
    assert host.postgres_tablespaces[0]["owner"] == "bob"
    await send_command(host, PostgresqlTablespaceCommand(tablespace="fast", present=False))
    assert host.postgres_tablespaces == []


# --- publication operation (reemote-original) -------------------------------


PUBLICATION_ENTRY = {
    "name": "pub",
    "owner": "postgres",
    "all_tables": False,
    "tables": ["public.users"],
}


async def test_publication_seam_create_own_then_noop_then_drop():
    host = SimulatedHost(name="h")
    await send_command(
        host,
        PostgresqlPublicationCommand(publication="pub", tables=("public.users",)),
    )
    await send_command(
        host, PostgresqlPublicationCommand(publication="pub", owner="alice", alter=True)
    )
    assert host.postgres_publications == {
        "postgres": [{**PUBLICATION_ENTRY, "owner": "alice"}]
    }
    ctx, commands = await materialize(
        host, postgresql.publication, publication="pub", tables=["users"], owner="alice"
    )
    assert not ctx.changed
    assert commands == []
    await send_command(host, PostgresqlPublicationCommand(publication="pub", present=False))
    assert host.postgres_publications == {"postgres": []}


# --- subscription operation (reemote-original) ------------------------------


SUBSCRIPTION_ENTRY = {
    "name": "sub",
    "owner": "postgres",
    "enabled": True,
    "publications": ["pub_a"],
}


async def test_subscription_seam_create_disable_drop():
    host = SimulatedHost(name="h")
    await send_command(
        host,
        PostgresqlSubscriptionCommand(
            subscription="sub", connection="host=192.168.0.10",
            publications=("pub_a",),
        ),
    )
    # The connection string is never stored (the fact hides conninfo).
    assert host.postgres_subscriptions == {"postgres": [SUBSCRIPTION_ENTRY]}
    # A connect=False create lands disabled, exactly like the server forces.
    await send_command(
        host,
        PostgresqlSubscriptionCommand(
            subscription="pre",
            connection="host=192.168.0.10",
            publications=("pub_a",),
            enabled=False,
            connect=False,
        ),
    )
    pre = next(s for s in host.postgres_subscriptions["postgres"] if s["name"] == "pre")
    assert pre["enabled"] is False
    await send_command(
        host, PostgresqlSubscriptionCommand(subscription="pre", present=False)
    )
    await send_command(
        host,
        PostgresqlSubscriptionCommand(
            subscription="sub", enabled=False, alter=True
        ),
    )
    assert host.postgres_subscriptions["postgres"][0]["enabled"] is False
    ctx, commands = await materialize(
        host, postgresql.subscription, subscription="sub",
        connection="host=192.168.0.10", publications=["pub_a"], enabled=False,
    )
    assert not ctx.changed
    assert commands == []
    await send_command(
        host, PostgresqlSubscriptionCommand(subscription="sub", present=False)
    )
    assert host.postgres_subscriptions == {"postgres": []}


# --- end to end (run / run_prepare + run_apply) -------------------------------


async def test_postgresql_role_end_to_end_create_then_noop():
    # Through run(): the first apply creates the role into the simulated
    # state (elevated -- psql runs as the postgres OS user via peer auth);
    # a second run reads it back and is a no-op.
    def deploy(host):
        yield op(postgresql.role, name="Create the app role", role="app", sudo=True)

    host = SimulatedHost(name="h")

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's create

    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deploy, host_factory=factory
    )
    assert plans["h"][0].changed
    (entry,) = report.log
    assert entry.changed
    assert "app" in host.postgres_roles
    assert "$ sudo psql -Ac 'CREATE ROLE \"app\"" in format_log(report, show_commands=True)

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == "postgresql role app exists and does not need updates"


async def test_postgresql_dry_run_sends_nothing():
    def deploy(host):
        yield op(postgresql.schema, name="Create the app schema", schema="app")

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        deploy,
        dry=True,
        host_factory=lambda entry: host,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].commands == (PostgresqlSchemaCommand(schema="app"),)
    assert host.postgres_schemas == {}
    assert "changed" in format_plan(plans)


async def test_postgresql_create_then_noop_in_one_deploy():
    # The prepare plan (which never sends) shows both identical creates as
    # changes; the apply phase's fresh per-step fact cache sees the first
    # create, so the second is a no-op in the log.
    def deploy(host):
        yield op(postgresql.schema, name="create", schema="app")
        yield op(postgresql.schema, name="re-create", schema="app")

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed  # prepare never sends, so still absent
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == "postgresql schema app already exists"
    assert host.postgres_schemas == {"postgres": [{"name": "app", "owner": "postgres"}]}


async def test_postgresql_determinism_violation_is_a_hard_error():
    # Branching the deploy on a mutable seam field diverges between the
    # prepare and apply request sequences -> DeterminismError.
    def nondeterministic_deploy(host):
        yield op(postgresql.role, name="Create the app role", role="app")
        if "app" in host.postgres_roles:  # mutable-fact branch: forbidden
            yield op(postgresql.membership, name="join", role="app", target_role="admins")
        else:
            yield op(postgresql.schema, name="schema", schema="app")

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], nondeterministic_deploy)
    with pytest.raises(DeterminismError, match="diverges"):
        await run_apply(runtimes, plans=plans)


async def test_postgresql_provisioning_pipeline_in_lockstep():
    # role -> database (owned by the role) -> membership -> schema, each
    # step's apply seeing the previous step's mutation through the fresh
    # fact cache: the database's owner OID resolves to the just-created
    # role, and every step reports a change.
    def deploy(host):
        yield op(postgresql.role, name="Create the app role", role="app", sudo=True)
        yield op(
            postgresql.database, name="Create the app database",
            database="appdb", owner="app", sudo=True,
        )
        yield op(
            postgresql.membership, name="Grant admins to app",
            role="app", target_role="admins", sudo=True,
        )
        yield op(
            postgresql.schema, name="Create the app schema",
            schema="app", owner="app", psql_database="appdb", sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], deploy)
    assert [p.changed for p in plans["h"]] == [True, True, True, True]
    report = await run_apply(runtimes, plans=plans)
    assert [entry.changed for entry in report.log] == [True, True, True, True]
    assert host.postgres_databases["appdb"]["owner"] == "app"
    assert host.postgres_databases["appdb"]["dba"] == host.postgres_roles["app"]["oid"]
    assert host.postgres_role_memberships == [
        {"role": "admins", "member": "app", "admin_option": False}
    ]
    assert host.postgres_schemas == {"appdb": [{"name": "app", "owner": "app"}]}