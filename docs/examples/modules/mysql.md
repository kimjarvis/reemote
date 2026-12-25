# Module examples: mysql

Scripts under `examples/modules/mysql/` — one per fact or operation of
the [`mysql`](../../modules/mysql.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

Every operation script's requests ride under `sudo`, so the `mysql`
client connects as `root` through unix-socket authentication — no
password travels through operation arguments, plans or logs (the baseline's
`mysql_password` option is deliberately dropped namespace-wide, and
`mysql.user`'s `password` parameter is replaced by the comparable
`auth_plugin`). The read-only fact scripts gather as the login user
first; a read the server denies is re-read elevated, with the host's own
escalation tool (the `FileContents` fallback precedent), so the login OS user
needs no MySQL account of its own. Alternatively keep credentials in a host-side
`~/.my.cnf` (or pass `mysql_defaults_file` / `mysql_user` / `mysql_host`
to `gather_fact` for a TCP login backed by an option file).

The nine plain read-only fact-gathering examples (`mysql_mysql_databases.py`
reading `MysqlDatabases`, `mysql_mysql_users.py` reading `MysqlUsers`,
`mysql_mysql_binary_logs.py` reading `MysqlBinaryLogs`,
`mysql_mysql_connections.py` reading `MysqlConnections`,
`mysql_mysql_engines.py` reading `MysqlEngines`,
`mysql_mysql_plugins.py` reading `MysqlPlugins`,
`mysql_mysql_replication.py` reading `MysqlReplication`,
`mysql_mysql_status.py` reading `MysqlStatus`, and
`mysql_mysql_variables.py` reading `MysqlVariables`, each over
`gather_fact`) are not rendered here — they read a single fact, and the
facts themselves are documented on the
[`mysql` module page](../../modules/mysql.md). The four fixture-reading
facts (`mysql_mysql_columns.py` reading `MysqlColumns`,
`mysql_mysql_indexes.py` reading `MysqlIndexes`, `mysql_mysql_tables.py`
reading `MysqlTables` and `mysql_mysql_user_grants.py` reading
`MysqlUserGrants`) are not rendered here either; each bootstraps the
`shop` database and its `orders` table (or the `shop_app`@`localhost`
account, for `mysql_mysql_user_grants.py`) with a bootstrap deploy before
its gather and drops them again in a `finally` cleanup deploy.

The provisioning helper (`provision_mysql.py`) is not rendered here — it is
the standalone prerequisite and teardown program, not a per-fact
demonstration. It is run separately from the examples with a required
inventory file (`--inventory`, `-i`, help "inventory file", no default) and
a boolean desired state (`--present`, `-p`): `--present True` (also
`-p=True`) provisions the MySQL server on the supported families, and
`--present False` (also `-p=False`) uninstalls it and restores the hosts.
The scripts below assume the server is already present on their hosts and
do not provision it themselves; they only import utility functions such as
`inventory_parser()` and `SUPPORTED_FAMILIES` from the helper.

When provisioning, the helper installs the distribution's server packages
and brings the service up, idempotently: on Ubuntu the `mysql-server` and
`mysql-client` debs with `mysql.service` enabled and running; on RedHat
`mysql-server` on EL9 or `mysql8.4-server` on EL10 (with its client) and
`mysqld.service` enabled and running. On both families it loads the
`auth_socket` plugin where the server does not already have it. The demo
Ubuntu host no longer runs the MySQL snap its earlier baseline assumed, so
Ubuntu is provisioned through `apt` like RedHat through `dnf`; a still-live
snap's socket and port collide with the deb's daemon and has to be removed
first. When deprovisioning (`--present False`), the helper stops and
disables the service, removes the installed packages, and leaves unrelated
host state alone. It reverses only the supporting software, not changes
made by the examples.

Every script reads the inventory file named by the required
`-i`/`--inventory` argument (e.g. `inventory.json`), validated up front
with `validate_inventory`. The supported families are `"Ubuntu"` and
`"RedHat"` (`SUPPORTED_FAMILIES`); `is_mysql_host` guards every operation
request and filters the host list before each `gather_fact` fan-out, so
hosts on any other family are named on a
`== Skipped (when guard is_mysql_host): ... ==` line or rendered as a
skipped step in the plan and never contacted — the `"Alpine"` hosts in
particular have no part in this story. Every operation request carries
`sudo=True`, so the `mysql` client connects as `root` through the unix
socket's `auth_socket` authentication, and the demo CentOS Stream 9 hosts'
sudo runs in the `unconfined_t` domain, so the socket carries these
examples live on the RedHat hosts too. Fact reads ride the login user
first and are re-read elevated with `sudo` when the server denies them
(the `FileContents` fallback precedent), so the login OS user needs no
MySQL account of its own. No password travels through operation
arguments, plans or logs (the baseline's `mysql_password` option is
deliberately dropped namespace-wide, and `mysql.user`'s `password`
parameter is replaced by the comparable `auth_plugin`).

Pass `--check` to any operation script for a read-only preview: scripts
with prerequisite setup probe that bootstrap with a dry plan, report any
host missing it and skip the guarded plan, while the others print the
dry-run plan directly. The apply run and the cleanup pass are skipped in
that mode. After the apply run (including a failed apply), each operation
script runs a `cleanup` deploy in a `finally` that undoes its own
artifacts with `present=False` operations or a cleanup SQL statement such
as `DROP TABLE IF EXISTS`, leaving only the provisioned server behind. A
cleanup failure is printed on its own and never replaces an apply
failure, but exits non-zero after a successful apply. The nine plain fact
examples are read-only and leave no host artifacts, so they need no
cleanup pass; the four fixture-reading facts described above bootstrap
before the gather and clean up in a `finally`.

The scripts are compile-checked and exercised offline by
`tests/core/test_examples.py`. To aim them at your own machines, pass your own
file to `--inventory` (for example `--inventory inventory.json`) naming
hosts whose family is `"Ubuntu"` or `"RedHat"`; run `provision_mysql.py
--inventory inventory.json --present True` first to install and start the
server.

## Managing a database

The database operation: `mysql.database` mirrors the baseline's
`mysql.database` and extends it beyond creation. It reads
[`MysqlDatabases`][reemote.modules.mysql.mysql.MysqlDatabases]
to decide: an absent database yields one `CREATE DATABASE` carrying
`charset` and `collate`; an existing one whose character set or collation
differs is reconciled through `ALTER DATABASE` (the baseline applies them only
at CREATE time and never alters). The `user`/`user_privileges` grant
delegation is the baseline's, sharing the `mysql.privileges` core.
`present=False` drops the database. The script yields the same create
request twice — the second is a guaranteed no-op in the apply phase,
because the first create is visible to it through the fresh per-step fact
cache (in the prepare phase, where nothing is sent, both plan as changes).
Its `cleanup` pass drops `shop` with `present=False`.

::: mysql_database
    options:
      members: []

## Managing a user

The user operation: `mysql.user` mirrors the baseline's `mysql.user`, minus
the credential: `password` (`IDENTIFIED BY`, creation-only because the
hash cannot be compared) is deliberately dropped and replaced by
`auth_plugin` (`IDENTIFIED WITH`, e.g. `auth_socket`), which IS comparable
against [`MysqlUsers`][reemote.modules.mysql.mysql.MysqlUsers]' plugin
column and so also alters on drift. It reads the same fact to decide
existence, reconciles the REQUIRE SSL/X509 options and the `max_*`
resource limits through `ALTER USER` only where they differ, and
delegates the global `privileges` bundle to the `mysql.privileges` core.
`present=False` drops the account. The script yields the same create
request twice — the second is a guaranteed no-op in the apply phase,
because the first create is visible to it through the fresh per-step fact
cache (in the prepare phase, where nothing is sent, both plan as changes).
Its `cleanup` pass drops the `shop_app`@`localhost` account with
`present=False`.

::: mysql_user
    options:
      members: []

## Granting or revoking privileges

The privileges operation: `mysql.privileges` mirrors the baseline's
`mysql.privileges`, diffing the desired set against
[`MysqlUserGrants`][reemote.modules.mysql.mysql.MysqlUserGrants] for the
exact `database.table` target: only missing privileges are granted, only
extra ones revoked (sorted, so both phases render identically), `USAGE`
is never revoked when something is granted, and `with_grant_option=True`
uses the two-step ALL + `WITH GRANT OPTION` forms the baseline special-cases.
The account must already exist — the script's `bootstrap` pass ensures the
`shop` database and the `shop_app`@`localhost` account; the guarded
deploy then yields the same grant request twice — the second is a
guaranteed no-op in the apply phase, because the first grant is visible
to it through the fresh per-step fact cache (in the prepare phase, where
nothing is sent, both plan as changes). Its `cleanup` pass revokes the
grants (`privileges=()`), drops the `shop_app`@`localhost` account and
drops `shop`, all with `present=False`.

::: mysql_privileges
    options:
      members: []

## Executing arbitrary SQL

The SQL operation: `mysql.sql` mirrors the baseline's `mysql.sql`, executing a
statement through `mysql -Be`. It is stateless — the statement always
runs, in both the plan's apply phase and every subsequent run — so it is
the escape hatch for anything the typed operations do not cover; prefer
a fact-comparing operation when one exists, and a statement that is
naturally idempotent (`CREATE ... IF NOT EXISTS`) when it does not. The
SQL text appears verbatim in the plan and log, so never embed credentials
in it. The script yields the same idempotent statement twice. Its
`bootstrap` pass ensures the `shop` database exists and its `cleanup`
pass drops the `healthcheck` table and then `shop` with `present=False`.

::: mysql_sql
    options:
      members: []

## Dumping a database

The dump operation: `mysql.dump` mirrors the baseline's `mysql.dump`, writing
a `mysqldump` of a database to a file on the TARGET host (`dest`). It is
stateless — the dump always runs, overwriting the destination — and, as
in the baseline, `database=None` renders a bare `mysqldump` (no
`--all-databases` is injected). The operation creates the destination's
parent directory and runs the redirect inside root's elevated shell, so
`dest` is written as root wherever it points. The script yields one dump
request writing under `/var/backups`. Its `bootstrap` pass ensures the
`shop` database exists and its `cleanup` pass removes
`/var/backups/shop.sql` with `files.file(present=False)` and then drops
`shop` with `present=False`.

::: mysql_dump
    options:
      members: []

## Loading a SQL file

The load operation: `mysql.load` mirrors the baseline's `mysql.load`, feeding
a SQL file through `mysql`. It is stateless — the file always executes —
and `src` is a path on the TARGET host: spool controller-side bytes there
with `files.put` first. The script pairs a dump with a load of its own
output so the round-trip is self-contained. Its `bootstrap` pass ensures
the `shop` database exists and its `cleanup` pass removes
`/var/backups/shop.sql` with `files.file(present=False)` and then drops
`shop` with `present=False`.

::: mysql_load
    options:
      members: []

## Managing a table

The table operation: `mysql.table` is a reemote-original operation
creating or dropping a table. It reads
[`MysqlTables`][reemote.modules.mysql.mysql.MysqlTables] and is
idempotent on EXISTENCE only: an absent table yields `CREATE TABLE` with
the verbatim `columns` definitions plus `engine`, `charset`, `collate`
and `comment`; an existing one is left alone — its structure is never
diffed (column definitions are free SQL text; inferring ALTERs would be
a schema migration engine), `MysqlColumns`/`MysqlIndexes` provide the
visibility and `mysql.sql` the migration escape hatch. `present=False`
drops it. The script yields the same create request twice — the second
is a guaranteed no-op in the apply phase, because the first create is
visible to it through the fresh per-step fact cache (in the prepare
phase, where nothing is sent, both plan as changes). Its `bootstrap`
pass ensures the `shop` database exists and its `cleanup` pass drops the
`orders` table and then `shop` with `present=False`.

::: mysql_table
    options:
      members: []

## Managing an index

The index operation: `mysql.index` is a reemote-original operation, the
`postgresql.index` shape. It reads
[`MysqlIndexes`][reemote.modules.mysql.mysql.MysqlIndexes] keyed on the
index name within the table: an absent index yields `CREATE INDEX`
(`CREATE UNIQUE INDEX` with `unique=True`, a named `index_type`, and
FULLTEXT/SPATIAL as the CREATE prefix), and `present=False` drops it. An
existing index whose columns, uniqueness or type differ raises
`OperationError` rather than silently rebuilding a possibly
constraint-backing index — drop it first to rebuild. The script's
`bootstrap` pass ensures the `shop` database and its `orders` table; the
guarded deploy then yields the same create request twice — the second is
a guaranteed no-op in the apply phase, because the first create is
visible to it through the fresh per-step fact cache (in the prepare
phase, where nothing is sent, both plan as changes). Its `cleanup` pass
drops the index, the `orders` table and then `shop` with
`present=False`.

::: mysql_index
    options:
      members: []

## Tuning a global variable

The variable operation: `mysql.variable` is a reemote-original
operation, the `postgresql.setting` shape, tuning a global system
variable through `SET GLOBAL` — or `SET PERSIST` with `persist=True`
(MySQL 8.0+), which applies at runtime AND survives restarts via
`mysqld-auto.cnf`. It reads
[`MysqlVariables`][reemote.modules.mysql.mysql.MysqlVariables] and
compares the value as TEXT in the server's own rendering — there is no
unit normalization, so pass `262144` rather than `"256K"` for a
byte-sized variable and `"1"`/`"0"` for booleans; an unknown variable
name raises `ValueError` in prepare. `present=False` renders a stateless
`RESET PERSIST`, removing the persisted override. The script yields the
same set request twice — the second is a guaranteed no-op in the apply
phase, because the first write is visible to it through the fresh
per-step fact cache (in the prepare phase, where nothing is sent, both
plan as changes). Its `cleanup` pass resets the persisted override with
`present=False` (a stateless `RESET PERSIST`); the runtime value stays
at 300 until the server restarts.

::: mysql_variable
    options:
      members: []

## Managing a plugin

The plugin operation: `mysql.plugin` is a reemote-original operation
installing or uninstalling a server plugin. It reads
[`MysqlPlugins`][reemote.modules.mysql.mysql.MysqlPlugins] keyed on the
plugin name: an absent plugin yields `INSTALL PLUGIN ... SONAME` (the
library must exist in the server's plugin directory), and
`present=False` yields `UNINSTALL PLUGIN`. A plugin loaded from a
DIFFERENT library, or uninstalling a built-in (library `None`), raises
`OperationError` in prepare. The script ensures the common `auth_socket`
plugin is installed — on most servers it already is, so both requests
plan as no-ops. The same request is yielded twice; a genuinely missing
plugin is installed by the first and seen by the second through the
fresh per-step fact cache. Pass `--check` to stop after the dry plan;
the `auth_socket` plugin is supporting server capability that the
standalone `provision_mysql.py` ensures is loaded, so this example leaves
it in place and runs no cleanup pass.

::: mysql_plugin
    options:
      members: []

## Managing a role

The role operation: `mysql.role` is a reemote-original operation
managing roles (MySQL 8.0+) and their memberships. Existence is
idempotent against
[`MysqlUsers`][reemote.modules.mysql.mysql.MysqlUsers] keyed
`role@role_hostname`; membership is idempotent against the role-grant
extension of
[`MysqlUserGrants`][reemote.modules.mysql.mysql.MysqlUserGrants] (the
backticked ``role``@``host`` key with the `ROLE` privilege). `members`
are `user@host` accounts the role is granted to — memberships are only
added, never revoked (list every member the role should keep), and the
member accounts must already exist. `present=False` drops the role,
which revokes every membership server-side. The script yields the same
create-and-grant request twice — the second is a guaranteed no-op in the
apply phase, because the first create and grant are visible to it
through the fresh per-step fact cache (in the prepare phase, where
nothing is sent, both plan as changes). Its `bootstrap` pass ensures the
`shop_app`@`localhost` member account exists; its `cleanup` pass drops
the `shop_readonly` role and then the `shop_app`@`localhost` account with
`present=False`.

::: mysql_role
    options:
      members: []

## Controlling replication

The replica operation: `mysql.replica` is a reemote-original operation
scoped to START/STOP/RESET REPLICA (MySQL 8.0.22+ syntax).
`CHANGE REPLICATION SOURCE TO` is deliberately dropped — it requires
`SOURCE_PASSWORD` inline and MySQL has no passfile for replication, so
the operation's own note sends source configuration to `mysql.sql` or
server tooling — and the script follows that note, staging its own
channel with a `CHANGE REPLICATION SOURCE TO` aimed at RFC 5737
documentation space, so no host has to arrive pre-configured as a
replica. It reads
[`MysqlReplication`][reemote.modules.mysql.mysql.MysqlReplication]:
both threads `Yes` means running, both `No` means stopped, and a channel
that is not configured raises `OperationError` in prepare. `reset=True`
statelessly renders `STOP REPLICA; RESET REPLICA ALL`, discarding every
channel's configuration — which is how the script ends, so the next run
starts from the same clean server.

The script yields the same start request twice to show what the wave
driver's fresh per-step fact cache buys: on a replica whose source is
reachable the first START lands and the second plans as a true no-op,
while against the unreachable demo source the threads read `Connecting`
— neither `Yes` nor `No` — so the second request re-reads, finds them not
running and renders another `START REPLICA`, which MySQL accepts quietly.

Pass `--check` to stop after the dry-preview wave tree without applying
anything: the apply run and its barrier are skipped in that mode. The
deploy undoes its own host changes: the closing `mysql.replica(reset=True)`
renders `STOP REPLICA; RESET REPLICA ALL` and discards the demo channel,
leaving only the provisioned server behind.

::: mysql_replica
    options:
      members: []

## Killing a connection

The kill operation: `mysql.kill` is a reemote-original operation, the
`server.kill` shape: stateless, always yields — a connection ID is a
snapshot value, so comparing it against `MysqlConnections` inside the
operation would race the server anyway. `query_only=True` renders
`KILL QUERY` (cancel the running statement, keep the connection);
otherwise `KILL` closes the connection. Killing an already-gone ID
errors server-side (`Unknown thread id`), surfaced as `CommandError` at
apply time. A hard-coded ID could only ever be a placeholder, so the
script stages its own session instead: it creates a dedicated
`reemote_demo` database, an `act` barrier launches a `SELECT SLEEP(30)`
client against it, the next wave's `MysqlConnections` read picks that
session out by its `database` column (the fact omits query text, so the
dedicated database is what makes the session findable), and the ID from
that host's own processlist feeds the `KILL QUERY` request before the
demo database is dropped. Reading a barrier back mid-deploy is what the
wave driver is for — the two-phase `run` prepare phase would read the
processlist before the session existed.

Pass `--check` to stop after the dry-preview wave tree without applying
anything: the apply run and its barrier are skipped in that mode. The
deploy undoes its own host changes: the closing `mysql.database(present=False)`
drops the demo database and the killed session exits on its own once its
statement ends, leaving only the provisioned server behind.

::: mysql_kill
    options:
      members: []

## Maintaining tables

The optimize operation: `mysql.optimize` is a reemote-original
operation running `OPTIMIZE TABLE` (or `ANALYZE`/`CHECK`/`REPAIR` through
`action`) over a list of tables in one database. It is stateless like
the baseline's dump/load: maintenance is a periodic action, not a desired
state, so there is nothing to compare a fact against — every request
runs. InnoDB maps OPTIMIZE to a recreate+analyze and does not support
REPAIR (the server reports a note, not an error). Its `bootstrap` pass
ensures the `shop` database and its `orders` table; the guarded deploy
then yields one analyze request over the `orders` table; its `cleanup`
pass drops the `orders` table and then `shop` with `present=False`.

::: mysql_optimize
    options:
      members: []