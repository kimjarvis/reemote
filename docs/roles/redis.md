# redis — Redis cache role

Installs and configures the Redis caching service.

Adapted from Ansible role: [`geerlingguy.redis`](https://github.com/geerlingguy/ansible-role-redis)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | `2` on Ubuntu (`3` on RedHat) on a changing pass, `1` (`2` once converged) — one checkpoint, plus one `LinuxDistribution` read on RedHat only |
| Outputs | none — the deploy returns `None`; no other role reads redis's results |
| Extra deps | **`reemote[templates]`** (jinja2 renders `redis.conf.j2`) |
| Offline test | [`tests/roles/test_redis.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_redis.py) |
| Factory | plain (non-`async`) — the runner calls `redis(v)`; the render is control-side Python inside the body, not a barrier |

`redis` installs the Redis-compatible key-value server on Ubuntu and RedHat
hosts: `redis-server` through apt, `redis` through dnf on an Enterprise Linux 9
or older, and `valkey` — RHEL 10's own replacement for Redis, from AppStream —
on EL10 and newer. It creates the target's configuration directory
(`/etc/redis`, `redis:redis`, mode `02770` on Ubuntu and `0750` on EL9;
`/etc/valkey`, `valkey:root`, mode `0750` on EL10), writes the config from the
role's Jinja2 template (`/etc/redis/redis.conf`, mode `0640` / `0644`, or
`/etc/valkey/valkey.conf`, mode `0640`), and starts and enables the target's
service (`redis-server` / `redis` / `valkey`); a config change queues the role's
one handler, `restart redis`. The role has no command/shell tasks, and reads one
fact — `server.LinuxDistribution` — on RedHat hosts only, to tell EL9 from EL10.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with `yield from scoped("redis", redis(v))(host)`
and a run is one `run_waves` pass. The Ansible role's whole task list *and* its
handler are that single deploy, and its `defaults/main.yml` is `RedisVars`.

On Ubuntu this is a **checkpoint-only role** (design doc §18.13), as memcached
is; on RedHat it grows one extra barrier, because the RedHat half of its
`vars/<OS>.yml` tables — upstream dispatches `Debian.yml`, `RedHat.yml` and
`Archlinux.yml` on `ansible_os_family`, so Ubuntu reads the Debian one — is keyed
by *release* as well as family here. Upstream's Debian
quirk — `configure.yml` *before* `setup-Debian.yml`, so the install's immediate
start reads the managed config — is not portable onto this role: the
`redis:redis` ownership the config tasks converge on (D6) names an account the
package's postinst creates, so on a never-installed host the pre-install
`chown redis:redis /etc/redis` fails with `invalid user` (issue #120). Both
families therefore run one order, upstream's RedHat one: package, directory,
config, companion, service — the install first, so an RPM replace or backup of
a pre-existing config cannot land on the role's write, and the account the file
tasks chown to already exists (D9). The stream is:

```python
info: dict[str, Any] | None = None
if host.family == "RedHat":                    # wave 0 — the one fact, the release
    info = yield fact(LinuxDistribution)        # that picks the Redis-or-Valkey target
plan = redis_plan(hv, host.family, info)
yield from configure(plan)(host)                # five requests, install first
wave_report = yield checkpoint("configure done") # the role's only report barrier
notified = changed_hosts(wave_report, NOTIFY_RESTART)
yield from handler(notified, plan.service)(host) # the restart, or nothing
```

## 1. What it is, and where it came from

The role's tasks — and its handler — map onto reemote requests and barriers:

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `include_vars: "{{ ansible_os_family }}.yml"` | frozen `vars/<OS>.yml` tables keyed by *target* — `PACKAGE_DEFAULTS`, `SERVICES`, `CONF_DIRS`/`CONF_PATHS`, `CONF_DIR_MODES`/`CONF_MODES`, `CONF_USERS`/`CONF_GROUPS`, `PIDFILE_DIRS`, `LOGFILE_DEFAULTS`/`DBDIR_DEFAULTS`, `ENABLEREPO_DEFAULTS` — where the target is the family name on Ubuntu and EL9-and-below and `Valkey` on EL10 (D8). Keying the tables by target rather than family costs a gather only inside the RedHat arm, where the release actually separates two layouts | recipe + barrier |
| `set_fact: redis_package={{ __redis_package }}` when not defined | `RedisVars.package` defaults to `None` — "not defined" — and `redis_plan` substitutes the target's `PACKAGE_DEFAULTS` entry; an explicit `package` key wins, as the extra variable won over the `set_fact` | recipe |
| `file: dest=/etc/redis state=directory mode={{ redis_conf_dir_mode }}` | `files.directory(path=plan.conf_dir, user=plan.conf_user, group=plan.conf_group, mode=plan.dir_mode)` — `/etc/redis` `redis:redis` `02770` (setgid, normalizes to the canonical int `2770`) on Ubuntu and `/etc/valkey` `valkey:root` `0750` on EL10; the task carries no `notify`, so its change never restarts the daemon | covered |
| `template: redis.conf.j2 dest=/etc/redis/redis.conf mode={{ redis_conf_mode }}` `notify: restart redis` | control-side Jinja2 render → `files.install(dest=plan.conf_path, user=plan.conf_user, group=plan.conf_group, mode=plan.conf_mode)` + `files.file` metadata companion; both names notify | recipe |
| `apt:` (`setup-Debian.yml`, no `update_cache`) / `package: enablerepo=` (`setup-RedHat.yml`) | one `"Install Redis"` request on the family's manager: `apt.packages(packages=(plan.package,))` — *no* `apt.update`, unlike memcached's — or `dnf.packages(packages=(plan.package,), enable_repos=plan.enable_repos)`, the repo tuple from `ENABLEREPO_DEFAULTS` (`("epel",)` on EL9, `()` on EL10, empty omitting the flag as `default(omit, true)` does) | covered |
| `service: name={{ redis_daemon }} state=started enabled={{ redis_enabled }}` | `systemd.service(service=plan.service, running=True, enabled=plan.enabled)` — the target's unit from `SERVICES` (`redis-server` / `redis` / `valkey`) | covered |
| `handlers/main.yml: restart redis` (`service: state=restarted`) | `wave_report = yield checkpoint("configure done")` → `changed_hosts(…, NOTIFY_RESTART)` → `restart_handler(notified, plan.service)` | barrier |

The task mapping itself needed no library extension — every task landed on a
shipped operation, and the EL10 gap is a *packaging* gap, not a missing module.
Nor is there an `act` or `control` barrier: the only read is the RedHat arm's
`fact(LinuxDistribution)`, which resolves the target before a single request is
built, so everything downstream stays a pure function of variables plus that one
value. The first
*live* two-pass run did, however, expose one probe gap — a managed file behind
a non-traversable service directory (`02770` on Ubuntu, `0750` on RedHat) reads
as absent to the unprivileged idempotence probe, so the config re-installs on
every real-host run — filed as
[issue #70](https://github.com/kimjarvis/reemote/issues/70) and now closed: an
existence read that comes back absent to the login user is checked against the
nearest existing ancestor directory's search bit, and a directory the login
cannot traverse turns the answer into an elevated re-probe — only a negative
*elevated* answer reads as absent. `SimulatedHost` models the same denial
(`login_path_visible`), so the offline suite pins it.

## 2. Install

```bash
pip install "reemote[templates]"   # or: uv add "reemote[templates]"
```

`jinja2` is the only extra: the config is rendered from the role's bundled
`redis.conf.j2` (four `if` guards and three `for` loops), which a plain f-string
cannot reproduce. The import enters only through `reemote.roles._render`,
*inside* `render_redis_conf`, so `import reemote.roles` stays clean without the
extra and a missing `jinja2` surfaces at render time rather than at import time.

SSH access to each target host with the key named in its `connection`, and
passwordless sudo (or a `privilege` section in the inventory): every request
carries `sudo=True`, because reemote has no play-level `become`. The config
write is a spool-and-install (`files.install`), so the transfer itself never
elevates; the service-owned config (`0640` on Ubuntu and EL10, `0644` on EL9)
converges through the content fact's two-tier elevated read-back.
--->

::: reemote.roles.redis
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - redis

**Variables:**

### Role variables (`defaults/main.yml`)

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `package` | `str` \| `None` | `None` — "not defined", so the target's `vars/<OS>.yml` entry applies: `redis-server` (Ubuntu), `redis` (RedHat up to EL9), `valkey` (RedHat from EL10) | `redis_package` |
| `enabled` | `bool` | `True` — the unit's boot-time state | `redis_enabled` |
| `port` | `int` | `6379` (`port`) | `redis_port` |
| `bind_interface` | `str` | `127.0.0.1` (`bind`) | `redis_bind_interface` |
| `unixsocket` | `str` | `""` — empty renders no `unixsocket` line, as the `{% if %}` guard does | `redis_unixsocket` |
| `timeout` | `int` | `300` (`timeout`) | `redis_timeout` |
| `loglevel` | `debug` \| `verbose` \| `notice` \| `warning` | `notice` (`loglevel`) | `redis_loglevel` |
| `logfile` | `str` \| `None` | `None` — the target's `LOGFILE_DEFAULTS` entry: `/var/log/redis/redis-server.log` (Ubuntu, EL9), `/var/log/valkey/valkey.log` (EL10) (`logfile`) | `redis_logfile` |
| `databases` | `int` | `16` (`databases`) | `redis_databases` |
| `save` | `tuple[str, …]` | `("900 1", "300 10", "60 10000")` — one `save` line each; an empty tuple disables snapshot persistence | `redis_save` |
| `rdbcompression` | `yes` \| `no` | `yes` (`rdbcompression`) | `redis_rdbcompression` |
| `dbfilename` | `str` | `dump.rdb` (`dbfilename`) | `redis_dbfilename` |
| `dbdir` | `str` \| `None` | `None` — the target's `DBDIR_DEFAULTS` entry: `/var/lib/redis` (Ubuntu, EL9), `/var/lib/valkey` (EL10) (`dir`) | `redis_dbdir` |
| `maxmemory` | `int` | `0` — falsy renders no maxmemory block, as the `{% if %}` gate does | `redis_maxmemory` |
| `maxmemory_policy` | `str` | `noeviction` (`maxmemory-policy`) | `redis_maxmemory_policy` |
| `maxmemory_samples` | `int` | `5` (`maxmemory-samples`) | `redis_maxmemory_samples` |
| `appendonly` | `yes` \| `no` | `no` (`appendonly`) | `redis_appendonly` |
| `appendfsync` | `always` \| `everysec` \| `no` | `everysec` (`appendfsync`) | `redis_appendfsync` |
| `includes` | `tuple[str, …]` | `()` — one `include` line each | `redis_includes` |
| `requirepass` | `str` | `""` — empty renders no `requirepass` line | `redis_requirepass` |
| `disabled_commands` | `tuple[str, …]` | `()` — one `rename-command <cmd> ""` line each | `redis_disabled_commands` |
| `extra_config` | `str` | `""` — raw lines appended at the end of the config | `redis_extra_config` |
| `enablerepo` | `str` \| `None` | `None` — the target's `ENABLEREPO_DEFAULTS` entry: `epel` on EL9, `""` on Ubuntu and EL10. Live only on the RedHat install request, as `dnf.packages(enable_repos=…)`; empty omits the flag (D4, D8) | `redis_enablerepo` |

<!---
Precedence is `model defaults < inventory role mapping < overrides`. Validation is
fail-fast at `resolve_vars`, before any host is contacted: `package`,
`bind_interface`, `logfile`, `dbfilename` and `dbdir` must be null or a
non-empty string (`package: None` means "the target's table entry", D2);
`loglevel`, `rdbcompression`, `appendonly` and `appendfsync` are
`Literal` enums over the values the README and the config file itself accept;
sequences are `tuple`s (a JSON list arrives normalized to one, the hashability
rule). A wrongly typed value is a pydantic `ValidationError` — a
`ValueError`, so the runner maps it. A key naming no field in the role mapping,
such as `packagez`, raises `RoleVarsError` naming the valid keys. Plain `int`
fields keep pydantic's lax coercion — `"6380"` is accepted as `6380` — the
repo-wide convention (memcached's `port` behaves the same) and the render is
identical either way (D5).

## 5. Run it

The role is library code; `examples/roles/redis.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json` from the current working directory,
resolves the role's variables (the defaults overlaid with the entry's
`redis` role mapping, then the call-site `overrides`), wraps the deploy built
from the `redis` factory in the SELinux prerequisite an enforcing Enterprise
Linux host needs for the demo port, and drives it with `run_waves` — a
`dry=True` preview, then the real apply — printing the wave tree each time:

```python
from reemote import dnf, fact, files, op, resolve_vars, run_waves, selinux, validate_inventory
from reemote.roles import RedisVars, redis

DEMO_PORT = 6380
REDIS_SE_TYPE = "redis_port_t"
SEMANAGE_PACKAGE = "policycoreutils-python-utils"
REDIS_OVERRIDES = {"port": DEMO_PORT, "save": ()}

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(RedisVars, "redis", inventory, overrides=REDIS_OVERRIDES)
    role = redis(vars_set)                                                    # plain factory

    def deploy(host):
        if host.family == "RedHat":                                           # SELinux hosts only
            yield op(dnf.packages,
                     name="Install the SELinux port labeller",
                     packages=(SEMANAGE_PACKAGE,), sudo=True)
            yield fact(files.FileExists, "/usr/sbin/semanage")                # plan-time gate
            yield op(selinux.port,
                     name=f"Allow the daemon to bind tcp/{DEMO_PORT}",
                     protocol="tcp", port_num=DEMO_PORT,
                     se_type=REDIS_SE_TYPE, sudo=True)
        yield from role(host)

    report, _hosts = await run_waves(inventory, deploy, dry=True)            # parks at the first barrier
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)                      # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/redis.py
```

The call-site `REDIS_OVERRIDES` move the listen port to `6380` and disable
snapshot persistence, so the demonstration writes a config that visibly
differs from the packaged default and the `restart redis` handler has
something to fire on. On an enforcing Enterprise Linux host the port override
needs one more step, which is the example's business and not the role's: the
daemon runs in the SELinux `redis_t` domain, whose stock policy grants
`name_bind` only on ports labelled `redis_port_t` (`6379` and the TLS and
sentinel ports), so an unlabelled `6380` fails at service start with
`Could not create server TCP listening socket 127.0.0.1:6380: bind: Permission
denied` and an AVC denial against `unreserved_port_t` — on EL9's Redis and
EL10's Valkey alike (the demo's AlmaLinux 10 keeps the Redis policy: its
`/usr/bin/valkey-server` is labelled `redis_exec_t`, and `semanage port -ln`
still lists `redis_port_t tcp 6379, 16379, 26379`). Hence the prerequisite:
three requests, install the package that ships `/usr/sbin/semanage`, park on
`fact(files.FileExists, "/usr/sbin/semanage")`, then label `tcp/6380`. The middle
barrier is load-bearing — `selinux.port` is not a blind write, it reads the port
table through `semanage`, which on a bare image the deploy has only just
installed. A dry preview never applies, so planning the label in the same wave as
the install shells a missing binary (`exit 127`) and aborts the pass on that host;
with the park, the preview stops before the read and the apply phase lands the
label one wave later. It is the haproxy example's prerequisite, barrier and all.
The guard reads `host.family`, so Ubuntu (AppArmor, no such label) and any
off-target host see the waves below unchanged, and the undo pass drops the label
again — the `semanage` package stays, a distro tool the host may well have had
before (and which the label's own removal runs). The same split, an SELinux
exemption the role never makes, is the solr example's
`selinux.permissive_domain` prerequisite.

The `dry=True` pass is *not* empty on Ubuntu: the role's
first items are requests, so the dry run plans all five configure requests
and then parks on the checkpoint barrier (`barrier: configure done → unknown
until run`) — the notification read needs a real apply report, so the handler
wave stays unplanned, exactly like Ansible's `--check` skipping handlers. A
RedHat host plans only the labeller install, then parks on its `FileExists`
barrier; neither the label, its `LinuxDistribution` read nor its own configure
requests can be planned before the install has landed. Nothing is applied.

**Run the program twice.** The second offline pass must report no change on
every target host: the package is installed, the config directory carries the
target's mode, the config is byte-identical with the daemon's own metadata (the
target's `0640`/`0644`), the service is running and enabled — and the
checkpoint notifies nobody, so the handler wave never appears. That is the
migration's idempotence claim, and the offline suite asserts it on all three
targets. On a *live* Ubuntu host the second pass converges for the same
reason:
`dpkg` re-owns `/etc/redis` to `redis:redis 02770`, so the unprivileged
idempotence probe cannot traverse into the directory and reads the managed file
as absent — issue #70's gate catches that and re-probes elevated, where the file
is visible. The elevated re-probe is pinned offline by
`tests/roles/test_redis.py`, not by a live run.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so the shape below is what the test pins:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | Ubuntu: nothing but the five `configure` requests and `checkpoint("configure done")`. RedHat: `fact(LinuxDistribution)` | the family alone picks Ubuntu's names, so its whole task list is one pure request wave; the RedHat host has to learn its release before it can name a package (D8) |
| 1 | `configure` (RedHat) + `handler` (Ubuntu): `apt.packages((plan.package,))` *or* `dnf.packages((plan.package,), enable_repos=plan.enable_repos)`, then `files.directory(plan.conf_dir, plan.conf_user:plan.conf_group, mode=plan.dir_mode)`, `files.install(plan.conf_path, …)` + `files.file(mode=plan.conf_mode)` companion, `systemd.service(plan.service, running=True, enabled=…)`, then `checkpoint("configure done")` on the RedHat side | every input is a resolved variable or a target-table entry frozen at the barrier, in the one shared order (package **before** the file tasks on both families, so the D6 ownership names an account the install created, D9); the checkpoint reads the outcome |
| 2 | `handler`: `restart_handler(notified, plan.service)` on the RedHat host — a request only where the checkpoint selected it | the role's one `notify:` channel; an empty notification set emits no request, so a converged pass has no handler wave at all |

Five rules are load-bearing:

* **One checkpoint everywhere, one fact on RedHat only.** The vars split by OS
  family, so `include_vars` collapses to frozen tables and Ubuntu needs no read
  at all (the memcached precedent). Inside the RedHat arm, though, the target
  depends on the *release*, which `host.family` cannot give and no variable may
  smuggle past the determinism guard — so the major version rides a
  `fact(LinuxDistribution)` read, exactly as the java and zabbix-agent roles
  read theirs. It is the only `fact`, it sits ahead of every request, and the
  RedHat host therefore keeps three waves on a changing pass against Ubuntu's
  two (§18.13): the extra wave is the read, not a speculative barrier.
* **One order on both families, inside the wave.** `tasks/main.yml` configures
  after `setup-RedHat.yml` — an RPM install may replace or back up a
  pre-existing config — and before `setup-Debian.yml`, so the install's
  immediate start reads the managed config (the README's example: hosts with
  IPv6 disabled). Upstream's Debian order is safe only because its file tasks
  leave the ownership at the implicit `root:root`; with the D6 `redis:redis`
  target it chowns to an account `redis-tools`' postinst has not yet created
  on a never-installed host, and the sweep's fresh Ubuntu 26.04 answered
  `chown: invalid user: 'redis:redis'` (issue #120). The migration therefore
  runs the RedHat sequence on both families — package → directory → config →
  companion → service — as deviation D9; the test pins it, and the request
  *names* are identical across the two, so the notification channel never
  forks.
* **Two waves of work, one barrier each.** The checkpoint must immediately
  follow the stage it reports on (§4.3); the handler wave's entries would be
  invisible to a second checkpoint, and nothing after the restart reads a
  report. The RedHat host's leading fact read closes a wave of its own, which
  is why its two work waves are numbered 1 and 2 instead of 0 and 1.
* **The companion is a first-pass no-op by design, and it notifies.**
  `files.install` writes content *and* metadata, so `files.file` changes
  nothing until a later pass finds drift: content byte-identical but mode
  `0600` → install reports no change (its idempotence is content-only) and the
  companion re-applies the target's mode — and, like Ansible's template module
  reporting a change on owner/group/mode drift, its notification fires the
  restart too (D3). Conversely the *directory* task changed nothing in the
  notify channel: a mode drift converges silently, because the role puts no
  `notify` on it.
* **The handler entry is the library's generated name.** The log line is
  `Restart redis-server (handler)` on Ubuntu, `Restart redis (handler)` on
  EL9 and `Restart valkey (handler)` on EL10 — `restart_handler`'s default label
  over the target's unit, not a request the role names — and `changed_hosts`
  matches the *notifying* names
  (`Configure Redis`, `Set Redis configuration attributes`) exactly; the
  package and service tasks carry no `notify` in the role, so their changes
  never restart the daemon.

A host whose `family` is outside `TARGET_FAMILIES` (`"Ubuntu"`, `"RedHat"`)
returns before its first `yield`: no requests, no barriers, no report lines —
an Alpine entry in a shared inventory is never contacted, exactly as upstream
ships no Alpine branch.

## 7. Transcript

From `tests/roles/test_redis.py`, against the two simulated target hosts — the Ubuntu host and a RedHat host whose `LinuxDistribution` seam reports AlmaLinux 9 — plus an Alpine entry the role never touches. No between-pass bridge is needed — the simulation's own mutators maintain every seam the second pass reads. Dry preview first: Ubuntu plans all five configure requests and finds its checkpoint unknown, while the RedHat host parks on its one read and plans nothing — its requests cannot be built until the release is known. Nothing is applied:

```text
(root)
  wave 0
    ubuntu: Install Redis            [changed: 1 package(s) to install]
    ubuntu: Ensure Redis configuration directory [changed: /etc/redis missing, will create]
    ubuntu: Configure Redis          [changed: content /etc/redis/redis.conf is absent, will install]
    ubuntu: Set Redis configuration attributes [changed: /etc/redis/redis.conf missing, will create; parent /etc/redis missing, will create]
    ubuntu: Ensure Redis is started and enabled [changed: redis-server.service not running (None), will start; redis-server.service not enabled, will enable]
    barrier: configure done → unknown until run
    barrier: LinuxDistribution → unknown until run
```

Fresh hosts, real apply — `web1` is the RedHat host. Its stream spends wave 0 on the distribution read, so its requests, its checkpoint and its handler land **one global wave behind** Ubuntu's, and both hosts run the same install-first ordering:

```text
(root)
  wave 0
    ubuntu: Install Redis            [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install redis-server
    ubuntu: Ensure Redis configuration directory [changed: /etc/redis missing, will create]
        $ sudo mkdir -p /etc/redis
        $ sudo chmod 2770 /etc/redis
        $ sudo chown redis:redis /etc/redis
    ubuntu: Configure Redis          [changed: content /etc/redis/redis.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-862d2769988f5147/content
        $ sudo sh -c 'mkdir -p /etc/redis && cp /tmp/reemote-install-862d2769988f5147/content /etc/redis/redis.conf && chown redis:redis /etc/redis/redis.conf && chmod 640 /etc/redis/redis.conf && rm -rf /tmp/reemote-install-862d2769988f5147'
    ubuntu: Set Redis configuration attributes [no change: file /etc/redis/redis.conf already exists]
    ubuntu: Ensure Redis is started and enabled [changed: redis-server.service not running (None), will start; redis-server.service not enabled, will enable]
        $ sudo systemctl start redis-server.service
        $ sudo systemctl enable redis-server.service
    barrier: configure done → 1 host notified
    barrier: LinuxDistribution → {'name': 'AlmaLinux', 'family': 'RedHat', 'major': '9', 'minor': '6', 'release_meta': {'ID': 'almalinux', 'VERSION_ID': '9.6'}}
  wave 1
    ubuntu: Restart redis-server (handler) [changed: redis-server.service already running; redis-server.service will restart]
        $ sudo systemctl restart redis-server.service
    web1: Install Redis            [changed: 1 package(s) to install]
        $ sudo dnf install -y --enablerepo=epel redis
    web1: Ensure Redis configuration directory [changed: /etc/redis missing, will create]
        $ sudo mkdir -p /etc/redis
        $ sudo chmod 750 /etc/redis
        $ sudo chown redis:redis /etc/redis
    web1: Configure Redis          [changed: content /etc/redis/redis.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-862d2769988f5147/content
        $ sudo sh -c 'mkdir -p /etc/redis && cp /tmp/reemote-install-862d2769988f5147/content /etc/redis/redis.conf && chown redis:redis /etc/redis/redis.conf && chmod 644 /etc/redis/redis.conf && rm -rf /tmp/reemote-install-862d2769988f5147'
    web1: Set Redis configuration attributes [no change: file /etc/redis/redis.conf already exists]
    web1: Ensure Redis is started and enabled [changed: redis.service not running (None), will start; redis.service not enabled, will enable]
        $ sudo systemctl start redis.service
        $ sudo systemctl enable redis.service
    barrier: configure done → 2 hosts notified
  wave 2
    web1: Restart redis (handler)  [changed: redis.service already running; redis.service will restart]
        $ sudo systemctl restart redis.service
```

The rerun — both barriers re-run (the checkpoint reads the wave, the fact re-reads
the machine), every request on **both** hosts is a no-op, and the handler waves
disappear:

```text
(root)
  wave 0
    ubuntu: Install Redis            [no change: all packages present]
    ubuntu: Ensure Redis configuration directory [no change: directory /etc/redis already exists]
    ubuntu: Configure Redis          [no change: content already up to date (/etc/redis/redis.conf)]
    ubuntu: Set Redis configuration attributes [no change: file /etc/redis/redis.conf already exists]
    ubuntu: Ensure Redis is started and enabled [no change: redis-server.service already running; redis-server.service already enabled]
    barrier: configure done → 0 hosts notified
    barrier: LinuxDistribution → {'name': 'AlmaLinux', 'family': 'RedHat', 'major': '9', 'minor': '6', 'release_meta': {'ID': 'almalinux', 'VERSION_ID': '9.6'}}
  wave 1
    web1: Install Redis            [no change: all packages present]
    web1: Ensure Redis configuration directory [no change: directory /etc/redis already exists]
    web1: Configure Redis          [no change: content already up to date (/etc/redis/redis.conf)]
    web1: Set Redis configuration attributes [no change: file /etc/redis/redis.conf already exists]
    web1: Ensure Redis is started and enabled [no change: redis.service already running; redis.service already enabled]
    barrier: configure done → 0 hosts notified
```

Note the install order inside each host's run of its wave: `apt-get install
redis-server` (and the `dnf install` on `web1`) comes *first*, so the service
account the file tasks chown to — created by the package's own postinst —
already exists when they run (D9, the fix for issue #120's
`chown: invalid user: 'redis:redis'`). The install's immediate daemon start
therefore reads the packaged default config; the role's rendered file lands
right after it, and the handler restart moves the daemon onto the managed
config. The target tables then show
through cleanly: `chmod 2770`/`640` and `redis-server.service` on Ubuntu,
`chmod 750`/`644` and `redis.service` on RedHat. The mode-drift pass — content
untouched, stat mode pushed to `600` — isolates the companion's purpose on either
target: `Configure Redis` stays `[no change: content already up to date]` while
`Set Redis configuration attributes [changed: …]` converges the target's mode
(`0640`/`0644`) and notifies the handler.

The same inventory with the RedHat host's seam set to AlmaLinux 10 keeps the shape
and changes every name: still a RedHat host, still dnf with the install first and
the identical request names, but the package, unit, paths, modes and rendered
config all come from the Valkey target — and no `--enablerepo` rides the
transaction, because the package is in AppStream and a repository id the host has
not configured would fail the whole install (D8):

```text
(root)
  wave 0
    ubuntu: Install Redis            [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install redis-server
    ubuntu: Ensure Redis configuration directory [changed: /etc/redis missing, will create]
        $ sudo mkdir -p /etc/redis
        $ sudo chmod 2770 /etc/redis
        $ sudo chown redis:redis /etc/redis
    ubuntu: Configure Redis          [changed: content /etc/redis/redis.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-862d2769988f5147/content
        $ sudo sh -c 'mkdir -p /etc/redis && cp /tmp/reemote-install-862d2769988f5147/content /etc/redis/redis.conf && chown redis:redis /etc/redis/redis.conf && chmod 640 /etc/redis/redis.conf && rm -rf /tmp/reemote-install-862d2769988f5147'
    ubuntu: Set Redis configuration attributes [no change: file /etc/redis/redis.conf already exists]
    ubuntu: Ensure Redis is started and enabled [changed: redis-server.service not running (None), will start; redis-server.service not enabled, will enable]
        $ sudo systemctl start redis-server.service
        $ sudo systemctl enable redis-server.service
    barrier: configure done → 1 host notified
    barrier: LinuxDistribution → {'name': 'AlmaLinux', 'family': 'RedHat', 'major': '10', 'minor': '3', 'release_meta': {'ID': 'almalinux', 'VERSION_ID': '10.3'}}
  wave 1
    ubuntu: Restart redis-server (handler) [changed: redis-server.service already running; redis-server.service will restart]
        $ sudo systemctl restart redis-server.service
    web1: Install Redis            [changed: 1 package(s) to install]
        $ sudo dnf install -y valkey
    web1: Ensure Redis configuration directory [changed: /etc/valkey missing, will create]
        $ sudo mkdir -p /etc/valkey
        $ sudo chmod 750 /etc/valkey
        $ sudo chown valkey:root /etc/valkey
    web1: Configure Redis          [changed: content /etc/valkey/valkey.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-e93eefdbd64312b4/content
        $ sudo sh -c 'mkdir -p /etc/valkey && cp /tmp/reemote-install-e93eefdbd64312b4/content /etc/valkey/valkey.conf && chown valkey:root /etc/valkey/valkey.conf && chmod 640 /etc/valkey/valkey.conf && rm -rf /tmp/reemote-install-e93eefdbd64312b4'
    web1: Set Redis configuration attributes [no change: file /etc/valkey/valkey.conf already exists]
    web1: Ensure Redis is started and enabled [changed: valkey.service not running (None), will start; valkey.service not enabled, will enable]
        $ sudo systemctl start valkey.service
        $ sudo systemctl enable valkey.service
    barrier: configure done → 2 hosts notified
  wave 2
    web1: Restart valkey (handler) [changed: valkey.service already running; valkey.service will restart]
        $ sudo systemctl restart valkey.service
```

Its rerun converges the same way — `all packages present`, the config
byte-identical `valkey:root 0640`, `valkey.service` running and enabled, nobody
notified — and the Alpine host appears in no tree at all: no barrier record, no
request line.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | `ansible_managed` is frozen to the literal `Ansible managed` | Ansible's ansible.cfg default is a *timestamped* string ("Ansible managed: `<file>` modified on `<date>`…"), which would rewrite the config on every run and fire the restart handler forever; the frozen header keeps it byte-stable (the php/memcached migration's precedent) |
| D2 | The `include_vars`/`set_fact` pair collapses to per-target tables and one field | `__redis_package` becomes `RedisVars.package` — left unset (`None`) it resolves to the target's `PACKAGE_DEFAULTS` entry, the README documenting `redis_package` as user-overridable — while `redis_daemon`, the two paths and the two modes are `vars/<OS>.yml` entries the role never documents as overrides, so they are frozen `SERVICES`/`CONF_*` tables keyed by target (D8) |
| D3 | A `files.file` metadata companion is **added**, and its name **notifies** | `files.install`'s idempotence is content-only, so an owner/mode `0640` drift on unchanged content would never converge; Ansible's template module reports a change on owner/group/mode drift too, so the companion joins `NOTIFY_RESTART` (the java/memcached companion precedent) |
| D4 | The Archlinux path stays scoped out, and RedHat becomes a target | a Phase 0 decision widened to the two families the upstream vars tables ship. `redis_enablerepo` is now live — it threads `dnf.packages(enable_repos=…)` on the RedHat install only, and is omitted when empty exactly as Ansible's `default(omit, true)` did (the git role's precedent). Archlinux stays out: reemote ships no pacman |
| D5 | Type gates move to `RedisVars`, and the family guard to the body's opening `if` | a wrongly typed variable is a pydantic rejection at `resolve_vars` time, before any host is contacted — but lax-mode int coercion (`"6380"` → `6380`) is *wider* than a strict `isinstance` gate, the repo-wide convention (memcached's `port` behaves the same); an off-target host emits nothing at all, no `when:` and no `[skipped]` lines |
| D6 | The config file **and directory** are managed as `redis:redis` (`valkey:root` on EL10), not the template task's implicit `root:root` | the packaged unit runs `User=redis` (`User=valkey` on EL10), so a root-owned `0640` config is unreadable to the daemon — proven on the live demo host, where a re-`chown` to root made the next handler restart fail with `Fatal error, can't open config file '/etc/redis/redis.conf': Permission denied`. `redis:redis` is also the end state the packaging itself converges to (`dpkg` re-owns `/etc/redis` on install, the EL package owns its shipped `redis.conf` `redis:redis`), and EL10's Valkey RPM and its tmpfiles.d entry own `/etc/valkey` and `valkey.conf` as `valkey:root 750`/`640` — which is what the role converges on. The upstream role's owner-less template task never reverts any of it once the package has set it |
| D7 | One bundled template serves every target | upstream ships a single `templates/redis.conf.j2` whose `pidfile` line reads `{{ redis_daemon }}`, so `include_vars` was already the family mechanism; `render_redis_conf` passes the target's `SERVICES` entry and `PIDFILE_DIRS` directory into that one context, so Ubuntu renders `redis-server.pid`, RedHat `redis.pid` and EL10 `/run/valkey/valkey.pid` — the Valkey unit's own `RuntimeDirectory` — from byte-identical template text |
| D8 | The RedHat arm dispatches by Enterprise Linux release, which upstream never did | RHEL 10 and its rebuilds retired Redis: `dnf install redis` fails with `Unable to find a match: redis`, while `valkey` — the distribution's own Redis-compatible server, from AppStream — resolves. The Redis name therefore stays the EL9-and-below answer and from `VALKEY_MIN_MAJOR` up the target is `Valkey`: package, unit, `/etc/valkey/valkey.conf` and the log/pidfile/data paths become the Valkey tables, and `enablerepo` defaults to empty because the package needs no extra repository. The dispatch is the role's one fact — `fact(LinuxDistribution)`, RedHat only, since a major version is not derivable from `host.family` — and it costs the RedHat stream one wave of offset (§6) and one error path: a read whose major version is unreadable, or whose reported family contradicts the inventory, fails at the barrier before any request |
| D9 | The Debian path installs **before** configuring, which upstream did not do | upstream runs `configure.yml` ahead of `setup-Debian.yml` so the install's immediate start reads the managed config — safe only because its file tasks leave the ownership at the implicit `root:root`. With the D6 `redis:redis` ownership, the account being `redis-tools`' postinst creation, that order asks for `chown redis:redis /etc/redis` on a never-installed host and fails with `chown: invalid user: 'redis:redis'` — what the verification sweep hit on a fresh Ubuntu 26.04 (issue #120). The RedHat sequence satisfies D6 unconditionally: after the install the account, the re-owned directory and the `dpkg-statoverride` `640 redis:redis` conffile are in place, and the role's file tasks converge on top; on a first install the daemon starts once against the packaged default and the handler restart moves it to the rendered config |

## 9. Scoped out

* **Archlinux branch** (`vars/Archlinux.yml`, `tasks/setup-Archlinux.yml`): the
  upstream role names it, but reemote ships no pacman module, so an Archlinux
  host falls to the family guard and emits nothing.
* **Any other family** — Alpine included: upstream ships no `vars/Alpine.yml`
  and no Suse/Debian-derivative table beyond the two, so the target set is
  exactly `TARGET_FAMILIES` and every other host is silently skipped (§6).
* **`redis_ver` / build-from-source** and the role's galaxy CI scaffolding:
  never part of the default task path.
* **Sentinel** (`valkey-sentinel` on EL10, `redis-sentinel` elsewhere): like
  upstream, the role manages one server — one package, one unit, one config
  file. A host that needs sentinel composes the requests itself.
* **SELinux port labelling**: the upstream task list mapped above has no
  `seport`/`semanage` step, so the role never touches the policy. A non-default
  `port` on an enforcing Enterprise Linux host therefore needs the
  `selinux.port` request the example makes ahead of the role — an operator step,
  and out of the migration's scope (§5).
--->
