# Module examples: postgresql

Scripts under `examples/modules/postgresql/` — one per fact and one per operation of
the [`postgresql`](../../modules/postgresql.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_postgresql.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not a per-fact demonstration. It is run
separately from the examples with a required inventory file (`--inventory`, `-i`, help
"inventory file", no default) and a boolean desired state (`--present`, `-p`):
`--present True` (also `-p=True`) provisions the PostgreSQL server on the supported
families, and `--present False` (also `-p=False`) uninstalls it and restores the hosts.
The scripts below assume the server is already present on their hosts and do not
provision it themselves; they only import utility functions such as
`inventory_parser()` from the helper.

When provisioning, the helper installs the distribution's server packages and brings
the service up, idempotently: on Ubuntu the `postgresql` and `postgresql-contrib`
debs with `postgresql.service` enabled and running; on RedHat `postgresql-server` and
`postgresql-contrib` (from the `postgresql` module stream on EL9, the base packages on
EL10 where DNF5 has retired modularity) with `postgresql-setup --initdb` where the
cluster is uninitialized, and `postgresql.service` enabled and running; on Alpine
`postgresql17` and `postgresql17-contrib` via `apk` with the OpenRC `postgresql`
service started and added to the default runlevel. Every family's install creates the
`postgres` OS user and a stock `pg_hba.conf`. When deprovisioning (`--present False`),
the helper stops and disables the service, removes the packages, the configuration,
data and runtime directories the install created, and resets the RedHat module
stream on EL9, leaving unrelated host state alone. It reverses only the supporting
software, not changes made by the examples.

Every script reads the inventory file named by the required `-i`/`--inventory` argument
(e.g. `inventory.json`), validated up front with `validate_inventory`. The supported
families are `"Ubuntu"`, `"RedHat"` and `"Alpine"` (`SUPPORTED_FAMILIES`);
`is_postgresql_host` guards every operation request and filters the host list before
each `gather_fact` fan-out, so hosts on any other family are named on a
`== Skipped (when guard is_postgresql_host): ... ==` line or rendered as a skipped
step in the plan and never contacted. The shared inventory file carries no `privilege`
section, so each script calls `attach_postgresql_privilege` before any host is
materialized to attach `privilege = {"sudo_user": "postgres"}` on Ubuntu/RedHat and
`privilege = {"doas_user": "postgres"}` on Alpine. Every operation request carries
`**escalation(host)` — `sudo -u postgres` on Ubuntu/RedHat or `doas -n -u postgres` on
Alpine — and every fact read the login user cannot answer retries elevated as
`postgres` through the fact's own fallback, so `psql` connects as the `postgres`
superuser role through the stock peer-authenticated local socket. No password travels
through operation arguments, plans or logs (the baseline's `psql_password` option and
`postgresql.role`'s `password` parameter are deliberately dropped namespace-wide).

Pass `--check` to any operation script for a read-only preview: scripts with
prerequisite setup probe that bootstrap with a dry plan, report any host missing it
and skip the guarded plan, while the others print the dry-run plan directly. The
apply run and the cleanup pass are skipped in that mode. After the apply run
(including a failed apply), each operation script runs a `cleanup` deploy in a
`finally` that undoes its own artifacts with `present=False` operations or a
cleanup SQL statement such as `DROP TABLE IF EXISTS`, leaving only the provisioned
server behind. A cleanup failure
is printed on its own and never replaces an apply failure, but exits non-zero after
a successful apply. The fact examples are read-only and leave no host artifacts, so
they need no cleanup pass.

The read-only fact-gathering examples (`postgresql_postgresql_roles.py`
reading `PostgresqlRoles`, `postgresql_postgresql_databases.py` reading
`PostgresqlDatabases`, `postgresql_postgresql_role_memberships.py` reading
`PostgresqlRoleMemberships`, `postgresql_postgresql_privileges.py` reading
`PostgresqlPrivileges`, `postgresql_postgresql_default_privileges.py`
reading `PostgresqlDefaultPrivileges`, `postgresql_postgresql_schemas.py`
reading `PostgresqlSchemas`, `postgresql_postgresql_tables.py` reading
`PostgresqlTables`, `postgresql_postgresql_indexes.py` reading
`PostgresqlIndexes`, `postgresql_postgresql_extensions.py` reading
`PostgresqlExtensions`, `postgresql_postgresql_settings.py` reading
`PostgresqlSettings`, `postgresql_postgresql_tablespaces.py` reading
`PostgresqlTablespaces`, `postgresql_postgresql_replication.py` reading
`PostgresqlReplication`, `postgresql_postgresql_connections.py` reading
`PostgresqlConnections`, `postgresql_postgresql_publications.py` reading
`PostgresqlPublications`, and `postgresql_postgresql_subscriptions.py`
reading `PostgresqlSubscriptions`, each over `gather_fact`) are not
rendered here — they read a single fact, and the facts themselves are
documented on the [`postgresql` module page](../../modules/postgresql.md).
Every fact example passes `psql_user="postgres"`; the eight database-scoped
ones (`PostgresqlDefaultPrivileges`, `PostgresqlExtensions`, `PostgresqlIndexes`,
`PostgresqlPrivileges`, `PostgresqlPublications`, `PostgresqlSchemas`,
`PostgresqlSubscriptions` and `PostgresqlTables`) also pass
`psql_database="postgres"`.

The scripts are compile-checked and exercised offline by
`tests/core/test_examples.py`. To aim them at your own machines, pass your own file to
`--inventory` (for example `--inventory inventory.json`) naming hosts whose family is
`"Ubuntu"`, `"RedHat"` or `"Alpine"`; run `provision_postgresql.py --inventory
inventory.json --present True` first to install and start the server.

## Managing a database

The database operation: `postgresql.database` mirrors the baseline's
`postgresql.database` and extends it beyond creation. It reads
[`PostgresqlDatabases`][reemote.modules.postgresql.postgresql.PostgresqlDatabases]
to decide: an absent database yields one `CREATE DATABASE` carrying
`owner`, `template`, `encoding`, the `lc_*` options, `tablespace`,
`connection_limit` and `allow_connections`; an existing one reconciles
`OWNER`, `SET TABLESPACE`, `CONNECTION LIMIT` and `ALLOW_CONNECTIONS`
through `ALTER DATABASE` only where they differ, reporting the
creation-only options (template, encoding, locales) as skipped rather than
pretending to change them. Tablespaces resolve by NAME against
[`PostgresqlTablespaces`][reemote.modules.postgresql.postgresql.PostgresqlTablespaces]'
OIDs — fixing the baseline's comparison of the name against the OID column,
which never matched. `present=False` drops the database. The script first
ensures the `app_user` owner role, then yields the same database create
request twice — the second is a guaranteed no-op in the apply phase, because
the first create is visible to it through the fresh per-step fact cache (in
the prepare phase, where nothing is sent, both plan as changes). Its `cleanup`
pass drops `appdb` and then the `app_user` role with `present=False`.

::: postgresql_database
    options:
      members: []

## Managing a role

The role operation: `postgresql.role` mirrors the baseline's
`postgresql.role` and extends it beyond creation. It reads
[`PostgresqlRoles`][reemote.modules.postgresql.postgresql.PostgresqlRoles]
to decide: an absent role yields one `CREATE ROLE` rendering the six boolean
flags explicitly as `X`/`NOX` pairs (`LOGIN`, `SUPERUSER`, `INHERIT`,
`CREATEDB`, `CREATEROLE`, `REPLICATION`), plus `BYPASSRLS`/`NOBYPASSRLS` and
`CONNECTION LIMIT` when those options are set; an existing
one reconciles the set flags and the connection limit through `ALTER ROLE`
only where they differ. The baseline's `password` parameter is deliberately
dropped — credentials never travel through operation arguments, plans or
logs. `present=False` drops the role. The script yields the same create
request twice — the second is a guaranteed no-op in the apply phase,
because the first create is visible to it through the fresh per-step fact
cache (in the prepare phase, where nothing is sent, both plan as changes) —
then a third request reconciles only `createdb=True` through `ALTER ROLE`.
Its `cleanup` pass drops the `app_user` role with `present=False`.

::: postgresql_role
    options:
      members: []

## Executing arbitrary SQL

The SQL operation: `postgresql.sql` mirrors the baseline's `postgresql.sql`,
executing a statement through `psql -Ac`. It is stateless — the statement
always runs, in both the plan's apply phase and every subsequent run — so
it is the escape hatch for anything the typed operations do not cover;
prefer a fact-comparing operation when one exists, and a statement that is
naturally idempotent (`CREATE ... IF NOT EXISTS`, `ALTER ... SET`) when it
does not. The script yields the same idempotent statement twice and its `cleanup` pass
drops `public.deploy_marker` with `DROP TABLE IF EXISTS`.

::: postgresql_sql
    options:
      members: []

## Dumping a database

The dump operation: `postgresql.dump` mirrors the baseline's `postgresql.dump`,
writing a `pg_dump` of a database to a file on the TARGET host (`dest`).
It is stateless — the dump always runs, overwriting the destination — with
`pg_dump` carrying the connection options. The script yields one dump
request writing inside the server user's home, which the families name differently
(`/var/lib/postgresql` on Ubuntu and Alpine, `/var/lib/pgsql` on Enterprise Linux) and
which the `postgres` user the request rides under owns. Its `cleanup` pass removes the
`postgres_dump.sql` file with `files.file(present=False)`.

::: postgresql_dump
    options:
      members: []

## Loading a SQL file

The load operation: `postgresql.load` mirrors the baseline's `postgresql.load`,
feeding a SQL file through `psql`. It is stateless — the file always
executes — and `src` is a path on the TARGET host: spool controller-side
bytes there with `files.put` first. The script pairs a dump with a load of
its own output so the round-trip is self-contained, and its `cleanup` pass removes the
`postgres_roundtrip.sql` file with `files.file(present=False)`.

::: postgresql_load
    options:
      members: []

## Granting or revoking privileges

The privilege operation: `postgresql.privilege` is a reemote-original
operation modeled on Ansible's `postgresql_privs`, granting or revoking
object privileges idempotently. It reads
[`PostgresqlPrivileges`][reemote.modules.postgresql.postgresql.PostgresqlPrivileges]
for the grantee's current grants and touches only the difference:
`present=True` grants just the missing privileges (`ALL` expands to the
object type's full set), `present=False` revokes just the held ones, and
`grant_option=True` upgrades a grant to `WITH GRANT OPTION`, or with
`present=False` withdraws only the grant option. Objects are named by
`objects` (bare or `schema.name`) or by `all_in_schema`, which addresses every
object of the type the grantee
already holds grants on. `role` also accepts a list of grantees (Ansible's
`roles` plural), each reconciled against its own grants; the `tablespace`
type grants `CREATE` on a tablespace, and the `default_privs` type manages
`ALTER DEFAULT PRIVILEGES` idempotently against
[`PostgresqlDefaultPrivileges`][reemote.modules.postgresql.postgresql.PostgresqlDefaultPrivileges]
(`objects` names the object classes, `all_in_schema` scopes `IN SCHEMA`,
`target_roles` names the `FOR ROLE` targets); `session_role` prefixes
`SET ROLE` so the statement rides that SQL role. Its `bootstrap` pass ensures the
grantee roles and `appdb`; the guarded deploy then creates the table and yields the
same grant requests twice —
the second is a guaranteed no-op in the apply phase, because the first
grant is visible to it through the fresh per-step fact cache (in the
prepare phase, where nothing is sent, both plan as changes). Its `cleanup` pass revokes
the default-privilege and table grants, drops `appdb` (which removes the
`public.users` table), and drops both grantee roles.

::: postgresql_privilege
    options:
      members: []

## Managing role membership

The membership operation: `postgresql.membership` is a reemote-original
operation modeled on Ansible's `postgresql_membership`, managing
`GRANT <target_role> TO <role>` idempotently. It reads
[`PostgresqlRoleMemberships`][reemote.modules.postgresql.postgresql.PostgresqlRoleMemberships]
for the pair's current state: `present=True` grants the membership (or
upgrades it to `WITH ADMIN OPTION` when `admin_option=True` and the option
is missing), `admin_option=False` on an existing admin grant withdraws
just the option (the membership is kept), and
`present=False` revokes the membership. The script first ensures the
`app_read` (NOLOGIN) group role and the `app_user` login role, then yields the
same grant request twice — the second is a guaranteed no-op in the apply phase,
because the first grant is visible to it through the fresh per-step fact
cache (in the prepare phase, where nothing is sent, both plan as changes). Its
`cleanup` pass revokes the membership and drops the `app_user` and `app_read` roles.

::: postgresql_membership
    options:
      members: []

## Managing a schema

The schema operation: `postgresql.schema` is a reemote-original operation
modeled on Ansible's `postgresql_schema`, managing a schema inside the
database named by `psql_database`. It reads
[`PostgresqlSchemas`][reemote.modules.postgresql.postgresql.PostgresqlSchemas]
to decide: an absent schema yields `CREATE SCHEMA` (with `AUTHORIZATION`
when `owner` is given), an existing one re-owns through
`ALTER SCHEMA ... OWNER TO` only when the owner differs, and
`present=False` drops it (`cascade=True` appends `CASCADE`). Its `bootstrap` pass
ensures the `app_user` role and `appdb`; the guarded deploy then yields the same
create request twice — the second is a guaranteed no-op in
the apply phase, because the first create is visible to it through the
fresh per-step fact cache (in the prepare phase, where nothing is sent,
both plan as changes). Its `cleanup` pass drops the `app` schema, `appdb` and the
`app_user` role.

::: postgresql_schema
    options:
      members: []

## Managing an extension

The extension operation: `postgresql.extension` is a reemote-original
operation modeled on Ansible's `postgresql_ext`, installing an extension
into the database named by `psql_database`. It reads
[`PostgresqlExtensions`][reemote.modules.postgresql.postgresql.PostgresqlExtensions]
to decide: an absent extension yields `CREATE EXTENSION` (with `SCHEMA`
and `VERSION` when given), an installed one reconciles a schema move
(`ALTER EXTENSION ... SET SCHEMA`) and a version update
(`ALTER EXTENSION ... UPDATE TO`) only where they differ, and
`present=False` drops it (`cascade=True` appends `CASCADE`). Its `bootstrap` pass
ensures `appdb`; the guarded deploy then yields the same install request twice —
the second is a guaranteed no-op
in the apply phase, because the first install is visible to it through the
fresh per-step fact cache (in the prepare phase, where nothing is sent,
both plan as changes). Its `cleanup` pass drops the `pgcrypto` extension and then
`appdb`.

::: postgresql_extension
    options:
      members: []

## Managing an index

The index operation: `postgresql.index` is a reemote-original operation
modeled on Ansible's `postgresql_idx`, managing an index in the database
named by `psql_database`. It reads
[`PostgresqlIndexes`][reemote.modules.postgresql.postgresql.PostgresqlIndexes]
to decide: an absent index yields `CREATE INDEX` (or
`CREATE UNIQUE INDEX`, `CONCURRENTLY` with `concurrent=True`, a non-default
`method`, a `tablespace` and the `columns` list), and `present=False` drops it.
An existing index whose table, uniqueness, method or named tablespace
differs raises `OperationError` rather than silently rebuilding a possibly
constraint-backing index — drop it first to rebuild. Its `bootstrap` pass ensures
`appdb`; the guarded deploy then creates the table and yields the
same create request twice — the second is a guaranteed no-op in the apply
phase, because the first create is visible to it through the fresh
per-step fact cache (in the prepare phase, where nothing is sent, both
plan as changes) — and then adds a `unique=True` index (`users_email_unique_idx`), so
both the plain and unique CREATE INDEX forms are exercised. Its `cleanup` pass drops
both indexes and then `appdb` (which removes the `public.users` table).

::: postgresql_index
    options:
      members: []

## Tuning a server setting

The setting operation: `postgresql.setting` is a reemote-original
operation modeled on Ansible's `postgresql_set`, tuning a GUC through
`ALTER SYSTEM SET`/`RESET` — which writes `postgresql.auto.conf`,
overriding the main configuration file (the config-file-rewrite apply
method is deliberately dropped). It reads
[`PostgresqlSettings`][reemote.modules.postgresql.postgresql.PostgresqlSettings]
to compare the requested value against the parameter's current `setting`
as text in the parameter's own unit — there is no unit normalization, so
pass `262144` rather than `2GB` for `shared_buffers` in 8kB blocks;
`present=False` resets the parameter, a no-op when its source is
already `default`. `reload=True` appends `SELECT pg_reload_conf()` after a
change (never after a no-op); parameters needing a restart carry
`pending_restart` in the fact until the server restarts. The script sets
`log_min_duration_statement` to `500` with `reload=True` and yields
the same set request twice — the second is a guaranteed no-op in the apply
phase, because the first write is visible to it through the fresh
per-step fact cache (in the prepare phase, where nothing is sent, both
plan as changes). Its `cleanup` pass resets `log_min_duration_statement` with
`present=False` and `reload=True`.

::: postgresql_setting
    options:
      members: []

## Managing a tablespace

The tablespace operation: `postgresql.tablespace` is a reemote-original
operation modeled on Ansible's `postgresql_tablespace`, managing a
tablespace's lifecycle. It reads
[`PostgresqlTablespaces`][reemote.modules.postgresql.postgresql.PostgresqlTablespaces]
to decide: an absent tablespace yields `CREATE TABLESPACE ... LOCATION`
(with `OWNER` when given — the directory must already exist, be empty and
be owned by the server user),
an existing one re-owns only when the owner differs, and `present=False`
drops it. A location change on an existing tablespace raises
`OperationError` — PostgreSQL cannot move one; drop it first. The script
prepares the location itself — a leading `files.directory` request creates
`tbs_fast` inside the family's server home with `postgres` ownership and
mode `700` — and then yields the same create request twice, so the second
is a guaranteed no-op
in the apply phase, because the first create is visible to it through the
fresh per-step fact cache (in the prepare phase, where nothing is sent,
both plan as changes). Its `cleanup` pass drops the `fast` tablespace and removes the
`tbs_fast` directory with `files.directory(present=False)`.

::: postgresql_tablespace
    options:
      members: []

## Managing a publication

The publication operation: `postgresql.publication` is a
reemote-original operation managing logical-replication publications in
the database named by `psql_database`. It reads
[`PostgresqlPublications`][reemote.modules.postgresql.postgresql.PostgresqlPublications]
to decide: an absent publication yields `CREATE PUBLICATION ... FOR TABLE`
(the table set sorted and schema-qualified) or `FOR ALL TABLES`, followed
by an owner `ALTER` when `owner` is given; an existing one reconciles its
table set and owner through `ALTER PUBLICATION` only where they differ.
Switching between `FOR TABLE` and `FOR ALL TABLES` raises
`OperationError` — drop the publication first. `present=False` drops it.
Its `bootstrap` pass ensures `appdb`; the guarded deploy then creates the table and
yields the same create request twice — the second is a
guaranteed no-op in the apply phase, because the first create is visible
to it through the fresh per-step fact cache (in the prepare phase, where
nothing is sent, both plan as changes). Its `cleanup` pass drops `app_pub` and then
`appdb` (which removes the `public.users` table).

::: postgresql_publication
    options:
      members: []

## Managing a subscription

The subscription operation: `postgresql.subscription` is a
reemote-original operation managing logical-replication subscriptions in
the database named by `psql_database`. It reads
[`PostgresqlSubscriptions`][reemote.modules.postgresql.postgresql.PostgresqlSubscriptions]
to decide: an absent subscription yields `CREATE SUBSCRIPTION ...
CONNECTION '<dsn>' PUBLICATION <names>` (with `WITH (enabled = false)`
when `enabled=False`, or `WITH (connect = false, enabled = false)` when
`connect=False`), and an existing one reconciles its publication list
and enabled flag through `ALTER SUBSCRIPTION` only where they differ. The
connection string is never compared — the fact deliberately hides
`subconninfo` because it can embed credentials — so changing the DSN needs
a drop and re-create. `present=False` drops it. Its `bootstrap` pass ensures
`appdb`; the guarded deploy then yields the same
create request twice with `enabled=False` and `connect=False`, so no publisher is
dialed, no replication slot is created and the apply worker stays stopped — the
publisher need not exist yet. The second is a guaranteed no-op in the apply phase,
because the first create is visible to it through the fresh per-step fact cache
(in the prepare phase, where nothing is sent, both plan as changes). Its `cleanup`
pass detaches `app_sub` from its remote slot through `postgresql.sql` (DROP
SUBSCRIPTION contacts the publisher to drop the named slot even for a disabled
subscription, and the placeholder publisher is unreachable), then drops `app_sub`
and `appdb`. It probes `appdb` read-only first and skips hosts where it is absent,
so a bootstrap that failed before creating the database does not send the
detach statement to a missing database.

::: postgresql_subscription
    options:
      members: []