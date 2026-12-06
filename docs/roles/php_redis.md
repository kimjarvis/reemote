# php_redis — PHP Redis (PhpRedis) extension role

Installs the PhpRedis extension for PHP.

Adapted from Ansible role: [`geerlingguy.php-redis`](https://github.com/geerlingguy/ansible-role-php-redis)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | 3 changed / 2 converged, **on both families** (there is no repository step to add one) |
| Outputs | none — the body returns `None` on every path |
| Extra deps | none — the role ships no templates and renders nothing |
| Offline test | [`tests/roles/test_php_redis.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_php_redis.py) |

`php_redis` installs the PhpRedis extension package — the one task on the
upstream role's default path — and runs the two handlers that task notifies:
`restart webserver`, then the chained `restart php-fpm`.

Like `php_mysql` and `php_memcached`, this is a **handler-carrying dependency**
role. Upstream ships no `handlers/main.yml` at all: its `notify` reached into the
declared dependency
[`geerlingguy.php`](https://github.com/geerlingguy/ansible-role-php) for both
handlers, which is exactly the cross-role handler resolution reemote has no
registry for. The role carries the handlers' effective behaviour itself — the two
daemon names with the dependency's per-family defaults, and the three upstream
gates (`enable_webserver`, `enable_php_fpm`, `fpm_state == 'started'`). It
differs from its two siblings in three ways: its RedHat `php_enablerepo` default is
the literal `epel` up to EL9 rather than an empty string, so the `--enablerepo` flag
ships **on** there (D3); its RedHat package name — and that repository scope —
follow the Enterprise Linux release, because EL10 does not build the series
upstream named and carries its successor in AppStream (D8); and it has an opt-in
build-from-source branch that this migration scopes out and rejects rather than
ignoring (D4).

```python
hv = v.for_host(host)
if host.family not in TARGET_FAMILIES:
    return
distribution = yield fact(LinuxDistribution)          # wave 0: the release read
rv = resolve_redis(hv, host.family, distribution)
yield from install(host.family, rv.packages, rv.enable_repos)(host)
report = yield checkpoint("install done")             # wave 1; this *is* the notify
notified = changed_hosts(report, NOTIFYING)
yield from handler(rv, hv, webserver_hosts, fpm_hosts)(host)   # wave 2, only if notified
```

Unlike `php_xdebug`, this role cannot `yield from` the shipped `php` role to get
its dependency: that role is Ubuntu-only and this one's RedHat half must run too,
so the two handlers are reproduced in-stream instead of imported (D2). Composing
`php` first remains the faithful way to get the *rest* of the dependency — the two
roles only overlap on the handler variables.

## 1. What it is, and where it came from

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `include_vars` OS-family dispatch (`vars/Debian.yml`, `vars/RedHat.yml`) | the body's opening family check + one `host.family` branch in `resolve_redis`/`install` | recipe (D1) |
| `set_fact: php_redis_package` (unless already defined) | `PhpRedisVars.package` — `None` falls back to the frozen name, on RedHat the release's (D8) | covered |
| `vars/RedHat.yml` on Enterprise Linux 9 and 10 | `redhat_package()` — `php-pecl-redis5` below `PHP_REDIS6_MIN_MAJOR`, `php-pecl-redis6` from it up; `redhat_enablerepo()` — `epel` below it, nothing from it up | deviation (D8) |
| `apt: name={{ php_redis_package }}` (`when: os_family == 'Debian'`) | `op(apt.packages, packages=(…, ), sudo=True)` under the upstream task name | covered |
| `yum: name={{ php_redis_package }} enablerepo={{ php_enablerepo }}` (`when: os_family == 'RedHat'`) | `op(dnf.packages, packages=(…, ), enable_repos=…, sudo=True)` under the upstream task name | covered |
| `php_enablerepo: "remi,epel"` (comma-separated string, default `epel` up to EL9 and empty from EL10) | `split_enablerepo` → `dnf.packages(enable_repos=("remi", "epel"))` — one `--enablerepo=<id>` per id | covered (D3, D8) |
| `notify: restart webserver` + `notify: restart php-fpm` (both handlers live in `geerlingguy.php`) | `checkpoint("install done")` → `changed_hosts` → `service_handler` ×2, webserver yielded first | recipe (D2, D5) |
| the handlers' upstream gates (`php_enable_webserver`, `php_enable_php_fpm`, `php_fpm_state == 'started'`, `php_fpm_handler_state`) | five carried variables on `PhpRedisVars` + the body's notified-set gating | deviation (D2) |
| `include_tasks: install-from-source.yml` (`when: php_redis_install_from_source`) | — | **scoped out** (D4): `true` raises at variable resolution |
| the molecule pre-task `apt: update_cache=yes` and the `redis-test.php` post-task | — | out of scope (D7) |
| the role's implicit variable assumptions | pydantic validation on `PhpRedisVars` | deviation (D6) |

No library gap blocked this migration, so none was filed. `dnf.packages` already
renders `enable_repos=` as exactly Ansible's `yum: enablerepo=` spelling (issue
[#32](https://github.com/kimjarvis/reemote/issues/32) — the *additive* flag, never
`repos=`, which would replace the repo set), and the checkpoint + `changed_hosts`
pair is the documented handler recipe. Unlike the sibling `php_memcached` role,
this one needs no `act` barrier at all: it enables no repository, so the whole
default path is two requests and two barriers.

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — the role ships no templates and renders nothing; the
package names are module constants, one per target release.

SSH access to each target host with the key named in its `connection`, and
passwordless sudo (or a `privilege` section in the inventory): both install
requests and both handler requests carry `sudo=True`, because reemote has no
play-level `become` — the role's README runs the whole play with it.

## 3. Variables

`PhpRedisVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `php_redis`
role mapping, so Ansible's `php_enablerepo` is simply `enablerepo` there.

--->

::: reemote.roles.php_redis
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - php_redis

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `package` | `str \| None` | `None` (family name) | `php_redis_package` |
| `enablerepo` | `str \| None` | `None` — the release's own answer: `epel` up to EL9, `""` from EL10. RedHat-only, **inert on Ubuntu** (D3, D8) | `php_enablerepo` |
| `install_from_source` | `bool` | `false` — `true` **raises** (D4) | `php_redis_install_from_source` |
| `default_version_debian` | `str \| None` | `None` (Ubuntu table) | `php_default_version_debian` |
| `enable_webserver` | `bool` | `true` | `php_enable_webserver` |
| `enable_php_fpm` | `bool` | `false` | `php_enable_php_fpm` |
| `webserver_daemon` | `str \| None` | `None` (`apache2`/`httpd`) | `php_webserver_daemon` |
| `fpm_daemon` | `str \| None` | `None` (`php<version>-fpm`/`php-fpm`) | `php_fpm_daemon` |
| `fpm_state` | `Literal["started","stopped","restarted","reloaded"]` | `started` | `php_fpm_state` |
| `fpm_handler_state` | `Literal["restarted","reloaded","started"]` | `restarted` | `php_fpm_handler_state` |

<!---

Precedence is `model defaults < inventory role mapping < overrides>`. The five
handler fields (D2) carry the dependency role's variables under the same bare
names `PhpVars` uses, so one operator value moves both roles when they are
composed. Validation is fail-fast, before any host is contacted:
`default_version_debian` must be dotted digits if set — the same check the `php`
role runs — the two FPM fields are `Literal`s, `package` must be non-empty,
`install_from_source` may not be `true`, and `extra="forbid"` plus
`resolve_vars`' binding report a key that names no field (which is also how the
four `php_redis_source_*` knobs are refused, D4). Note that
`default_version_debian` exists only for the handler's unit name: the Debian
*package* is a literal, so the override never moves it (D1). On RedHat the release
is what names the package and answers for the repository scope, and both come from
the barrier rather than from a variable (D8).

### 3.1 The family dispatch

| Family / release | Package (no override) | Repo scope | Install op | Handler daemons (no override) |
| --- | --- | --- | --- | --- |
| Ubuntu | `php-redis` | none (apt has no such flag) | `apt.packages` | `apache2`, `php<resolved>-fpm` |
| RedHat, EL9 and below | `php-pecl-redis5` | `enable_repos=("epel",)` by default | `dnf.packages` (+ `enable_repos`) | `httpd`, `php-fpm` |
| RedHat, EL10 and above | `php-pecl-redis6` | none by default — the package is in AppStream, and a repo id the host lacks aborts the transaction (D8) | `dnf.packages` (+ `enable_repos`) | `httpd`, `php-fpm` |

The Debian answer is a literal — no `{{ php_default_version_debian }}`
interpolation, unlike the sibling `php_mysql` role's `php8.3-mysql` — which is
why the README's `php_redis_package` override, not a version table, is the answer
to a non-default PHP series. The RedHat one is a literal too, but only upstream:
its `vars/RedHat.yml` names the **Redis 5** series, which Rocky 9 and RHEL 9 build
and EL10 does not — there the extension ships as `php-pecl-redis6`, the PhpRedis 6
series, in AppStream. `host.family` reads `"RedHat"` on both, so
`redhat_package()` dispatches on the `major` the wave-0 barrier gathered (D8);
`php-pecl-redis` itself stays one `package` override away. The same read answers
for `enablerepo`: `redhat_enablerepo()` keeps upstream's `epel` while the Redis 5
series has to come from EPEL, and drops the flag from EL10, where the package sits
in AppStream and naming a repository the host has not configured would fail the
whole transaction with `Error: Unknown repo: 'epel'`.

The distribution barrier runs on every target host either way: it resolves the
`php<version>-fpm` unit the carried FPM handler restarts (through
`php_version()`/`daemon_names()` imported from the `php` role) and the upstream
`include_vars` resolved these same variables on every host. On RedHat its answer
now decides the package and the repository scope as well — the two things in the
stream that are not family-constant.

## 5. Run it

The role is library code; `examples/roles/php_redis.py` is the runnable artifact
— a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the
role's variables (no call-site overrides — the inventory mapping is enough),
builds the deploy from the `php_redis` factory and drives it with `run_waves` — a
`dry=True` one-wave preview, then the apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import PhpRedisVars, php_redis

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(PhpRedisVars, "php_redis", inventory)
    deploy = php_redis(vars_set)                                  # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)  # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)            # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/php_redis.py
```

The `dry=True` pass parks at the role's very first item, the
`LinuxDistribution` barrier (`barrier: LinuxDistribution → unknown until run`):
the plan needs the release before it can name either the FPM unit or the RedHat
package, so the dry preview shows no request at all. A converged rerun is the
honest preview.

**Shared demo hosts.** The installing pass restarts the webserver unit
(`apache2` on Ubuntu, `httpd` on RedHat) by default — on a host where another
server owns the port that unit needs (the shipped `ubuntu` demo host runs nginx
on `:80` while apache2 serves `:8080`), set `enable_webserver: false` or point
`webserver_daemon` at the unit that actually serves, the same as an operator
setting `php_webserver_daemon`.

**Run the program twice.** The second run must report no change and queue no
restart: the package is installed, so the checkpoint names nobody and the handler
wave disappears entirely. That is the migration's idempotence claim, and the
offline suite asserts it on both families.

### 5.1 Composing this role

`examples/roles/php_redis.py` runs `php_redis` on its own. To use it as a
*component* of a larger deploy, see
[`examples/roles/composing_roles.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composing_roles.py):
a parent per-host generator embeds the role with
`yield from scoped("php_redis", php_redis(v))(host)`. The role publishes no
outputs — nothing in the corpus consumes any — so it returns `None` on every
path, the family-guard one included. Composing it *after* `php` (or `apache`) is
the deployment that mirrors the upstream dependency chain; the handler variables
then simply exist on both roles and should be set consistently. Composing
[`redis`](redis.md) first is the equivalent of the README's other suggestion —
this role installs the client extension only, never the daemon.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so the stream is three waves on the installing pass and **two** on a
settled host, identically on both families:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(LinuxDistribution)` | the version read the dependency chain performed before this role's first task; here it feeds the carried FPM unit and, on RedHat, the PhpRedis series the release packages (D1, D8) |
| 1 | `install`: `apt.packages(("php-redis",))` on Ubuntu, `dnf.packages(("php-pecl-redis5",), enable_repos=("epel",))` on RedHat up to EL9 and `dnf.packages(("php-pecl-redis6",))` with no repo scope from EL10, closed by `checkpoint("install done")` | the checkpoint **is** the play-end `notify` of both handlers: it reads the wave it just closed and names the hosts whose install changed |
| 2 | `handler`: `service_handler(notified, (webserver,), action="restarted")` then `service_handler(notified, (fpm,), action=…)` — only on the gates the variables allow | the upstream chain (`restart webserver` → `restart php-fpm`) collapses to the documented upstream-first listing: the webserver request precedes the FPM one on the same host |

Three ordering rules are load-bearing:

* **The install precedes the checkpoint, and nothing sits between them.** A
  checkpoint placed after the handler wave would read the handler's own entries
  and notify nobody.
* **There is no wave ahead of the install.** That is the structural difference
  from the sibling `php_memcached` role, whose RedHat half reads `dnf repolist`
  and shells `dnf config-manager` first; here the repository scope rides *inside*
  the transaction as `--enablerepo=epel` (D3), which is what upstream's `yum` task
  did too — up to EL9, since from EL10 the release leaves the flag off entirely
  (D8).
* **`restarted` is stateless and always reports changed** — faithful to
  Ansible's service module, and why the installing pass shows the handler lines
  even when the unit was already up. On the converged pass the checkpoint names
  nobody, `service_handler` yields no request, and the handler wave is not
  appended at all.

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` returns before its
first `yield`, so it emits no requests, no barriers and no report lines at all —
including Alpine, which the upstream role never supported.

## 7. Transcript

From `tests/roles/test_php_redis.py::test_tree_snapshot`, against a simulated
Ubuntu 24.04 host and a simulated Rocky 9 host, each with the role's default
variables. Fresh Ubuntu host, first pass:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PhpRedis extension (Debian). [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php-redis
    barrier: install done → 1 host notified
  wave 2
    ubuntu: Restart apache2 (handler) [changed: apache2.service not running (None), will start]
        $ sudo systemctl start apache2.service
```

The rerun — the distribution barrier is a real read, not a cached plan value, so
it still closes wave 0; the install converges, the checkpoint names nobody, and
**the handler wave disappears**:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PhpRedis extension (Debian). [no change: all packages present]
    barrier: install done → 0 hosts notified
```

The RedHat first pass is the same three waves — no repository read, no action,
and the default `--enablerepo` visible on the transaction line:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 0, 'release_meta': {}}
  wave 1
    rocky: Install PhpRedis extension (RedHat). [changed: 1 package(s) to install]
        $ sudo dnf install -y --enablerepo=epel php-pecl-redis5
    barrier: install done → 1 host notified
  wave 2
    rocky: Restart httpd (handler)  [changed: httpd.service not running (None), will start]
        $ sudo systemctl start httpd.service
```

and it converges to two waves exactly like Ubuntu:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 0, 'release_meta': {}}
  wave 1
    rocky: Install PhpRedis extension (RedHat). [no change: all packages present]
    barrier: install done → 0 hosts notified
```

The same RedHat slot one major up — the tree of
`test_el10_redhat_host_installs_the_redis6_series`, whose host keeps the name
`rocky` and only moves its distribution seam — is the same three waves with a
different package and no repository flag on the transaction line (D8):

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'AlmaLinux', 'family': 'RedHat', 'major': 10, 'minor': 0, 'release_meta': {}}
  wave 1
    rocky: Install PhpRedis extension (RedHat). [changed: 1 package(s) to install]
        $ sudo dnf install -y php-pecl-redis6
    barrier: install done → 1 host notified
  wave 2
    rocky: Restart httpd (handler)  [changed: httpd.service not running (None), will start]
        $ sudo systemctl start httpd.service
```

With `enablerepo: ""` the dnf line loses the flag
(`sudo dnf install -y php-pecl-redis5`), which is also what an EL10 host gets by
default now, with `enablerepo: "remi,epel"` it becomes
`sudo dnf install -y --enablerepo=remi --enablerepo=epel php-pecl-redis5`, and
with `enable_php_fpm: true` the handler wave gains the chained
`Restart php8.3-fpm (handler)` request *after* the webserver one (`php-fpm` on
RedHat). A `package` override changes only the name on the transaction line. An
Alpine host appears in no tree: no barrier record, no request line.

### Live verification

Run for real against the demo Ubuntu host (`supervisor@192.168.0.181`, Ubuntu
24.04.5 `noble`, 1447 installed packages) with a one-host inventory. Its
pre-state: a **Sury** PHP 8.3 stack (`/etc/apt/sources.list.d/ondrej-php-noble.sources`,
`php8.3-cli`/`php8.3-fpm` 8.3.37-3+debsuryorg24.04.1+1, `/etc/php` holding only
`8.3`), `redis-server` already installed and active (so the extension had a
daemon to talk to, which this role never installs), `nginx` active and owning
`:80`, `apache2` active and owning `:8080` and `:443`, `php8.3-fpm` active on the
unix socket `/run/php/php8.3-fpm.sock`, no `php*-redis`/`php*-igbinary` at all and
`php -m` reporting no `redis`.

That stack is why the run set one variable. `apt-cache policy php-redis` resolves
the role's default Debian package to Sury's `6.3.0-5+debsuryorg24.04.1+1`, whose
`Depends:` line is `php8.6-redis, php-igbinary` — so
`apt-get install -s -y php-redis` simulated **2 upgraded, 6 newly installed**: a
`php8.6-common`/`-cli`/`-readline`/`-igbinary`/`-redis` stack *and* an upgrade of
the `php-cli` and `php-common` metapackages (to `2:8.6+108~exp1+…` and
`2:108~exp1+…`), on a host that only runs PHP 8.3. Sury's `php-redis` tracks
Sury's default PHP, not the PHP this host has installed. The run therefore pinned
the extension to the host's own series — the `php_redis_package` override the
README documents ("which package to install which provides the PhpRedis
extension", shown with the Debian/Ubuntu default):

```json
"roles": {"php_redis": {"package": "php8.3-redis"}}
```

which simulates as `0 upgraded, 2 newly installed, 0 to remove` (the extension
plus its `php8.3-igbinary` dependency). Everything else stayed at the role's
defaults, so the webserver handler restarted `apache2` — safe here because
apache's only `Listen`s are `8080`/`443` and nginx keeps `:80`.

First invocation (dry preview, then apply — the apply tree verbatim, the
`release_meta` dict elided only for width):

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 4, 'release_meta': {'PRETTY_NAME': 'Ubuntu 24.04.5 LTS', … 'CODENAME': 'noble'}}
  wave 1
    ubuntu: Install PhpRedis extension (Debian). [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php8.3-redis
    barrier: install done → 1 host notified
  wave 2
    ubuntu: Restart apache2 (handler) [changed: apache2.service already running; apache2.service will restart]
        $ sudo systemctl restart apache2.service
```

Three waves, exactly the pinned fresh shape — including the handler wave riding
*only* the installing pass, and reporting `already running; will restart` rather
than starting a stopped unit (§6's stateless-`restarted` rule). The host agreed:
`apt` history recorded one transaction,
`Commandline: apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold install php8.3-redis`
with `Install:` naming precisely those two packages (`php8.3-igbinary` marked
`automatic`), the `mods-available/redis.ini` file and its `cli`/`fpm` `conf.d`
symlinks appeared, and `php -m` then reported the `redis` module. `dpkg -l`
counted 1449. `nginx.conf` was untouched — same 883 bytes, same `e9ae40a7ba2d…`.

The second invocation:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {…}
  wave 1
    ubuntu: Install PhpRedis extension (Debian). [no change: all packages present]
    barrier: install done → 0 hosts notified
```

Two waves, `no change`, `0 hosts notified` and therefore **no handler wave** —
the pinned converged shape reproduced on real hardware.

The host was then restored, and only from that one transaction: the two packages
were purged (`0 upgraded, 0 newly installed, 2 to remove` — simulated first, and
purged explicitly rather than with `--auto-remove`, because this host marks
several `php8.3-*` packages automatic and an apt-chosen sweep is not what a
restore should rely on). That took their conffiles with them
(`/etc/php/8.3/mods-available/redis.ini` and both `conf.d` symlinks gone, `php -m`
reporting no `redis`), and `php8.3-fpm` was restarted so no stale extension
stayed loaded in the running master. Afterwards: `dpkg -l | grep -c '^ii'` back to
**1447** and `diff` of the package-name lists taken before and after reported
**no difference at all**; `apache2`, `nginx`, `php8.3-fpm`, `redis-server` and
`memcached` all `active`/`enabled`, nginx on `:80` (`http://localhost/` → 200),
apache on `:8080`/`:443` (→ 404, the pre-existing missing-`DocumentRoot` state
recorded before the run), `/etc/nginx/nginx.conf` byte-identical to the snapshot
(`sha256 e9ae40a7ba2d…`), no `/tmp/reemote-*` spool residue — this role writes no
files — and `apt` history left holding the install and its exact reverse.

The RedHat branch was also run live, against the EL10 demo host
(`supervisor@192.168.0.234`, AlmaLinux 10.3) — twice, once before the repository
default became release-dependent and once after. The install converged on both
runs. `dnf history` transaction 132 records `Command Line: install -y
--enablerepo=epel php-pecl-redis6` and transaction 134 the same install with no
flag at all (`Command Line: install -y php-pecl-redis6`), each `Return-Code
Success`, each installing `php-pecl-redis6-6.1.0-2.el10` plus its `php-common`
dependency from `@appstream` — the name dispatch works on real hardware.
Transactions 133 and 135 are the example's undo passes, and `rpm -q` reports
neither package installed now.

Two things came out of the first run. The stream stops at the handler: this host
runs no `httpd` unit (`rpm -q httpd`: not installed), and the role restarts a
webserver it never installs, so `webserver_daemon` or `enable_webserver: false` is
the operator's call, exactly as §5's shared-host note says — host state, not a
naming gap. And the `--enablerepo=epel` rode that transaction only because this
image happens to ship an `/etc/yum.repos.d/epel.repo` while `rpm -q epel-release`
reports the package is not installed. On a host without that entry the flag is
fatal rather than inert: `dnf install -y --enablerepo=zzz_not_a_repo php` fails
outright with `Error: Unknown repo: 'zzz_not_a_repo'`, whereas `dnf install -y
--assumeno php-pecl-redis6` resolves both packages from AppStream with no
repository flag. That is why the EL10 default carries none (D8), as transaction 134
confirms. The EL9 rendering, and the flag's other two spellings — `""` and
`"remi,epel"` — stay pinned offline. See §7.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The `include_vars` dispatch and the two `when: os_family ==` guards become the body's opening family check and one `host.family` branch | the two branches keep their upstream task names verbatim, **periods included** (`Install PhpRedis extension (Debian).` / `(RedHat).`), which is what keeps the single `NOTIFYING` set honest. The two `vars/<OS>.yml` values freeze to `DEBIAN_PACKAGE`/`REDHAT_PACKAGE` — the latter upstream's Redis 5 series spelling, and frozen only below EL10 (D8). Alpine has **no upstream path at all** — `include_vars` would look for a nonexistent `Alpine.yml` and neither task would run — so it stays outside `TARGET_FAMILIES` as parity, not scope |
| D2 | The notified handlers live in the *dependency* role and are **carried here** | `geerlingguy.php` ships `handlers/main.yml`; this role ships none, and reemote has no cross-role handler registry. The two daemon-name variables default to the dependency's per-family values (`apache2`/`httpd`, `php<version>-fpm`/`php-fpm`) and its three gates are reproduced on the notified set. Composing `php` first is still the faithful way to get the rest of the dependency, but this role cannot `yield from` it: php is Ubuntu-only and the RedHat branch must run too |
| D3 | `php_enablerepo` defaults to `"epel"` on the release upstream tested against, not the empty string the sibling php roles use | that is the literal in upstream `defaults/main.yml`, so an EL9 host with no variables set runs `dnf install -y --enablerepo=epel php-pecl-redis5`. The field itself defaults to `None` — "not defined" — so the release answers for it, which is `epel` up to EL9 and nothing from EL10 (D8). Setting `enablerepo` to `""` drops the flag exactly as Ansible's `default(omit, true)` did; `"remi,epel"` renders one bare `--enablerepo=<id>` per id (issue #32, additive). On Ubuntu the variable is inert, because the upstream role reads it only on the `yum` task |
| D4 | The opt-in build-from-source branch is **scoped out** and `true` fails fast | `php_redis_install_from_source` defaults to `false`, and the branch is five tasks (a `git` clone, `phpize`, `./configure`, `make`/`make install`, a `copy` of `files/redis.ini`) whose middle three are gated on a `creates:` path taken from the dependency role's `php_extension_conf_paths`. Rejecting at variable resolution beats silently installing a package (`git`/`drush`/`ruby` precedent); the four `php_redis_source_*` sub-knobs are not fields either, so `extra="forbid"` refuses them |
| D5 | The play-end `notify` becomes the in-stream checkpoint | `changed_hosts` reads `checkpoint("install done")`'s report, so the restarts ride only the pass that actually installed something, and the chained handler collapses to the documented upstream-first listing — the webserver request preceding the FPM one on the same host is all the notification chain guaranteed |
| D6 | The role's implicit variable assumptions become pydantic validation | `default_version_debian` must be dotted digits if set (the same check `PhpVars` runs), the two FPM fields are `Literal`s, `package` must be non-empty, and a bad value raises `ValidationError` — a `ValueError`, so the runner maps it — before any host is contacted |
| D7 | The role's `molecule` scaffolding stays out | the pre-task `apt: update_cache=yes` is harness, not role behaviour (the role's own `apt` task never asks for a refresh); the `repo-epel`/`repo-remi`/`geerlingguy.redis` plays and the `redis-test.php` post-task belong to the harness too — reemote has no test-phase hook, and this role installs no Redis daemon, exactly as the README frames it |
| D8 | The RedHat package name — and the default repository scope — are dispatched on the Enterprise Linux major | upstream's `php-pecl-redis5` exists on EL9 and earlier only: EL10 ships the extension as `php-pecl-redis6`, the PhpRedis 6 series, in AppStream. `host.family` is `"RedHat"` on both and a `when` guard sees only static inventory data, so both values come from the `LinuxDistribution` the wave-0 barrier already reads — no extra barrier, and `redhat_package()`/`redhat_enablerepo()` raise rather than guess if the read carries no numeric major. `enablerepo` therefore became release-dependent too: its literal `epel` names a repository an EL10 host may well not have configured, and `dnf` rejects the whole transaction over an unknown repo id (`Error: Unknown repo: 'epel'`) instead of ignoring the flag, so the EL10 default is empty and only the explicit operator value still reaches the command line on either release |

## 9. Scoped out

* **Non-target families.** Alpine (never supported upstream — no
  `vars/Alpine.yml`, no `apk` task, absent from `meta` and the CI matrix) is
  guarded out. Plain **Debian** hosts ride the same `Debian.yml` path upstream,
  but the agreed migration target is the Ubuntu and RedHat families, so a
  `"Debian"`-declared host is guarded out too; extending `TARGET_FAMILIES` is a
  one-constant change since Ubuntu already carries the Debian branch.
* **The build-from-source branch.** Five tasks behind a default-false flag (D4).
  A host that needs a PhpRedis version its package manager lacks currently sets
  `package` (Remi/EPEL carry several series) or installs the extension outside
  this role.
* **Installing Redis itself.** The README is explicit that the role "doesn't
  *explicitly* require Redis to be installed"; the daemon is
  [`redis`](redis.md)'s job (upstream's `geerlingguy.redis`), and the molecule
  play that pulls it in is harness (D7).
* **The full PHP dependency.** This role installs only the PhpRedis extension,
  like upstream. The webserver, the PHP packages and the FPM unit are the `php`
  (and `apache`/`nginx`) roles' work; composing them is the equivalent of the
  role's `dependencies: [{role: geerlingguy.php}]` meta entry.
* **Restarting a deliberately stopped FPM.** The upstream handler's
  `when: php_fpm_state == 'started'` gate is carried verbatim: an
  `fpm_state: stopped` host installs the extension but never starts the service
  back.
* **The Redis 5 series on EL10.** Nothing maps `php-pecl-redis5` back onto an
  EL10 host, and no fallback install of the 6 series rides behind it: the dispatch
  picks the name the release ships (D8). A mapping that pins `package:
  php-pecl-redis5` on EL10 is honoured verbatim and fails in the dnf transaction —
  an explicit override is the operator's statement, not a hint.

--->
