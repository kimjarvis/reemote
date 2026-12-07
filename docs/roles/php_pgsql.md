# php_pgsql — PHP PostgreSQL (pgsql) extension role

Installs the PHP PostgreSQL extension.

Adapted from Ansible role: [`geerlingguy.php-pgsql`](https://github.com/geerlingguy/ansible-role-php-pgsql)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | 3 changed / 2 converged, **on both families** (there is no repository step to add one) |
| Outputs | none — the body returns `None` on every path |
| Extra deps | none — the role ships no templates and renders nothing |
| Offline test | [`tests/roles/test_php_pgsql.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_php_pgsql.py) |

`php_pgsql` installs the PHP PostgreSQL extension package — the one task the
upstream role has — and runs the two handlers that task notifies:
`restart webserver`, then the chained `restart php-fpm`.

This is a **handler-carrying dependency** role, the same shape as its three
siblings `php_mysql`, `php_redis` and `php_memcached`: upstream ships no
`handlers/main.yml` at all (nor `templates/`, nor `files/`, nor an opt-in task
branch), and its `notify` reached into the declared dependency
[`geerlingguy.php`](https://github.com/geerlingguy/ansible-role-php) for both
handlers — exactly the cross-role handler resolution reemote has no registry for.
The role carries the handlers' effective behaviour itself: the two daemon names
with the dependency's per-family defaults, and the three upstream gates
(`enable_webserver`, `enable_php_fpm`, `fpm_state == 'started'`).

It differs from every sibling in one detail worth stating up front:
`vars/Debian.yml` hardcodes a **versioned** package name, `php8.3-pgsql` (D4).
`php_mysql` interpolates `php_default_version_debian` into its Debian name, and
`php_redis`/`php_memcached` use unversioned names that track whatever the host's
PHP is; this one is a literal that follows neither the release nor the role's own
version variable. Its `php_enablerepo` default is the empty string like
`php_mysql`'s — not `php_redis`'s literal `epel` — so the RedHat transaction
ships with **no** `--enablerepo` flag until an operator asks for one (D3).

```python
hv = v.for_host(host)
if host.family not in TARGET_FAMILIES:
    return
distribution = yield fact(LinuxDistribution)          # wave 0: the version read
rv = resolve_pgsql(hv, host.family, distribution)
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
| `include_vars` OS-family dispatch (`vars/Debian.yml`, `vars/RedHat.yml`) | the body's opening family check + one `host.family` branch in `resolve_pgsql`/`install` | recipe (D1) |
| `set_fact: php_pgsql_package` (unless already defined) | `PhpPgsqlVars.package` — `None` falls back to the family's literal | covered |
| `apt: name={{ php_pgsql_package }}` (`when: os_family == 'Debian'`) | `op(apt.packages, packages=(…, ), sudo=True)` under the upstream task name | covered |
| `yum: name={{ php_pgsql_package }} enablerepo={{ php_enablerepo \| default(omit, true) }}` (`when: os_family == 'RedHat'`) | `op(dnf.packages, packages=(…, ), enable_repos=…, sudo=True)` under the upstream task name | covered |
| `php_enablerepo: ""` (comma-separated string, default empty) | `split_enablerepo` → `dnf.packages(enable_repos=(…))` — one `--enablerepo=<id>` per id, none at all by default | covered (D3) |
| `notify: restart webserver` + `notify: restart php-fpm` (both handlers live in `geerlingguy.php`) | `checkpoint("install done")` → `changed_hosts` → `service_handler` ×2, webserver yielded first | recipe (D2, D5) |
| the handlers' upstream gates (`php_enable_webserver`, `php_enable_php_fpm`, `php_fpm_state == 'started'`, `php_fpm_handler_state`) | five carried variables on `PhpPgsqlVars` + the body's notified-set gating | deviation (D2) |
| the molecule pre-task `apt: update_cache=yes`, the `repo-remi`/`apache`/`postgresql`/`php` plays and the `php -i \| grep 'PostgreSQL Support => enabled'` post-task | — | out of scope (D7) |
| the role's implicit variable assumptions | pydantic validation on `PhpPgsqlVars` | deviation (D6) |

No library gap blocked this migration, so none was filed. `dnf.packages` already
renders `enable_repos=` as exactly Ansible's `yum: enablerepo=` spelling (issue
[#32](https://github.com/kimjarvis/reemote/issues/32) — the *additive* flag, never
`repos=`, which would replace the repo set), and the checkpoint + `changed_hosts`
pair is the documented handler recipe. The role's whole default path is **two
requests and two barriers**: it enables no repository (so no `act` barrier, as in
`php_memcached`), writes no file, runs no probe, and — unlike `php_redis` — has no
opt-in branch to scope out.

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — the role ships no templates and renders nothing; both
package names are frozen constants.

SSH access to each target host with the key named in its `connection`, and
passwordless sudo (or a `privilege` section in the inventory): both install
requests and both handler requests carry `sudo=True`, because reemote has no
play-level `become` — the role's README runs the whole play with it (its molecule
play has `become: true` commented out and works only because the harness defaults
to root).

## 3. Variables

`PhpPgsqlVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `php_pgsql`
role mapping, so Ansible's `php_enablerepo` is simply `enablerepo` there.

--->

::: reemote.roles.php_pgsql
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - php_pgsql

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `package` | `str \| None` | `None` (family literal) | `php_pgsql_package` |
| `enablerepo` | `str` | `""` — RedHat-only, **inert on Ubuntu** (D3) | `php_enablerepo` |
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
role runs — the two FPM fields are `Literal`s, `package` must be non-empty, and
`extra="forbid"` plus `resolve_vars` report a key that names no field. Note that
`default_version_debian` exists only for the handler's unit name: the *package* is
a literal on the Debian branch and a constant on the RedHat one, so no version
setting ever moves it (D4).

### 3.1 The family dispatch

| Family | Package (no override) | Repo scope | Install op | Handler daemons (no override) |
| --- | --- | --- | --- | --- |
| Ubuntu | `php8.3-pgsql` | none (apt has no such flag) | `apt.packages` | `apache2`, `php<resolved>-fpm` |
| RedHat | `php-pgsql` | `()` by default — no flag | `dnf.packages` (+ `enable_repos`) | `httpd`, `php-fpm` |

Both `vars/<OS>.yml` answers are literals, but only the Debian one carries a PHP
version: `php8.3-pgsql`. That is why the README's `php_pgsql_package` override —
not a version table — is the answer to a non-default PHP series, and why a host
whose PHP is 8.1 (Ubuntu 22.04's default) fails on the default name unless a
third-party repository provides 8.3; the same cost lands on Ubuntu 26.04, whose
series is 8.5 (issue #120 item 3). The example applies that override per release
for the reader — see section 5. The RedHat name is the plain AppStream
`php-pgsql`; the software-collections spelling (`php72-php-pgsql`) is one
`package` override away. The distribution barrier still runs on both families: it
resolves the `php<version>-fpm` unit the carried FPM handler restarts (through
`php_version()`/`daemon_names()` imported from the `php` role), and the upstream
`include_vars` resolved these same variables on every host — on RedHat its answer
is deliberately inert (asserted as such).

## 5. Run it

The role is library code; `examples/roles/php_pgsql.py` is the runnable artifact
— a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the
role's variables (no call-site overrides — the inventory mapping is enough),
builds the deploy from the `php_pgsql` factory and drives it with `run_waves` — a
`dry=True` one-wave preview, then the apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import PhpPgsqlVars, php_pgsql

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    inventory, _pinned = await select_pgsql_packages(inventory)   # per-release name
    vars_set = resolve_vars(PhpPgsqlVars, "php_pgsql", inventory)
    deploy = php_pgsql(vars_set)                                  # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)  # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)            # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/php_pgsql.py
```

The `dry=True` pass parks at the role's very first item, the
`LinuxDistribution` barrier (`barrier: LinuxDistribution → unknown until run`):
the plan needs the release before it can name the FPM unit, so the dry preview
shows no request at all. A converged rerun is the honest preview.

**The package name, decided per release.** `DEBIAN_PACKAGE` stays upstream's
verbatim `php8.3-pgsql` (D4) — the role keeps the literal the README documents and
the example supplies the value. On a host whose PHP is not 8.3 that literal is not
installable from the archive, which is issue #120 item 3's Ubuntu 26.04 failure.
`select_pgsql_packages` therefore reads each Ubuntu host's `LinuxDistribution`
before the demo starts and writes `package: php<series>-pgsql` into the entry's
`php_pgsql` role mapping, naming the series with `php_version()` — the same
function the `php` role resolves and the sibling `php_mysql` interpolates:
`php8.1-pgsql` on 22.04, `php8.3-pgsql` on 24.04, `php8.5-pgsql` on 26.04, every
one of them in the archive (on 26.04 resolute itself carries `php8.5-pgsql`
`8.5.13`, at equal priority with the third-party repository). An entry that
already names a `package` is left alone, so the operator's own choice wins and the
gate is only a default. `undo_php_pgsql` reads that mapping back off `host.roles`
instead of falling through to the constant, so the teardown removes the name the
run installed — which also covers an inventory that pinned a series itself.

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

`examples/roles/php_pgsql.py` runs `php_pgsql` on its own. To use it as a
*component* of a larger deploy, see
[`examples/roles/composing_roles.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composing_roles.py):
a parent per-host generator embeds the role with
`yield from scoped("php_pgsql", php_pgsql(v))(host)`. The role publishes no
outputs — nothing in the corpus consumes any — so it returns `None` on every
path, the family-guard one included. Composing it *after* `php` (or `apache`) is
the deployment that mirrors the upstream dependency chain; the handler variables
then simply exist on both roles and should be set consistently. Composing
[`postgresql`](postgresql.md) first is the equivalent of the README's example
playbook — this role installs the client extension only, never the server.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so the stream is three waves on the installing pass and **two** on a
settled host, identically on both families:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(LinuxDistribution)` | the version read the dependency chain performed before this role's first task; here it feeds only the carried FPM unit, since both package names are literals (D1, D4) |
| 1 | `install`: `apt.packages(("php8.3-pgsql",))` on Ubuntu, `dnf.packages(("php-pgsql",), enable_repos=())` on RedHat — closed by `checkpoint("install done")` | the checkpoint **is** the play-end `notify` of both handlers: it reads the wave it just closed and names the hosts whose install changed |
| 2 | `handler`: `service_handler(notified, (webserver,), action="restarted")` then `service_handler(notified, (fpm,), action=…)` — only on the gates the variables allow | the upstream chain (`restart webserver` → `restart php-fpm`) collapses to the documented upstream-first listing: the webserver request precedes the FPM one on the same host |

Three ordering rules are load-bearing:

* **The install precedes the checkpoint, and nothing sits between them.** A
  checkpoint placed after the handler wave would read the handler's own entries
  and notify nobody.
* **There is no wave ahead of the install.** That is the structural difference
  from the sibling `php_memcached` role, whose RedHat half reads `dnf repolist`
  and shells `dnf config-manager` first; here the repository scope, if the
  operator asks for one, rides *inside* the transaction as `--enablerepo=<id>`
  (D3), which is what upstream's `yum` task did too.
* **`restarted` is stateless and always reports changed** — faithful to
  Ansible's service module, and why the installing pass shows the handler lines
  even when the unit was already up. On the converged pass the checkpoint names
  nobody, `service_handler` yields no request, and the handler wave is not
  appended at all.

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` returns before its
first `yield`, so it emits no requests, no barriers and no report lines at all —
including Alpine, which the upstream role never supported.

## 7. Transcript

From `tests/roles/test_php_pgsql.py::test_tree_snapshot`, against a simulated
Ubuntu 24.04 host and a simulated Rocky 9 host, each with the role's default
variables. Fresh Ubuntu host, first pass:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PHP PostgreSQL dependencies (Debian). [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php8.3-pgsql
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
    ubuntu: Install PHP PostgreSQL dependencies (Debian). [no change: all packages present]
    barrier: install done → 0 hosts notified
```

The RedHat first pass is the same three waves — no repository read, no action —
and the default path's transaction line carries **no** `--enablerepo` flag,
because `php_enablerepo` is the empty string here (D3):

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 0, 'release_meta': {}}
  wave 1
    rocky: Install PHP PostgreSQL dependencies (RedHat). [changed: 1 package(s) to install]
        $ sudo dnf install -y php-pgsql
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
    rocky: Install PHP PostgreSQL dependencies (RedHat). [no change: all packages present]
    barrier: install done → 0 hosts notified
```

With `enablerepo: "remi,epel"` the dnf line becomes
`sudo dnf install -y --enablerepo=remi --enablerepo=epel php-pgsql`, and with the
value the upstream converge playbook sets, `enablerepo: "remi,remi-php82"`, it
becomes `sudo dnf install -y --enablerepo=remi --enablerepo=remi-php82 php-pgsql`;
with `enable_php_fpm: true` the handler wave gains the chained
`Restart php8.3-fpm (handler)` request *after* the webserver one (`php-fpm` on
RedHat). A `package` override changes only the name on the transaction line —
`php8.1-pgsql` on an Ubuntu host whose PHP is not 8.3, `php72-php-pgsql` on a
software-collections RedHat host. An Alpine host appears in no tree: no barrier
record, no request line.

### Live verification

Run for real against the demo Ubuntu host (`supervisor@192.168.0.181`, Ubuntu
24.04.5 `noble`, 1447 installed packages) with a one-host inventory and **no role
variables at all** — the entry carries no `php_pgsql` mapping, so the model
defaults are what ran. Its pre-state: a **Sury** PHP 8.3 stack
(`/etc/apt/sources.list.d/ondrej-php-noble.sources`, `php8.3-cli` 8.3.37-3+debsuryorg24.04.1+1,
`/etc/php` holding only `8.3`), no `php*-pgsql` and no `libpq5` anywhere in
`dpkg -l`, `php -m` reporting no `pgsql`, `nginx` active and owning `:80`,
`apache2` active and owning `:8080` and `:443`, `php8.3-fpm` active on the unix
socket `/run/php/php8.3-fpm.sock`.

That is the sibling contrast worth recording: where `php_redis` had to *pin*
`package` because Sury's unversioned `php-redis` tracks Sury's **default** PHP (8.6
on this host) and simulated a six-package stack upgrade, this role's
`vars/Debian.yml` literal is versioned, so it names the series the host actually
runs. `apt-cache policy php8.3-pgsql` resolved to Sury's
`8.3.37-3+debsuryorg24.04.1+1` and `apt-get install -s -y php8.3-pgsql` simulated
`0 upgraded, 2 newly installed, 0 to remove` — the extension plus Ubuntu's
`libpq5` (16.15-0ubuntu0.24.04.1), nothing else. D4's claim, observed from the
other side: the literal is right exactly when the host's PHP is 8.3, which is why
it is a role variable rather than a constant.

First invocation (dry preview, then apply — the apply tree verbatim, the
`release_meta` dict elided only for width):

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 4, 'release_meta': {'PRETTY_NAME': 'Ubuntu 24.04.5 LTS', … 'CODENAME': 'noble'}}
  wave 1
    ubuntu: Install PHP PostgreSQL dependencies (Debian). [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php8.3-pgsql
    barrier: install done → 1 host notified
  wave 2
    ubuntu: Restart apache2 (handler) [changed: apache2.service already running; apache2.service will restart]
        $ sudo systemctl restart apache2.service
```

Three waves, exactly the pinned fresh shape — the default package name and the
upstream task name verbatim on the transaction line, the handler wave riding
*only* the installing pass, and `already running; will restart` rather than
starting a stopped unit (§6's stateless-`restarted` rule). Restarting `apache2`
is safe here because apache's only `Listen`s are `8080`/`443` and nginx keeps
`:80`. The host agreed: `apt` history recorded one transaction,
`Commandline: apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold install php8.3-pgsql`
with `Install:` naming precisely those two packages (`libpq5` marked
`automatic`); `/etc/php/8.3/mods-available/pgsql.ini` and `pdo_pgsql.ini` gained
their `20-…` symlinks in both `cli/conf.d` and `fpm/conf.d`, and `php -m` then
reported `pgsql` and `pdo_pgsql`. `dpkg -l` counted 1449. `nginx.conf` was
untouched — same 883 bytes, same `e9ae40a7ba2d…`.

The second invocation:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {…}
  wave 1
    ubuntu: Install PHP PostgreSQL dependencies (Debian). [no change: all packages present]
    barrier: install done → 0 hosts notified
```

Two waves, `no change`, `0 hosts notified` and therefore **no handler wave** —
the pinned converged shape reproduced on real hardware.

The host was then restored, and only from that one transaction: both packages
were purged (`0 upgraded, 0 newly installed, 2 to remove` — simulated first, and
purged by name rather than with `--auto-remove`, because this host marks several
`php8.3-*` packages automatic and an apt-chosen sweep is not what a restore
should rely on). That took their conffiles with them (both `mods-available` ini
files and all four `conf.d` symlinks gone, `php -m` reporting no `pgsql`). Unlike
the `php_redis` run, `php8.3-fpm` needed no restart afterwards: the carried FPM
handler is gated off by `enable_php_fpm: false`, and the running master reads
`conf.d` only at start, so it never had the extension loaded to begin with.
Afterwards: `dpkg -l | grep -c '^ii'` back to **1447** and `diff` of the
package-name lists taken before and after reported **no difference at all**;
`apache2`, `nginx` and `php8.3-fpm` all still `active`, nginx on `:80`, apache on
`:8080`/`:443`, `/etc/nginx/nginx.conf` byte-identical to the snapshot
(`sha256 e9ae40a7ba2d…`), no `/tmp/reemote-*` spool residue — this role writes no
files — and `apt` history left holding the install and its exact reverse.

The RedHat branch (the bare `dnf install -y php-pgsql` the empty
`php_enablerepo` default produces, and its `--enablerepo=remi --enablerepo=epel`
variants) was not run live: this batch's live scope is the Ubuntu demo host, and
that path is pinned offline on both passes, together with the flag's three
renderings — `""`, `"remi,epel"` and `"remi,remi-php82"`. See §7.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The `include_vars` dispatch and the two `when: os_family ==` guards become the body's opening family check and one `host.family` branch | the two branches keep their upstream task names verbatim, **periods included** (`Install PHP PostgreSQL dependencies (Debian).` / `(RedHat).`), which is what keeps the single `NOTIFYING` set honest. The two `vars/<OS>.yml` values freeze to `DEBIAN_PACKAGE`/`REDHAT_PACKAGE`. Alpine has **no upstream path at all** — `include_vars` would look for a nonexistent `Alpine.yml` and neither task would run — so it stays outside `TARGET_FAMILIES` as parity, not scope |
| D2 | The notified handlers live in the *dependency* role and are **carried here** | `geerlingguy.php` ships `handlers/main.yml`; this role ships none, and reemote has no cross-role handler registry. The two daemon-name variables default to the dependency's per-family values (`apache2`/`httpd`, `php<version>-fpm`/`php-fpm`) and its three gates are reproduced on the notified set. Composing `php` first is still the faithful way to get the rest of the dependency, but this role cannot `yield from` it: php is Ubuntu-only and the RedHat branch must run too |
| D3 | `php_enablerepo` keeps its upstream default of `""`, so the RedHat install ships with no flag | the sibling `php_redis` role's defaults file carries the literal `epel`; this one carries the empty string, and Ansible's `default(omit, true)` dropped the argument — so the default RedHat run is a bare `dnf install -y php-pgsql`. `split_enablerepo` turns `"remi,epel"` (the README) or `"remi,remi-php82"` (the converge playbook) into one bare `--enablerepo=<id>` per id (issue #32, additive). On Ubuntu the variable is inert, because the upstream role reads it only on the `yum` task |
| D4 | The Debian package name stays the **versioned literal** `php8.3-pgsql`, interpolated by nothing | `vars/Debian.yml` hardcodes it: unlike `php_mysql`'s `php{{ php_default_version_debian }}-mysql` and unlike the unversioned `php-redis`/`php-memcached` names, this literal tracks neither the release nor the role's own version variable. It is kept verbatim (the README lists it as the Debian default and tells operators to override `php_pgsql_package` for "a unique/special package"), so `default_version_debian` moves only the carried FPM unit — asserted on an Ubuntu 22.04 host and with the variable set, where package and unit deliberately disagree |
| D5 | The play-end `notify` becomes the in-stream checkpoint | `changed_hosts` reads `checkpoint("install done")`'s report, so the restarts ride only the pass that actually installed something, and the chained handler collapses to the documented upstream-first listing — the webserver request preceding the FPM one on the same host is all the notification chain guaranteed |
| D6 | The role's implicit variable assumptions become pydantic validation | `default_version_debian` must be dotted digits if set (the same check `PhpVars` runs), the two FPM fields are `Literal`s, `package` must be non-empty, and a bad value raises `ValidationError` — a `ValueError`, so the runner maps it — before any host is contacted |
| D7 | The role's `molecule` scaffolding stays out | the pre-task `apt: update_cache=yes` is harness, not role behaviour (the role's own `apt` task never asks for a refresh); the `repo-remi`/`apache`/`postgresql`/`php` plays and the `php -i \| grep 'PostgreSQL Support => enabled'` post-task belong to the harness too — reemote has no test-phase hook, and this role installs neither a PostgreSQL server nor PHP itself, exactly as the README frames it |

## 9. Scoped out

* **Non-target families.** Alpine (never supported upstream — no
  `vars/Alpine.yml`, no `apk` task, absent from `meta`) is guarded out. Plain
  **Debian** hosts ride the same `Debian.yml` path upstream, but the agreed
  migration target is the Ubuntu and RedHat families, so a `"Debian"`-declared
  host is guarded out too; extending `TARGET_FAMILIES` is a one-constant change
  since Ubuntu already carries the Debian branch.
* **Verifying the extension.** Upstream's post-task greps `php -i` for
  `PostgreSQL Support => enabled`. reemote has no test-phase hook and this role
  owns only the package transaction, so the check stays with the operator (an
  `act(Shell, …)` in their own deploy, or `php -m`), exactly as D7 frames it.
* **Installing PostgreSQL itself.** The README's example playbook pairs this role
  with `geerlingguy.postgresql`; the server is
  [`postgresql`](postgresql.md)'s job, and the molecule play that pulls it in is
  harness (D7).
* **The full PHP dependency.** This role installs only the pgsql extension, like
  upstream. The webserver, the PHP packages and the FPM unit are the `php` (and
  `apache`/`nginx`) roles' work; composing them is the equivalent of the role's
  `dependencies: [{role: geerlingguy.php}]` meta entry.
* **Restarting a deliberately stopped FPM.** The upstream handler's
  `when: php_fpm_state == 'started'` gate is carried verbatim: an
  `fpm_state: stopped` host installs the extension but never starts the service
  back.

--->
