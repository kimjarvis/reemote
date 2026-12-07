# php_memcached — PHP Memcached extension role

Installs the PHP Memcached extension.

Adapted from Ansible role: [`geerlingguy.php-memcached`](https://github.com/geerlingguy/ansible-role-php-memcached)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | Ubuntu 3 changed / 2 converged; RedHat 5 changed / 3 converged (the enable wave disappears once CRB is on) |
| Outputs | none — the body returns `None` on every path |
| Extra deps | none — the role ships no templates and renders nothing |
| Offline test | [`tests/roles/test_php_memcached.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_php_memcached.py) |

`php_memcached` installs the PHP Memcached extension package — the one package
task the upstream role has — and runs the two handlers that task notifies:
`restart webserver`, then the chained `restart php-fpm`. On RedHat it enables
the CodeReady Builder repository first, because that is where the module's build
dependencies come from.

Like `php_mysql`, this is a **handler-carrying dependency** role. Upstream ships
no `handlers/main.yml` at all: its `notify` reached into the declared dependency
[`geerlingguy.php`](https://github.com/geerlingguy/ansible-role-php) for both
handlers, which is exactly the cross-role handler resolution reemote has no
registry for. The role carries the handlers' effective behaviour itself — the two
daemon names with the dependency's per-family defaults, and the three upstream
gates (`enable_webserver`, `enable_php_fpm`, `fpm_state == 'started'`). It adds
one thing `php_mysql` does not have: a RedHat `dnf repolist --all` read that
gates the `dnf config-manager --set-enabled crb` command (D3).

```python
hv = v.for_host(host)
if host.family not in TARGET_FAMILIES:
    return
distribution = yield fact(LinuxDistribution)          # wave 0: the version read
rv = resolve_memcached(hv, host.family, distribution)
if host.family == "RedHat":
    yield from enable_crb()(host)                     # waves 1-2: read, then gated act
yield from install(host.family, rv.packages, rv.enable_repos)(host)
report = yield checkpoint("install done")             # this *is* the notify
notified = changed_hosts(report, NOTIFYING)
yield from handler(rv, hv, webserver_hosts, fpm_hosts)(host)   # only if notified
```

Unlike `php_xdebug`, this role cannot `yield from` the shipped `php` role to get
its dependency: that role is Ubuntu-only and this one's RedHat half must run
too, so the two handlers are reproduced in-stream instead of imported (D2).
Composing `php` first remains the faithful way to get the *rest* of the
dependency — the two roles only overlap on the handler variables.

## 1. What it is, and where it came from

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `include_vars` OS-family dispatch (`vars/Debian.yml`, `vars/RedHat.yml`) | the body's opening family check + one `host.family` branch in `resolve_memcached`/`install` | recipe (D1) |
| `set_fact: php_memcached_package` (unless already defined) | `PhpMemcachedVars.package` — `None` falls back to the family's static name | covered |
| `community.general.dnf_config_manager: name=crb state=enabled` (`when: os_family == 'RedHat'`) | `yield fact(dnf.DnfRepoList)` → `crb_enabled` → `yield act(Shell, "dnf config-manager --set-enabled crb", sudo=True)`, with the body raising its own `CommandError` | recipe (D3) |
| `yum: name={{ php_memcached_package }} enablerepo={{ php_enablerepo }}` (`when: os_family == 'RedHat'`) | `op(dnf.packages, packages=(…, ), enable_repos=…, sudo=True)` under the upstream task name | covered |
| `apt: name={{ php_memcached_package }}` (`when: os_family == 'Debian'`) | `op(apt.packages, packages=(…, ), sudo=True)` under the upstream task name | covered |
| `notify: restart webserver` + `notify: restart php-fpm` (both handlers live in `geerlingguy.php`) | `checkpoint("install done")` → `changed_hosts` → `service_handler` ×2, webserver yielded first | recipe (D2, D6) |
| the handlers' upstream gates (`php_enable_webserver`, `php_enable_php_fpm`, `php_fpm_state == 'started'`, `php_fpm_handler_state`) | five carried variables on `PhpMemcachedVars` + the body's notified-set gating | deviation (D2) |
| `php_enablerepo: "remi,epel"` (comma-separated string) | `split_enablerepo` → `dnf.packages(enable_repos=("remi", "epel"))` — one `--enablerepo=<id>` per id | covered (D5) |
| the role's implicit variable assumptions | pydantic validation on `PhpMemcachedVars` | deviation (D7) |

No library gap blocked this migration, so none was filed. reemote ships no
`dnf_config_manager` operation, but the module's own behaviour decomposes into
two things the library already has: the runtime listing `dnf.DnfRepoList`
(`dnf repolist --all`, whose rows carry the `enabled`/`disabled` status the
module reads) and `actions.Shell` for the enable itself. `Shell` is what
[`certbot`](certbot.md) uses for the same repository on the same release; the
difference is the gate — certbot's upstream task is a raw `shell:` with
`changed_when: false`, so its act runs unconditionally, while this role's is a
state-checking module, so the command is skipped entirely on a host where CRB is
already on (D3).

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — the role ships no templates and renders nothing; both
package names are frozen constants.

SSH access to each target host with the key named in its `connection`, and
passwordless sudo (or a `privilege` section in the inventory): both install
requests and both handler requests carry `sudo=True`, and so does the CRB
enable, because reemote has no play-level `become` — the role's README runs the
whole play with it.

On the EL side the `php-pecl-memcached` name comes from **EPEL** — it is the PECL
build upstream ships there, and CRB only carries the dependencies it builds
against — so a bare EL host answers the install with `Unable to find a match`.
The role never enables a repository (it only offers `enablerepo` to *scope* a
transaction), so the example composes the shipped
[`repo_epel`](repo_epel.md) role ahead of it (the `elasticsearch_curator`
example's pattern). A host that already carries `/etc/yum.repos.d/epel.repo` from
its own release package is `repo_epel`'s own skip case: only the `enabled=`
toggle runs there.

## 3. Variables

`PhpMemcachedVars` is a frozen pydantic model (`extra="forbid"`) whose fields
carry bare names; the role name passed to `resolve_vars` binds the entry's
`php_memcached` role mapping, so Ansible's `php_enablerepo` is simply
`enablerepo` there.

--->

::: reemote.roles.php_memcached
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - php_memcached

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `package` | `str \| None` | `None` (family name) | `php_memcached_package` |
| `enablerepo` | `str` | `""` — RedHat-only, **inert on Ubuntu** (D5) | `php_enablerepo` |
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
`default_version_debian` must be dotted digits if set — the same check the
`php` role runs — the two FPM fields are `Literal`s, and `extra="forbid"` plus
`resolve_vars`' binding report a key that names no field. Note that the field
exists only for the handler's unit name: the *package* is static on both
families here, so the override never moves it (D1).

### 3.1 The family dispatch

| Family | Package (no override) | Repository step | Install op | Handler daemons (no override) |
| --- | --- | --- | --- | --- |
| Ubuntu | `php-memcached` | none | `apt.packages` | `apache2`, `php<resolved>-fpm` |
| RedHat | `php-pecl-memcached` | `crb` read + gated enable (and, in the example, the composed `repo_epel`) | `dnf.packages` (+ `enable_repos`) | `httpd`, `php-fpm` |

Both `vars/<OS>.yml` answers are literals — no `{{ php_default_version_debian }}`
interpolation, unlike the sibling `php_mysql` role's `php8.3-mysql` — which is
why the README's `php5-memcached` and software-collections cases are overrides of
`package` rather than a version table. The distribution barrier still runs on
both families: it resolves the `php<version>-fpm` unit the carried FPM handler
restarts (through `php_version()`/`daemon_names()` imported from the `php` role),
and the upstream `include_vars` resolved these same variables on every host.

## 5. Run it

The role is library code; `examples/roles/php_memcached.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json` from the current working directory,
resolves the role's variables (no call-site overrides — the inventory mapping is
enough), builds the deploy from the `php_memcached` factory — preceded, on a
RedHat-family host, by the shipped `repo_epel` prerequisite — and drives it with
`run_waves` — a `dry=True` one-wave preview, then the apply — printing the wave
tree each time:

```python
from reemote import resolve_vars, run_waves, scoped, validate_inventory
from reemote.roles import EpelVars, PhpMemcachedVars, php_memcached, repo_epel

def is_redhat(host):                            # static: only host.family
    return host.family == "RedHat"

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(PhpMemcachedVars, "php_memcached", inventory)
    epel_vars = resolve_vars(EpelVars, "epel", inventory)          # the prerequisite

    def deploy(host):
        if is_redhat(host):                                       # repo_epel raises elsewhere
            yield from scoped("epel", repo_epel(epel_vars))(host)
        yield from scoped("php_memcached", php_memcached(vars_set))(host)

    report, _hosts = await run_waves(inventory, deploy, dry=True)      # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)                # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/php_memcached.py
```

The `dry=True` pass is one wave deep, and every host parks on a
`LinuxDistribution` barrier (`barrier: LinuxDistribution → unknown until run`):
on RedHat that is the composed EPEL role's own read, ahead of the role's, and on
Ubuntu the role's, which the plan needs for the FPM unit name. Either way the dry
preview shows no request at all — it never even reaches the repository read — and
applies nothing. The runner composes the EPEL prerequisite because
`php-pecl-memcached` is an EPEL name (the `elasticsearch_curator` example's
pattern); a converged rerun is the honest preview.

**Shared demo hosts.** The installing pass restarts the webserver unit
(`apache2` on Ubuntu, `httpd` on RedHat) by default — on a host where another
server owns port 80 (the shipped `ubuntu` demo host runs nginx on `:80` while
apache2 serves `:8080`), set `enable_webserver: false` or point
`webserver_daemon` at the unit that actually serves, the same as an operator
setting `php_webserver_daemon`.

**Run the program twice.** The second run must report no change, queue no
restart and run no `dnf config-manager` command: the package is installed, the
repository read now answers `enabled`, EPEL is already enabled, so the checkpoint
names nobody and both extra waves disappear. That is the migration's idempotence
claim, and the offline suite asserts it on both families.

### 5.1 Composing this role

`examples/roles/php_memcached.py` composes one role alongside `php_memcached` —
the `repo_epel` prerequisite the RedHat branch needs — so it is not a bare
single-role runner; see §5. To use the role as a *component* of a larger
deploy, see
[`examples/roles/composing_roles.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composing_roles.py):
a parent per-host generator embeds the role with
`yield from scoped("php_memcached", php_memcached(v))(host)`. The role publishes
no outputs — nothing in the corpus consumes any — so it returns `None` on every
path, the family-guard one included. Composing it *after* `php` (or `apache`) is
the deployment that mirrors the upstream dependency chain; the handler variables
then simply exist on both roles and should be set consistently.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so the wave count is **host-dependent** and differs by family:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(LinuxDistribution)` | the version read the dependency chain performed before this role's first task; here it feeds only the carried FPM unit, since both package names are static (D1) |
| 1 | RedHat only: `fact(dnf.DnfRepoList)` | the state read `community.general.dnf_config_manager` performs before it acts — the row's `status` decides whether the next wave exists at all (D3) |
| 2 | RedHat only, while `crb` is disabled: `act(Shell, "dnf config-manager --set-enabled crb", sudo=True)` | the enable itself; a non-zero exit raises `CommandError` from the body, and because an `act` leaves no report record it **cannot** notify the handlers — upstream's fan-in, where only the two install tasks notify |
| 3 | `install`: `apt.packages(("php-memcached",))` on Ubuntu, `dnf.packages(("php-pecl-memcached",), enable_repos=…)` on RedHat — closed by `checkpoint("install done")` | the checkpoint **is** the play-end `notify` of both handlers: it reads the wave it just closed and names the hosts whose install changed |
| 4 | `handler`: `service_handler(notified, (webserver,), action="restarted")` then `service_handler(notified, (fpm,), action=…)` — only on the gates the variables allow | the upstream chain (`restart webserver` → `restart php-fpm`) collapses to the documented upstream-first listing: the webserver request precedes the FPM one on the same host |

Three ordering rules are load-bearing:

* **The repository step precedes the install.** The package builds against CRB's
  dependencies, not the other way round, so the read and the gated enable close
  their waves before the `dnf.packages` request exists.
* **The checkpoint immediately follows the install.** A checkpoint placed after
  the handler wave would read the handler's own entries and notify nobody.
* **`restarted` is stateless and always reports changed** — faithful to
  Ansible's service module, and why the installing pass shows the handler lines
  even when the unit was already up. On the converged pass the checkpoint names
  nobody, `service_handler` yields no request, and the handler wave is not
  appended at all.

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` returns before
its first `yield`, so it emits no requests, no barriers and no report lines at
all — including Alpine, which the upstream role never supported.

## 7. Transcript

From `tests/roles/test_php_memcached.py::test_tree_snapshot`, against a simulated
Ubuntu 24.04 host and a simulated Rocky 9 host (each with the role's default
variables, the Rocky machine's `dnf repolist --all` answering with `crb`
disabled). Fresh Ubuntu host, first pass:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PHP Memcached extension (Debian). [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php-memcached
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
    ubuntu: Install PHP Memcached extension (Debian). [no change: all packages present]
    barrier: install done → 0 hosts notified
```

The RedHat first pass carries the two extra waves — the repository read, and the
`act` it gates (an action barrier's line is its `Result`, not a `$` command,
because a barrier never records a change):

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 0, 'release_meta': {}}
  wave 1
    barrier: DnfRepoList → [{'repoid': 'appstream', 'name': 'Rocky Linux 9 - AppStream', 'status': 'enabled'}, {'repoid': 'baseos', 'name': 'Rocky Linux 9 - BaseOS', 'status': 'enabled'}, {'repoid': 'crb', 'name': 'Rocky Linux 9 - CRB', 'status': 'disabled'}, {'repoid': 'extras', 'name': 'Rocky Linux 9 - Extras', 'status': 'enabled'}]
  wave 2
    barrier: Enable CRB repository (RedHat-based systems). → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 3
    rocky: Install PHP Memcached extension (RedHat). [changed: 1 package(s) to install]
        $ sudo dnf install -y php-pecl-memcached
    barrier: install done → 1 host notified
  wave 4
    rocky: Restart httpd (handler)  [changed: httpd.service not running (None), will start]
        $ sudo systemctl start httpd.service
```

On the rerun the simulation reports `crb` as `enabled` — the effect the real
`dnf config-manager` leaves behind — so wave 2 is not appended at all, and the
stream settles to three waves:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 0, 'release_meta': {}}
  wave 1
    barrier: DnfRepoList → [{'repoid': 'appstream', 'name': 'Rocky Linux 9 - AppStream', 'status': 'enabled'}, {'repoid': 'baseos', 'name': 'Rocky Linux 9 - BaseOS', 'status': 'enabled'}, {'repoid': 'crb', 'name': 'Rocky Linux 9 - CRB', 'status': 'enabled'}, {'repoid': 'extras', 'name': 'Rocky Linux 9 - Extras', 'status': 'enabled'}]
  wave 2
    rocky: Install PHP Memcached extension (RedHat). [no change: all packages present]
    barrier: install done → 0 hosts notified
```

With `enablerepo: "remi,epel"` the dnf line becomes
`sudo dnf install -y --enablerepo=remi --enablerepo=epel php-pecl-memcached`,
and with `enable_php_fpm: true` the handler wave gains the chained
`Restart php8.3-fpm (handler)` request *after* the webserver one (`php-fpm` on
RedHat). A host whose CRB enable fails raises before its install request is
applied, so nothing half-installs. An Alpine host appears in no tree: no barrier
record, no request line.

### Live verification

Run for real against the demo Ubuntu host (`supervisor@192.168.0.181`, Ubuntu
24.04.5 `noble`, 1447 installed packages) with a one-host inventory. Its
pre-state mattered here: the host already carries a **Sury** PHP stack
(`/etc/apt/sources.list.d/ondrej-php-noble.sources`, `php8.3-cli`/`php8.3-fpm`
8.3.37-3+debsuryorg24.04.1+1, `/etc/php` holding only `8.3`), `nginx` active and
enabled and owning `:80`, `apache2` active and enabled and `Listen 8080`-only,
`php8.3-fpm` active and enabled on the unix socket `/run/php/php8.3-fpm.sock`,
`memcached` active and enabled, and no `php*-memcached`, `php*-igbinary`,
`php*-msgpack`, `libhashkit2t64` or `libmemcached11t64` at all.

That stack is why the run set one variable. `apt-cache policy php-memcached`
resolves the role's default Debian package to Sury's `3.4.0-3+debsuryorg24.04.1+1`,
whose `Depends:` line is `ucf, php8.6-memcached, php-igbinary, php-msgpack` — so
`apt-get install -s -y php-memcached` simulated **2 upgraded, 9 newly installed**:
a whole `php8.6-common`/`-cli`/`-readline`/`-igbinary`/`-msgpack`/`-memcached`
stack plus `libhashkit2t64`/`libmemcached11t64`, *and* an upgrade of the
`php-cli` and `php-common` metapackages (`2:8.3+93ubuntu2` →
`2:8.6+108~exp1+debsuryorg24.04.1+1`, `2:93ubuntu2` → `2:108~exp1+…`). Sury's
`php-memcached` tracks Sury's default PHP, not the PHP this host has installed.
The run therefore pinned the extension to the host's own series — the
`package` override the upstream README documents for exactly this situation
("For Debian/Ubuntu and PHP 5.x, use `php5-memcached`"):

```json
"roles": {"php_memcached": {"package": "php8.3-memcached"}}
```

which simulates as `0 upgraded, 5 newly installed, 0 to remove`. Everything else
stayed at the role's defaults, so the webserver handler restarted `apache2` —
safe here because apache's only `Listen` is `8080` and nginx keeps `:80`.

First invocation (dry preview, then apply — the apply tree verbatim):

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 4, 'release_meta': {… 'VERSION_CODENAME': 'noble', 'ID': 'ubuntu', …}}
  wave 1
    ubuntu: Install PHP Memcached extension (Debian). [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php8.3-memcached
    barrier: install done → 1 host notified
  wave 2
    ubuntu: Restart apache2 (handler) [changed: apache2.service already running; apache2.service will restart]
        $ sudo systemctl restart apache2.service
```

Three waves, exactly the pinned fresh shape — including the handler wave riding
*only* the installing pass, and reporting `already running; will restart` rather
than starting a stopped unit (§6's stateless-`restarted` rule). The host agreed:
`apt` history recorded one transaction,
`Commandline: apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold install php8.3-memcached`
with `Install:` naming precisely those five packages and `automatic` on the four
dependencies, and `php -m` then reported the `memcached` module (it had reported
none). `nginx.conf` was untouched — same 883 bytes, same `e9ae40a7ba2d…`.

The second invocation:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {…}
  wave 1
    ubuntu: Install PHP Memcached extension (Debian). [no change: all packages present]
    barrier: install done → 0 hosts notified
```

Two waves, `no change`, `0 hosts notified` and therefore **no handler wave** —
the pinned converged shape reproduced on real hardware.

The host was then restored, and only from that one transaction: the five
packages were purged (`0 newly installed, 5 to remove`), which took their
conffiles with them (`/etc/php/8.3/mods-available/memcached.ini` and the
`cli`/`fpm` `conf.d` symlinks all gone, `php -m` reporting no `memcached`), and
`php8.3-fpm` was restarted so no stale extension stayed loaded in the running
master. Afterwards: `dpkg -l | grep -c '^ii'` back to **1447**, `apache2`,
`nginx`, `php8.3-fpm` and `memcached` all `active`/`enabled`, nginx on `:80`
(`http://localhost/` → 200), apache on `:8080` (→ 404, the pre-existing
`DocumentRoot [/var/www/vhosts/example_com] does not exist` state recorded
before the run), `/etc/nginx/nginx.conf` byte-identical to the snapshot
(`sha256 e9ae40a7ba2d…`), no `/tmp/reemote-*` spool residue — this role writes no
files — and `apt` history left holding the install and its exact reverse.

The RedHat branch (the `DnfRepoList` read and the gated `dnf config-manager`
enable) was not run live: this batch's live scope is the Ubuntu demo host, and
that path is pinned offline on both passes, including the wave that disappears
once `crb` reads `enabled`. See §7.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The `include_vars` dispatch and the two `when: os_family ==` guards become the body's opening family check and one `host.family` branch | the two branches keep their upstream task names verbatim, **periods included** (`Install PHP Memcached extension (Debian).` / `(RedHat).`), which is what keeps the single `NOTIFYING` set honest. The two `vars/<OS>.yml` values freeze to `DEBIAN_PACKAGE`/`REDHAT_PACKAGE`. Alpine has **no upstream path at all** — `include_vars` would look for a nonexistent `Alpine.yml` — so it stays outside `TARGET_FAMILIES` as parity, not scope |
| D2 | The notified handlers live in the *dependency* role and are **carried here** | `geerlingguy.php` ships `handlers/main.yml`; this role ships none, and reemote has no cross-role handler registry. The two daemon-name variables default to the dependency's per-family values (`apache2`/`httpd`, `php<version>-fpm`/`php-fpm`) and its three gates are reproduced on the notified set. Composing `php` first is still the faithful way to get the rest of the dependency, but this role cannot `yield from` it: php is Ubuntu-only and the RedHat branch must run too |
| D3 | `community.general.dnf_config_manager` becomes a `DnfRepoList` read plus a **gated** `act(Shell)` | reemote ships no config-manager operation, and the `crb` stanza lives in the distribution's own repo file, so `dnf.repo` (which writes a file) is the wrong verb. The gate is what makes the mapping faithful: the module reports `ok` without touching anything on a host where CRB is on, and the second pass here runs no command at all. An `act` result is data, so the body raises `CommandError` itself on a non-zero exit, keeping the task's failure semantics. Contrast `certbot`, whose equivalent step is an unconditional `act` because that role's task is a raw `shell:` with `changed_when: false` |
| D4 | No Fedora gate is invented | upstream's task is gated only on `os_family == 'RedHat'`, so a Fedora host runs the same enable — and fails there if `crb` is not a repository it has (RHEL 8 names the same repository `codeready-builder`/`powertools`). Recorded rather than corrected, since silently widening or narrowing the branch is the failure this migration avoids; `php_enablerepo: remi` is upstream's own answer |
| D5 | `php_enablerepo` stays a comma-separated string | `split_enablerepo` turns `"remi,epel"` into the tuple `dnf.packages(enable_repos=…)` renders as one bare `--enablerepo=<id>` per id — Ansible's `yum: enablerepo=` spelling, additive (issue #32). On Ubuntu it is inert, because the upstream role only reads it on the yum task; the field stays so an existing inventory binds |
| D6 | The play-end `notify` becomes the in-stream checkpoint | `changed_hosts` reads `checkpoint("install done")`'s report, so the restarts ride only the pass that actually installed something, and the chained handler collapses to the documented upstream-first listing — the webserver request preceding the FPM one on the same host is all the notification chain guaranteed |
| D7 | The role's implicit variable assumptions become pydantic validation | `default_version_debian` must be dotted digits if set (the same check `PhpVars` runs), the two FPM fields are `Literal`s, and a bad value raises `ValidationError` — a `ValueError`, so the runner maps it — before any host is contacted |

## 9. Scoped out

* **Non-target families.** Alpine (never supported upstream — no
  `vars/Alpine.yml`, no `apk` task, absent from `meta` and the CI matrix) is
  guarded out. Plain **Debian** hosts ride the same `Debian.yml` path upstream,
  but the agreed migration target is the Ubuntu and RedHat families, so a
  `"Debian"`-declared host is guarded out too; extending `TARGET_FAMILIES` is a
  one-constant change since Ubuntu already carries the Debian branch.
* **The full PHP dependency.** This role installs only the Memcached extension,
  like upstream. The webserver, the PHP packages and the FPM unit are the
  `php` (and `apache`/`nginx`) roles' work; composing them is the equivalent of
  the role's `dependencies: [{role: geerlingguy.php}]` meta entry.
* **Renaming the CRB repository per release.** The command uses the RHEL 9+ id
  `crb`, because that is what upstream's task passes and what its CI image
  (Rocky 9) has. RHEL 8's `codeready-builder-*`/`powertools` ids are an override
  of the constant upstream never parameterised (D4), not a resolved branch.
* **Software Collections spelling.** The README's `php72-php-memcached` case is
  an override (`package: php72-php-memcached`), not a default — matching
  upstream, whose default stays `php-pecl-memcached`.
* **Restarting a deliberately stopped FPM.** The upstream handler's
  `when: php_fpm_state == 'started'` gate is carried verbatim: an
  `fpm_state: stopped` host installs the extension but never starts the service
  back.

--->
