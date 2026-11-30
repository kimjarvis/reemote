# exim — Exim mail transfer agent role

| | |
| --- | --- |
| Role | [`geerlingguy.exim`](https://github.com/geerlingguy/ansible-role-exim) |
| Module | [`reemote.roles.exim`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/exim.py) |
| Runner | [`examples/roles/exim.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/exim.py) |
| Target | **Ubuntu and RedHat** — hosts in either OS family; the README leads with "RedHat/CentOS or Debian/Ubuntu", the role ships `vars/Debian.yml` **and** `vars/RedHat.yml`, and its CI matrix is `rockylinux10`/`ubuntu2404`/`debian13`, while Alpine appears nowhere in the role |
| Variables | the entry's `exim` role mapping → `EximVars` |

<!---
| Waves | 2 fresh / 1 converged on Ubuntu — and **1 wave either way** on a default RedHat host, because the only notifying tasks are the Debian-only config edits (2 with `primary_hostname` set) |
| Outputs | none — the deploy returns `None`, including on the family guard's early return |
| Extra deps | none (`reemote[templates]` is not needed — the three edits are pure text transforms; the role ships no `templates/`) |
| Offline test | [`tests/roles/test_exim.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_exim.py) |
| Factory | plain (non-`async`) — the runner calls `exim(v)`; the role reads no remote state between its tasks, so it issues no `fact`, `act` or `control` barrier at all |

`exim` installs and configures the Exim MTA on Ubuntu and RHEL-family hosts: the
family's own package (`exim4` on Debian/Ubuntu, `exim` on EL), the `lineinfile`
directives the role writes to that family's configuration file and the `0644`
mode those tasks assert, the unit started and enabled, and the role's single
`restart exim` handler.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("exim", exim(v))(host)` and a run is one `run_waves` pass. The
Ansible role's whole task list — an `include_vars`, four tasks, one of them a
two-item loop — and its one handler are that single deploy; its
`defaults/main.yml` is `EximVars`.

Where the Postfix role was the corpus's minimal handler role, this one is the
corpus's **family-divergent** role: the task list *itself* differs per OS family.
`include_vars` picks the package name, the unit name and the configuration file,
and the `lineinfile` loop that writes the two `dc_*` keys is guarded by
`when: ansible_facts.os_family == 'Debian'`. Both differences are answered from a
frozen table, so the emitted stream differs by family — five requests and a
restart on Ubuntu, two requests and no restart on a default RedHat host — and the
interesting part of the port is not the operations but *that*: which requests exist
at all, and which of them Ansible would have flushed a handler for.

## 1. What it is, and where it came from

Status vocabulary: **covered** (a direct operation), **barrier** (a read the
body parks on), **recipe** (a documented shape change), **deviation** (a
deliberate porting choice).

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `include_vars: "{{ ansible_facts.os_family }}.yml"` (`vars/Debian.yml`, `vars/RedHat.yml`) | the frozen `FAMILIES` table, keyed by the inventory `family` — package, unit, config file **and directive list** per row | deviation (D2, D5) |
| `Ensure exim is installed.` — `package: name={{ exim_package }} state=present` | `apt.packages(packages=("exim4",), sudo=True)` on Ubuntu, `dnf.packages(packages=("exim",), …)` on RedHat | covered (D2) |
| `Configure exim (Debian only).` — `lineinfile` × 2 `with_items`, `when: os_family == 'Debian'` | two `files.transform(path, transform, mode="0644", sudo=True)` requests, each carrying the pure fixpoint for its own `regexp`/`line` pair; on RedHat the loop yields nothing at all | recipe (D3), deviation (D5) |
| `Configure primary_hostname (if set).` — `lineinfile`, `when: exim_primary_hostname is defined` and `… \| length > 0` | a third `files.transform`, built only when the resolved field is non-empty | deviation (D6) |
| *(both `lineinfile` tasks' `mode: 0644`, on a pass where no line changed)* | one paired `files.file(path, mode="0644", sudo=True)` request, notifying, yielded only when the plan has edits | recipe (D4) |
| `notify: restart exim` on those two tasks | `checkpoint("configure done")` + `changed_hosts(report, notifying_names(plan))` | barrier |
| `Ensure exim is running.` — `service: name={{ exim_daemon }} state=started enabled=True` | `systemd.service(service="exim4"\|"exim", running=True, enabled=True, sudo=True)` | covered (D8) |
| handler `service: "name={{ exim_daemon }} state=restarted"` | `restart_handler(notified, plan.daemon)` → `Restart exim4 (handler)` / `Restart exim (handler)` | recipe (D9) |

No library gap blocks this migration: `files.transform` is the `lineinfile`
shape (read the file's text through the spool family, apply a pure function,
install the result), `files.file` converges the mode, `systemd.service` is
fact-gated on the unit's own state, and both package managers are gated on their
installed-packages read. Nothing between the play's four tasks is a read — no
`register`, no `stat`, no version probe — so the role needs no `fact` and no
`act` barrier, and its single `checkpoint` is the whole in-stream story. What the
port does need is a decision about what `lineinfile` *means*, proven against the
module's own source rather than from memory (D3, D4), and a place to put the
`when:` conditions that decide whether a task exists at all (D5, D6).

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — the role renders nothing; each configuration edit is an
f-string directive line and an anchored regexp compiled into a closure.

SSH access to each Ubuntu or RedHat host with the key named in its `connection`,
and passwordless sudo (or a `privilege` section in the inventory): every request
carries `sudo=True`, because `/etc/exim4` and `/etc/exim` are root-owned and
reemote has no play-level `become`. The transfers themselves stay unprivileged —
they spool under `/tmp`, and the `cp`/`chmod` that installs the configuration
file is the elevated half.

On the apt side the Debian package is interactive by default; reemote's
`apt.packages` runs it with `DEBIAN_FRONTEND=noninteractive` and the
`--force-confdef`/`--force-confold` `Dpkg` options, which is what makes an
unattended `exim4` install possible at all — and why the role must still rewrite
`dc_eximconfig_configtype` afterwards: a non-interactive debconf install answers
`local`, and the role's default is `internet`. The same postinst is what creates
`/etc/exim4/update-exim4.conf.conf` (with `dc_localdelivery='mail_spool'` already
in it) and what starts and enables the unit, so on a real host the service request
often reports no change — see §7.

On the RPM side there is one real prerequisite the play never stated: **Exim is
not in the base repositories of RHEL-family distributions** — it comes from EPEL,
which upstream assumes is already enabled (its molecule image ships it). The role
adds no repository task of its own (D10); a RedHat site either enables EPEL
itself or composes [`repo_epel`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/repo_epel.py)
ahead of this role.

## 3. Variables

`EximVars` is a frozen pydantic model whose fields carry bare names; the role
name passed to `resolve_vars` binds the entry's `exim` role mapping.

--->

::: reemote.roles.exim
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - exim

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `dc_eximconfig_configtype` | `str` | `internet` | `exim_dc_eximconfig_configtype` |
| `dc_localdelivery` | `str` | `mail_spool` | `exim_dc_localdelivery` |
| `primary_hostname` | `str` | `""` (unset — the task is skipped) | `exim_primary_hostname` |

<!---
Precedence is `model defaults < inventory role mapping < overrides`, and
`extra="forbid"` plus `resolve_vars`' binding report a key that names no field, so
`dc_eximconfig_type` (a typoed abbreviation) fails before any host is contacted
rather than silently leaving the default. All three are **free-form strings,
validated by nothing here**: upstream passes them straight into the Jinja line,
and it is Exim, not the role, that decides whether `internet`, `local`,
`mail_spool` or `maildir` is a legal value — so the port does not invent a
validator the play never had. `primary_hostname` is a `str` defaulting to `""`
rather than an `Optional[str]` defaulting to `None`, because upstream's default is
the empty string and its guard is `| length > 0` (D6).

What is deliberately **not** a variable: the package name, the unit name and the
configuration file. Upstream derives all three per family in `vars/<family>.yml`
and the README documents only the three above, so they are inventory-derived here
(D2, D5) rather than overridable. Contrast the Postfix role, whose
`postfix_config_file` is a documented variable because that play read it from
`defaults/main.yml`.

## 5. Run it

The role is library code; `examples/roles/exim.py` is the runnable artifact —
a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the
role's variables, builds the deploy from the `exim` factory and drives it with
`run_waves` — a `dry=True` preview, then the apply — printing the wave tree each
time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import EximVars, exim

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(EximVars, "exim", inventory)
    deploy = exim(vars_set)                                       # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)  # one wave deep
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)            # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/exim.py
```

The shipped `inventory.json` carries no `exim` role mapping, so the model
defaults decide the site — upstream's `defaults/main.yml` verbatim:
`dc_eximconfig_configtype='internet'`, `dc_localdelivery='mail_spool'`, no forced
`primary_hostname`, the unit started and enabled. What the **family** decides —
and no variable does — is which package and which file: `exim4` and
`/etc/exim4/update-exim4.conf.conf` on Ubuntu, `exim` and `/etc/exim/exim.conf`
on RedHat. The dry pass is one wave deep: Ubuntu's five requests and RedHat's two
are planned and printed, and the run parks on
`barrier: configure done → unknown until run`, because the handler decision is a
report the preview cannot have yet.

**Run the program twice.** The second run must report no change: the package is
installed, the directives hold their values, the file is `0644`, the unit is
running and enabled — and the checkpoint names nobody, so there is no handler wave
at all. That is the migration's idempotence claim, and the offline suite asserts
it on both families.

> **Shared demo host.** The `ubuntu` demo host also runs the other role examples,
> and Debian carries only one MTA at a time: `postfix` declares
> `Conflicts: mail-transport-agent`, which the Exim daemon `Provides`, so
> installing `exim4` on a host that runs Postfix **removes** Postfix and hands
> `/usr/sbin/sendmail` to Exim through `update-alternatives`. What Exim then
> *listens* on is not this role's decision: `dc_eximconfig_configtype='internet'`
> selects internet **delivery**, while the listener is `dc_local_interfaces`,
> which the role never touches and which Ubuntu's non-interactive postinst leaves
> at `127.0.0.1 ; ::1` (§7's live run confirms port 25 stayed loopback-only).
> Check what a host holds before running:
>
> ```bash
> ssh <user>@<ubuntu-host> 'dpkg -l "*exim*" postfix | tail -n +4'
> ```
>
> To undo a real run, disable and purge Exim — by the names actually installed,
> which on Ubuntu 24.04 are `exim4`, `exim4-base`, `exim4-config` and
> `exim4-daemon-heavy` — and put the previous MTA back:
>
> ```bash
> ssh <user>@<ubuntu-host> 'sudo systemctl disable --now exim4'
> ssh <user>@<ubuntu-host> 'sudo apt-get -y --purge remove exim4 exim4-base exim4-config exim4-daemon-heavy bsd-mailx'
> ssh <user>@<ubuntu-host> 'sudo apt-get install -y postfix && sudo systemctl enable --now postfix'
> ```
>
> Prefer naming the packages over `apt-get autoremove`, which also drops orphans
> that predate the run. The purge leaves the edited
> `update-exim4.conf.conf` behind as conffile residue (`rc` in `dpkg -l`), so a
> host you want pristine needs
> `sudo rm /etc/exim4/update-exim4.conf.conf` before purging. The RedHat hosts take
> the same steps under `dnf` with the single `exim` package and
> `/etc/exim/exim.conf`.

## 6. What it does

One deploy, whose **length** depends on the family. Every request shares a wave
because no barrier sits between them; the checkpoint is what makes the second one
exist:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `install` (one package request on the family's manager), `configure` (the plan's `files.transform` edits in the play's order, then — only if there were edits — the single `files.file` mode companion), `service` (the unit's running/enabled state) — closed by `checkpoint("configure done")` | the play's task order, preserved: package, config, service. The checkpoint **is** the play's end-of-play handler flush — it reads the wave it just closed and names the hosts whose *config* changed. Ubuntu yields five requests here, a default RedHat host two (D5) |
| 1 | `handler`: `Restart exim4 (handler)` on Ubuntu, `Restart exim (handler)` on RedHat — only on the hosts the checkpoint named | `changed_hosts(report, notifying_names(plan))`; an empty set yields no request, the wave holds no records, and the driver never appends it — which is why the Ubuntu rerun is one wave, and why RedHat never needed a second |

Two ordering rules are load-bearing:

* **The install precedes the edits, in the same wave.** `lineinfile` defaulted to
  `create: no`, so a host with no configuration file skipped the task; here the
  package request runs first exactly as it does in the play, and by the time the
  transforms read the file it exists (D7). Requests do not close waves, so this
  ordering is the role's own yield order, not a driver artefact.
* **The checkpoint immediately follows the requests it reports on** — the
  barrier-placement rule. Nothing is yielded between the last request and the
  `checkpoint`, so the report it returns is exactly the set the handler needs; the
  service task's own change (a start, an enable) is deliberately *not* a
  notification, because upstream gave that task no `notify`.

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` — Alpine, the
family upstream never supported in the role, its vars, or its CI — returns before
its first `yield`, so it emits no requests, no barriers and no report lines at
all.

## 7. Transcript

From `tests/roles/test_exim.py::test_ubuntu_tree_snapshot`, against the simulated
Ubuntu host seeded as the Debian postinst leaves `update-exim4.conf.conf` — an
active `dc_eximconfig_configtype='local'` the role rewrites, and a
`dc_localdelivery='mail_spool'` that already matches. Fresh host, first pass:

```text
(root)
  wave 0
    ubuntu: Ensure exim is installed. [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install exim4
    ubuntu: Configure exim (dc_eximconfig_configtype). [changed: content /etc/exim4/update-exim4.conf.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-7152fd3ee586c545/content
        $ sudo sh -c 'mkdir -p /etc/exim4 && cp /tmp/reemote-install-7152fd3ee586c545/content /etc/exim4/update-exim4.conf.conf && chmod 644 /etc/exim4/update-exim4.conf.conf && rm -rf /tmp/reemote-install-7152fd3ee586c545'
    ubuntu: Configure exim (dc_localdelivery). [no change: content already up to date (/etc/exim4/update-exim4.conf.conf)]
    ubuntu: Ensure exim configuration mode. [no change: file /etc/exim4/update-exim4.conf.conf already exists]
    ubuntu: Ensure exim is running.  [changed: exim4.service not running (None), will start; exim4.service not enabled, will enable]
        $ sudo systemctl start exim4.service
        $ sudo systemctl enable exim4.service
    barrier: configure done → 1 host notified
  wave 1
    ubuntu: Restart exim4 (handler)  [changed: exim4.service already running; exim4.service will restart]
        $ sudo systemctl restart exim4.service
```

Note the two lines that report no change *inside* a changed run: `transform` is
content-idempotent, so a directive already set writes nothing, and the mode
companion is a no-op while the file is `0644`. Neither notifies on its own
account. The rerun — one wave, no handler line anywhere:

```text
(root)
  wave 0
    ubuntu: Ensure exim is installed. [no change: all packages present]
    ubuntu: Configure exim (dc_eximconfig_configtype). [no change: content already up to date (/etc/exim4/update-exim4.conf.conf)]
    ubuntu: Configure exim (dc_localdelivery). [no change: content already up to date (/etc/exim4/update-exim4.conf.conf)]
    ubuntu: Ensure exim configuration mode. [no change: file /etc/exim4/update-exim4.conf.conf already exists]
    ubuntu: Ensure exim is running.  [no change: exim4.service already running; exim4.service already enabled]
    barrier: configure done → 0 hosts notified
```

The same inventory's Rocky host, first pass, is the family divergence made
visible — **two requests and no second wave**, because the play's Debian-only
loop ran nothing here, so no notifying name moved even though the package
installed and the unit started:

```text
(root)
  wave 0
    rocky: Ensure exim is installed. [changed: 1 package(s) to install]
        $ sudo dnf install -y exim
    rocky: Ensure exim is running.  [changed: exim.service not running (None), will start; exim.service not enabled, will enable]
        $ sudo systemctl start exim.service
        $ sudo systemctl enable exim.service
    barrier: configure done → 1 host notified
```

Read that last line carefully: the tree's `→ N host(s) notified` counter is the
driver's coarse read of the wave's **changed** hosts, not the notification set.
The notification itself is `notifying_names(plan)` through `changed_hosts`, and on
this host that set is empty — which is why no `Restart exim (handler)` follows.
The rerun is the same single wave with both lines unchanged
(`test_rocky_tree_snapshot` pins both).

Setting `primary_hostname: mail.example.com` is what gives RedHat its config
half, and with it its handler wave (`test_rocky_primary_tree_snapshot`):

```text
(root)
  wave 0
    rocky: Ensure exim is installed. [changed: 1 package(s) to install]
        $ sudo dnf install -y exim
    rocky: Configure exim (primary_hostname). [changed: content /etc/exim/exim.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-bce03a4af93a3649/content
        $ sudo sh -c 'mkdir -p /etc/exim && cp /tmp/reemote-install-bce03a4af93a3649/content /etc/exim/exim.conf && chmod 644 /etc/exim/exim.conf && rm -rf /tmp/reemote-install-bce03a4af93a3649'
    rocky: Ensure exim configuration mode. [no change: file /etc/exim/exim.conf already exists]
    rocky: Ensure exim is running.  [changed: exim.service not running (None), will start; exim.service not enabled, will enable]
        $ sudo systemctl start exim.service
        $ sudo systemctl enable exim.service
    barrier: configure done → 1 host notified
  wave 1
    rocky: Restart exim (handler)   [changed: exim.service already running; exim.service will restart]
        $ sudo systemctl restart exim.service
```

The EL seed matters here: the stock `/etc/exim/exim.conf` ships the directive
**commented out**, as `# primary_hostname = localhost`, and upstream's regexp is
`^#?\s?primary_hostname` — the optional `#` and space mean a commented line *is* a
match, so the edit replaces it in place, uncommented, rather than appending a
second one. The `dc_*` patterns are anchored at the bare name with no separator,
so a commented `#dc_localdelivery=…` would **not** match and the line would be
appended instead. Both directions are pinned as pure-transform units
(`test_primary_pattern_uncomments_the_directive_in_place`,
`test_dc_pattern_leaves_a_commented_key_alone`).

Two more shapes worth reading:
`test_mode_drift_alone_notifies_and_converges` — with the content already at the
fixpoint and the file at `0600`, no transform writes, yet
`Ensure exim configuration mode.` reports changed and the handler runs. That is
D4's companion doing the job Ansible's `check_file_attrs` did: a mode-only
difference was a `changed` `lineinfile`, and `changed` notified. And
`test_alpine_host_emits_nothing_at_all` shows the guard from the outside — an
Alpine entry appears in no wave at all. `test_dc_variables_are_ignored_on_red_hat`
and `test_the_role_runs_no_shell_command_at_all` close the two remaining claims:
setting both `dc_*` variables on a RedHat host still emits no edit, and nothing in
the stream shells out.

### Live verification

Run for real against the demo Ubuntu host — `ubuntua`, Ubuntu 24.04.5 LTS,
192.168.0.181, reached through a single-entry copy of the inventory so the RedHat
and Alpine demo hosts were never contacted — twice with `examples/roles/exim.py`
on the model defaults, then torn down.

The pre-state was a machine whose MTA was Postfix: 1447 installed packages whose
sorted `name version` list hashed to `fd1d54d2…`, `postfix` 3.8.6-1ubuntu0.1
`active`/`enabled` with `master` listening on `0.0.0.0:25` and `[::]:25`,
`/etc/postfix/main.cf` at `d7edb5a2…` (1375 bytes, `644 root:root`), no `exim*`
package and no `/etc/exim4` at all. The first invocation planned the wave, then
applied it:

```text
== Wave tree (dry preview, one wave deep) ==
(root)
  wave 0
    ubuntu: Ensure exim is installed. [changed: 1 package(s) to install]
    ubuntu: Configure exim (dc_eximconfig_configtype). [changed: content /etc/exim4/update-exim4.conf.conf is absent, will install]
    ubuntu: Configure exim (dc_localdelivery). [changed: content /etc/exim4/update-exim4.conf.conf is absent, will install]
    ubuntu: Ensure exim configuration mode. [changed: /etc/exim4/update-exim4.conf.conf missing, will create; parent /etc/exim4 missing, will create]
    ubuntu: Ensure exim is running.  [changed: exim4.service not running (inactive), will start; exim4.service not enabled, will enable]
    barrier: configure done → unknown until run

== Wave tree (apply phase) ==
(root)
  wave 0
    ubuntu: Ensure exim is installed. [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install exim4
    ubuntu: Configure exim (dc_eximconfig_configtype). [changed: content /etc/exim4/update-exim4.conf.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-7152fd3ee586c545/content
        $ sudo sh -c 'mkdir -p /etc/exim4 && cp /tmp/reemote-install-7152fd3ee586c545/content /etc/exim4/update-exim4.conf.conf && chmod 644 /etc/exim4/update-exim4.conf.conf && rm -rf /tmp/reemote-install-7152fd3ee586c545'
    ubuntu: Configure exim (dc_localdelivery). [no change: content already up to date (/etc/exim4/update-exim4.conf.conf)]
    ubuntu: Ensure exim configuration mode. [no change: file /etc/exim4/update-exim4.conf.conf already exists]
    ubuntu: Ensure exim is running.  [no change: exim4.service already running; exim4.service already enabled]
    barrier: configure done → 1 host notified
  wave 1
    ubuntu: Restart exim4 (handler)  [changed: exim4.service already running; exim4.service will restart]
        $ sudo systemctl restart exim4.service
```

Two waves, the pinned fresh shape — and the same spool digest, `7152fd3ee586c545`,
that the simulated tree prints. Both live deltas come from the install actually
running first, in the same wave:

* The dry pass read the answer file as **absent** (the package was not installed
  yet when the preview looked), and the apply found it **present but differing**:
  `apt-get install exim4`'s own postinst wrote
  `/etc/exim4/update-exim4.conf.conf`, so `transform` rewrote the packaged
  `dc_eximconfig_configtype='local'` to `'internet'` rather than creating the file
  — and `dc_localdelivery='mail_spool'` reported *no change*, because that is what
  Debian ships. This is §6's ordering claim proven on a machine: because the
  install runs first in the same wave, the transforms read the file the postinst
  wrote and merged into it — had they run first, the role would have written a
  one-line file over Debian's answer file and the driver would have applied the
  package's own write on top of it.
* `Ensure exim is running.` was a **no-change** line, not a start+enable: the
  package's init script had already started and enabled `exim4.service`. The
  simulated host installs nothing, so the offline tree shows the change; the
  request is the same either way.

What the run did to the host is the part worth recording. `exim4` pulled in
`exim4-base`, `exim4-config`, `exim4-daemon-heavy`, `bsd-mailx`, seven libraries
and `mysql-common` — 13 names added — and **removed `postfix`** to settle the
`mail-transport-agent` conflict, leaving it as `rc` (deinstalled, conffiles kept,
`main.cf` still `d7edb5a2…`). The unit came up `active`/`enabled`, and port 25
moved from Postfix's `master` on all interfaces to Exim on **`127.0.0.1:25` and
`[::1]:25` only** — `internet` is the delivery type, and the packaged
`dc_local_interfaces='127.0.0.1 ; ::1'`, which this role does not manage, still
decides the listener.

The second invocation converged exactly as pinned — and its own dry preview
already reported all five lines unchanged while still parking on
`barrier: configure done → unknown until run`:

```text
== Wave tree (apply phase) ==
(root)
  wave 0
    ubuntu: Ensure exim is installed. [no change: all packages present]
    ubuntu: Configure exim (dc_eximconfig_configtype). [no change: content already up to date (/etc/exim4/update-exim4.conf.conf)]
    ubuntu: Configure exim (dc_localdelivery). [no change: content already up to date (/etc/exim4/update-exim4.conf.conf)]
    ubuntu: Ensure exim configuration mode. [no change: file /etc/exim4/update-exim4.conf.conf already exists]
    ubuntu: Ensure exim is running.  [no change: exim4.service already running; exim4.service already enabled]
    barrier: configure done → 0 hosts notified
```

One wave, five no-change lines, `0 hosts notified`, no handler wave anywhere — the
idempotence claim, live.

The teardown reversed the transaction by name rather than with a bare
`autoremove`: `systemctl disable --now exim4`, then
`apt-get -s purge` on the 13 added names to confirm the plan removed *exactly*
those 13 with nothing dragged (`libnsl2` became orphaned but predated the run, so
it stayed), then the real `apt-get -y --purge remove`, then
`apt-get install -y postfix && systemctl enable --now postfix`. Verified by
content, not exit code: the package list is back to **1447 entries whose sorted
`name version` digest equals the pre-run `fd1d54d2…`** (so `NAMES_IDENTICAL` and
`NAME_VERSION_IDENTICAL`), no `exim*` package remains, `/etc/exim4` is gone, Postfix
is `ii` 3.8.6-1ubuntu0.1 and `active`/`enabled` with `main.cf` at
`d7edb5a2…`/1375 bytes/`644 root:root` — the pre-run digest — `master` owns
`0.0.0.0:25`/`[::]:25` again, `/usr/sbin/sendmail` is the same 31184-byte
`root:root` file with its original date, and no `/tmp/reemote-*` spool survives.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | A host outside `"Ubuntu"`/`"RedHat"` emits **nothing at all**; upstream's declared `Debian` family is answered by the `"Ubuntu"` one | the family guard is the body's opening `if`, not a `when=` on each request. reemote's `family` vocabulary has no `Debian` value — Ubuntu is its apt-family name — and upstream has no Alpine support to migrate: no `vars/Alpine.yml`, no Alpine CI image, no apk reference anywhere in the role |
| D2 | `include_vars` becomes a frozen `FAMILIES` table keyed by the inventory `family`, and the generic `ansible.builtin.package` task becomes **one request on that family's own manager** (`apt.packages` / `dnf.packages`) | Ansible's generic dispatcher decides at run time, which is why its play needed no branch; reemote reads `host.family` from the inventory, so no `LinuxDistribution` fact barrier is invented. Neither family gets a cache refresh — the role has no `apt: update_cache` task, only molecule's `pre_tasks` do, and those are not the role |
| D3 | Each `lineinfile` item becomes a **`files.transform` request carrying a pure fixpoint**, named for the directive it edits | the transform reproduces the module's `present` branch exactly — the LAST line matching the `regexp` is replaced (the module overwrites its match index for every hit and breaks early only under `first_match_only`), an earlier match survives, nothing matches means append — but its idempotence is *content-only*. Per-item names (`Configure exim (dc_localdelivery).`) rather than upstream's two task names, because the request name *is* the notification channel and the tree is more honest per line |
| D4 | The two tasks' shared `mode: 0644` rides **each transform and one shared notifying `files.file` companion**, yielded only when the plan has edits | `transform` writes nothing when the text already equals the target, so a mode-only drift would never converge; Ansible's `check_file_attrs` counted that drift as `changed` and queued the restart, so the companion notifies too. One companion, not one per task: two on the same file could only differ by the second reporting "no change" after the first converged the mode, so the notification set is identical either way |
| D5 | `when: ansible_facts.os_family == 'Debian'` is not a `when=` predicate but a property of the table — `FamilyProfile.directives` holds the two `dc_*` items for Ubuntu and nothing for RedHat | the consequence is visible in the tree: an un-notifying RedHat pass has no handler wave at all, even on a fresh host where the package installed and the unit started, exactly as the play would have skipped its handler. Note that the tree's `barrier: configure done → N host(s) notified` line counts the wave's *changed* hosts — the driver's coarse read — so that fresh RedHat pass prints `1 host notified` and still runs no restart; the notification itself is `notifying_names` through `changed_hosts` (D9) |
| D6 | `when: exim_primary_hostname is defined` and `when: … \| length > 0` become a **plan-time emptiness test** on the resolved field | `is defined` is automatic once pydantic guarantees the default, and *emptiness* rather than blankness is what `\| length > 0` asked, so a whitespace-only value still writes its line. A skipped task yields no request here rather than a skipped log marker. The edit targets the family's configuration file, just as upstream's single task does — so on Debian the line lands in `update-exim4.conf.conf`, whose recognized keys are the `dc_*` ones; that is upstream's behavior, and the port does not try to improve on it |
| D7 | `lineinfile`'s default **`create: no`** (a missing configuration file was a silent `file not present` no-op) has no analogue: `transform(None)` creates the file with the role's directives in it | the install precedes the edits, in the same wave, exactly as in the play, so the file exists before anything reads it. On a host where it somehow does not, this role writes what the play would have written to an empty file rather than skipping the config entirely (same reliance as the Postfix role's D4) |
| D8 | `ansible.builtin.service` becomes **`systemd.service`** with the task's literal `state: started` / `enabled: True` | both target families ship systemd and reemote models no SysV fallback. Because upstream hardcoded both, no `service_state`/`service_enabled` variable is invented here — unlike `PostfixVars`, which had real knobs to migrate. The play had no such knob, so the port offers no way to ask for a stopped Exim |
| D9 | The handler flush is an **in-stream checkpoint**, and the handler has no gate of its own | `checkpoint("configure done")` + `changed_hosts(report, notifying_names(plan))` is the play's end-of-play flush; only the config edits and their mode companion are notifying names, since neither the package task nor the service task carries a `notify`. Upstream's handler is unconditional, so a host whose config changed runs `systemctl restart` on a unit the service task has already started — `restarted` always reports changed, faithful to Ansible |
| D10 | No repository task is added, though Exim is an **EPEL package** on RHEL-family distributions | upstream declares `Requirements: None` and ships no repository task, because its molecule image already has EPEL enabled. Silently adding an `epel-release` install would manage a package the play never touched; the requirement is documented instead, and the [`repo_epel`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/repo_epel.py) role composes ahead of this one |

## 9. Scoped out

* **Alpine and any other family.** Upstream supports Debian/Ubuntu and
  RedHat/CentOS only — its `include_vars` has no `Alpine.yml` to load, so the play
  fails outright there — and so an Alpine host is dropped by the guard rather than
  mapped onto the Debian layout (D1).
* **Every other Exim directive.** The role manages exactly three lines and so does
  this port: `dc_other_hostnames`, `dc_local_interfaces`, `dc_relay_nets`,
  `dc_smarthost`, the routers, the transports and the ACLs in
  `exim4.conf.template` / `exim.conf` are outside its task list, so nothing here
  invents them. `dc_local_interfaces` is the one that matters operationally: it,
  not `dc_eximconfig_configtype`, decides which addresses port 25 is bound to.
  `update-exim4.conf` is never run either — the play edited text and restarted the
  unit, and so does this port.
* **Generating the real configuration.** On Debian the file this role edits is
  *input* to `update-exim4.conf`, not the config Exim reads. Upstream relied on the
  restart (and the package's own trigger) to pick the change up; the port
  reproduces that and does not add a regeneration step the play never had.
* **Configuration-file ownership.** Both tasks asserted `mode: 0644` and nothing
  else, so `user=`/`group=` stay unmanaged: the file keeps the `root:root`
  ownership the package gave it.
* **EPEL, and any repository management.** See D10 and §2.
* **Opt-in and non-default branches.** There are none — the role is four tasks and
  one handler — so nothing is scoped out on that basis; the only conditional task
  (`primary_hostname`) is migrated as a variable (D6).
* **Check mode.** `ansible_check_mode` has no analogue beyond the one-wave `dry`
  preview, which parks on the checkpoint rather than guessing the notification
  set; a converged rerun is the honest preview.

--->
