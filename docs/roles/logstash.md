# logstash — Logstash log pipeline role

| | |
| --- | --- |
| Role | [`geerlingguy.logstash`](https://github.com/geerlingguy/ansible-role-logstash) |
| Module | [`reemote.roles.logstash`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/logstash.py) |
| Runner | [`examples/roles/logstash.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/logstash.py) |
| Target | **Ubuntu, RedHat** — hosts in the `"Ubuntu"` or `"RedHat"` OS family |
| Variables | the entry's `logstash` role mapping → `LogstashVars` |

<!---
| Waves | `3` on **both** Ubuntu passes — one checkpoint plus the plugin-list `act`, then a tail that always follows; `4` on RedHat — a leading `control` key fetch closes an empty wave 0; `+1` wave per missing plugin |
| Outputs | none — the deploy returns `None`; no other role reads logstash's results |
| Extra deps | **`reemote[templates]`** (jinja2 renders the beats/syslog/output templates) |
| Offline test | [`tests/roles/test_logstash.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_logstash.py) |
| Factory | plain (non-`async`) — the runner calls `logstash(v)`; the renders, the SSL read and the version branch are control-side Python inside the body, not barriers |

`logstash` installs Logstash on Ubuntu and RedHat hosts: on Debian the
`apt-transport-https`/`gnupg2` dependencies, the Elasticsearch signing key
downloaded into `/etc/apt/trusted.gpg.d/logstash.asc`, the `artifacts.elastic.co`
apt repository (appended to `/etc/apt/sources.list`, with its change-gated index
refresh), the `logstash` package and the packaged `logstash` account added to the
`adm` group so it can read the local syslog; on RedHat the `rpm_key` import into
the rpm keyring and `setup-RedHat.yml`'s repository file through `dnf.repo`, then
the package. Family-neutral from there: the rendered `/etc/logstash/conf.d`
config files (the beats input, the elasticsearch output, the five filter files
the role ships in `files/filters`) with their metadata companions, the local-
syslog input created or removed on its own gate, the optional SSL key-pair
directory and its two files, then the `logstash-plugin` `list`/`install` pair,
the started/enabled service and one restart handler. It is the elasticsearch
vendor-repo twin plus a second command stage: the role's two `command:` tasks
become `act(Shell)` barriers, so logstash is the corpus's **act-pair role** —
the plugin read runs every pass and a plugin install notifies the restart
*synthetically* (D7), because an `act` records nothing in the report.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("logstash", logstash(v))(host)` and a run is one `run_waves`
pass. The Ansible role's whole task list *and* its handler are that single
deploy, and its `defaults/main.yml` is `LogstashVars`.

The Ubuntu stream is **two waves and one checkpoint**, plus the two `command`
tasks the `plugins.yml` pair becomes:

```python
yield from install(plan)(host)               # wave 0 — deps, key, repo, package, user
yield from configure(plan)(host)             #         + install/companion pairs, filters, syslog
yield from secure(plan)(host)                #         + the SSL directory and copies (if enabled)
wave_report = yield checkpoint("configure done")   # the notification read
notified = changed_hosts(wave_report, NOTIFY_RESTART)
result = yield act(Shell, command=plugin_list_command)  # wave 1 — the list read
for plugin in missing_plugins(result["stdout"], plan.plugins):
    yield act(Shell, command=plugin_install_command(plugin))  # +1 wave each
    notified = notified | {host.name}        # D7 — an act leaves no report entry
yield from start(plan)(host)                 # the tail — service, then restart
yield from handler(notified)(host)           # Ansible flushed `restart logstash` at play end
```

There is **no fact barrier at all**: the only remote reads are the `act` pair
the `command` tasks become, and the RedHat path's control-side key fetch. The
`ssl.yml` sources are controller-side files read with an ordinary Python read
inside the body (the apache §3 recipe — no extra wave), then installed through
`files.install`.

## 1. What it is, and where it came from

The role's tasks — and its handler — map onto reemote requests and barriers:

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `include_tasks: setup-{{ ansible_os_family }}.yml` | the `TARGET_FAMILIES` guard and the family branch inside `install`: `setup-Debian.yml`'s requests on Ubuntu, `setup-RedHat.yml`'s on RedHat — no `LinuxDistribution` read, the inventory `family` declaration dispatches | recipe |
| `apt: name=[apt-transport-https, gnupg2]` | `apt.packages(packages=DEPENDENCIES, sudo=True)` — one request, the role's own order | covered |
| `apt_key: url=…/GPG-KEY-elasticsearch` | `files.download(url=KEY_URL, dest="/etc/apt/trusted.gpg.d/logstash.asc", mode="0644")` — control-side fetch, content-idempotent install (D1) | recipe |
| `apt_repository: repo="deb …/7.x/apt stable main" update_cache=true` (no `name`) | `apt.repo(src=…, update_cache=True)` with **no `filename`** — the same `/etc/apt/sources.list` the unnamed task appended to; the refresh rides the change (D2) | covered |
| `apt: name={{ logstash_package }}` | `apt.packages(packages=(plan.package,), present=True)` — the pin rides the package string | covered |
| `user: name=logstash group=logstash groups=adm` `notify: restart logstash` (Debian only) | `server.user(user="logstash", group="logstash", groups=("adm",), sudo=True)` — reconciled through the `Users` fact; the name notifies, RedHat has no twin | covered |
| `rpm_key: key=…/GPG-KEY-elasticsearch state=present` | `control(files.fetch_url)` → `dnf.key(src=BytesIO, keyid="d88e42b4", sudo=True)` — a stream, not a URL the target reads, and a pinned short id so the import converges through `RpmGpgKeys` (D9) | recipe |
| `template: logstash.repo.j2 → /etc/yum.repos.d/logstash.repo` | `dnf.repo(src=f"logstash-{version}", baseurl=…, description=…, gpgkey=KEY_URL)` — the constructed file keeps the section id and the still-honoured lines, drops the two inert ones (D10) | recipe |
| `package: name={{ logstash_package }}` (RedHat) | `dnf.packages(packages=(plan.package,), present=True)` — the generic task's dnf twin | covered |
| `template: 01-beats-input.conf.j2 + 30-elasticsearch-output.conf.j2 … mode=0644` `with_items` `notify` | control-side Jinja2 render → one `files.install` + `files.file` companion pair per file ("Create beats input configuration" / "Set beats input configuration attributes", and the output twin); both names notify (D3, D4) | recipe |
| `copy: files/filters/*.conf … mode=0644` `with_items` `notify` | the five shipped filter files as static constants → five `files.install` + companion pairs; every name notifies (D3, D4) | recipe |
| `template: 02-local-syslog-input.conf.j2 …` `when: logstash_monitor_local_syslog` `notify` | `files.install` + companion pair when the flag is on (D5) | recipe |
| `file: 02-local-syslog-input.conf state=absent` `when: not …` `notify` | `files.file(path=SYSLOG_PATH, present=False)` in the `else` branch; a real removal notifies (D5) | recipe |
| `file: {{ ssl_dir }} state=directory mode=0755` | `files.directory(path=ssl_dir, mode="0755")` — no `notify`, so its name is not in `NOTIFY_RESTART` | covered |
| `copy: ssl key + certificate … mode=0644` `with_items` `notify` | the two controller-side files the body already read, each a `files.install` + companion pair (key first, cert second); both names notify (D11) | recipe |
| `command: ./bin/logstash-plugin list` (`chdir`, `changed_when: false`, `register`) | `act(Shell, command=plugin_list_command(hv), sudo=True)` — the `chdir` inlined into a `sudo sh -c 'cd … && …'` chain, the `Result` is data the body fail-checks, and the read never feeds the notification set (D6, D8) | barrier |
| `command: ./bin/logstash-plugin install <item>` (`when: item not in …stdout`, `notify`) | one `act(Shell, command=plugin_install_command(hv, plugin), sudo=True)` per missing plugin; on success the body adds this host to the notification set itself, because an `act` records nothing (D7) | barrier |
| `meta: flush_handlers` (play end) + `service: name=logstash state=started enabled=…` | `wave_report = yield checkpoint("configure done")` → `changed_hosts(…, NOTIFY_RESTART)`, then `systemd.service(service="logstash", running=True, enabled=…)` **before** `restart_handler(notified, "logstash")` — the role's own flush-at-play-end order | barrier |

The task mapping needed no library extension. The two `command:` tasks were the
role's only shape that has no operation equivalent, and the barrier model
carries them directly as `act` reads (D6, D7); the Phase 3 sweep over the open
issues found nothing new. The key's `apt_key` re-import is the one faithfulness
choice *not* copied (D1), and the elevated install's own `mkdir -p` makes
`/etc/logstash/conf.d` a side effect rather than a task (D4).

## 2. Install

```bash
pip install "reemote[templates]"   # or: uv add "reemote[templates]"
```

`jinja2` is the only extra: `01-beats-input.conf.j2` carries an `{% if %}`
guard on the SSL pair and the `basename` filter, and
`30-elasticsearch-output.conf.j2` renders the hosts list through `to_json`;
`02-local-syslog-input.conf.j2` and the five filter files are plain text. The
import enters only through `reemote.roles._render`, *inside* the render
functions, so `import reemote.roles` stays clean without the extra and a missing
`jinja2` surfaces at render time rather than at import time.

SSH access to each Ubuntu host with the key named in its `connection`, and
passwordless sudo (or a `privilege` section in the inventory): every request
carries `sudo=True`, because reemote has no play-level `become`. The key and
config writes are spool-and-install (`files.download`, `files.install`), so the
transfers themselves never elevate. Logstash also needs a **Java runtime** — the
README's `geerlingguy.java` prerequisite; the migrated answer is to compose the
shipped `java` role in the parent deploy (D12). The rendered output config also
names Elasticsearch nodes — the shipped `elasticsearch` role installs it — but
this role only writes the config, so the output stays the caller's to provide.
The controller needs egress to `artifacts.elastic.co` for the key fetch and, on
RedHat, the target reads the repository itself when it installs the package.
--->

::: reemote.roles.logstash
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - logstash

**Variables:**

### Role variables (`defaults/main.yml`)

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `version` | `str` | `7.x` — the Elastic repository channel; selects the apt line and the `dnf.repo` section/baseurl | `logstash_version` |
| `package` | `str` | `logstash` — the README pins a concrete version *through the name* (`logstash=1:7.10.2-1`) | `logstash_package` |
| `listen_port_beats` | `int` | `5044` — the `beats` input's port | `logstash_listen_port_beats` |
| `elasticsearch_hosts` | `tuple[str, …]` | `("http://localhost:9200",)` — the output's `hosts` list, rendered through `to_json` | `logstash_elasticsearch_hosts` |
| `local_syslog_path` | `str` | `/var/log/syslog` — the file the local-syslog input tails | `logstash_local_syslog_path` |
| `monitor_local_syslog` | `bool` | `True` — create the input, or ensure its file is absent (both notify, D5) | `logstash_monitor_local_syslog` |
| `logstash_dir` | `str` | `/usr/share/logstash` — the `chdir` of both `logstash-plugin` commands | `logstash_dir` |
| `ssl_dir` | `str` | `/etc/pki/logstash` — the destination directory of the SSL pair | `logstash_ssl_dir` |
| `ssl_certificate_file` | `str` | `""` — controller-local certificate path; empty disables the whole `ssl.yml` stage | `logstash_ssl_certificate_file` |
| `ssl_key_file` | `str` | `""` — controller-local key path; both-or-neither with the certificate (D11) | `logstash_ssl_key_file` |
| `enabled_on_boot` | `bool` | `True` — the final `service` task's `enabled` | `logstash_enabled_on_boot` |
| `install_plugins` | `tuple[str, …]` | `("logstash-input-beats", "logstash-filter-multiline")` — the plugins `plugins.yml` installs when the list read does not report them | `logstash_install_plugins` |
| `setup_default_config` | `bool` | `True` — gate for the two template tasks and the five filter files (the syslog input is *not* gated) | `logstash_setup_default_config` |

<!---
Precedence is `model defaults < inventory role mapping < overrides`. Validation
is fail-fast at `resolve_vars`, before any host is contacted: `package`,
`logstash_dir`, `ssl_dir` and `local_syslog_path` must be non-empty strings, and
the SSL key and certificate are **both-or-neither** — a model validator rejects
a set key with an empty certificate, which upstream discovered mid-run as a copy
task with an empty `src` (D11). `listen_port_beats` keeps pydantic's lax int
coercion (`"5045"` is accepted as `5045`, the repo-wide convention);
`elasticsearch_hosts` and `install_plugins` are sequences, so a JSON list binds
to the tuple field. A wrongly typed value is a pydantic `ValidationError` — a
`ValueError`, so the runner maps it. A key naming no field in the role mapping,
such as `packagez`, raises `RoleVarsError` naming the valid keys.

## 5. Run it

The role is library code; `examples/roles/logstash.py` is the runnable artifact
— a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the
role's variables (the defaults overlaid with the entry's `logstash` role
mapping, then the call-site `overrides`), builds the deploy from the `logstash`
factory and drives it with `run_waves` — a `dry=True` preview, then the real
apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import LogstashVars, logstash

LOGSTASH_OVERRIDES = {
    "listen_port_beats": 5045,
    "elasticsearch_hosts": ("http://localhost:9200", "http://es2.example:9200"),
}

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(LogstashVars, "logstash", inventory, overrides=LOGSTASH_OVERRIDES)
    deploy = logstash(vars_set)                                              # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)            # parks at the checkpoint
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)                      # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/logstash.py
```

The call-site `LOGSTASH_OVERRIDES` move the `beats` input to `5045` and point
the output at two Elasticsearch nodes, so the demonstration writes both config
files visibly different from the role's defaults — the checkpoint then has a
notification and the `restart logstash` handler something to fire on. The
`dry=True` pass is *not* empty: the role's first items are requests, so the dry
run plans the whole configure wave and then parks on the checkpoint barrier
(`barrier: configure done → unknown until run`) — the notification read needs a
real apply report, so the plugin acts, the service task and the handler stay
unplanned, exactly like Ansible's `--check` skipping handlers. Nothing is
applied. (On RedHat the first barrier is the key fetch instead, so the dry pass
parks there and plans nothing at all.)

**Run the program twice.** The second pass must report no change at all: the
dependencies and the package are installed, the key and the repository line are
in place (so the change-gated `apt-get update` never re-runs), the `logstash`
user is in `adm`, every config file is byte-identical with root:root `0644`
metadata, and the service is running and enabled — the checkpoint notifies
nobody, so no restart appears. The plugin `list` act still runs (an `act` is not
a state gate — D6), but its stdout reports both plugins present, so no `install`
act fires and the synthetic notify never queues. That is the migration's
idempotence claim, and the offline suite asserts it — a stronger claim than the
elasticsearch role's, since logstash has no always-changed wait line.

## 6. What it does

One deploy. The checkpoint closes the configure wave; the plugin `list` act and
the tail — service, then restart — follow it. Ansible ran `flush_handlers` at
play end, after the service task, so the tail wave *never disappears* even once
converged — the service task is still enforced:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `install`: `apt.packages(DEPENDENCIES)`, `files.download(key)`, `apt.repo(src, update_cache=True)`, `apt.packages((package,))`, `server.user(adm)` — then `configure`: install/companion pairs for the two templates, the five filters and the syslog input — then `secure` (if enabled) — then `checkpoint("configure done")` | every input is a resolved variable or a frozen constant, so the whole task list is one pure request wave, in the role's own order; the checkpoint reads its outcome |
| 1 | `act(Shell, plugin_list_command)` — the `logstash-plugin list` read | the only thing the tail needs that a request cannot supply: what plugins the machine already reports |
| 2 | `start`: `systemd.service(running=True, enabled=…)`, then `handler`: `restart_handler(notified, "logstash")` (request only on notified hosts) | the post-`flush_handlers` tail: state enforcement first, then the restart — in yield order within the wave |

On RedHat, `install` opens with the `control(files.fetch_url)` barrier, so the
numbering shifts by one wave: wave 0 is that fetch alone, wave 1 the dnf setup
plus the identical configure requests and checkpoint, wave 2 the list act, wave
3 the identical tail — the table's rows, one wave later. When a plugin is
missing, each `logstash-plugin install` act closes its own wave, so the tail
slides one wave later per install (five waves for two missing plugins).

Four rules are load-bearing:

* **Two `act` barriers, no facts, no `LinuxDistribution` read.** The only
  remote reads are the `plugins.yml` pair; the family branch is decided by the
  inventory `family` declaration alone. A `fact(FileExists)` before the list
  act would duplicate the operation-internal gating the install already did, so
  none exists — the read is unconditional, like Ansible's
  `changed_when: false`.
* **Three waves on both Ubuntu passes.** Like elasticsearch, the service task
  and the plugin read follow the checkpoint unconditionally, so the second wave
  never collapses — but unlike elasticsearch, the converged pass reports
  *nothing* changed: there is no stateless poll in this role.
* **A plugin install notifies without a report entry (D7).** `changed_hosts`
  can only see requests, so after a successful install the body adds this host
  to the notification set itself (`notified | {host.name}`); the `list` act's
  stdout still gates *which* installs run (D8 — the raw substring test, faithful
  to `item not in stdout`).
* **The handler entry is the library's generated name.** The log line is
  `Restart logstash (handler)` — `restart_handler`'s default label — and
  `changed_hosts` matches the *notifying* names exactly; the dependency, key,
  repository, package, SSL-directory and final `service` tasks carry no `notify`
  in the role, so their changes never restart the daemon.

A host whose `family` is in neither `TARGET_FAMILIES` returns before its first
`yield`: no requests, no barriers, no report lines — upstream ships no
`setup-Alpine.yml`, so an Alpine entry in a shared inventory is never contacted.

## 7. Transcript

From `tests/roles/test_logstash.py`, against the simulated Ubuntu host at the
role's defaults, plus an Alpine host the role never touches. The key fetch is
stubbed at the control-side seam and the plugin-list answer rides the
`shell_results` seam — the simulation never runs `logstash-plugin`. Dry preview
first: the configure wave is planned, the checkpoint is unknown, nothing is
applied.

```text
(root)
  wave 0
    ubuntu: Ensure required dependencies are installed [changed: 2 package(s) to install]
    ubuntu: Add Elasticsearch apt key   [changed: content /etc/apt/trusted.gpg.d/logstash.asc is absent, will install]
    ubuntu: Add Logstash repository     [changed: apt repo "deb …/7.x/apt stable main" missing, will be added to /etc/apt/sources.list; apt update]
    ubuntu: Install Logstash            [changed: 1 package(s) to install]
    ubuntu: Add Logstash user to adm group [changed: user logstash differs, will update]
    ubuntu: Create beats input configuration [changed: content …/01-beats-input.conf is absent, will install]
    ubuntu: Set beats input configuration attributes [no change: file …/01-beats-input.conf already exists]
    ubuntu: Create elasticsearch output configuration [changed: content …/30-elasticsearch-output.conf is absent, will install]
    ubuntu: Set elasticsearch output configuration attributes [no change: …]
    ubuntu: Create Logstash filter 10-syslog.conf … 15-drupal.conf [changed ×5, companions no change ×5]
    ubuntu: Create Logstash configuration file for local syslog [changed: content …/02-local-syslog-input.conf is absent, will install]
    ubuntu: Set local syslog configuration attributes [no change: …]
    barrier: configure done → 1 host notified
  wave 1
    barrier: Get list of installed plugins → {'exit_status': 0, 'stdout': 'logstash-input-beats\nlogstash-filter-multiline\n', …}
  wave 2
    ubuntu: Ensure Logstash is started and enabled on boot [changed: logstash.service not running (None), will start; not enabled, will enable]
    ubuntu: Restart logstash (handler)  [changed: logstash.service already running; logstash.service will restart]
```

The rerun — every *state* request is a no-op, the checkpoint notifies nobody,
the list act reports both plugins present so no install fires, and **the handler
never appears**; the act and the always-following service keep three waves:

```text
(root)
  wave 0
    ubuntu: Ensure required dependencies are installed [no change: all packages present]
    ubuntu: Add Elasticsearch apt key   [no change: content already up to date (/etc/apt/trusted.gpg.d/logstash.asc)]
    ubuntu: Add Logstash repository     [no change: apt repo "deb …/7.x/apt stable main" exists]
    ubuntu: Install Logstash            [no change: all packages present]
    ubuntu: Add Logstash user to adm group [no change: user logstash already as requested]
    ubuntu: Create/Set ×15 configs      [no change: content already up to date; file already exists]
    barrier: configure done → 0 hosts notified
  wave 1
    barrier: Get list of installed plugins → {'exit_status': 0, 'stdout': 'logstash-input-beats\nlogstash-filter-multiline\n', …}
  wave 2
    ubuntu: Ensure Logstash is started and enabled on boot [no change: already running; already enabled]
```

The missing-plugin pass — a converged host whose configs stay put but whose
plugin list is emptied — isolates the synthetic notify (D7). Both install acts
run (each closing its own wave, so the tail slides to wave 4), yet **the only
changed line is the handler**; no config line is changed:

```text
(root)
  wave 0
    … configure requests (all "no change") …
    barrier: configure done → 0 hosts notified
  wave 1
    barrier: Get list of installed plugins → {'exit_status': 0, 'stdout': '', …}
  wave 2
    barrier: Install Logstash plugin logstash-input-beats → {'exit_status': 0, …}
  wave 3
    barrier: Install Logstash plugin logstash-filter-multiline → {'exit_status': 0, …}
  wave 4
    ubuntu: Ensure Logstash is started and enabled on boot [no change: …]
    ubuntu: Restart logstash (handler)  [changed: logstash.service already running; logstash.service will restart]
```

The same pair on the simulated RedHat host — the `control` fetch closes an empty
wave 0, wave 1 carries the dnf setup and the *identical* configure tail, wave 2
the list act, wave 3 the same post-checkpoint pair:

```text
(root)
  wave 0
    barrier: fetch_url → -----BEGIN PGP PUBLIC KEY BLOCK-----…
  wave 1
    rocky1: Add Elasticsearch GPG key   [changed: import GPG key from <stream>]
    rocky1: Add Logstash repository     [changed: repo file /etc/yum.repos.d/logstash-7.x.repo missing or differs]
    rocky1: Install Logstash            [changed: 1 package(s) to install]
    rocky1: Create/Set ×15 configs      [changed installs / no-change companions]
    barrier: configure done → 1 host notified
  wave 2
    barrier: Get list of installed plugins → {'exit_status': 0, 'stdout': 'logstash-input-beats\n…', …}
  wave 3
    rocky1: Ensure Logstash is started and enabled on boot [changed: not running, will start; not enabled, will enable]
    rocky1: Restart logstash (handler)  [changed: already running; will restart]
```

(The simulated `rpm --import` stub keys its `rpm_gpg_keys` entry by content hash
rather than parsing the OpenPGP packet, so the offline RedHat rerun bridges the
entry to the pinned `d88e42b4` first — what a real rpmdb records; the test names
this seam, D9.)

Note the handler's rendering on the fresh host: `restart_handler`'s
`restarted=True` starts a *stopped* unit (Ansible's `state: restarted`), so on a
never-started machine the restart logs as a start and the following service task
finds it already running. The mode-drift pass — content untouched, stat mode
pushed off `0644` — isolates the companion's purpose: `Create … configuration`
stays `[no change: content already up to date]` while `Set … attributes
[changed: …]` converges `0644` and notifies the handler (D4).

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | `apt_key: url=` becomes a content-idempotent `files.download` of the armored key to `/etc/apt/trusted.gpg.d/logstash.asc` | Ansible's module re-imports into the legacy global keyring on every run; reemote fetches the URL *control-side*, compares the bytes against the destination and installs only on a real difference. A host also running the `elasticsearch` role keeps a second copy under that role's name — apt deduplicates by key id, so the trust is identical. Not checksum-pinned: Elastic rotates the artifact |
| D2 | The unnamed `apt_repository` maps to `apt.repo` with **no `filename`** | `apt_repository` without a `name`/`filename` appended its line to `/etc/apt/sources.list`, and `apt.repo(filename=None)` manages exactly that file — a faithful mapping; `update_cache: true` becomes the change-gated `apt.repo(update_cache=True)` refresh, so a converged pass runs no `apt-get update` |
| D3 | the `template`/`copy` `with_items` loops become one **named** request pair per file | the report tree and the notification channel need per-file names the single loop task never had — the two templates, the five filters, the syslog input and the SSL pair each get a `files.install` (+ companion) with its own name |
| D4 | `files.file` metadata companions are **added**, and their names **notify** | `files.install`'s idempotence is content-only, but the role's `template`/`copy` tasks enforce `root:root` `0644` on every run and report a change when it drifts (the elasticsearch/java companion precedent). The elevated install's own `mkdir -p` creates `conf.d`, so no directory task exists |
| D5 | the `02-local-syslog-input.conf` create/remove `when:` pair becomes an `if`/`else` in the body | both branches notify, exactly as both upstream tasks do; the run/removal is idempotent on the existence fact |
| D6 | `command: ./bin/logstash-plugin list` (`chdir`, `changed_when: false`, `register`) becomes an `act(Shell)` barrier | the `chdir` is inlined into a `sudo sh -c 'cd … && …'` chain, the `Result` is data so the body checks `exit_status` and raises `CommandError`, and — the `changed_when: false` counterpart — the read never feeds the notification set |
| D7 | `command: ./bin/logstash-plugin install <item>` (`notify`) becomes one `act(Shell)` barrier per missing plugin | an `act` produces no report entry, so when any install runs the body adds this host to the checkpoint-read notification set itself — the same `restart logstash` the upstream `notify` queues, and the install still runs before the restart (handlers flush at play end) |
| D8 | `when: "item not in logstash_plugins_list.stdout"` is Ansible's **substring** test on the raw stdout, reproduced verbatim | a configured plugin whose name appears inside any reported line — including another plugin's name — is not installed, the upstream quirk intact |
| D9 | `rpm_key: key=<URL>` becomes a `control` fetch plus `dnf.key(src=stream, keyid="d88e42b4")` | reemote's `dnf.key` takes a control-side stream, not a URL the target reads. The pinned short id is the *first* key of the published file (which carries two; `rpm --import` records both); it makes the import idempotent through the `RpmGpgKeys` fact — the elasticsearch precedent, same key |
| D10 | `template logstash.repo.j2` becomes `dnf.repo`'s constructed file | `dnf.repo` couples the section id and the filename, so the file is `/etc/yum.repos.d/logstash-<version>.repo` where upstream wrote `logstash.repo` with a `[logstash-<version>]` section — the section id, what `dnf repolist` shows, is preserved. `type=rpm-md` is dnf's default and `autorefresh=1` a yum-era option dnf ignores, so neither line is rendered; no metadata refresh follows, because the role's RedHat path ran none |
| D11 | the `ssl.yml` copy sources are controller-local paths read with a plain `open()` (no barrier) and installed through `files.install`; the pair is **both-or-neither** | transfers never elevate, and the destination directory is root-owned. A model validator rejects a key set without a certificate — upstream would fail its copy loop with an empty `src` — so the requirement is stated at `resolve_vars` time |
| D12 | the Java prerequisite stays with the caller | the Ansible README's example playbook pulls `geerlingguy.java`; the role itself never installed Java, and the migrated answer is to compose the shipped `java` role in the parent deploy |

## 9. Scoped out

* **Alpine / other families** (upstream ships no `setup-Alpine.yml` or other
  per-family file): the `TARGET_FAMILIES` guard skips any host outside
  `("Ubuntu", "RedHat")` — reemote's `apk` module could carry a third branch,
  but there is no upstream task list to migrate, and inventing one is outside
  the mapping's faithfulness rule.
* **The opt-in SSL branch is *implemented*, not scoped out** (per the migration
  scope decision): `ssl_key_file` + `ssl_certificate_file` drive the directory
  and the two install/companion pairs. It stays default-off, so the offline
  transcript above never shows it; the `test_ssl_stage_*` cases cover it.
* **Version pinning through the package name** (`logstash_package:
  logstash=1:7.10.2-1`): rides `LogstashVars.package` verbatim — the README
  documents it — so nothing is excluded, but no offline test changes: it is the
  same `apt.packages`/`dnf.packages` request. A wildcard pin re-installs every
  pass, which is the README's own warning, not a migration deviation.
* **The shipped `java` and `elasticsearch` roles as dependencies**: the output
  template points at Elasticsearch nodes and the daemon needs a JVM, but logstash
  never installed either — composing them is the caller's deploy, per D12.
* **The role's molecule/galaxy CI scaffolding** (`molecule/`, the `.travis.yml`
  and `rockylinux`/`ubuntu` CI matrices): never part of the task path.
--->
