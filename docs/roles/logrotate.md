# logrotate — log rotation role

Installs and configures logrotate: the distro package, the rendered
`/etc/logrotate.conf`, one `/etc/logrotate.d/<name>` file per managed entry (and
the removal of the entries declared `absent`), the `logrotate.timer` unit state,
and the `OnCalendar=hourly` timer drop-in.

Adapted from Ansible role: [`robertdebock.logrotate`](https://github.com/robertdebock/ansible-role-logrotate)

Supported OSs: Ubuntu, RedHat, Alpine

<!---
| Waves | `1` — on every family, converged or not |
| Outputs | `None` — no composing role in the corpus consumes an output |
| Extra deps | **`reemote[templates]`** (jinja2 renders `logrotate.conf.j2` + `entry.j2`) |
| Offline test | [`tests/roles/test_logrotate.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_logrotate.py) |

`logrotate` is the largest migrated role that runs in a **single wave**. Its
`tasks/main.yml` has eight tasks and its `templates/` directory has two files,
and between them the play reads nothing: no `command:` probe, no `stat`, no
`register:`, and — the decisive one — no `handlers/main.yml` at all. There is
therefore no `fact`, no `act` and no `checkpoint` barrier in the body. The
install, the two template loops, the unit state and the hourly drop-in are one
request stream, and `run_waves` materializes and applies each request before
pulling the next, so the package is present before the unit it starts and the
rendered text is complete before it is installed:

```python
if host.family not in TARGET_FAMILIES:                      # no inventory family is off-target (D1)
    return
plan = logrotate_plan(hv, host.family)                      # control-side render, costs no wave
yield from install(host.family)(host)                       # "Install logrotate"
yield from configure(plan)(host)                            # the conf, the entries, then the removals
yield from timer(plan)(host)                                # the unit, then the hourly drop-in
```

`tasks/assert.yml` — twenty-four gates run once against localhost before the
install — disappears into `LogrotateVars` and `LogrotateEntry` (D2), and
`vars/main.yml`'s three lookups freeze into module constants. Two of those
lookups are keyed on facts reemote does not gather at all, which is why no
`fact(LinuxDistribution)` barrier is needed: the `su` owner pair is keyed on
`ansible_facts['distribution']` (whose only non-default entry, `Debian: adm`, is
outside the three target families) and the unit on `ansible_facts['os_family']`
plus `distribution_major_version` (every RedHat and Alpine entry is `""`).

## 1. What it is, and where it came from

Status vocabulary: **covered** (a direct operation), **recipe** (a documented
shape change), **deviation** (possible with a recorded difference), **barrier**
(a read the body consumes — this role has none).

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `import_tasks: assert.yml` (24 gates, `run_once`/`delegate_to: localhost`) | pydantic `Literal` fields, field validators and two model validators | deviation (D2) |
| `include_vars` of `vars/main.yml` (package list, config paths, owner pair, unit name) | the frozen `PACKAGES`/`CONFIG_PATH`/`CONFD_DIR`/`SERVICE_BY_FAMILY` constants + the family guard | deviation (D1, D7) |
| `set_fact: logrotate_service` (`os_family` + major-version table) | `SERVICE_BY_FAMILY`, three literal entries, no version read | deviation (D1) |
| `package: name={{ logrotate_packages }}` | `op(apt.packages, …)` on Ubuntu, `op(dnf.packages, …)` on RedHat, `op(apk.packages, …)` on Alpine, `sudo=True` | covered |
| `template: logrotate.conf.j2 → /etc/logrotate.conf`, `mode: "0644"` | control-side `render_conf` → `op(files.install, content=…, dest=…, mode="0644", user="root", group="root", sudo=True)` | recipe (D3) |
| `template: entry.j2 → logrotate.d/{{ item.name }}` (`loop`, `when: state != "absent"`) | `render_entry` per item → the same `files.install`, named `Generate logrotate.d entry <name>` | recipe (D3) |
| `file: path=logrotate.d/{{ item.name }} state=absent` (`loop`, `when: state == "absent"`) | `op(files.file, path=…, present=False, sudo=True)`, named `Remove logrotate.d entry <name>` | covered |
| the two loops' ordering | two passes: every write, then every removal, in list order | deviation (D4) |
| `service: name={{ logrotate_service }} state=… enabled=…`, `when: … != ""` | `op(systemd.service, service=…, running=…, enabled=…, sudo=True)`, inside `if plan.service` | covered |
| `community.general.ini_file: …/logrotate.timer.d/override.conf`, `section=Timer`, `option=OnCalendar`, `value=hourly` | `op(systemd.dropin, unit=…, filename="override", content="[Timer]\nOnCalendar=hourly\n", sudo=True)` | deviation (D6) |
| the paired `file: … state=absent` for a non-`hourly` frequency | the same `systemd.dropin` with `present=False` | deviation (D6) |
| `meta/main.yml`'s dependencies (`robertdebock.cron`) | a *prepare*-role dependency, not a task | out of scope |

No library gap blocked this migration, so none was filed — but one is worth
naming. `reemote.logrotate` ships a `rule` operation, and it is a *writer* for
one `/etc/logrotate.d` file; it is simply typed for less than the template is.
`rule` takes paths, frequency, rotate, compress, delaycompress, missingok,
notifempty, create (mode/owner/group), sharedscripts, prerotate, postrotate and
`present` — fifteen of the twenty-four `item.` keys `entry.j2` reads. It has no
spelling at all for `copylog`/`copy`, `copytruncate`, `maxsize`, `minsize`, `su`,
`dateext`, `dateformat`, `dateyesterday` or `nomissingok`. That gap is filed as
[issue #138](https://github.com/kimjarvis/reemote/issues/138), which also records
the two semantic halves: `rule`'s booleans can only *add* a directive — it never
writes `nocompress` — and its `frequency` and `rotate` lines are unconditional, so
a rule can never leave them to the global conf the way an unset template key does.
A role built on it would silently drop nine of the vocabulary its own README
documents, so this migration vendors both templates and writes them with
`files.install`, exactly
as [`apache`](apache.md) and [`nginx`](nginx.md) do (D3). The `rule` operation
stays the right tool for a one-file deploy that needs `logrotate -d` validation.

## 2. Install

```bash
pip install "reemote[templates]"     # or: uv add "reemote[templates]"
```

`jinja2` is the only extra. The base library imports neither `jinja2` nor
`pyyaml` — they enter through `reemote/roles/_render.py`, and `logrotate` imports
that module *inside* `render`, so `import reemote.roles` stays clean without the
extra and a missing `jinja2` surfaces as an `ImportError` at render time rather
than at import time. Both templates use only built-in Jinja2 filters (`join`,
the `is string` test), so the shared `jinja2_environment` — Ansible's whitespace
defaults plus `StrictUndefined` — reproduces the role's output byte for byte.

SSH access to each Ubuntu, RedHat or Alpine host with the key named in its
`connection`, and passwordless sudo (or a `privilege` section in the inventory):
every request carries `sudo=True`, because reemote has no play-level `become` and
`/etc/logrotate.conf`, `/etc/logrotate.d` and the systemd drop-in tree are
root-owned.

## 3. Variables

`LogrotateVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `logrotate`
role mapping, so an inventory written for the role needs no key gymnastics.

--->

::: reemote.roles.logrotate
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - logrotate

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `frequency` | `Literal["hourly","daily","weekly","monthly"]` | `weekly` | `logrotate_frequency` |
| `keep` | `int` | `4` | `logrotate_keep` |
| `compress` | `bool` | `true` | `logrotate_compress` |
| `dateext` | `bool` | `false` | `logrotate_dateext` |
| `create` | `bool` | `true` | `logrotate_create` |
| `user` | `str` | `root` (non-empty) | `logrotate_user` |
| `group` | `str` | `root` on all three families (D1) | `logrotate_group` |
| `service_state` | `Literal["started","stopped"]` | `started` | `logrotate_service_state` |
| `service_enabled` | `bool` | `true` | `logrotate_service_enabled` |
| `entries` | `tuple[LogrotateEntry, …]` | `()` | `logrotate_entries` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`. Sequences
are `tuple`, never `list`: the model is frozen and hashable, and the entries
ride into the plan the body builds. `entries` is undefined in
`defaults/main.yml`, so the role's two loops skip the host entirely; an empty
tuple here is that same default path.

The unit is *not* a variable. Upstream resolves `logrotate_service` from
`vars/main.yml`, and the shipped inventory's three families answer
`logrotate.timer` (Ubuntu) and `""` (RedHat, Alpine) — so it is a frozen
constant, and an operator who wants the timer left alone on Ubuntu sets
`service_state`/`service_enabled` rather than a name.

### 3.1 Entry fields

Each `entries` item is a `LogrotateEntry`: frozen, `extra="forbid"`, and a
one-to-one spelling of `entry.j2`'s `item.` keys. Every field but `name`
defaults to `None` and is dumped with `exclude_none=True`, which is what keeps
the template's `{% if item.X is defined %}` branches meaningful — an unset key
emits no directive, so the entry inherits the global one.

| `LogrotateEntry` field | Default | Notes |
| --- | --- | --- |
| `name` | **required** | the `logrotate.d` file name and the request label; validated as one non-empty path segment |
| `state` | `present` | `Literal["present","absent"]`; an `absent` item needs nothing but its name |
| `path` / `paths` | `null` | **exactly one**, absolute; `paths` is a `tuple` and renders joined by spaces |
| `frequency` | `null` | the same four values as the global `frequency` |
| `keep` | `null` | the `rotate` count |
| `compress` | `null` | `true` → `compress`, `false` → `nocompress`, unset → neither |
| `delaycompress`, `missingok`, `nomissingok`, `notifempty`, `copylog`, `copytruncate`, `create`, `sharedscripts`, `dateext`, `dateyesterday` | `null` | `copylog` renders the `copy` directive; each writes its line only when true |
| `create_mode`, `create_user`, `create_group` | `null` | **all three or none**; appended to `create` |
| `maxsize`, `minsize` | `null` | size text with its unit (`"128M"`), never coerced |
| `su` | `null` | the owner pair as logrotate spells it (`"root root"`) |
| `dateformat` | `null` | e.g. `"-%Y%m%d"` |
| `prerotate`, `postrotate` | `null` | one command or a non-empty `tuple` of them, each on its own line inside `prerotate`/`endscript` |

## 5. Run it

The role is library code; `examples/roles/logrotate.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json` from the current working directory,
resolves the role's variables, builds the deploy from the `logrotate` factory
and drives it with `run_waves` — a `dry=True` preview, then the real apply —
printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import LogrotateVars, logrotate

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(LogrotateVars, "logrotate", inventory)
    deploy = logrotate(vars_set)
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # the whole wave, applied by nobody
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/logrotate.py
```

The shipped `inventory.json` carries no `logrotate` role mapping, so every value
is `defaults/main.yml` as migrated — weekly, `rotate 4`, `compress`, `su root
root`, no managed drop-ins. Because the body holds no barrier, the dry preview is
not truncated at a rendezvous: it plans the *complete* wave and applies nothing,
which makes the preview the honest picture of the apply. Managed drop-ins are
declared per host in the inventory mapping:

```json
{"roles": {"logrotate": {"entries": [
  {"name": "nginx", "path": "/var/log/nginx/*.log", "keep": 12,
   "missingok": true, "postrotate": "systemctl reload nginx"}
]}}}
```

**Shared demo hosts.** The `security` role and the `logrotate` module article
both touch rotation on the Ubuntu demo host, and the distro ships
`/etc/logrotate.d/` entries of its own for `apt`, `dpkg`, `btmp` and the rest.
This role converges beside that state rather than fighting it: it only ever
writes the files its entries name — plus `/etc/logrotate.conf`, which is the
whole point of the global-frequency variables — and every write is
content-idempotent.

`main()` maps the failure modes (bad inventory, a rejected variable,
`CommandError`, `HostConnectionError`, `PrivilegeError`) to a one-line stderr
message and exit 1. The body itself raises nothing: unlike `apache`, there is no
probe whose answer the body branches on. A missing `reemote[templates]` extra is
deliberately *not* caught — it is a setup problem, not a run failure.

**Convergence is measured per pass.** Re-apply against a host the role already
served and every line reports `no change`: the package is installed, both config
files match the render byte for byte, the timer is active and enabled, and the
hourly drop-in is already written (or already absent). The offline suite pins
both trees below.

### 5.1 Composing this role

`examples/roles/logrotate.py` runs `logrotate` on its own. The role publishes no
outputs — nothing composes it today — so a parent embeds it with plain
`yield from scoped("logrotate", logrotate(v))(host)` to tag its report path; see
[`examples/roles/composing_roles.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composing_roles.py)
for the composition pattern itself. A composing role that installs an nginx-like
package *and* wants its logs rotated runs `logrotate` after it in the same body —
one stream, no rendezvous, since the role reads nothing back.

## 6. What it does

One deploy, **one wave**, always. There is no barrier to close a wave and no
handler to open a third, so the wave count does not depend on the host's state —
a converged host reports the same four (or six, or eight) lines with
`no change` on each:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `install` + `configure` + `timer` as one stream: the package request, the global conf, one write per `present` entry, one removal per `absent` entry, then the unit's running/enabled state and the hourly drop-in's write or removal | `run_waves` applies each request before pulling the next, so no barrier is needed to order them; the role ships no handlers, so nothing reports on the wave either |

Three ordering facts are load-bearing:

* **The install precedes the unit.** `Start logrotate` can only manage a unit the
  package shipped, and one stream gives that for free — no `checkpoint` sits
  between the two, so nothing splits the wave and nothing is silently dropped.
* **Writes precede removals.** The plan holds two lists, not one interleaved one
  (D4), so an entry renamed in a playbook (old name `absent`, new name `present`)
  removes the old file after writing the new one, never the reverse.
* **The drop-in half of the pair is exclusive.** `frequency == "hourly"` writes
  `override.conf`, anything else removes it, and both then chain a
  `daemon-reload` (D6) — the reload the Ansible task never ran.

A host whose `host.family` is outside `TARGET_FAMILIES` returns before its first
`yield`, so it emits no requests, no barriers and no report lines at all. Today
no such inventory entry exists — the three target families *are* every family the
inventory schema admits — so the guard is defensive, and a test pins both halves.

## 7. Transcript

From `tests/roles/test_logrotate.py::test_first_pass_tree_is_stable`, against a
simulated Ubuntu host with default variables. Fresh host, first pass:

```text
(root)
  wave 0
    ubuntu: Install logrotate        [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y … install logrotate
    ubuntu: Configure logrotate      [changed: content /etc/logrotate.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-c7411a82d7d13a34/content
        $ sudo sh -c 'mkdir -p /etc && cp … /etc/logrotate.conf && chown root:root /etc/logrotate.conf && chmod 644 /etc/logrotate.conf && rm -rf …'
    ubuntu: Start logrotate          [changed: logrotate.timer not running (None), will start; logrotate.timer not enabled, will enable]
        $ sudo systemctl start logrotate.timer
        $ sudo systemctl enable logrotate.timer
    ubuntu: Disable hourly logrotate [no change: drop-in already absent (/etc/systemd/system/logrotate.timer.d/override.conf)]
```

The rerun — the same wave, the same four lines, nothing applied:

```text
(root)
  wave 0
    ubuntu: Install logrotate        [no change: all packages present]
    ubuntu: Configure logrotate      [no change: content already up to date (/etc/logrotate.conf)]
    ubuntu: Start logrotate          [no change: logrotate.timer already running; logrotate.timer already enabled]
    ubuntu: Disable hourly logrotate [no change: drop-in already absent (/etc/systemd/system/logrotate.timer.d/override.conf)]
```

With two entries declared — `nginx` present, `stale` absent — and
`frequency: hourly`, the same wave grows two requests and the drop-in flips to
the writing half (the spool directories are named after the content they carry,
so the test pins these hashes too):

```text
(root)
  wave 0
    ubuntu: Install logrotate        [changed: 1 package(s) to install]
    ubuntu: Configure logrotate      [changed: content /etc/logrotate.conf is absent, will install]
    ubuntu: Generate logrotate.d entry nginx [changed: content /etc/logrotate.d/nginx is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-ec09789bac429c20/content
        $ sudo sh -c 'mkdir -p /etc/logrotate.d && cp … /etc/logrotate.d/nginx && chown root:root … && chmod 644 … && rm -rf …'
    ubuntu: Remove logrotate.d entry stale [changed: /etc/logrotate.d/stale present, will remove]
        $ sudo rm -f /etc/logrotate.d/stale
    ubuntu: Start logrotate          [changed: logrotate.timer not running (None), will start; logrotate.timer not enabled, will enable]
    ubuntu: Enable hourly logrotate  [changed: drop-in /etc/systemd/system/logrotate.timer.d/override.conf missing or differs from the desired content]
        $ scp <systemd conf> -> /tmp/reemote-systemd-3490557eef404443/systemd.conf
        $ sudo sh -c 'mkdir -p /etc/systemd/system/logrotate.timer.d && cp … && chmod 0644 … && rm -rf …'
        $ sudo systemctl daemon-reload
```

On RedHat and Alpine the wave stops after the two configuration lines: the
frozen service name is `""`, and that empty string is the role's own
`when: logrotate_service != ""`, so neither `Start logrotate` nor a drop-in
request is ever built — even with `frequency: hourly` set:

```text
(root)
  wave 0
    rocky: Install logrotate        [changed: 1 package(s) to install]
        $ sudo dnf install -y logrotate
    rocky: Configure logrotate      [changed: content /etc/logrotate.conf is absent, will install]
```

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The family guard is the body's opening `if`, and `vars/main.yml`'s three lookups freeze into **constants** | two of them are keyed on facts reemote does not gather: the owner pair on `ansible_facts['distribution']` (only `Debian` differs, so all three targets resolve `root root` — Debian proper is out of scope, and `user`/`group` stay overridable) and the unit on `os_family` + `distribution_major_version` (every EL and Alpine entry is `""`, so no version read is needed) |
| D2 | `assert.yml`'s 24 gates became **pydantic validation** | the two frequency sets and `service_state` are `Literal` fields, the `path`/`paths` exclusivity and the `create_*` all-or-nothing rule are model validators; a bad value raises `ValidationError` (a `ValueError`) while the inventory resolves — before any host is contacted, not after the install. Where an empty string would render a *broken* directive the gate is tightened from "is string and is not none" to non-empty, and `name` gains a check the role never made: it is concatenated into a path, so a separator would let one entry write outside `logrotate.d` |
| D3 | Both `template:` tasks render control-side from the role's **vendored templates** and install through `files.install`, rather than through `logrotate.rule` | `rule` types fifteen of the twenty-four keys `entry.j2` reads — no `copylog`, `copytruncate`, `maxsize`, `minsize`, `su`, `dateext`, `dateformat`, `dateyesterday`, `nomissingok` — and would silently drop the other nine (filed as [issue #138](https://github.com/kimjarvis/reemote/issues/138)). The templates are vendored verbatim (byte-checked against the upstream `.j2`), and each optional field defaults to `None` and is dumped with `exclude_none=True`, which is what keeps `{% if item.compress is defined %}` meaningful |
| D4 | The two `loop: logrotate_entries` tasks stay **two passes** | every `present` entry is written first, then every `absent` one removed, in the role's own task order and in list order within each — so a rename cannot remove the file it just wrote |
| D5 | `template:`/`file: state=absent` map to `files.install` and `files.file(present=False)` | `files.install` is content-idempotent: the `mode: "0644"` rides every write but is never compared, so a `chmod` drift on a managed file does not re-install it (`files.file` owns metadata, and `fail2ban` shows the paired-mode recipe for roles that want it converged) |
| D6 | `community.general.ini_file` becomes **`systemd.dropin`** | the drop-in owns the whole `override.conf` fragment instead of merging one option into it, and chains a `daemon-reload` after the write or the removal that the Ansible task never ran — without it systemd keeps the old `OnCalendar` until something else reloads |
| D7 | `logrotate_packages`, `logrotate_config_directory`, `logrotate_config_file` and `logrotate_confd_directory` are **module constants, not variables** | they live in `vars/main.yml`, which the role treats as read-only fact. Neither the install nor the paths refresh the package cache: the role has no `update_cache` task, so neither does this, and `prepare.yml`'s `robertdebock.bootstrap` owns the index |
| D8 | `ansible_managed` is frozen to its default `# Ansible managed` | a timestamped header would rewrite both configs on every run and break the converged pass |
| D9 | The templates' stale static comments are **kept verbatim** | `# rotate log files weekly` above a `{{ logrotate_frequency }}` line, `# keep 4 weeks worth of backlogs` above `rotate {{ logrotate_keep }}` — the vendored template is what makes the rendered file byte-identical to Ansible's, so tidying the comments would be a diff on every host |

## 9. Scoped out

* **Debian proper, SUSE and the rest of `meta/platforms.yml`.** Upstream lists
  more than the three families migrated here. Debian is the one with a real
  difference — `_logrotate_group['Debian']` is `adm`, so its `su` line reads
  `su root adm` — and it is reachable by setting `group="adm"`. SUSE has no
  `vars` entry beyond the unit name, so nothing was lost.
* **The `logrotate.rule` write path.** This role never calls
  `reemote.logrotate.rule`; the templates are the source of truth (D3). What
  `rule` still owns — the `logrotate -d` `validate` hook and a rotate-now
  trigger — stays available to a composing deploy.
* **Cron-based rotation.** On RedHat and Alpine the role manages no unit because
  the distro drives logrotate from `/etc/cron.daily/logrotate`; upstream pulls
  `robertdebock.cron` in `meta/main.yml`'s *dependencies* for that, and
  dependency roles are a playbook concern, not a task.
* **Removing the package.** `entries` with `state: "absent"` removes drop-ins;
  nothing uninstalls logrotate or rewrites the file the package shipped. The
  global conf is owned from the first run onward.
* **`logrotate_dateext`'s timestamped suffixes.** `dateext` is written to the
  global conf, and `dateformat` per entry; the rotated files themselves and the
  state file under `/var/lib/logrotate` stay logrotate's.

--->
