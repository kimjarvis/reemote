# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remaining pytest coverage for the mysql module after fixture triage.

Parsing, command rendering and operation planning/validation for all
thirteen ``Mysql*`` facts and fourteen mysql operations are covered by the
YAML fixtures under ``tests/fixtures/modules/mysql``. This module keeps the
checks the fixture harness does not model: pure private helpers and
descriptor ``shell()`` rendering, ``SimulatedHost`` seam copy-on-read and
``send_command`` mutation semantics, elevated/denied-read transport
fallbacks, extra ``**kwargs`` absorption and ``op()`` meta-parameter
handling, end-to-end run/plan/apply flows, fact fan-out and top-level
exports.
"""

import shlex
from types import SimpleNamespace
from typing import Any

import pytest

import reemote
from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    DeterminismError,
    command_shell,
    format_log,
    format_plan,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import CommandNotFoundError, Host
from reemote.modules import mysql
from reemote.modules.mysql.mysql import (
    MysqlBinaryLogs,
    MysqlColumns,
    MysqlConnections,
    MysqlDatabaseCommand,
    MysqlDatabases,
    MysqlDumpCommand,
    MysqlEngines,
    MysqlIndexCommand,
    MysqlIndexes,
    MysqlKillCommand,
    MysqlLoadCommand,
    MysqlOptimizeCommand,
    MysqlPluginCommand,
    MysqlPlugins,
    MysqlPrivilegesCommand,
    MysqlReplicaCommand,
    MysqlReplication,
    MysqlRoleCommand,
    MysqlSqlCommand,
    MysqlStatus,
    MysqlTableCommand,
    MysqlTables,
    MysqlUserCommand,
    MysqlUserGrants,
    MysqlUsers,
    MysqlVariableCommand,
    MysqlVariables,
    _account,
    _mysql_sql,
    _parse_rows,
    _quote_ident,
    _quote_literal,
    _try_int,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Answers the transport seam with canned results instead of connecting.

    The login-user read answers ``stdout`` with ``exit_status``/``stderr``;
    a ``sudo``-wrapped re-read answers ``elevated_stdout`` when one is set
    (the auth_socket denied-read fallback shape).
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


async def materialize(host: Host, operation, **kwargs):
    """Run an operation against a fresh cache; return ``(ctx, commands)``."""
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [cmd async for cmd in operation(ctx, **kwargs)]
    return ctx, commands


# --- shared helpers ----------------------------------------------------------


def test_parse_rows_empty_output_is_empty_list():
    # The hardened deviation from the baseline: empty stdout parses to [] rather
    # than raising on an unconditional header read (a guarded fact whose
    # command errors reads as empty output).
    assert _parse_rows([]) == []
    # A lone blank line is a header with no rows, still [].
    assert _parse_rows([""]) == []


def test_parse_rows_header_keyed_and_null_marker():
    # Tab-separated mysql -B output: the first line names the columns,
    # each following line is one row. Both the empty field and the
    # literal NULL batch marker read as None (real mysql -B prints NULL
    # columns as NULL; the baseline's fixtures only exercise the empty form).
    lines = ["A\tB\tC", "x\tNULL\tz", "y\t\tw"]
    assert _parse_rows(lines) == [
        {"A": "x", "B": None, "C": "z"},
        {"A": "y", "B": None, "C": "w"},
    ]


def test_parse_rows_lower_titles_and_extra_fields():
    lines = ["SCHEMA_NAME\tX", "shop\textra\tfields"]
    assert _parse_rows(lines, lower_titles=True) == [{"schema_name": "shop", "x": "extra"}]


def test_quote_ident_doubles_embedded_backticks():
    assert _quote_ident("plain") == "`plain`"
    assert _quote_ident("we`ird") == "`we``ird`"


def test_quote_literal_doubles_quotes_and_backslashes():
    assert _quote_literal("plain") == "'plain'"
    assert _quote_literal("it's") == "'it''s'"
    assert _quote_literal("a\\b") == "'a\\\\b'"


def test_try_int_coerces_numeric_text_only():
    assert _try_int(None) is None
    assert _try_int("5") == 5
    assert _try_int("0") == 0
    assert _try_int("0.000000") == "0.000000"


def test_account_doubles_embedded_double_quotes():
    assert _account("app", "localhost") == '"app"@"localhost"'
    assert _account('we"ird', "%") == '"we""ird"@"%"'


def test_mysql_sql_flag_order_and_quoting():
    # The baseline's operand order: the positional database, then -u user,
    # -h host, -P port. Flags are space-separated and shlex-quoted (the
    # documented deviation from the baseline's attached -u<user> form); plain
    # values quote to themselves, so ordinary names keep command parity.
    assert _mysql_sql("SELECT 1") == "mysql -Be 'SELECT 1'"
    assert _mysql_sql(
        "SELECT 1",
        mysql_database="mydb",
        mysql_user="myuser",
        mysql_host="myhost",
        mysql_port=3306,
    ) == "mysql mydb -u myuser -h myhost -P 3306 -Be 'SELECT 1'"
    # A value carrying shell metacharacters is quoted literally.
    assert _mysql_sql("SELECT 1", mysql_database="my db") == (
        "mysql 'my db' -Be 'SELECT 1'"
    )


def test_mysql_sql_defaults_file_is_first_and_guard_appends():
    # --defaults-extra-file must be the FIRST option on a mysql command
    # line; the ignore_errors guard appends || true (MysqlUserGrants /
    # MysqlBinaryLogs behaviour).
    assert _mysql_sql(
        "SELECT 1", mysql_defaults_file="/etc/my.cnf.d/x.cnf", mysql_user="u"
    ) == "mysql --defaults-extra-file=/etc/my.cnf.d/x.cnf -u u -Be 'SELECT 1'"
    assert _mysql_sql("SHOW GRANTS FOR \"u\"@\"h\"", ignore_errors=True) == (
        "mysql -Be 'SHOW GRANTS FOR \"u\"@\"h\"' || true"
    )


# --- descriptor rendering ----------------------------------------------------


def test_database_command_rendering():
    assert MysqlDatabaseCommand(database="shop").shell() == (
        "mysql -Be 'CREATE DATABASE `shop`'"
    )
    # The baseline's clause order: COLLATE then CHARSET.
    assert MysqlDatabaseCommand(
        database="shop", charset="utf8mb4", collate="utf8mb4_bin"
    ).shell() == "mysql -Be 'CREATE DATABASE `shop` COLLATE `utf8mb4_bin` CHARSET `utf8mb4`'"
    assert MysqlDatabaseCommand(
        database="shop", alter=True, charset="utf8mb4"
    ).shell() == "mysql -Be 'ALTER DATABASE `shop` CHARSET `utf8mb4`'"
    assert MysqlDatabaseCommand(database="shop", present=False).shell() == (
        "mysql -Be 'DROP DATABASE `shop`'"
    )


def test_dump_command_rendering():
    # The mkdir + redirect chain rides one sh -c so a sudo-flagged request
    # creates the parent and writes the dump elevated (the gpg.export_key
    # precedent); a dest with shell metacharacters is quoted inside the wrap.
    cmd = MysqlDumpCommand(dest="/tmp/d b.sql", mysql_database="shop")
    shell = cmd.shell()
    assert shell.startswith("sh -c ")
    assert shlex.split(shell)[2] == "mkdir -p /tmp && mysqldump shop > '/tmp/d b.sql'"
    assert command_shell(cmd, sudo=True).startswith("sudo sh -c ")
    # baseline parity: database=None renders a bare mysqldump (no
    # --all-databases is injected).
    assert shlex.split(MysqlDumpCommand(dest="/tmp/all.sql").shell())[2] == (
        "mkdir -p /tmp && mysqldump > /tmp/all.sql"
    )


def test_index_command_rendering():
    assert MysqlIndexCommand(
        database="shop", table="t", index="idx", columns=("a", "b"), unique=True
    ).shell() == "mysql -Be 'CREATE UNIQUE INDEX `idx` USING BTREE ON `shop`.`t` (a, b)'"
    assert MysqlIndexCommand(
        database="shop", table="t", index="ft", columns=("body",), index_type="FULLTEXT"
    ).shell() == "mysql -Be 'CREATE FULLTEXT INDEX `ft` ON `shop`.`t` (body)'"
    assert MysqlIndexCommand(
        database="shop", table="t", index="h", columns=("a",), index_type="HASH"
    ).shell() == "mysql -Be 'CREATE INDEX `h` USING HASH ON `shop`.`t` (a)'"
    assert MysqlIndexCommand(
        database="shop", table="t", index="idx", present=False
    ).shell() == "mysql -Be 'DROP INDEX `idx` ON `shop`.`t`'"


def test_kill_command_rendering():
    assert MysqlKillCommand(process_id=7).shell() == "mysql -Be 'KILL 7'"
    assert MysqlKillCommand(process_id=7, query_only=True).shell() == (
        "mysql -Be 'KILL QUERY 7'"
    )


def test_load_command_rendering():
    # The < redirect rides sh -c so a sudo-flagged request reads the file
    # elevated (the iptables.restore precedent).
    cmd = MysqlLoadCommand(src="/tmp/d b.sql", mysql_database="shop")
    shell = cmd.shell()
    assert shell.startswith("sh -c ")
    assert shlex.split(shell)[2] == "mysql shop < '/tmp/d b.sql'"
    assert command_shell(cmd, sudo=True).startswith("sudo sh -c ")


def test_optimize_command_rendering():
    assert MysqlOptimizeCommand(database="shop", tables=("a", "b")).shell() == (
        "mysql -Be 'OPTIMIZE TABLE `shop`.`a`, `shop`.`b`'"
    )
    assert MysqlOptimizeCommand(
        database="shop", tables=("a",), action="analyze"
    ).shell() == "mysql -Be 'ANALYZE TABLE `shop`.`a`'"


def test_plugin_command_rendering():
    sql = "INSTALL PLUGIN `validate_password` SONAME 'validate_password.so'"
    assert MysqlPluginCommand(
        plugin="validate_password", soname="validate_password.so"
    ).shell() == "mysql -Be " + shlex.quote(sql)
    assert MysqlPluginCommand(plugin="validate_password", present=False).shell() == (
        "mysql -Be 'UNINSTALL PLUGIN `validate_password`'"
    )


def test_privileges_command_rendering():
    assert MysqlPrivilegesCommand(
        action="GRANT",
        privileges=("SELECT", "INSERT"),
        database="`shop`",
        table="*",
        user="app",
        user_hostname="localhost",
    ).shell() == 'mysql -Be \'GRANT SELECT, INSERT ON `shop`.* TO "app"@"localhost"\''
    assert MysqlPrivilegesCommand(
        action="GRANT",
        privileges=("ALL PRIVILEGES",),
        database="`shop`",
        table="*",
        user="app",
        user_hostname="localhost",
        with_statement="GRANT OPTION",
    ).shell() == (
        'mysql -Be \'GRANT ALL PRIVILEGES ON `shop`.* TO "app"@"localhost" '
        "WITH GRANT OPTION'"
    )
    assert MysqlPrivilegesCommand(
        action="REVOKE",
        privileges=("UPDATE",),
        database="*",
        table="*",
        user="app",
        user_hostname="localhost",
    ).shell() == 'mysql -Be \'REVOKE UPDATE ON *.* FROM "app"@"localhost"\''


def test_replica_command_rendering():
    assert MysqlReplicaCommand().shell() == "mysql -Be 'START REPLICA'"
    assert MysqlReplicaCommand(running=False, channel="ch1").shell() == (
        "mysql -Be " + shlex.quote("STOP REPLICA FOR CHANNEL 'ch1'")
    )
    assert MysqlReplicaCommand(reset=True).shell() == (
        "mysql -Be 'STOP REPLICA; RESET REPLICA ALL'"
    )


def test_role_command_rendering():
    assert MysqlRoleCommand(role="ro").shell() == "mysql -Be 'CREATE ROLE `ro`@`%`'"
    assert MysqlRoleCommand(role="ro", present=False).shell() == (
        "mysql -Be 'DROP ROLE `ro`@`%`'"
    )
    assert MysqlRoleCommand(role="ro", member="app").shell() == (
        'mysql -Be \'GRANT `ro`@`%` TO "app"@"localhost"\''
    )
    assert MysqlRoleCommand(role="ro", member="app", member_present=False).shell() == (
        'mysql -Be \'REVOKE `ro`@`%` FROM "app"@"localhost"\''
    )


def test_sql_command_rendering_and_connection_tail():
    assert MysqlSqlCommand(sql="SELECT 1").shell() == "mysql -Be 'SELECT 1'"
    assert MysqlSqlCommand(sql="SELECT 1", mysql_database="shop").shell() == (
        "mysql shop -Be 'SELECT 1'"
    )
    # The full connection tail: defaults-file first, then database,
    # user, host, port.
    assert MysqlSqlCommand(
        sql="SELECT 1",
        mysql_user="u",
        mysql_host="h",
        mysql_port=3306,
        mysql_defaults_file="/etc/my.cnf.d/x.cnf",
    ).shell() == (
        "mysql --defaults-extra-file=/etc/my.cnf.d/x.cnf -u u -h h -P 3306 "
        "-Be 'SELECT 1'"
    )


def test_table_command_rendering():
    sql = (
        "CREATE TABLE `shop`.`t` (id INT PRIMARY KEY, name VARCHAR(50)) "
        "ENGINE = `InnoDB` DEFAULT CHARSET = `utf8mb4` COMMENT = 'items'"
    )
    assert MysqlTableCommand(
        database="shop",
        table="t",
        columns=("id INT PRIMARY KEY", "name VARCHAR(50)"),
        engine="InnoDB",
        charset="utf8mb4",
        comment="items",
    ).shell() == "mysql -Be " + shlex.quote(sql)
    assert MysqlTableCommand(database="shop", table="t", present=False).shell() == (
        "mysql -Be 'DROP TABLE `shop`.`t`'"
    )


def test_user_command_rendering():
    assert MysqlUserCommand(user="app").shell() == (
        'mysql -Be \'CREATE USER "app"@"localhost"\''
    )
    sql = (
        'CREATE USER "app"@"localhost" IDENTIFIED WITH auth_socket '
        "REQUIRE CIPHER 'CIPH' WITH MAX_USER_CONNECTIONS 5"
    )
    assert MysqlUserCommand(
        user="app",
        auth_plugin="auth_socket",
        require="X509",
        require_cipher="CIPH",
        max_connections=5,
    ).shell() == "mysql -Be " + shlex.quote(sql)
    assert MysqlUserCommand(user="app", alter=True, require="SSL").shell() == (
        'mysql -Be \'ALTER USER "app"@"localhost" REQUIRE SSL\''
    )
    assert MysqlUserCommand(user="app", require="X509").shell() == (
        'mysql -Be \'CREATE USER "app"@"localhost" REQUIRE X509\''
    )
    assert MysqlUserCommand(user="app", present=False).shell() == (
        'mysql -Be \'DROP USER "app"@"localhost"\''
    )


def test_variable_command_rendering():
    assert MysqlVariableCommand(name="max_connections", value="500").shell() == (
        "mysql -Be 'SET GLOBAL `max_connections` = 500'"
    )
    assert MysqlVariableCommand(
        name="sql_mode", value="STRICT_TRANS_TABLES", persist=True
    ).shell() == (
        "mysql -Be " + shlex.quote("SET PERSIST `sql_mode` = 'STRICT_TRANS_TABLES'")
    )
    # A negative numeric renders bare too.
    assert MysqlVariableCommand(name="x", value="-5").shell() == (
        "mysql -Be 'SET GLOBAL `x` = -5'"
    )
    assert MysqlVariableCommand(name="max_connections", present=False).shell() == (
        "mysql -Be 'RESET PERSIST `max_connections`'"
    )


def test_command_shell_elevated_forms():
    cmd = MysqlDatabaseCommand(database="shop")
    assert command_shell(cmd, sudo=True) == "sudo mysql -Be 'CREATE DATABASE `shop`'"
    assert command_shell(cmd, sudo=True, sudo_user="mysql") == (
        "sudo -u mysql mysql -Be 'CREATE DATABASE `shop`'"
    )
    assert command_shell(cmd, su=True) == (
        "su -c 'mysql -Be '\"'\"'CREATE DATABASE `shop`'\"'\"''"
    )


# --- MysqlDatabases seam and transport ----------------------------------------


DATABASES_OUTPUT = """\
CATALOG_NAME\tSCHEMA_NAME\tDEFAULT_CHARACTER_SET_NAME\tDEFAULT_COLLATION_NAME\tSQL_PATH
def\tinformation_schema\tutf8\tutf8_general_ci\tNULL
def\tmysql\tutf8mb4\tutf8mb4_general_ci\tNULL
def\tperformance_schema\tutf8\tutf8_general_ci\tNULL
def\tbaseline_stuff\tutf8\tutf8_general_ci\tNULL
"""

DATABASES_FACT = {
    "information_schema": {"character_set": "utf8", "collation_name": "utf8_general_ci"},
    "mysql": {"character_set": "utf8mb4", "collation_name": "utf8mb4_general_ci"},
    "performance_schema": {"character_set": "utf8", "collation_name": "utf8_general_ci"},
    "baseline_stuff": {"character_set": "utf8", "collation_name": "utf8_general_ci"},
}


async def test_mysql_databases_seam_copy_on_read():
    host = SimulatedHost(name="h", mysql_databases={"shop": dict(DATABASES_FACT["mysql"])})
    result = await MysqlDatabases.process(host)
    assert result == {"shop": DATABASES_FACT["mysql"]}
    result["shop"]["character_set"] = "latin1"
    assert host.mysql_databases["shop"]["character_set"] == "utf8mb4"


# --- elevated fallback (denied login-user reads) ------------------------------


ACCESS_DENIED_STDERR = (
    "ERROR 1045 (28000): Access denied for user 'supervisor'@'localhost' "
    "(using password: NO)"
)


async def test_mysql_databases_denied_read_rereads_elevated():
    # The auth_socket shape: the login user is denied (empty stdout), so
    # the fact re-reads elevated -- the FileContents fallback precedent --
    # and parses the sudo read instead of an empty server. The elevated
    # tier first asks the host which tool it has (issue #78), which is the
    # ``sudo -n true`` probe between the two reads.
    host = CannedShellHost(
        "",
        exit_status=1,
        stderr=ACCESS_DENIED_STDERR,
        elevated_stdout=DATABASES_OUTPUT,
    )
    assert await MysqlDatabases.process(host) == DATABASES_FACT
    assert host.shells == [
        "mysql -Be 'SELECT * FROM information_schema.SCHEMATA'",
        "sudo -n true",
        "sudo mysql -Be 'SELECT * FROM information_schema.SCHEMATA'",
    ]


async def test_mysql_user_grants_denied_guarded_read_rereads_elevated():
    # The || true guard masks the exit status but not the access-denied
    # stderr, so a guarded fact falls back too.
    host = CannedShellHost(
        "", stderr=ACCESS_DENIED_STDERR, elevated_stdout=GRANTS_OUTPUT
    )
    assert await MysqlUserGrants.process(host, "someuser") == GRANTS_FACT
    assert host.shells == [
        'mysql -Be \'SHOW GRANTS FOR "someuser"@"localhost"\' || true',
        "sudo -n true",
        'sudo mysql -Be \'SHOW GRANTS FOR "someuser"@"localhost"\' || true',
    ]


async def test_mysql_databases_missing_client_raises_without_elevation():
    # Exit 127 stays CommandNotFoundError: a missing mysql must never
    # parse as an empty fact, and elevating cannot install it.
    host = CannedShellHost("", exit_status=127, stderr="sh: mysql: not found")
    with pytest.raises(CommandNotFoundError):
        await MysqlDatabases.process(host)
    assert host.shells == ["mysql -Be 'SELECT * FROM information_schema.SCHEMATA'"]


async def test_mysql_denied_read_traces_login_probe_tolerated_not_missing_client():
    from reemote import trace_events

    events: list[object] = []
    host = CannedShellHost(
        "",
        exit_status=1,
        stderr=ACCESS_DENIED_STDERR,
        elevated_stdout=DATABASES_OUTPUT,
    )
    with trace_events(events.append):
        assert await MysqlDatabases.process(host) == DATABASES_FACT

    probes = [event for event in events if hasattr(event, "exit_status")]
    by_command = {event.command: event for event in probes}
    login = by_command["mysql -Be 'SELECT * FROM information_schema.SCHEMATA'"]
    elevated = by_command[
        "sudo mysql -Be 'SELECT * FROM information_schema.SCHEMATA'"
    ]
    assert login.tolerated is True
    assert elevated.tolerated is False

    denied_127 = CannedShellHost(
        "", exit_status=127, stderr="sh: mysql: not found"
    )
    events.clear()
    with trace_events(events.append), pytest.raises(CommandNotFoundError):
        await MysqlDatabases.process(denied_127)
    assert len(events) == 1 and events[0].tolerated is False


async def test_mysql_tables_statement_error_does_not_elevate():
    # A non-auth failure keeps the tolerant empty parse: the fallback is
    # for denied reads only, so a host without sudo is never asked.
    host = CannedShellHost(
        "", exit_status=1, stderr="ERROR 1049 (42000): Unknown database 'nope'"
    )
    assert await MysqlTables.process(host, "nope") == []
    assert host.shells == [MysqlTables.command("nope")]


async def test_database_noop_when_elevated_read_sees_existing_database():
    # The reported failure: the database already exists, the login-user
    # read is denied, and the blind fact planned a CREATE that died on
    # ERROR 1007. The elevated fallback sees it, so the operation no-ops.
    host = CannedShellHost(
        "",
        exit_status=1,
        stderr=ACCESS_DENIED_STDERR,
        elevated_stdout=DATABASES_OUTPUT,
    )
    ctx, commands = await materialize(
        host,
        mysql.database,
        database="baseline_stuff",
        charset="utf8",
        collate="utf8_general_ci",
    )
    assert not ctx.changed
    assert commands == []
    assert ctx.reason == "mysql database baseline_stuff already exists"


async def test_database_creates_when_elevated_read_lacks_database():
    # The fallback cuts both ways: a database the elevated read does not
    # see is still created, with the fact read riding sudo exactly once.
    host = CannedShellHost(
        "",
        exit_status=1,
        stderr=ACCESS_DENIED_STDERR,
        elevated_stdout=DATABASES_OUTPUT,
    )
    ctx, commands = await materialize(host, mysql.database, database="shop")
    assert ctx.changed
    assert [cmd.shell() for cmd in commands] == ["mysql -Be 'CREATE DATABASE `shop`'"]
    assert host.shells == [
        "mysql -Be 'SELECT * FROM information_schema.SCHEMATA'",
        "sudo -n true",
        "sudo mysql -Be 'SELECT * FROM information_schema.SCHEMATA'",
    ]


# --- MysqlUsers seam ----------------------------------------------------------


ROOT_PRIVILEGES = [
    "Alter", "Alter_routine", "Create", "Create_routine", "Create_tablespace",
    "Create_tmp_table", "Create_user", "Create_view", "Delete", "Drop",
    "Event", "Execute", "File", "Grant", "Index", "Insert", "Lock_tables",
    "Process", "References", "Reload", "Repl_client", "Repl_slave", "Select",
    "Show_db", "Show_view", "Shutdown", "Super", "Trigger", "Update",
]

USERS_FACT = {
    "root@localhost": {
        "Password": None,
        "ssl_type": None,
        "ssl_cipher": None,
        "x509_issuer": None,
        "x509_subject": None,
        "max_questions": 0,
        "max_updates": 0,
        "max_connections": 0,
        "max_user_connections": 0,
        "plugin": "unix_socket",
        "authentication_string": None,
        "password_expired": False,
        "is_role": False,
        "default_role": None,
        "max_statement_time": "0.000000",
        "privileges": ROOT_PRIVILEGES,
    },
    "baseline@localhost": {
        "Password": "*DAABDB4081CCE333168409A6DB119E18D8EAA073",
        "ssl_type": None,
        "ssl_cipher": None,
        "x509_issuer": None,
        "x509_subject": None,
        "max_questions": 0,
        "max_updates": 0,
        "max_connections": 0,
        "max_user_connections": 0,
        "plugin": None,
        "authentication_string": None,
        "password_expired": False,
        "is_role": False,
        "default_role": None,
        "max_statement_time": "0.000000",
        "privileges": [],
    },
}


async def test_mysql_users_seam_copy_on_read():
    entry = dict(USERS_FACT["root@localhost"])
    host = SimulatedHost(name="h", mysql_users={"root@localhost": entry})
    result = await MysqlUsers.process(host)
    assert result == {"root@localhost": USERS_FACT["root@localhost"]}
    result["root@localhost"]["privileges"].append("Extra")
    assert host.mysql_users["root@localhost"]["privileges"] == ROOT_PRIVILEGES


# --- MysqlUserGrants seam -----------------------------------------------------


GRANTS_OUTPUT = """\
GRANT USAGE ON *.* TO `someuser`@`localhost` IDENTIFIED BY PASSWORD '*THISISSECRET'
GRANT ALL PRIVILEGES ON `some_database`.* TO `someuser`@`localhost` WITH GRANT OPTION
"""

GRANTS_FACT = {
    "*.*": ["USAGE"],
    "`some_database`.*": ["ALL PRIVILEGES", "GRANT OPTION"],
}


async def test_mysql_user_grants_seam_copy_on_read():
    host = SimulatedHost(
        name="h",
        mysql_user_grants={"someuser@localhost": {"*.*": ["USAGE"]}},
    )
    result = await MysqlUserGrants.process(host, "someuser")
    assert result == {"*.*": ["USAGE"]}
    result["*.*"].append("SELECT")
    assert host.mysql_user_grants["someuser@localhost"]["*.*"] == ["USAGE"]
    assert await MysqlUserGrants.process(host, "other") == {}


# --- MysqlBinaryLogs seam -----------------------------------------------------


async def test_mysql_binary_logs_seam_copy_on_read():
    entry = {"name": "binlog.000001", "size": 157, "encrypted": True}
    host = SimulatedHost(name="h", mysql_binary_logs=[entry])
    result = await MysqlBinaryLogs.process(host)
    assert result == [entry]
    result[0]["size"] = 1
    assert host.mysql_binary_logs[0]["size"] == 157


# --- MysqlColumns seam --------------------------------------------------------


COLUMNS_FACT = [
    {
        "name": "id",
        "type": "int unsigned",
        "nullable": False,
        "default": None,
        "key": "PRI",
        "extra": "auto_increment",
        "comment": "",
        "position": 1,
    },
    {
        "name": "email",
        "type": "varchar(255)",
        "nullable": True,
        "default": None,
        "key": "UNI",
        "extra": "",
        "comment": "The email",
        "position": 2,
    },
]


async def test_mysql_columns_seam_copy_on_read():
    host = SimulatedHost(name="h", mysql_columns={"shop.t": [dict(COLUMNS_FACT[0])]})
    result = await MysqlColumns.process(host, "shop", "t")
    assert result == [COLUMNS_FACT[0]]
    result[0]["name"] = "changed"
    assert host.mysql_columns["shop.t"][0]["name"] == "id"
    # An unknown database/table reads as [].
    assert await MysqlColumns.process(host, "shop", "u") == []


# --- MysqlConnections seam ----------------------------------------------------


async def test_mysql_connections_seam_copy_on_read():
    entry = {
        "id": 7, "user": "app", "host": "localhost:51234", "database": "shop",
        "command": "Query", "time": 12, "state": "Sending data",
    }
    host = SimulatedHost(name="h", mysql_connections=[entry])
    result = await MysqlConnections.process(host)
    assert result == [entry]
    result[0]["time"] = 0
    assert host.mysql_connections[0]["time"] == 12


# --- MysqlEngines seam --------------------------------------------------------


async def test_mysql_engines_seam_copy_on_read():
    entry = {
        "name": "InnoDB", "support": "DEFAULT", "comment": "",
        "transactions": True, "xa": True, "savepoints": True,
    }
    host = SimulatedHost(name="h", mysql_engines=[entry])
    result = await MysqlEngines.process(host)
    assert result == [entry]
    result[0]["support"] = "NO"
    assert host.mysql_engines[0]["support"] == "DEFAULT"


# --- MysqlIndexes seam --------------------------------------------------------


INDEXES_FACT = [
    {"name": "PRIMARY", "table": "t", "columns": ["id"], "unique": True, "index_type": "BTREE"},
    {"name": "idx_ab", "table": "t", "columns": ["a", "b"], "unique": False, "index_type": "BTREE"},
    {"name": "ft", "table": "u", "columns": ["body"], "unique": False, "index_type": "FULLTEXT"},
]


async def test_mysql_indexes_seam_copy_on_read_and_narrowing():
    host = SimulatedHost(name="h", mysql_indexes={"shop": [dict(e) for e in INDEXES_FACT]})
    result = await MysqlIndexes.process(host, "shop")
    assert result == INDEXES_FACT
    result[1]["columns"].append("c")
    assert host.mysql_indexes["shop"][1]["columns"] == ["a", "b"]
    # The table argument narrows the seam exactly as the WHERE clause.
    assert await MysqlIndexes.process(host, "shop", "u") == [INDEXES_FACT[2]]
    assert await MysqlIndexes.process(host, "other") == []


# --- MysqlPlugins seam --------------------------------------------------------


async def test_mysql_plugins_seam_copy_on_read():
    entry = {
        "name": "InnoDB", "status": "ACTIVE", "type": "STORAGE ENGINE",
        "library": None, "license": "GPL",
    }
    host = SimulatedHost(name="h", mysql_plugins=[entry])
    result = await MysqlPlugins.process(host)
    assert result == [entry]
    result[0]["status"] = "DISABLED"
    assert host.mysql_plugins[0]["status"] == "ACTIVE"


# --- MysqlReplication seam ----------------------------------------------------


REPLICATION_FACT = [
    {
        "channel": "",
        "source_host": "192.168.0.10",
        "source_port": 3306,
        "source_user": "repl",
        "io_running": "Yes",
        "sql_running": "Yes",
        "seconds_behind_source": 0,
        "last_error": "",
    },
    {
        "channel": "ch1",
        "source_host": "192.168.0.11",
        "source_port": 3307,
        "source_user": "repl",
        "io_running": "Connecting",
        "sql_running": "No",
        "seconds_behind_source": None,
        "last_error": "Error text",
    },
]


async def test_mysql_replication_seam_copy_on_read():
    host = SimulatedHost(name="h", mysql_replication=[dict(REPLICATION_FACT[0])])
    result = await MysqlReplication.process(host)
    assert result == [REPLICATION_FACT[0]]
    result[0]["io_running"] = "No"
    assert host.mysql_replication[0]["io_running"] == "Yes"


# --- MysqlStatus / MysqlVariables seam ----------------------------------------


async def test_mysql_status_and_variables_seam_copy_on_read():
    host = SimulatedHost(
        name="h",
        mysql_status={"Uptime": "12345"},
        mysql_variables={"max_connections": "151"},
    )
    status = await MysqlStatus.process(host)
    variables = await MysqlVariables.process(host)
    status["Uptime"] = "0"
    variables["max_connections"] = "500"
    assert host.mysql_status == {"Uptime": "12345"}
    assert host.mysql_variables == {"max_connections": "151"}


# --- MysqlTables seam ---------------------------------------------------------


TABLES_FACT = [
    {
        "name": "t",
        "engine": "InnoDB",
        "rows": 100,
        "data_length": 16384,
        "index_length": 8192,
        "collation": "utf8mb4_0900_ai_ci",
        "comment": "",
    },
    {
        "name": "v",
        "engine": None,
        "rows": 0,
        "data_length": 0,
        "index_length": 0,
        "collation": None,
        "comment": "VIEW",
    },
]


async def test_mysql_tables_seam_copy_on_read():
    host = SimulatedHost(name="h", mysql_tables={"shop": [dict(TABLES_FACT[0])]})
    result = await MysqlTables.process(host, "shop")
    assert result == [TABLES_FACT[0]]
    result[0]["rows"] = 0
    assert host.mysql_tables["shop"][0]["rows"] == 100
    assert await MysqlTables.process(host, "other") == []# --- operations: shared seam entries -----------------------------------------


# A database entry at the simulation's create defaults, so a seeded
# database reads as "no diffs" for a default request.
DB_ENTRY = {"character_set": "utf8mb4", "collation_name": "utf8mb4_0900_ai_ci"}

# An account entry at the simulation's create defaults (the mysql.user
# columns the user operation's drift check uses).
USER_ENTRY = {
    "privileges": [],
    "plugin": "caching_sha2_password",
    "authentication_string": None,
    "ssl_type": None,
    "ssl_cipher": None,
    "x509_issuer": None,
    "x509_subject": None,
    "max_user_connections": 0,
    "max_questions": 0,
    "max_updates": 0,
    "max_connections": 0,
    "password_expired": False,
    "is_role": False,
    "account_locked": False,
}

INDEX_ENTRY = {
    "name": "idx", "table": "t", "columns": ["a", "b"],
    "unique": False, "index_type": "BTREE",
}


REPLICA_STOPPED = {
    **REPLICATION_FACT[0],
    "io_running": "No",
    "sql_running": "No",
    "seconds_behind_source": None,
}


# --- mysql.variable op() meta-parameter ---------------------------------------


async def test_variable_op_request_keeps_name_a_meta_parameter():
    # The option is ``variable``, not ``name``: op() consumes ``name`` as
    # the plan label and never forwards it, so an op()-built request must
    # still reach the operation's required ``variable`` parameter.
    host = SimulatedHost(name="h", mysql_variables={"max_connections": "151"})
    request = op(
        mysql.variable,
        name="Ensure max_connections is 300",
        variable="max_connections",
        value=300,
        persist=True,
        sudo=True,
    )
    assert request.name == "Ensure max_connections is 300"
    assert "name" not in request.kwargs
    ctx, commands = await materialize(host, request.func, **request.kwargs)
    assert ctx.changed
    assert commands == [
        MysqlVariableCommand(name="max_connections", value="300", persist=True)
    ]


# --- standalone operation request handling ------------------------------------


async def test_operations_absorb_extra_global_arguments():
    # **kwargs absorbs the baseline's global arguments (op() already strips
    # name/sudo/su); a dropped credential never reaches the shell.
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, mysql.sql, sql="SELECT 1", mysql_password="secret", unknown_global=True
    )
    assert ctx.changed
    assert commands[0].shell() == "mysql -Be 'SELECT 1'"
    assert "secret" not in commands[0].shell()


# --- SimulatedHost seam mutations (send_command) ------------------------------


async def test_seam_database_create_alter_drop_cascades():
    host = SimulatedHost(
        name="h",
        mysql_user_grants={
            "app@localhost": {"`shop`.*": ["SELECT"], "*.*": ["USAGE"]}
        },
    )
    await send_command(host, MysqlDatabaseCommand(database="shop"))
    assert host.mysql_databases == {"shop": DB_ENTRY}
    await send_command(
        host, MysqlDatabaseCommand(database="shop", alter=True, collate="utf8mb4_bin")
    )
    assert host.mysql_databases["shop"] == {
        "character_set": "utf8mb4", "collation_name": "utf8mb4_bin"
    }
    # DROP DATABASE destroys what the server destroys: the database's
    # tables, indexes, columns and every grant target scoped to it.
    host.mysql_tables["shop"] = [dict(TABLES_FACT[0])]
    host.mysql_indexes["shop"] = [dict(INDEX_ENTRY)]
    host.mysql_columns["shop.t"] = [dict(COLUMNS_FACT[0])]
    await send_command(host, MysqlDatabaseCommand(database="shop", present=False))
    assert host.mysql_databases == {}
    assert "shop" not in host.mysql_tables
    assert "shop" not in host.mysql_indexes
    assert "shop.t" not in host.mysql_columns
    assert host.mysql_user_grants["app@localhost"] == {"*.*": ["USAGE"]}


async def test_seam_user_create_alter_drop():
    host = SimulatedHost(name="h")
    await send_command(
        host,
        MysqlUserCommand(user="app", auth_plugin="auth_socket", require="SSL", max_connections=5),
    )
    entry = host.mysql_users["app@localhost"]
    assert entry["plugin"] == "auth_socket"
    assert entry["ssl_type"] == "ANY"
    assert entry["max_user_connections"] == 5
    assert entry["is_role"] is False
    await send_command(host, MysqlUserCommand(user="app", alter=True, require="X509"))
    assert host.mysql_users["app@localhost"]["ssl_type"] == "X509"
    # DROP USER pops the account and its grants.
    host.mysql_user_grants["app@localhost"] = {"*.*": ["SELECT"]}
    await send_command(host, MysqlUserCommand(user="app", present=False))
    assert "app@localhost" not in host.mysql_users
    assert "app@localhost" not in host.mysql_user_grants


async def test_seam_privileges_grant_revoke_normalization():
    host = SimulatedHost(
        name="h", mysql_user_grants={"app@localhost": {"*.*": ["USAGE"]}}
    )
    await send_command(
        host,
        MysqlPrivilegesCommand(
            action="GRANT", privileges=("SELECT",), database="*", table="*",
            user="app", user_hostname="localhost",
        ),
    )
    # Granting real privileges overrides USAGE, exactly as the server does.
    assert host.mysql_user_grants["app@localhost"]["*.*"] == ["SELECT"]
    await send_command(
        host,
        MysqlPrivilegesCommand(
            action="GRANT", privileges=("ALL PRIVILEGES",), database="*", table="*",
            user="app", user_hostname="localhost", with_statement="GRANT OPTION",
        ),
    )
    assert host.mysql_user_grants["app@localhost"]["*.*"] == [
        "ALL PRIVILEGES", "GRANT OPTION", "SELECT"
    ]
    # REVOKE ALL PRIVILEGES keeps GRANT OPTION (and role memberships).
    await send_command(
        host,
        MysqlPrivilegesCommand(
            action="REVOKE", privileges=("ALL PRIVILEGES",), database="*", table="*",
            user="app", user_hostname="localhost",
        ),
    )
    assert host.mysql_user_grants["app@localhost"]["*.*"] == ["GRANT OPTION"]
    await send_command(
        host,
        MysqlPrivilegesCommand(
            action="REVOKE", privileges=("GRANT OPTION",), database="*", table="*",
            user="app", user_hostname="localhost",
        ),
    )
    # An empty target is popped, not stored as [].
    assert host.mysql_user_grants["app@localhost"] == {}


async def test_seam_role_membership_round_trip():
    host = SimulatedHost(name="h", mysql_users={"app@localhost": dict(USER_ENTRY)})
    await send_command(host, MysqlRoleCommand(role="ro"))
    role = host.mysql_users["ro@%"]
    assert role["is_role"] is True
    assert role["account_locked"] is True
    assert role["password_expired"] is True
    await send_command(host, MysqlRoleCommand(role="ro", member="app"))
    assert host.mysql_user_grants["app@localhost"]["`ro`@`%`"] == ["ROLE"]
    # The operation's idempotence check reads the same key back.
    ctx, commands = await materialize(
        host, mysql.role, role="ro", members=["app@localhost"]
    )
    assert not ctx.changed
    assert commands == []
    # DROP ROLE revokes every membership server-side.
    await send_command(host, MysqlRoleCommand(role="ro", present=False))
    assert "ro@%" not in host.mysql_users
    assert "`ro`@`%`" not in host.mysql_user_grants["app@localhost"]


async def test_seam_table_create_drop_cascades():
    host = SimulatedHost(name="h")
    await send_command(
        host,
        MysqlTableCommand(database="shop", table="t", columns=("id INT",), comment="items"),
    )
    assert host.mysql_tables["shop"] == [
        {
            "name": "t", "engine": "InnoDB", "rows": 0, "data_length": 0,
            "index_length": 0, "collation": "utf8mb4_0900_ai_ci", "comment": "items",
        }
    ]
    # The column definitions are free SQL text the simulation does not
    # parse, so mysql_columns is NOT seeded by a create.
    assert "shop.t" not in host.mysql_columns
    host.mysql_indexes["shop"] = [dict(INDEX_ENTRY)]
    host.mysql_columns["shop.t"] = [dict(COLUMNS_FACT[0])]
    await send_command(host, MysqlTableCommand(database="shop", table="t", present=False))
    assert host.mysql_tables["shop"] == []
    assert host.mysql_indexes["shop"] == []
    assert "shop.t" not in host.mysql_columns


async def test_seam_index_create_drop():
    host = SimulatedHost(name="h")
    await send_command(
        host,
        MysqlIndexCommand(database="shop", table="t", index="idx", columns=("a", "b")),
    )
    assert host.mysql_indexes["shop"] == [INDEX_ENTRY]
    await send_command(
        host, MysqlIndexCommand(database="shop", table="t", index="idx", present=False)
    )
    assert host.mysql_indexes["shop"] == []


async def test_seam_variable_set_and_reset():
    host = SimulatedHost(name="h", mysql_variables={"max_connections": "151"})
    await send_command(host, MysqlVariableCommand(name="max_connections", value="500"))
    assert host.mysql_variables["max_connections"] == "500"
    # RESET PERSIST leaves the runtime value untouched (it keeps until
    # restart either way; the persisted-override set is not modelled).
    await send_command(host, MysqlVariableCommand(name="max_connections", present=False))
    assert host.mysql_variables["max_connections"] == "500"


async def test_seam_plugin_install_uninstall():
    host = SimulatedHost(name="h")
    await send_command(
        host, MysqlPluginCommand(plugin="validate_password", soname="validate_password.so")
    )
    assert host.mysql_plugins == [
        {
            "name": "validate_password", "status": "ACTIVE", "type": "",
            "library": "validate_password.so", "license": "GPL",
        }
    ]
    await send_command(host, MysqlPluginCommand(plugin="validate_password", present=False))
    assert host.mysql_plugins == []


async def test_seam_replica_start_stop_reset():
    errored = {**REPLICA_STOPPED, "last_error": "Error text"}
    host = SimulatedHost(name="h", mysql_replication=[dict(errored)])
    await send_command(host, MysqlReplicaCommand(running=True))
    entry = host.mysql_replication[0]
    assert entry["io_running"] == "Yes"
    assert entry["sql_running"] == "Yes"
    assert entry["last_error"] == ""
    assert entry["seconds_behind_source"] == 0
    await send_command(host, MysqlReplicaCommand(running=False))
    assert host.mysql_replication[0]["io_running"] == "No"
    assert host.mysql_replication[0]["seconds_behind_source"] is None
    await send_command(host, MysqlReplicaCommand(reset=True))
    assert host.mysql_replication == []


async def test_seam_kill_connection_and_query():
    conn = {
        "id": 7, "user": "app", "host": "localhost:51234", "database": "shop",
        "command": "Query", "time": 12, "state": "Sending data",
    }
    host = SimulatedHost(name="h", mysql_connections=[dict(conn)])
    await send_command(host, MysqlKillCommand(process_id=7, query_only=True))
    # KILL QUERY keeps the connection, idling.
    assert host.mysql_connections == [
        {**conn, "command": "Sleep", "time": 0, "state": None}
    ]
    await send_command(host, MysqlKillCommand(process_id=7))
    assert host.mysql_connections == []


async def test_seam_dump_marker_and_stateless_pass_arms():
    host = SimulatedHost(name="h")
    await send_command(host, MysqlDumpCommand(dest="/tmp/shop.sql", mysql_database="shop"))
    assert host.remote_files["/tmp/shop.sql"] == b"-- simulated mysqldump of shop\n"
    await send_command(host, MysqlDumpCommand(dest="/tmp/all.sql"))
    assert host.remote_files["/tmp/all.sql"] == (
        b"-- simulated mysqldump of an unspecified database\n"
    )
    # load/sql/optimize execute no modelled SQL: they pass without a
    # state change (and an unknown descriptor stays a hard TypeError).
    await send_command(host, MysqlLoadCommand(src="/tmp/shop.sql", mysql_database="shop"))
    await send_command(host, MysqlSqlCommand(sql="FLUSH PRIVILEGES"))
    await send_command(host, MysqlOptimizeCommand(database="shop", tables=("t",)))
    assert host.mysql_databases == {}


# --- end to end (run / run_prepare + run_apply) -------------------------------


async def test_mysql_database_end_to_end_create_then_noop():
    # Through run(): the first apply creates the database into the
    # simulated state (elevated -- mysql runs as root via socket auth);
    # a second run reads it back and is a no-op.
    def deploy(host):
        yield op(mysql.database, name="Create the shop database", database="shop", sudo=True)

    host = SimulatedHost(name="h")

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's create

    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deploy, host_factory=factory
    )
    assert plans["h"][0].changed
    (entry,) = report.log
    assert entry.changed
    assert "shop" in host.mysql_databases
    assert "$ sudo mysql -Be 'CREATE DATABASE `shop`'" in format_log(report, show_commands=True)

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == "mysql database shop already exists"


async def test_mysql_dry_run_sends_nothing():
    def deploy(host):
        yield op(mysql.database, name="Create the shop database", database="shop")

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        deploy,
        dry=True,
        host_factory=lambda entry: host,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].commands == (MysqlDatabaseCommand(database="shop"),)
    assert host.mysql_databases == {}
    assert "changed" in format_plan(plans)


async def test_mysql_create_then_noop_in_one_deploy():
    # The prepare plan (which never sends) shows both identical creates
    # as changes; the apply phase's fresh per-step fact cache sees the
    # first create, so the second is a no-op in the log.
    def deploy(host):
        yield op(mysql.database, name="create", database="shop")
        yield op(mysql.database, name="re-create", database="shop")

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed  # prepare never sends, so still absent
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == "mysql database shop already exists"
    assert host.mysql_databases == {"shop": DB_ENTRY}


async def test_mysql_determinism_violation_is_a_hard_error():
    # Branching the deploy on a mutable seam field diverges between the
    # prepare and apply request sequences -> DeterminismError.
    def nondeterministic_deploy(host):
        yield op(mysql.database, name="Create shop", database="shop")
        if "shop" in host.mysql_databases:  # mutable-fact branch: forbidden
            yield op(
                mysql.table, name="t", database="shop", table="t", columns=("id INT",)
            )
        else:
            yield op(mysql.sql, name="noop", sql="SELECT 1")

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], nondeterministic_deploy)
    with pytest.raises(DeterminismError, match="diverges"):
        await run_apply(runtimes, plans=plans)


async def test_mysql_provisioning_pipeline_in_lockstep():
    # user -> database (with the privileges bundle) -> table -> index,
    # each step's apply seeing the previous step's mutation through the
    # fresh fact cache: every step reports a change.
    def deploy(host):
        yield op(
            mysql.user, name="Create the app user", user="app",
            auth_plugin="auth_socket", sudo=True,
        )
        yield op(
            mysql.database, name="Create the shop database", database="shop",
            user="app", user_privileges=("SELECT", "INSERT"), sudo=True,
        )
        yield op(
            mysql.table, name="Create the items table", database="shop", table="t",
            columns=("id INT PRIMARY KEY", "name VARCHAR(50)"), sudo=True,
        )
        yield op(
            mysql.index, name="Index the name column", database="shop", table="t",
            index="idx_name", columns=("name",), sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], deploy)
    assert [p.changed for p in plans["h"]] == [True, True, True, True]
    report = await run_apply(runtimes, plans=plans)
    assert [entry.changed for entry in report.log] == [True, True, True, True]
    assert host.mysql_users["app@localhost"]["plugin"] == "auth_socket"
    assert host.mysql_databases["shop"] == DB_ENTRY
    assert host.mysql_user_grants["app@localhost"]["`shop`.*"] == ["INSERT", "SELECT"]
    assert host.mysql_tables["shop"][0]["name"] == "t"
    assert host.mysql_indexes["shop"][0]["name"] == "idx_name"


async def test_gather_fact_fans_out_across_hosts():
    hosts = [
        SimulatedHost(name="web1", mysql_variables={"max_connections": "151"}),
        SimulatedHost(name="web2", mysql_variables={"max_connections": "300"}),
    ]
    result = await gather_fact(hosts, MysqlVariables)
    assert set(result) == {"web1", "web2"}
    assert result["web1"] == {"max_connections": "151"}
    assert result["web2"] == {"max_connections": "300"}


# --- exports ------------------------------------------------------------------


MYSQL_EXPORTS = (
    "MysqlBinaryLog", "MysqlBinaryLogs", "MysqlColumn", "MysqlColumns",
    "MysqlConnection", "MysqlConnections", "MysqlDatabase", "MysqlDatabaseCommand",
    "MysqlDatabases", "MysqlDumpCommand", "MysqlEngine", "MysqlEngines",
    "MysqlIndex", "MysqlIndexCommand", "MysqlIndexes", "MysqlKillCommand",
    "MysqlLoadCommand", "MysqlOptimizeCommand", "MysqlPlugin", "MysqlPluginCommand",
    "MysqlPlugins", "MysqlPrivilegesCommand", "MysqlReplicaCommand",
    "MysqlReplicaStatus", "MysqlReplication", "MysqlRoleCommand", "MysqlSqlCommand",
    "MysqlStatus", "MysqlTable", "MysqlTableCommand", "MysqlTables", "MysqlUser",
    "MysqlUserCommand", "MysqlUserGrants", "MysqlUsers", "MysqlVariableCommand",
    "MysqlVariables",
)


def test_mysql_top_level_exports():
    # Facts, entry TypedDicts and descriptors re-export at the top level
    # (13 + 10 + 14 = 37 names); operations are reached through the
    # mysql namespace only.
    assert len(MYSQL_EXPORTS) == 37
    for name in MYSQL_EXPORTS:
        assert name in reemote.__all__
        assert getattr(reemote, name) is getattr(mysql, name)
    assert "mysql" in reemote.__all__
    for op_name in (
        "database", "dump", "index", "kill", "load", "optimize", "plugin",
        "privileges", "replica", "role", "sql", "table", "user", "variable",
    ):
        assert callable(getattr(mysql, op_name))