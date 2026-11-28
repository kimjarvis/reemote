# php_mysql — PHP MySQL extension role

| | |
| --- | --- |
| Role | [`geerlingguy.php-mysql`](https://github.com/geerlingguy/ansible-role-php-mysql) |
| Module | [`reemote.roles.php_mysql`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/php_mysql.py) |
| Example | [`examples/roles/php_mysql.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_mysql.py) |
| Target | **Ubuntu** and **RedHat** — hosts in those two OS families |
| Variables | the entry's `php_mysql` role mapping → `PhpMySqlVars` |

<!---
| Waves | 2 converged / 3 changed (the handler wave only rides the installing pass) |
| Outputs | none — the body returns `None` on every path |
| Extra deps | none — the role renders nothing |
| Offline test | [`tests/roles/test_php_mysql.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_php_mysql.py) |

`php_mysql` installs the PHP MySQL extension package — the one task the
upstream role has — and runs the two handlers that task notifies:
`restart webserver`, then the chained `restart php-fpm`.

This is the **handler-carrying dependency** of the migration sequence.
Upstream ships no `handlers/main.yml` at all: the play's `notify` reached into
the *declared dependency* [`geerlingguy.php`](https://github.com/geerlingguy/ansible-role-php)
for both handlers, which is exactly the cross-role handler resolution reemote
has no registry for. The role therefore carries the handlers' effective
behaviour itself — the two daemon names with the dependency's per-family
defaults, and the three upstream gates (`enable_webserver`, `enable_php_fpm`,
`fpm_state == 'started'`) — as its own variables:

```python
hv = v.for_host(host)
if host.family not in TARGET_FAMILIES:
    return
distribution = yield fact(LinuxDistribution)          # wave 0: the version read
rv = resolve_mysql(hv, host.family, distribution)
yield from install(host.family, rv.packages, rv.enable_repos)(host)
report = yield checkpoint("install done")             # wave 1; this *is* the notify
notified = changed_hosts(report, NOTIFYING)
yield from handler(rv, hv, webserver_hosts, fpm_hosts)(host)   # wave 2, only if notified
```

Unlike `php_xdebug`, this role cannot `yield from` the shipped `php` role to
get its dependency: that role is Ubuntu-only and this one's RedHat half must
run too, so the two handlers are reproduced in-stream instead of imported
(D2). Composing `php` first remains the faithful way to get the *rest* of the
dependency — the two roles only overlap on the handler variables.

## 1. What it is, and where it came from

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `include_vars` OS-family dispatch (`vars/Debian.yml`, `vars/RedHat.yml`) | the body's opening family check + one `host.family` branch in `resolve_mysql`/`install` | recipe (D1) |
| `set_fact: php_mysql_package` (unless already defined) | `PhpMySqlVars.package` — `None` falls back to the family's name | covered |
| `yum: name={{ php_mysql_package }} enablerepo={{ php_enablerepo }}` (`when: os_family == 'RedHat'`) | `op(dnf.packages, packages=(…, ), enable_repos=…, sudo=True)` under the upstream task name | covered |
| `apt: name={{ php_mysql_package }}` (`when: os_family == 'Debian'`) | `op(apt.packages, packages=(…, ), sudo=True)` under the upstream task name | covered |
| the Debian package name's `php{{ php_default_version_debian \| default('7.4') }}-mysql` | `php_version()` imported from the `php` role — override → Ubuntu version table → `8.2` | deviation (D3) |
| `notify: restart webserver` + `notify: restart php-fpm` (both handlers live in `geerlingguy.php`) | `checkpoint("install done")` → `changed_hosts` → `service_handler` ×2, webserver yielded first | recipe (D4) |
| the handlers' upstream gates (`php_enable_webserver`, `php_enable_php_fpm`, `php_fpm_state == 'started'`, `php_fpm_handler_state`) | five carried variables on `PhpMySqlVars` (D2) + the body's notified-set gating | deviation (D2) |
| `php_enablerepo: "remi,epel"` (comma-separated string) | `split_enablerepo` → `dnf.packages(enable_repos=("remi", "epel"))` — one `--enablerepo=<id>` per id | covered (D5) |
| the role's implicit variable assumptions | pydantic validation on `PhpMySqlVars` | deviation (D6) |

No library gap blocked this migration, so none was filed: `dnf.packages`
already renders `enable_repos=` as exactly Ansible's `yum: enablerepo=`
spelling (issue
[#32](https://github.com/kimjarvis/reemote/issues/32) — the *additive* flag,
never `repos=`, which would replace the repo set), and the checkpoint +
`changed_hosts` pair is the documented handler recipe.

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — the role ships no templates and renders nothing;
the package name is one f-string.

SSH access to each target host with the key named in its `connection`, and
passwordless sudo (or a `privilege` section in the inventory): both install
requests and both handler requests carry `sudo=True`, because reemote has no
play-level `become` — the role's README runs the whole play with it.

## 3. Variables

`PhpMySqlVars` is a frozen pydantic model (`extra="forbid"`) whose fields
carry bare names; the role name passed to `resolve_vars` binds the entry's
`php_mysql` role mapping, so Ansible's `php_enablerepo` is simply
`enablerepo` there.

--->

::: reemote.roles.php_mysql
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - php_mysql

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `package` | `str \| None` | `None` (family name) | `php_mysql_package` |
| `enablerepo` | `str` | `""` — RedHat-only, **inert on Ubuntu** (D5) | `php_enablerepo` |
| `default_version_debian` | `str \| None` | `None` (Ubuntu table) | `php_default_version_debian` |
| `enable_webserver` | `bool` | `true` | `php_enable_webserver` |
| `enable_php_fpm` | `bool` | `false` | `php_enable_php_fpm` |
| `webserver_daemon` | `str \| None` | `None` (`apache2`/`httpd`) | `php_webserver_daemon` |
| `fpm_daemon` | `str \| None` | `None` (`php<version>-fpm`/`php-fpm`) | `php_fpm_daemon` |
| `fpm_state` | `Literal["started","stopped","restarted","reloaded"]` | `started` | `php_fpm_state` |
| `fpm_handler_state` | `Literal["restarted","reloaded","started"]` | `restarted` | `php_fpm_handler_state` |

<!---

Precedence is `model defaults < inventory role mapping < overrides>`. The
five handler fields (D2) carry the dependency role's variables under the same
bare names `PhpVars` uses, so one operator value moves both roles when they
are composed. Validation is fail-fast, before any host is contacted:
`default_version_debian` must be dotted digits if set — the same check the
`php` role runs — the two FPM fields are `Literal`s, and `extra="forbid"`
plus `resolve_vars`' binding report a key that names no field.

### 3.1 The family dispatch

| Family | Package (no override) | Install op | Handler daemons (no override) |
| --- | --- | --- | --- |
| Ubuntu | `php<resolved>-mysql` | `apt.packages` | `apache2`, `php<resolved>-fpm` |
| RedHat | `php-mysqlnd` | `dnf.packages` (+ `enable_repos`) | `httpd`, `php-fpm` |

The `<resolved>` version is `php_version()` from the `php` role:
`default_version_debian` → the Ubuntu table (`20 → 7.4`, `22 → 8.1`,
`24 → 8.3`) → `8.2` (D3). That is why the distribution barrier runs on both
families even though RedHat ignores its answer — the upstream
`include_vars` resolved these same variables on every target host.

## 5. Run it

The role is library code; `examples/roles/php_mysql.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json` from the current working directory,
resolves the role's variables (no call-site overrides — the inventory
mapping is enough), builds the deploy from the `php_mysql` factory and
drives it with `run_waves` — a `dry=True` one-wave preview, then the apply —
printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import PhpMySqlVars, php_mysql

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(PhpMySqlVars, "php_mysql", inventory)
    deploy = php_mysql(vars_set)                                  # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)  # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)            # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/php_mysql.py
```

The `dry=True` pass parks at the role's very first item, the
`LinuxDistribution` barrier (`barrier: LinuxDistribution → unknown until
run`): the plan needs the release before it can name the package, so the
dry preview shows no request at all. A converged rerun is the honest
preview.

**Shared demo hosts.** The installing pass restarts the webserver unit
(`apache2` on Ubuntu, `httpd` on RedHat) by default — on a host where
another server owns port 80 (the shipped `ubuntu` demo host runs nginx
while apache2 sits failed), set `enable_webserver: false` or point
`webserver_daemon` at the unit that actually serves, the same as an
operator setting `php_webserver_daemon`.

**Run the program twice.** The second run must report no change and queue no
restart: the package is installed, so the checkpoint names nobody and the
handler wave disappears entirely. That is the migration's idempotence claim,
and the offline suite asserts it on both families.

### 5.1 Composing this role

`examples/roles/php_mysql.py` runs `php_mysql` on its own. To use it as a
*component* of a larger deploy, see
[`examples/roles/composing_roles.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composing_roles.py):
a parent per-host generator embeds the role with
`yield from scoped("php_mysql", php_mysql(v))(host)`. The role publishes no
outputs — nothing in the corpus consumes any — so it returns `None` on every
path, the family-guard one included. Composing it *after* `php` (or
`apache`) is the deployment that mirrors the upstream dependency chain; the
handler variables then simply exist on both roles and should be set
consistently.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is
not appended — so the wave count is **host-dependent**:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(LinuxDistribution)` | the version read the dependency chain performed before this role's first task (D3); its answer selects the Ubuntu package name and FPM unit |
| 1 | `install`: `apt.packages(("php<version>-mysql",))` on Ubuntu, `dnf.packages(("php-mysqlnd",), enable_repos=…)` on RedHat — closed by `checkpoint("install done")` | the checkpoint **is** the play-end `notify` of both handlers: it reads the wave it just closed and names the hosts whose install changed |
| 2 | `handler`: `service_handler(notified, (webserver,), action="restarted")` then `service_handler(notified, (fpm,), action=…)` — only on the gates the variables allow | the upstream chain (`restart webserver` → `restart php-fpm`) collapses to the documented upstream-first listing: the webserver request precedes the FPM one on the same host |

Two ordering rules are load-bearing:

* **The checkpoint immediately follows the install.** A checkpoint placed
  after the handler wave would read the handler's own entries and notify
  nobody.
* **`restarted` is stateless and always reports changed** — faithful to
  Ansible's service module, and why the installing pass shows the handler
  lines even when the unit was already up. On the converged pass the
  checkpoint names nobody, `service_handler` yields no request, and the
  handler wave is not appended at all.

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` returns
before its first `yield`, so it emits no requests, no barriers and no report
lines at all — including Alpine, which the upstream role never supported.

## 7. Transcript

From `tests/roles/test_php_mysql.py::test_tree_snapshot`, against a simulated
Ubuntu 24.04 host and a simulated Rocky 9 host (each with the role's default
variables). Fresh Ubuntu host, first pass:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PHP MySQL dependencies (Debian) [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php8.3-mysql
    barrier: install done → 1 host notified
  wave 2
    ubuntu: Restart apache2 (handler) [changed: apache2.service not running (None), will start]
        $ sudo systemctl start apache2.service
```

The rerun — the distribution barrier is a real read, not a cached plan value,
so it still closes wave 0; the install converges, the checkpoint names
nobody, and **the handler wave disappears**:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PHP MySQL dependencies (Debian) [no change: all packages present]
    barrier: install done → 0 hosts notified
```

The RedHat first pass differs only in the module line — the static
`vars/RedHat.yml` name, the dnf command, and the dependency's RedHat daemon
default:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 0, 'release_meta': {}}
  wave 1
    rocky: Install PHP MySQL dependencies (RedHat) [changed: 1 package(s) to install]
        $ sudo dnf install -y php-mysqlnd
    barrier: install done → 1 host notified
  wave 2
    rocky: Restart httpd (handler)  [changed: httpd.service not running (None), will start]
        $ sudo systemctl start httpd.service
```

With `enablerepo: "remi,epel"` the dnf line becomes
`sudo dnf install -y --enablerepo=remi --enablerepo=epel php-mysqlnd`, and
with `enable_php_fpm: true` the handler wave gains the chained
`Restart php8.3-fpm (handler)` request *after* the webserver one. An Alpine
host appears in no tree: no barrier record, no request line.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The `include_vars` dispatch and the two `when: os_family ==` guards become the body's opening family check and one `host.family` branch | the two branches keep their upstream task names verbatim (`Install PHP MySQL dependencies (Debian)` / `(RedHat)`), which is what keeps the single `NOTIFYING` set honest. Alpine has **no upstream path at all** — `include_vars` would look for a nonexistent `Alpine.yml` — so it stays outside `TARGET_FAMILIES` as parity, not scope |
| D2 | The notified handlers live in the *dependency* role and are **carried here** | `geerlingguy.php` ships `handlers/main.yml`; this role ships none, and reemote has no cross-role handler registry. The two daemon-name variables default to the dependency's per-family values and its three gates are reproduced on the notified set. Composing `php` first is still the faithful way to get the rest of the dependency, but this role cannot `yield from` it: php is Ubuntu-only and the RedHat branch must run too |
| D3 | The Debian name's literal `default("7.4")` resolves through `php_version()` instead | inside the declared dependency chain the literal never fires — the php role resolves `php_default_version_debian` from its Ubuntu table — so importing that function keeps the package name in lockstep with the PHP the stack installs (Ubuntu 24.04 → `php8.3-mysql`; the README's `php8.2-mysql` example is the same function's fallback). The field is named `default_version_debian` for the same reason |
| D4 | The play-end `notify` becomes the in-stream checkpoint | `changed_hosts` reads `checkpoint("install done")`'s report, so the restarts ride only the pass that actually installed something, and the chained handler collapses to the documented upstream-first listing — the webserver request preceding the FPM one on the same host is all the notification chain guaranteed |
| D5 | `php_enablerepo` stays a comma-separated string | `split_enablerepo` turns `"remi,epel"` into the tuple `dnf.packages(enable_repos=…)` renders as one bare `--enablerepo=<id>` per id — Ansible's `yum: enablerepo=` spelling, additive (issue #32). On Ubuntu it is inert, because the upstream role only reads it on the yum task; the field stays so an existing inventory binds |
| D6 | The role's implicit variable assumptions become pydantic validation | `default_version_debian` must be dotted digits if set (the same check `PhpVars` runs), the two FPM fields are `Literal`s, and a bad value raises `ValidationError` — a `ValueError`, so the runner maps it — before any host is contacted |

## 9. Scoped out

* **Non-target families.** Alpine (never supported upstream — no
  `vars/Alpine.yml`, no `apk` task, absent from `meta` and the CI matrix) is
  guarded out. Plain **Debian** hosts ride the same `Debian.yml` path
  upstream, but the agreed migration target is the Ubuntu and RedHat
  families, so a `"Debian"`-declared host is guarded out too; extending
  `TARGET_FAMILIES` is a one-constant change since Ubuntu already carries
  the Debian branch.
* **The full PHP dependency.** This role installs only the MySQL extension,
  like upstream. The webserver, the PHP packages and the FPM unit are the
  `php` (and `apache`/`nginx`) roles' work; composing them is the
  equivalent of the role's `dependencies: [{role: geerlingguy.php}]` meta
  entry.
* **Software Collections spelling.** The README's `php72-php-mysqlnd` case
  is an override (`package: php72-php-mysqlnd`), not a default — matching
  upstream, whose default stays `php-mysqlnd`.
* **Restarting a deliberately stopped FPM.** The upstream handler's
  `when: php_fpm_state == 'started'` gate is carried verbatim: an
  `fpm_state: stopped` host installs the extension but never starts the
  service back.

--->
