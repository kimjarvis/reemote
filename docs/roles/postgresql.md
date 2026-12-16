# postgresql — PostgreSQL server + data-plane role

Installs PostgreSQL and manages databases, users, privileges, and configuration.

Adapted from Ansible role: [`geerlingguy.postgresql`](https://github.com/geerlingguy/ansible-role-postgresql)

Supported OSs: Ubuntu, RedHat

<!---
| Passes | **2** — `postgresql` on the root view, `postgresql_data` on the `postgres` view |
| Waves | pass A: **7 fresh / 6 converged — the same counts on both families** (the `initdb` wave disappears, and with it Ubuntu's locale-gated restart); pass B: 2 |
| Outputs | `None` — no composing role in the corpus consumes an output |
| Extra deps | **`reemote[templates]`** (jinja2 renders `postgres.sh` + `pg_hba.conf`, registering the Ansible `comment` filter) |
| Offline test | [`tests/roles/test_postgresql.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_postgresql.py) |

`postgresql` installs PostgreSQL from the distribution packages — `dnf` on RedHat,
`apt` plus the `locale_gen` loop on Ubuntu — initializes the cluster, writes
`postgresql.conf` / `pg_hba.conf`, starts the service, then manages databases,
users and object privileges. The two families share the stream, the request names
and the wave counts; `initialize.yml`, `configure.yml` and the three data-plane
files are family-neutral, so everything that diverges lives in the setup half. It
is the only role in the corpus that cannot be one `run_waves` pass, and the reason
is a hard engine limit (§13): **run-as
users come from the inventory, never from a request.** The system tasks run as root
(the normal inventory view, `sudo=True`), but the role's `become_user: postgres`
data plane — and the peer-authenticated catalog read it needs — run as the OS
`postgres` user, which only an inventory `privilege.sudo_user` view can select.
`run_waves` builds one host list and closes it in its own `finally`, so nothing
inside a role can switch the privilege view mid-run. The role is therefore **two
factories**, driven as two passes:

```python
# Pass A — the system half, on the ordinary (root) inventory view.
distro = yield fact(LinuxDistribution)                 # wave 0 — the include_vars key
fips = yield fact(FipsEnabled)                         # wave 1 — the auth ternary
plan = resolve_plan(hv, distro["major"], bool(fips), host.family)
yield from setup(plan)(host)   # wave 2 — dnf on RedHat, apt (+ the locales) on Ubuntu
yield from locales(plan)(host)
yield from initialize(plan)(host)
init_report = yield checkpoint("initialize done")
if host.name in changed_hosts(init_report, {LOCALE_TASK}):        # Ubuntu only
    yield op(systemd.service, name=RESTART_LOCALES_TASK, restarted=True, sudo=True)
stat = yield act(Shell, command="test -e …/PG_VERSION", sudo=True)  # wave 3
if stat["exit_status"] != 0:
    yield act(Shell, command="sudo -u postgres …/initdb -D …", sudo=True)  # wave 4
yield from configure(plan)(host)                       # wave 5
conf_report = yield checkpoint("configure done")
yield from service(plan)(host)                         # wave 6
notified = changed_hosts(init_report, NOTIFY_RESTART) | changed_hosts(conf_report, NOTIFY_RESTART)
yield from handler(plan, notified)(host)

# Pass B — the data half, on a postgres-privilege inventory view.
data = resolve_data(hv)
yield fact(PostgresqlRoles, psql_user=data.pg_user, psql_host=data.socket_dirs[0],
           name="read pg_roles catalog")               # wave 0 — the reachability gate
yield from users(data)(host); yield from databases(data)(host); yield from users_props(data)(host)
```

The three reads the pre-migration example took *between* its `run()` calls — the
distribution and FIPS gathers, the `stat` gate and the `initdb` command — are
barriers now, so the templates are rendered inside the body from the values those
barriers returned. Nothing is frozen in a module-level plan dict keyed by host name,
and no name set is unioned across the inventory: the per-host body *is* the plan.

Both families run that one body. The guard is a two-family test, and a host outside
them returns before its first `yield` — an Alpine entry is silent exactly as an
Ubuntu entry was before the widening.

## 1. What it is, and where it came from

Status vocabulary: **covered** (a direct operation), **recipe** (a documented shape
change), **barrier** (a read the body consumes), **dead** (never runs in the role
either).

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `include_vars: <distribution>-{{ … }}.yml`, skipped for Fedora/Amazon | the frozen `REDHAT_VARS` / `UBUNTU_VARS` tables, keyed by the `LinuxDistribution` major and the declared family | deviation (D1) |
| `yum: name={{ postgresql_packages }} … exclude=… enablerepo=…` | `dnf.packages(packages=…, exclude=("python-unversioned-command",), enable_repos=…)` | covered (#27, #32) |
| `yum: name={{ postgresql_python_library }}` | `dnf.packages(packages=(python_library,))` | covered |
| `apt: name={{ postgresql_python_library }}` (`setup-Debian.yml`, the file's own order) | `apt.packages(packages=(python_library,), update=True, cache_valid_time=600)` — no `exclude`, no `enablerepo` | covered |
| `apt: name={{ postgresql_packages }}` | `apt.packages(packages=…)` | covered |
| `locale_gen: name={{ item }}` over `postgresql_locales` + the `when: locale_gen_result.changed` restart | one `server.locale(locale=…)` per locale in the setup wave, then `changed_hosts` on `checkpoint("initialize done")` → `systemd.service(restarted=True)` | barrier (D9) |
| `template: postgres.sh.j2` → `/etc/profile.d/`, notify restart | control-side render → `files.install(content=…)` | recipe (D6) |
| `file: state=directory` data dir, `0700 postgres:postgres` | `files.directory(mode="0700", user=…, group=…)` | covered |
| `command: test -e {{ … }}/PG_VERSION` (`stat` + `register`) | `act(Shell, command="test -e …", sudo=True)` — the exit status is the answer | barrier (D4) |
| `command: initdb …` (`become_user: postgres`, `when: not … exists`) | `act(Shell, command="sudo -u postgres …/initdb -D …", sudo=True)` | deviation (D2) |
| `lineinfile:` loop over `postgresql_global_config_options` | one `files.transform(path=postgresql.conf, transform=…)` **per option** | recipe (D6) |
| `template: pg_hba.conf.j2`, `0600 postgres:postgres`, notify restart | control-side render → `files.install(content=…, mode="0600", user=…, group=…)` | recipe (D6) |
| `file: state=directory` unix socket dirs | `files.directory(mode=socket_mode, user=…, group=…)` per dir | covered |
| `service: name=… state=… enabled=…` | `systemd.service(running=…, enabled=…)` | covered |
| `handlers: restart postgresql` (`sleep: 5`) | `checkpoint` → `changed_hosts` → `service_handler(action=…, sleep=5)` | recipe (D3, #44) |
| `postgresql_user:` presence loop (`users.yml`) | `postgresql.role(role=…)` — presence-only, no attribute listed | covered (#45) |
| `postgresql_db:` loop (`databases.yml`) | `postgresql.database(database=…, owner=…, template=…, encoding=…)` | covered |
| `postgresql_user:` `role_attr_flags` reconcile (`users_props.yml`) | `postgresql.role(role=…, **listed_flags)` — tri-state, unlisted left alone | covered (#31, #45) |
| `postgresql_privs:` loop (`users_props.yml`) | `postgresql.privilege(privileges=…, role=…, object_type=…, objects=…)` | covered (#29) |
| the catalog re-read between `run()` calls | `fact(PostgresqlRoles, psql_user=…, psql_host=…)` — pass B's first barrier | barrier (D5, #28) |
| the role's implicit gates (`name` required, the enums, the object types) | pydantic validation on `PostgresqlVars` / the item models | deviation (D8) |

Every library gap this migration originally found is closed on main (#27
`dnf.packages(exclude=)`, #28 the elevated catalog re-read, #29
`postgresql.privilege`, #30 `server.FipsEnabled`, #31/#45 the tri-state
`postgresql.role` attribute flags, #32 `dnf.packages(enable_repos=)`, #44
`systemd.service(sleep=)`), so the role drives the shipped module surface directly
and no new gap was filed. Widening to `setup-Debian.yml` found **no new gap**
either: both apt tasks and the `locale_gen` loop land on shipped operations
(`apt.packages`, gated by its own `AptUpdateStamp` read, and `server.locale` with
the `Locales` fact as its idempotence gate), so the Ubuntu half needs no issue of
its own.

## 2. Install

```bash
pip install "reemote[templates]"     # or: uv add "reemote[templates]"
```

`jinja2` is the only extra. The base library imports neither `jinja2` nor `pyyaml`
— they enter through `reemote/roles/_render.py`, and `postgresql` imports that
module *inside* its render helpers, so `import reemote.roles` stays clean without
the extra and a missing `jinja2` surfaces as an `ImportError` at render time rather
than at import time. `pg_hba.conf.j2` uses the Ansible `comment` filter, which the
shared environment registers, so the rendered header reproduces the role's output
byte for byte.

SSH access to each target host — Ubuntu or RedHat — with the key named in its
`connection`, and passwordless sudo (or a `privilege` section in the inventory):
every pass-A request carries `sudo=True`, because reemote has no play-level
`become`. Each host also needs egress to its own package manager's mirrors, `apt`
or `dnf`. **Pass B needs a
second privilege view** whose `privilege.sudo_user` is the OS `postgres` user — the
example builds it by copying the inventory and adding that one key per entry.

## 3. Variables

`PostgresqlVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `postgresql`
role mapping, so an inventory written for the role needs no key gymnastics.
Both passes share one `VarsSet`.

--->

::: reemote.roles.postgresql
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - postgresql
        - postgresql_data

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `enablerepo` | `str` | `""` → no `--enablerepo` — **RedHat only** (`defaults/main.yml` labels it RHEL/CentOS only; no apt task reads it) | `postgresql_enablerepo` |
| `restarted_state` | `Literal["restarted","reloaded","started"]` | `restarted` | `postgresql_restarted_state` |
| `user` | `str` | `postgres` | `postgresql_user` |
| `group` | `str` | `postgres` | `postgresql_group` |
| `auth_method` | `Literal["md5","scram-sha-256"] \| None` | `null` → `scram-sha-256` under FIPS else `md5` | `postgresql_auth_method` |
| `unix_socket_directories` | `tuple[str, …]` | `("/var/run/postgresql",)` | `postgresql_unix_socket_directories` |
| `service_state` | `Literal["started","stopped"]` | `started` | `postgresql_service_state` |
| `service_enabled` | `bool` | `true` | `postgresql_service_enabled` |
| `global_config_options` | `tuple[PgConfigOption, …] \| None` | `null` → the two defaults | `postgresql_global_config_options` |
| `hba_entries` | `tuple[PgHbaEntry, …] \| None` | `null` → the four defaults | `postgresql_hba_entries` |
| `databases` | `tuple[PgDatabase, …]` | `()` | `postgresql_databases` |
| `users` | `tuple[PgUser, …]` | `()` | `postgresql_users` |
| `privs` | `tuple[PgPriv, …]` | `()` | `postgresql_privs` |
| `locales` | `tuple[str, …]` | `("en_US.UTF-8",)` — **Ubuntu only**: a RedHat plan resolves it to empty, because `setup-RedHat.yml` carries no such task | `postgresql_locales` |
| `version` | `str \| None` | `null` → the family's table (informational on RedHat, names all three directories on Ubuntu) | `postgresql_version` |
| `packages` | `tuple[str, …] \| None` | `null` → the family's table | `postgresql_packages` |
| `python_library` | `str \| None` | `null` → the family's table | `postgresql_python_library` |
| `daemon` | `str \| None` | `null` → the family's table | `postgresql_daemon` |
| `data_dir` | `str \| None` | `null` → the family's table | `postgresql_data_dir` |
| `bin_path` | `str \| None` | `null` → the family's table | `postgresql_bin_path` |
| `config_path` | `str \| None` | `null` → the family's table | `postgresql_config_path` |
| `unix_socket_directories_mode` | `str \| None` | `null` → the family's table (`0755` on RedHat 9/10, `02775` on Ubuntu) | `postgresql_unix_socket_directories_mode` |

<!---

Precedence is `model defaults < inventory role mapping < overrides>. Sequences are `tuple`,
never `list`: the model is frozen and hashable, and a value that reaches `op()` must
hash. The family-overridable knobs are `None` by default and fall back to the row the
host's own table selects — `REDHAT_VARS[major]` for `vars/RedHat-<major>.yml`,
`UBUNTU_VARS[major]` for `vars/Ubuntu-<major>.yml` — which is the role's
`include_vars` dispatch. A major version outside its family's table raises
`ValueError` before any host is mutated, and `UBUNTU_VARS` carries the
`__postgresql_version`-interpolated paths literally because on the Debian half the
version is load-bearing. Note that upstream keys that half on the *distribution*
name, so `vars/Debian-9..13.yml` is a different file with a different unit name —
out of scope (D1).
`unix_socket_directories` accepts a bare string (wrapped to a one-tuple) and requires
absolute paths, reproducing the role's own gate.

`auth_method` `None` reproduces the role's `ansible_facts.fips | ternary(…)` default:
the `FipsEnabled` barrier supplies the flag, and `resolve_plan` picks `scram-sha-256`
under FIPS else `md5`. An explicit `auth_method` wins.

### 3.1 Item mapping fields

`postgresql_global_config_options`, `postgresql_hba_entries`, `postgresql_users`,
`postgresql_databases` and `postgresql_privs` items are frozen models with
`extra="allow"`, so the Ansible `.get(key, default)` semantics survive: only the keys
a template or a normalizer reads unconditionally are declared, and an absent optional
key stays *undefined* rather than rendering as `None`.

| Model | Required | Notes |
| --- | --- | --- |
| `PgConfigOption` | — | `option`/`value`/`state` validated by `resolve_plan` (which needs the whole-inventory `log_directory` cross-check); `state: absent` removes the line |
| `PgHbaEntry` | `type`, `database`, `user`, `auth_method` | the address/mask/options keys stay `extra` for the template's `\|default('')` branches |
| `PgUser` | `name` (non-empty) | `state`, `role_attr_flags`, `login_db`/`db`, `priv`, `login_user`, `port` stay `extra` |
| `PgDatabase` | `name` (non-empty) | `owner`, `template`, `encoding`, `lc_collate`, `lc_ctype`, `state` stay `extra` |
| `PgPriv` | — | the database is `login_db` *or* the `db` alias; `normalize_privs` reproduces `community.postgresql.postgresql_privs` argument handling, including the #29 scope rejection |

A default `global_config_options` is two items — `unix_socket_directories` and
`log_directory` — so the default run emits **two** `Configure global settings.`
transforms, one per lineinfile item, exactly like the role. `log_directory` is
mandatory when the option list is overridden: the role derives
`postgresql_effective_log_dir` from it, and `resolve_plan` raises if it is missing.

## 5. Run it

The role is library code; `examples/roles/postgresql.py` is the runnable artifact — a
standalone program with its own `main()`, no shared runner. It loads and validates
`inventory.json` from the current working directory, resolves the role's variables
once (shared by both passes), then drives **two** `run_waves` passes, each a `dry=True`
one-wave preview followed by the real apply, printing the wave tree every time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import PostgresqlVars, postgresql, postgresql_data

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(PostgresqlVars, "postgresql", inventory)

    deploy_a = postgresql(vars_set)                        # Pass A — root view
    report, _hosts = await run_waves(inventory, deploy_a, dry=True)
    report, _hosts = await run_waves(inventory, deploy_a)

    pg_inventory = [                                       # Pass B — postgres view
        {**entry, "privilege": {**entry.get("privilege", {}),
                                "sudo_user": vars_set[entry["host"]].user}}
        for entry in inventory
    ]
    deploy_b = postgresql_data(vars_set)
    report, _hosts = await run_waves(pg_inventory, deploy_b, dry=True)
    report, _hosts = await run_waves(pg_inventory, deploy_b)
```

From the repository root:

```bash
uv run python examples/roles/postgresql.py
```

The example ends in a `finally` undo deploy (see below) that hands the server
back — it stops and disables the unit, removes the profile and removes the package
set — while deliberately leaving the cluster directories and the catalog objects.

The second inventory is a copy of the first with one added key per entry —
`privilege.sudo_user` naming that host's resolved `user` (`postgres` by
default) — so pass B talks to exactly the same machines as pass A but runs the
catalog read and the users/databases/privileges operations as the OS `postgres` user.
Pass B must come *after* pass A has the service listening: peer authentication over
the unix socket needs a live server, which is why the `PostgresqlRoles` catalog read
is pass B's first barrier, not pass A's last.

Each `dry=True` pass is a one-wave preview: pass A parks on the `LinuxDistribution`
barrier (`barrier: LinuxDistribution → unknown until run`), pass B on the catalog
barrier, gathering nothing and applying nothing. A converged rerun of the whole
program is the honest preview.

`main()` maps the role's failure modes to a one-line stderr message and exit 1: a
missing/unreadable/invalid inventory (`OSError`, `JSONDecodeError`), a schema
violation (`InventoryError`), a rejected variable or a body's own hard error
(`ValueError` — the distribution contradicts the declared family, no vars of that
family are pinned for its major, a
config option is malformed, `initdb` exited non-zero — and `TypeError` for an
unreadable major version), and a host-level failure (`CommandError`,
`HostConnectionError`, `PrivilegeError` — the last usually meaning the
postgres-privilege view could not elevate).

**Run the program twice.** The second run must report no change and queue no handler:
the packages are installed, the cluster is already initialized (the `stat` gate finds
`PG_VERSION` and skips `initdb`), every rendered file is byte-identical, the unit is
running and enabled, and the users, databases and privileges already exist. That is
the migration's idempotence claim, and the offline suite asserts it across both
passes.

> **Shared demo host.** The shipped `inventory.json`'s `web1` / `web2` (`RedHat`)
> and `ubuntu` (`Ubuntu`) entries are the ones this role acts on; the `alpine`
> entry emits nothing at all, in either pass. The example's `finally` undo pass
> runs after the demo whether it converged or failed: it stops and disables
> `postgresql`, removes `/etc/profile.d/postgres.sh`, and removes the family's
> package set (`apt.packages(purge=True)` on Ubuntu, `dnf.packages` on RedHat),
> leaving the cluster directories under `/var/lib/pgsql/data` or
> `/var/lib/postgresql/<major>/main` and pass B's catalog objects in place as
> operator data.

## 6. What it does

Two deploys on two host views. Each barrier closes its own wave, and a wave with no
records is not appended — so the wave count is **host-dependent**, which is the point
of the barrier model.

**Pass A — `postgresql` (root view):**

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(LinuxDistribution)` | the `include_vars` dispatch key: the family selects the table and the major selects its row, and a distribution that contradicts the declared family raises before any request is built (Fedora/Amazon on a RedHat host, Debian/Arch on an Ubuntu host) |
| 1 | `fact(FipsEnabled)` | the `auth_method` ternary; both facts close their own wave because the plan is rendered from what they return |
| 2 | `setup` (the two `dnf.packages` on RedHat, the two `apt.packages` on Ubuntu) + Ubuntu's `locales` loop + `initialize` (the profile install, the data directory) — closed by `checkpoint("initialize done")` | one request name per task on both families, so the log stays one channel; the checkpoint reads the wave it just closed and names the hosts whose profile write changed *and* whose locale moved |
| 3 | the locale-gated `systemd.service(restarted=True)` — **Ubuntu only, and only when the loop changed** — plus `act(Shell, "test -e …/PG_VERSION", sudo=True)` | the restart cannot precede the checkpoint, so it rides this wave: still after `initialize`'s writes, still before `initdb`. The `stat` gate is an elevated action because the `0700 postgres` data dir cannot be traversed by the unprivileged `FileExists` fact; a barrier never raises on a non-zero exit — the `Result` is data |
| 4 | `act(Shell, "sudo -u postgres …/initdb -D …", sudo=True)` — **only when the gate's exit ≠ 0** | `initdb` stays in pass A: the elevation to root comes from the inventory, the drop to `postgres` is inside the command. A non-zero exit raises `ValueError` |
| 5 | `configure` (the log dir, one `files.transform` per config option, the `pg_hba.conf` install, the socket dirs) — closed by `checkpoint("configure done")` | the second checkpoint reads exactly this wave |
| 6 | `service` then `handler` | the notification union is `initialize \| configure`, both already applied, so the handler runs here — **before** the data plane — instead of after it |

**Pass B — `postgresql_data` (postgres view):**

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(PostgresqlRoles, psql_user=…, psql_host=…)` | a *reachability gate*, not a value the body consumes: peer auth needs a listening socket, so this fact fails fast if pass A left the service down |
| 1 | `users` (presence-only `postgresql.role`) → `databases` (`postgresql.database`, so an owning role exists) → `users_props` (the `role_attr_flags` reconcile + the `postgresql.privilege` grants) | no checkpoint — nothing reads an outcome, and the data plane never notifies the handler |

Three ordering rules are load-bearing:

* **Two passes, two views (§13).** Run-as users come from the inventory, never a
  request, and `run_waves` closes its host list in its own `finally` — so the
  privilege-view change is a second `run_waves` pass, not a mid-run switch.
* **Two `changed_hosts` reads over two checkpoints (§18.3).** `initialize` and
  `configure` each close a wave; the handler's notification set is their union, so a
  profile write, a config transform or an `pg_hba.conf` change all restart the daemon.
  The pass-A barrier sequence is exactly
  `[FactRequest, FactRequest, CheckpointRequest, ActionRequest, ActionRequest, CheckpointRequest]`
  on **both** families — Ubuntu's locale loop is a request in wave 2 and its gated
  restart a request in wave 3, so neither adds a barrier.
* **The handler moves earlier.** Its union is entirely inside pass A, so it now runs
  *before* the users and databases instead of after them. No data request notifies, so
  the reordering is safe.

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` returns before its
first `yield` in *both* passes, so it emits no requests, no barriers and no report
lines at all.

## 7. Transcript

From `tests/roles/test_postgresql.py::test_tree_snapshot`, against a simulated CentOS
Stream 9 host (`web1`) **and** an Ubuntu 24.04 host (`ubuntu`) — both targets, so every
wave below interleaves the two hosts line by line: the driver applies one planned step
across every free host before pulling the next one, and closes a wave only once each of
them is parked. The test inventory's third host, `alpine`, appears in no tree. The
inventory's `postgresql` role mapping — one shared mapping, so both families resolve the
same variables — sets one database (`exampledb`), one user (`jdoe` with
`role_attr_flags: CREATEDB`) and one table grant (`SELECT`, `INSERT` on
`public.accounts` to `jdoe`). Fresh hosts, **pass A first run** — seven waves on each,
`initdb` in wave 4 and the handler in wave 6:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'CentOS Stream', 'family': 'RedHat', 'major': 9, 'minor': None, 'release_meta': {}}
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 4, 'release_meta': {}}
  wave 1
    barrier: FipsEnabled → False
    barrier: FipsEnabled → False
  wave 2
    web1: Ensure PostgreSQL packages are installed. [changed: 3 package(s) to install]
        $ sudo dnf install -y --exclude=python-unversioned-command postgresql postgresql-server postgresql-contrib
    ubuntu: Ensure PostgreSQL Python libraries are installed. [changed: apt update; 1 package(s) to install]
        $ sudo apt-get update
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install python3-psycopg2
    web1: Ensure PostgreSQL Python libraries are installed. [changed: 1 package(s) to install]
        $ sudo dnf install -y python3-psycopg2
    ubuntu: Ensure PostgreSQL packages are installed. [changed: 3 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install postgresql postgresql-contrib libpq-dev
    web1: Set PostgreSQL environment variables. [changed: content /etc/profile.d/postgres.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-1e2908dc13b91103/content
        $ sudo sh -c 'mkdir -p /etc/profile.d && cp /tmp/reemote-install-1e2908dc13b91103/content /etc/profile.d/postgres.sh && chmod 644 /etc/profile.d/postgres.sh && rm -rf /tmp/reemote-install-1e2908dc13b91103'
    ubuntu: Ensure all configured locales are present. [changed: will enable en_US.UTF-8 in /etc/locale.gen; will regenerate the installed locales with locale-gen]
        $ scp <locale.gen> -> /tmp/reemote-server-locale-a2f4bb50cb6f54fe/locale
        $ sudo sh -c 'mkdir -p /etc && cp /tmp/reemote-server-locale-a2f4bb50cb6f54fe/locale /etc/locale.gen && chmod 0644 /etc/locale.gen && rm -rf /tmp/reemote-server-locale-a2f4bb50cb6f54fe'
        $ sudo locale-gen
    web1: Ensure PostgreSQL data directory exists. [changed: /var/lib/pgsql/data missing, will create]
        $ sudo mkdir -p /var/lib/pgsql/data
        $ sudo chmod 700 /var/lib/pgsql/data
        $ sudo chown postgres:postgres /var/lib/pgsql/data
    ubuntu: Set PostgreSQL environment variables. [changed: content /etc/profile.d/postgres.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-1e2908dc13b91103/content
        $ sudo sh -c 'mkdir -p /etc/profile.d && cp /tmp/reemote-install-1e2908dc13b91103/content /etc/profile.d/postgres.sh && chmod 644 /etc/profile.d/postgres.sh && rm -rf /tmp/reemote-install-1e2908dc13b91103'
    ubuntu: Ensure PostgreSQL data directory exists. [changed: /var/lib/postgresql/16/main missing, will create]
        $ sudo mkdir -p /var/lib/postgresql/16/main
        $ sudo chmod 700 /var/lib/postgresql/16/main
        $ sudo chown postgres:postgres /var/lib/postgresql/16/main
    barrier: initialize done → 2 hosts notified
    barrier: initialize done → 2 hosts notified
  wave 3
    ubuntu: Force-restart PostgreSQL after new locales are generated. [changed: postgresql.service not running (None), will start]
        $ sudo systemctl start postgresql.service
    barrier: stat PG_VERSION → {'exit_status': 1, 'stdout': '', 'stderr': ''}
    barrier: stat PG_VERSION → {'exit_status': 1, 'stdout': '', 'stderr': ''}
  wave 4
    barrier: initdb → {'exit_status': 0, 'stdout': '', 'stderr': ''}
    barrier: initdb → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 5
    web1: Ensure PostgreSQL log directory exists. [changed: /var/lib/pgsql/data/log missing, will create]
        $ sudo mkdir -p /var/lib/pgsql/data/log
        $ sudo chmod 700 /var/lib/pgsql/data/log
        $ sudo chown postgres:postgres /var/lib/pgsql/data/log
    ubuntu: Ensure PostgreSQL log directory exists. [changed: /var/lib/postgresql/16/main/log missing, will create]
        $ sudo mkdir -p /var/lib/postgresql/16/main/log
        $ sudo chmod 700 /var/lib/postgresql/16/main/log
        $ sudo chown postgres:postgres /var/lib/postgresql/16/main/log
    web1: Configure global settings. [changed: content /var/lib/pgsql/data/postgresql.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-e8bbcade32f985fa/content
        $ sudo sh -c 'mkdir -p /var/lib/pgsql/data && cp /tmp/reemote-install-e8bbcade32f985fa/content /var/lib/pgsql/data/postgresql.conf && chmod 644 /var/lib/pgsql/data/postgresql.conf && rm -rf /tmp/reemote-install-e8bbcade32f985fa'
    ubuntu: Configure global settings. [changed: content /etc/postgresql/16/main/postgresql.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-cd477df6b1c5aed9/content
        $ sudo sh -c 'mkdir -p /etc/postgresql/16/main && cp /tmp/reemote-install-cd477df6b1c5aed9/content /etc/postgresql/16/main/postgresql.conf && chmod 644 /etc/postgresql/16/main/postgresql.conf && rm -rf /tmp/reemote-install-cd477df6b1c5aed9'
    web1: Configure global settings. [changed: content /var/lib/pgsql/data/postgresql.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-e8bbcade32f985fa/content
        $ sudo sh -c 'mkdir -p /var/lib/pgsql/data && cp /tmp/reemote-install-e8bbcade32f985fa/content /var/lib/pgsql/data/postgresql.conf && chmod 644 /var/lib/pgsql/data/postgresql.conf && rm -rf /tmp/reemote-install-e8bbcade32f985fa'
    ubuntu: Configure global settings. [changed: content /etc/postgresql/16/main/postgresql.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-cd477df6b1c5aed9/content
        $ sudo sh -c 'mkdir -p /etc/postgresql/16/main && cp /tmp/reemote-install-cd477df6b1c5aed9/content /etc/postgresql/16/main/postgresql.conf && chmod 644 /etc/postgresql/16/main/postgresql.conf && rm -rf /tmp/reemote-install-cd477df6b1c5aed9'
    web1: Configure host based authentication. [changed: content /var/lib/pgsql/data/pg_hba.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-efb8487d6cac7f7b/content
        $ sudo sh -c 'mkdir -p /var/lib/pgsql/data && cp /tmp/reemote-install-efb8487d6cac7f7b/content /var/lib/pgsql/data/pg_hba.conf && chown postgres:postgres /var/lib/pgsql/data/pg_hba.conf && chmod 600 /var/lib/pgsql/data/pg_hba.conf && rm -rf /tmp/reemote-install-efb8487d6cac7f7b'
    ubuntu: Configure host based authentication. [changed: content /etc/postgresql/16/main/pg_hba.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-83f93d5317e1550d/content
        $ sudo sh -c 'mkdir -p /etc/postgresql/16/main && cp /tmp/reemote-install-83f93d5317e1550d/content /etc/postgresql/16/main/pg_hba.conf && chown postgres:postgres /etc/postgresql/16/main/pg_hba.conf && chmod 600 /etc/postgresql/16/main/pg_hba.conf && rm -rf /tmp/reemote-install-83f93d5317e1550d'
    web1: Ensure PostgreSQL unix socket dirs exist. [changed: /var/run/postgresql missing, will create]
        $ sudo mkdir -p /var/run/postgresql
        $ sudo chmod 755 /var/run/postgresql
        $ sudo chown postgres:postgres /var/run/postgresql
    ubuntu: Ensure PostgreSQL unix socket dirs exist. [changed: /var/run/postgresql missing, will create]
        $ sudo mkdir -p /var/run/postgresql
        $ sudo chmod 2775 /var/run/postgresql
        $ sudo chown postgres:postgres /var/run/postgresql
    barrier: configure done → 2 hosts notified
    barrier: configure done → 2 hosts notified
  wave 6
    web1: Ensure PostgreSQL is started and enabled on boot. [changed: postgresql.service not running (None), will start; postgresql.service not enabled, will enable]
        $ sudo systemctl start postgresql.service
        $ sudo systemctl enable postgresql.service
    ubuntu: Ensure PostgreSQL is started and enabled on boot. [changed: postgresql.service already running; postgresql.service not enabled, will enable]
        $ sudo systemctl enable postgresql.service
    web1: Restart postgresql (handler) [changed: postgresql.service already running; postgresql.service will restart (stop, sleep 5s, start)]
        $ sudo systemctl stop postgresql.service
        $ sudo sleep 5
        $ sudo systemctl start postgresql.service
    ubuntu: Restart postgresql (handler) [changed: postgresql.service already running; postgresql.service will restart (stop, sleep 5s, start)]
        $ sudo systemctl stop postgresql.service
        $ sudo sleep 5
        $ sudo systemctl start postgresql.service
```

The two `Configure global settings.` lines per host are the two default
`global_config_options` (`unix_socket_directories`, `log_directory`), each
one `files.transform` on `postgresql.conf` — the role's lineinfile loop, faithfully.
The handler renders stop / `sleep 5` / start rather than one `systemctl restart`,
because `systemd.service(sleep=5)` reproduces the role's own `sleep:` value (#44).

Where the two families diverge inside one shared stream: Ubuntu's file order is the
reverse (Python library first, and its first apt request folds in the index refresh the
molecule playbook's pre_tasks did — hence `changed: apt update`), it carries the
`Ensure all configured locales are present.` request and the `Force-restart…` request
RedHat has no task for, its directories are the version-interpolated
`/var/lib/postgresql/16/main` + `/etc/postgresql/16/main`, and its socket directory is
`chmod 2775` (Ubuntu's `variables.yml` default) where RedHat 9 pins `755`. Both hosts
nevertheless park on the same six barriers, which is why each barrier line appears twice
and why `initialize done` reports *2 hosts notified*.

**Pass B first run** — the catalog gate in wave 0, the data plane in wave 1, on both
hosts (pass B needs no distribution read, so it is family-neutral by construction):

```text
(root)
  wave 0
    barrier: read pg_roles catalog → {'postgres': {'super': True, 'inherit': True, 'createrole': True, 'createdb': True, 'canlogin': True, 'replication': True, 'connlimit': -1, 'password': None, 'validuntil': None, 'bypassrls': True, 'config': None, 'oid': 10}}
    barrier: read pg_roles catalog → {'postgres': {'super': True, 'inherit': True, 'createrole': True, 'createdb': True, 'canlogin': True, 'replication': True, 'connlimit': -1, 'password': None, 'validuntil': None, 'bypassrls': True, 'config': None, 'oid': 10}}
  wave 1
    web1: Ensure PostgreSQL users are present. [changed: postgresql role jdoe will be created]
        $ sudo psql -U postgres -h /var/run/postgresql -Ac 'CREATE ROLE "jdoe" LOGIN NOSUPERUSER INHERIT NOCREATEDB NOCREATEROLE NOREPLICATION'
    ubuntu: Ensure PostgreSQL users are present. [changed: postgresql role jdoe will be created]
        $ sudo psql -U postgres -h /var/run/postgresql -Ac 'CREATE ROLE "jdoe" LOGIN NOSUPERUSER INHERIT NOCREATEDB NOCREATEROLE NOREPLICATION'
    web1: Ensure PostgreSQL databases are present. [changed: postgresql database exampledb will be created]
        $ sudo psql -U postgres -h /var/run/postgresql -Ac 'CREATE DATABASE "exampledb" OWNER "postgres" TEMPLATE "template0" ENCODING '"'"'UTF8'"'"' LC_COLLATE '"'"'en_US.UTF-8'"'"' LC_CTYPE '"'"'en_US.UTF-8'"'"''
    ubuntu: Ensure PostgreSQL databases are present. [changed: postgresql database exampledb will be created]
        $ sudo psql -U postgres -h /var/run/postgresql -Ac 'CREATE DATABASE "exampledb" OWNER "postgres" TEMPLATE "template0" ENCODING '"'"'UTF8'"'"' LC_COLLATE '"'"'en_US.UTF-8'"'"' LC_CTYPE '"'"'en_US.UTF-8'"'"''
    web1: Ensure PostgreSQL users are configured correctly. [changed: postgresql role jdoe will be altered (createdb)]
        $ sudo psql -U postgres -h /var/run/postgresql -Ac 'ALTER ROLE "jdoe" CREATEDB'
    ubuntu: Ensure PostgreSQL users are configured correctly. [changed: postgresql role jdoe will be altered (createdb)]
        $ sudo psql -U postgres -h /var/run/postgresql -Ac 'ALTER ROLE "jdoe" CREATEDB'
    web1: Ensure PostgreSQL users privileges are configured correctly. [changed: postgresql will grant INSERT, SELECT to jdoe]
        $ sudo psql -d exampledb -U postgres -h /var/run/postgresql -Ac 'GRANT INSERT, SELECT ON TABLE "public"."accounts" TO "jdoe"'
    ubuntu: Ensure PostgreSQL users privileges are configured correctly. [changed: postgresql will grant INSERT, SELECT to jdoe]
        $ sudo psql -d exampledb -U postgres -h /var/run/postgresql -Ac 'GRANT INSERT, SELECT ON TABLE "public"."accounts" TO "jdoe"'
```

The converged rerun — pass A drops the `initdb` wave on both hosts (six waves, not
seven: the `stat` gate now exits `0`), Ubuntu's locale-gated restart drops out with it
because the loop reports no change, and the handler wave disappears because both
checkpoints find nothing; pass B still reads the catalog (a read, not a cached value)
and reconciles to no change:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'CentOS Stream', 'family': 'RedHat', 'major': 9, 'minor': None, 'release_meta': {}}
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 4, 'release_meta': {}}
  wave 1
    barrier: FipsEnabled → False
    barrier: FipsEnabled → False
  wave 2
    web1: Ensure PostgreSQL packages are installed. [no change: all packages present]
    ubuntu: Ensure PostgreSQL Python libraries are installed. [no change: apt update skipped, cache is fresh; all packages present]
    web1: Ensure PostgreSQL Python libraries are installed. [no change: all packages present]
    ubuntu: Ensure PostgreSQL packages are installed. [no change: all packages present]
    web1: Set PostgreSQL environment variables. [no change: content already up to date (/etc/profile.d/postgres.sh)]
    ubuntu: Ensure all configured locales are present. [no change: locale en_US.UTF-8 already enabled]
    web1: Ensure PostgreSQL data directory exists. [no change: directory /var/lib/pgsql/data already exists]
    ubuntu: Set PostgreSQL environment variables. [no change: content already up to date (/etc/profile.d/postgres.sh)]
    ubuntu: Ensure PostgreSQL data directory exists. [no change: directory /var/lib/postgresql/16/main already exists]
    barrier: initialize done → 0 hosts notified
    barrier: initialize done → 0 hosts notified
  wave 3
    barrier: stat PG_VERSION → {'exit_status': 0, 'stdout': '', 'stderr': ''}
    barrier: stat PG_VERSION → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 4
    web1: Ensure PostgreSQL log directory exists. [no change: directory /var/lib/pgsql/data/log already exists]
    ubuntu: Ensure PostgreSQL log directory exists. [no change: directory /var/lib/postgresql/16/main/log already exists]
    web1: Configure global settings. [no change: content already up to date (/var/lib/pgsql/data/postgresql.conf)]
    ubuntu: Configure global settings. [no change: content already up to date (/etc/postgresql/16/main/postgresql.conf)]
    web1: Configure global settings. [no change: content already up to date (/var/lib/pgsql/data/postgresql.conf)]
    ubuntu: Configure global settings. [no change: content already up to date (/etc/postgresql/16/main/postgresql.conf)]
    web1: Configure host based authentication. [no change: content already up to date (/var/lib/pgsql/data/pg_hba.conf)]
    ubuntu: Configure host based authentication. [no change: content already up to date (/etc/postgresql/16/main/pg_hba.conf)]
    web1: Ensure PostgreSQL unix socket dirs exist. [no change: directory /var/run/postgresql already exists]
    ubuntu: Ensure PostgreSQL unix socket dirs exist. [no change: directory /var/run/postgresql already exists]
    barrier: configure done → 0 hosts notified
    barrier: configure done → 0 hosts notified
  wave 5
    web1: Ensure PostgreSQL is started and enabled on boot. [no change: postgresql.service already running; postgresql.service already enabled]
    ubuntu: Ensure PostgreSQL is started and enabled on boot. [no change: postgresql.service already running; postgresql.service already enabled]
```

```text
(root)
  wave 0
    barrier: read pg_roles catalog → {'postgres': {'super': True, 'inherit': True, 'createrole': True, 'createdb': True, 'canlogin': True, 'replication': True, 'connlimit': -1, 'password': None, 'validuntil': None, 'bypassrls': True, 'config': None, 'oid': 10}, 'jdoe': {'super': False, 'inherit': True, 'createrole': False, 'createdb': True, 'canlogin': True, 'replication': False, 'connlimit': -1, 'password': None, 'validuntil': None, 'bypassrls': False, 'config': None, 'oid': 11}}
    barrier: read pg_roles catalog → {'postgres': {'super': True, 'inherit': True, 'createrole': True, 'createdb': True, 'canlogin': True, 'replication': True, 'connlimit': -1, 'password': None, 'validuntil': None, 'bypassrls': True, 'config': None, 'oid': 10}, 'jdoe': {'super': False, 'inherit': True, 'createrole': False, 'createdb': True, 'canlogin': True, 'replication': False, 'connlimit': -1, 'password': None, 'validuntil': None, 'bypassrls': False, 'config': None, 'oid': 11}}
  wave 1
    web1: Ensure PostgreSQL users are present. [no change: postgresql role jdoe exists and does not need updates]
    ubuntu: Ensure PostgreSQL users are present. [no change: postgresql role jdoe exists and does not need updates]
    web1: Ensure PostgreSQL databases are present. [no change: postgresql database exampledb already exists with the same parameters; TEMPLATE cannot be changed on an existing database]
    ubuntu: Ensure PostgreSQL databases are present. [no change: postgresql database exampledb already exists with the same parameters; TEMPLATE cannot be changed on an existing database]
    web1: Ensure PostgreSQL users are configured correctly. [no change: postgresql role jdoe exists and does not need updates]
    ubuntu: Ensure PostgreSQL users are configured correctly. [no change: postgresql role jdoe exists and does not need updates]
    web1: Ensure PostgreSQL users privileges are configured correctly. [no change: postgresql role jdoe already has the privileges]
    ubuntu: Ensure PostgreSQL users privileges are configured correctly. [no change: postgresql role jdoe already has the privileges]
```

Convergence is the parity claim: the same six waves on both families, `apt` and `dnf`
each reporting their own packages present, the locale already enabled, and no request
left in either stream — the locale-gated restart is not merely unchanged on the rerun,
it is never planned, because `changed_hosts` finds nothing.

The Alpine host appears in no tree of either pass: no barrier record, no request line.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | A host outside the `"Ubuntu"`/`"RedHat"` families emits **nothing at all**, in both passes | the family guard is the body's opening `if`, not a `when=` on each request. `include_vars`' OS dispatch collapses to the frozen `UBUNTU_VARS` / `REDHAT_VARS` tables keyed by the `LinuxDistribution` major; Fedora and Amazon are rejected (`ValueError`) because the role's own vars dispatch skips them, and so is a Debian or Arch distribution on an Ubuntu-declared host |
| D2 | `initdb` stays in **pass A** as `act(Shell, command="sudo -u postgres …/initdb -D …", sudo=True)` | the elevation to root comes from the inventory and the drop to `postgres` is inside the command, so the doubled `sudo` is intentional. It has to sit between `initialize` and `configure`; putting it in pass B would mean a third pass |
| D3 | **The handler moves earlier** — before the users and databases | its notification union is `initialize \| configure`, both entirely inside pass A, so it runs at the end of pass A. No data request notifies, so the reordering is safe |
| D4 | The `stat` gate is an elevated `Shell` **action**, not a `FileExists` fact | the data directory is `0700 postgres`, so the unprivileged fact cannot traverse it (Ansible's `stat` ran under play-level `become`). A barrier never raises on a non-zero exit — the `Result` is data, and the exit status is the "already initialized" answer |
| D5 | The catalog re-read is **pass B's first barrier**, a reachability gate | peer authentication over the unix socket needs a live server, which only exists after pass A. It is never pass A's last barrier, because pass A runs on the root view |
| D6 | `template:` becomes a **control-side render**; `files.install` / `files.transform` take the rendered `str` | reemote has no controller filesystem paths inside a deploy. `pg_hba.conf.j2` uses the Ansible `comment` filter, registered by the shared environment; each `lineinfile` item becomes one `files.transform` on `postgresql.conf` |
| D7 | Credentials are **out of scope** | `password`/`encrypted`/`login_password`/`VALID UNTIL` are dropped and every connection rides peer auth over the unix socket as the OS `postgres` user. `login_host` is ignored (Ansible's `login_unix_socket` wins in psycopg2). `PGOPTIONS` and `no_log` are moot with no password |
| D8 | The role's implicit gates become **pydantic validation**; a duplicate user **fails fast** | the enums are `Literal` fields, an item's `name` is required, and a bad value raises `ValidationError` (a `ValueError`) while the inventory is resolved — before any host is contacted. A duplicate user name raises instead of Ansible's last-item-wins, and a `state: absent` user is not created first. `postgresql_db`'s `UTF-8` default is normalized to the catalog spelling `UTF8`; an exotic `postgresql_privs` type is rejected control-side citing #29 |
| D9 | Ubuntu's `locale_gen` loop is a **wave member**, its restart a **checkpoint read** | one `server.locale` request per locale under one name, so Ansible's single `locale_gen_result.changed` register is one `changed_hosts` lookup on the initialize report. The restart therefore rides the *next* wave with the `stat` barrier — after `initialize`'s profile and data-directory writes rather than immediately after the loop — but still before `initdb`, and the wave counts stay identical on the two families |
| D10 | The apt index refresh is **folded in from the role's molecule playbook** | `setup-Debian.yml` asks for no `update_cache`, but on a clean host the apt requests could resolve nothing without a fresh index, so the first request carries `update=True, cache_valid_time=600` — the converge playbook's own pre_task value (the `java` precedent). It is gated on the `AptUpdateStamp` fact, so a converged host issues no `apt-get update` |

## 9. Scoped out

* **The families upstream gives no `vars` file to — and the two it names but the
  project does not treat as Ubuntu.** There is no Alpine path in the role at all, so an
  Alpine host is silent (parity, not scope). Fedora and Amazon have vars files the role
  deliberately skips, and `vars/Debian-9..13.yml` (a `postgresql@<version>-main` unit)
  and `setup-Archlinux.yml` (another package set) are branches this role's `"Ubuntu"`
  family does not stand for: an Ubuntu-declared host reporting either raises instead of
  guessing.
* **`pg_createcluster`.** `setup-Debian.yml` never calls it — the cluster comes from the
  packaged defaults plus the same `initdb` gate as RedHat — so nothing is dropped here;
  the Ubuntu half needs no Debian-specific cluster-management task.
* **Credentials.** No `password`, `encrypted`, `login_password` or `VALID UNTIL`;
  every connection is peer auth over the unix socket as the OS `postgres` user (D7).
* **`fail_on_role` and the deprecated `priv` warning.** Absorbed (out of scope per
  closed issue #29); a library role does not print progress.
* **Exotic `postgresql_privs` object types.** Anything outside `table`, `schema`,
  `sequence`, `function`, `database`, `tablespace`, `default_privs` is rejected
  control-side, citing #29's deliberate scope boundary.
* **Per-host privilege switching inside one pass.** Run-as users come from the
  inventory and `run_waves` closes its host list in its own `finally`, so the root and
  `postgres` views are two passes, never a mid-run switch (§13).

--->
