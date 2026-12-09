# nut_client — Network UPS Tools client role

Installs and configures the Network UPS Tools client.

Adapted from Ansible role: [`geerlingguy.nut_client`](https://github.com/geerlingguy/ansible-role-nut_client)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | 2 fresh / 1 converged — identical on both families (the only barrier is the handler checkpoint, so nothing else splits a wave) |
| Outputs | none — the deploy returns `None`, including on the family guard's early return |
| Extra deps | none (`reemote[templates]` is not needed — the two config edits are pure text transforms; the role ships no `templates/`) |
| Offline test | [`tests/roles/test_nut_client.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_nut_client.py) |
| Factory | plain (non-`async`) — the runner calls `nut_client(v)`; the role reads no remote state between its tasks, so it issues no `fact`, `act` or `control` barrier at all |

`nut_client` installs and configures the Network UPS Tools client on Ubuntu and
RHEL-family hosts: the one `nut-client` package, the `MONITOR` line the role's
`lineinfile` writes into the family's `upsmon.conf` (`/etc/nut` on Debian/Ubuntu,
`/etc/ups` on EL), the `MODE=netclient` line in its `nut.conf` — both at the
`0640` those same tasks assert — the unit started and enabled, and the role's
single `restart nut-client` handler.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("nut_client", nut_client(v))(host)` and a run is one
`run_waves` pass. The Ansible role's whole task list — four tasks, plus the
`include_vars` that picks their paths — and its one handler are that single
deploy; its `defaults/main.yml` is `NutClientVars`.

This is the corpus's **minimal two-file role**: six requests, one checkpoint, no
read of remote state anywhere, and a notification set that covers *one of the two*
config files. That asymmetry is the interesting part of the port — upstream
notifies on `upsmon.conf` and stays silent on `nut.conf`, which is exactly the
distinction a `checkpoint` has to reproduce, because the play flushed its
handlers at end of play and only one task told it to.

## 1. What it is, and where it came from

Status vocabulary: **covered** (a direct operation), **barrier** (a read the
body parks on), **recipe** (a documented shape change), **deviation** (a
deliberate porting choice).

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `include_vars: "{{ ansible_os_family }}.yml"` | the frozen `FAMILIES` table — `config_path` and `service` per family, keyed by the inventory `family` | deviation (D1, D2) |
| `package: name=nut-client state=present` | `apt.packages(packages=("nut-client",), sudo=True)` on Ubuntu, `dnf.packages(…)` on RedHat | covered (D3) |
| `lineinfile: path={{ nut_config_path }}/upsmon.conf regexp="^MONITOR.*" line="MONITOR …" mode: 0640` + `notify` | `files.transform(path, transform, mode="0640", sudo=True)` carrying that `regexp`/`line` fixpoint, plus a paired notifying `files.file` mode request | recipe (D4) |
| `lineinfile: path={{ nut_config_path }}/nut.conf regexp='^MODE.+' line="MODE=netclient" mode: 0640` (no `notify`) | the same pair, with neither name in `notifying_names` | recipe (D4, D9) |
| `notify: restart nut-client` on that task | `checkpoint("configure done")` + `changed_hosts(report, notifying_names(plan))` | barrier |
| `service: name={{ nut_client_service }} state=… enabled=…` (`when: not ansible_check_mode`) | `systemd.service(service=<family unit>, running=…, enabled=…, reset_failed=…, sudo=True)` | covered (D6, D10, D11) |
| handler `service: name={{ nut_client_service }} state=restarted` | `restart_handler(notified, plan.daemon)` → `Restart nut-client (handler)` / `Restart nut-monitor (handler)` | recipe (D9) |

No library gap blocks this migration: `files.transform` is the `lineinfile`
shape (read the file's text through the spool family, apply a pure function,
install the result), `files.file` converges the mode, `systemd.service` is
fact-gated on the unit's own state, and both package managers are gated on their
installed-packages read. Nothing between the play's four tasks is a read — no
`register`, no `stat`, no `upsc` probe — so the role needs no `fact` and no `act`
barrier, and its single `checkpoint` is the whole in-stream story. The two things
the port had to decide are what `lineinfile` *means* as a pure function (D4) and
which of the six requests Ansible would have flushed a handler for (D9).

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — the role renders nothing; each config line is an
f-string built from the variables and an anchored regexp compiled into a closure.

SSH access to each Ubuntu or RedHat host with the key named in its `connection`,
and passwordless sudo (or a `privilege` section in the inventory): every request
carries `sudo=True`, because `/etc/nut` and `/etc/ups` are root-owned and reemote
has no play-level `become`. The transfers themselves stay unprivileged — they
spool under `/tmp`, and the `cp`/`chmod` that installs the config file is the
elevated half. Nothing is downloaded from a vendor site: the package comes from
the distro's own archives (`apt-get install nut-client` / `dnf install -y
nut-client`), so a host that can reach its normal repository is enough. On the
apt side the install is unattended the way every reemote `apt` request is —
`DEBIAN_FRONTEND=noninteractive` with `--force-confdef`/`--force-confold` — and
the Debian postinst starts `nut-client.service` on its own, which is why the role
still has to rewrite `upsmon.conf` and restart the unit to point it at a real
server.

On the EL side the `nut-client` name comes from **EPEL**, not from the base
repositories: none of the CentOS Stream 9 base repos carries it, so the install
request answers `Unable to find a match` on a host that has never enabled the
repo. The role — upstream or this port — does not enable a repository, but the
example composes the shipped [repo_epel](repo_epel.md) role ahead of it (the
`elasticsearch_curator` example's pattern), so a demo run brings the repository
up itself; a site that enables EPEL by other means simply does not need the
composition.

## 3. Variables

`NutClientVars` is a frozen pydantic model whose fields carry bare names; the
role name passed to `resolve_vars` binds the entry's `nut_client` role mapping.

--->

::: reemote.roles.nut_client
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - nut_client

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `ups` | `str` | `nut-server` | `nut_client_ups` |
| `server` | `str` | `127.0.0.1` | `nut_client_server` |
| `username` | `str` | `observer` | `nut_client_username` |
| `password` | `str` | `password_here` | `nut_client_password` |
| `type` | `"primary" \| "secondary" \| "standalone"` | `secondary` | `nut_client_type` |
| `state` | `"started" \| "stopped" \| "restarted" \| "reloaded"` | `started` | `nut_client_state` |
| `enabled` | `bool` | `true` | `nut_client_enabled` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`, and
`extra="forbid"` plus `resolve_vars`' binding report a key that names no field,
so `nut_name` (a typoed alias) fails before any host is contacted rather than
silently leaving the default. The five MONITOR fields are validated as **single
non-empty tokens** (D7) — `ups`, `server`, `username`, `password` must not be
empty and must not contain whitespace, because the line they build is six
whitespace-separated fields that `upsmon` re-parses — while `type` is a
`Literal` of the three management options NUT accepts and `state` a `Literal` of
the four `systemd.service` verbs. `enabled` is a plain `bool`.

Nothing here is a per-family variable. The config **directory** and the **unit
name** come from `FAMILIES`, because upstream keeps them in `vars/Debian.yml` and
`vars/RedHat.yml` and exposes no variable for them; overriding
`nut_client_service` in an Ansible playbook worked only by shadowing
`include_vars`, and this port has no such accident to reproduce (D2).

## 5. Run it

The role is library code; `examples/roles/nut_client.py` is the runnable artifact
— a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the
role's variables, builds the deploy from the `nut_client` factory — preceded, on
a RedHat-family host, by the shipped `repo_epel` prerequisite — and drives it with
`run_waves` — a `dry=True` preview, then the apply — printing the wave tree each
time:

```python
from reemote import resolve_vars, run_waves, scoped, validate_inventory
from reemote.roles import EpelVars, NutClientVars, nut_client, repo_epel

def is_redhat(host):                            # static: only host.family
    return host.family == "RedHat"

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(NutClientVars, "nut_client", inventory)
    epel_vars = resolve_vars(EpelVars, "epel", inventory)          # the prerequisite

    def deploy(host):
        if is_redhat(host):                                       # repo_epel raises elsewhere
            yield from scoped("epel", repo_epel(epel_vars))(host)
        yield from scoped("nut_client", nut_client(vars_set))(host)

    report, _hosts = await run_waves(inventory, deploy, dry=True)  # one wave deep
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)            # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/nut_client.py
```

The shipped `inventory.json` carries no `nut_client` role mapping, so the model
defaults decide the site — upstream's `defaults/main.yml` verbatim: the
`nut-client` package, `MONITOR nut-server@127.0.0.1 1 observer password_here
secondary` in `/etc/nut/upsmon.conf`, `MODE=netclient` in `/etc/nut/nut.conf`,
both files `0640`, the unit started and enabled. Those defaults are placeholders
that describe no real UPS, and the role does not care: it writes what it is told
and starts what it installed. A site with a real `nut-server` sets `server`,
`ups`, `username` and `password` in its own inventory mapping. The runner also
composes the EPEL prerequisite: on a RedHat-family host
`scoped("epel", repo_epel(epel_vars))` runs ahead of the role, because the
`nut-client` request that follows only resolves once the repository exists (the
`elasticsearch_curator` example's pattern). The dry pass is one wave deep, and the
two families park in different places: on RedHat the composed role's own
`LinuxDistribution` read comes first, so the preview stops there; on Ubuntu the six
requests are planned and printed and the run parks on
`barrier: configure done → unknown until run`, because the handler decision is a
report the preview cannot have yet. Nothing is applied on either.

**Run the program twice.** The second run must report no change: the package is
installed, both directives hold their values, both files are `0640`, the unit is
running and enabled — and the checkpoint names nobody, so there is no handler
wave at all. That is the migration's idempotence claim, and the offline suite
asserts it on both families.

> **Shared demo host.** The `ubuntu` demo host also runs the other role
> examples. This role leaves `nut-client` running and enabled at boot, with an
> edited `/etc/nut/upsmon.conf` and `/etc/nut/nut.conf` whose `MODE=netclient`
> makes the box a NUT client pointed at whatever `server` its variables named. To
> undo a real run:
>
> ```bash
> ssh <user>@<ubuntu-host> 'sudo systemctl disable --now nut-client'
> ssh <user>@<ubuntu-host> 'sudo apt-get purge --auto-remove -y nut-client'
> ```
>
> The RedHat hosts take the same two steps under `dnf`, for the `nut-monitor`
> unit:
>
> ```bash
> ssh <user>@<redhat-host> 'sudo systemctl disable --now nut-monitor'
> ssh <user>@<redhat-host> 'sudo dnf remove -y nut-client'
> ```
>
> On Debian/Ubuntu `purge` drops the two edited config files with the package,
> which is a complete restore for a host that shipped no NUT at all — as the demo
> host does. On EL, removal leaves the edited files behind, so copy
> `/etc/ups/upsmon.conf` and `/etc/ups/nut.conf` aside first if the host had
> them.

## 6. What it does

One deploy. The six requests share a wave because no barrier sits between them;
the checkpoint is what makes the second one exist:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `install` (one package request on the family's manager), `configure` (the `upsmon.conf` transform and its mode companion, then the `nut.conf` pair, in the play's order), `service` (the unit's running/enabled state) — closed by `checkpoint("configure done")` | the play's task order, preserved: package, config, service. The checkpoint **is** the play's end-of-play handler flush — it reads the wave it just closed and names the hosts whose *`upsmon.conf`* changed |
| 1 | `handler`: `Restart nut-client (handler)` on Ubuntu, `Restart nut-monitor (handler)` on RedHat — only on the hosts the checkpoint named | `changed_hosts(report, notifying_names(plan))`; an empty set yields no request, the wave holds no records, and the driver never appends it — which is why the rerun is one wave |

Three ordering rules are load-bearing:

* **The install precedes the edits, in the same wave.** `lineinfile` defaulted to
  `create: no`, so a host with no `upsmon.conf` skipped the task; here the package
  request runs first exactly as it does in the play, and by the time the
  transforms read the files they exist (D5). Requests do not close waves, so this
  ordering is the role's own yield order, not a driver artefact.
* **The checkpoint immediately follows the requests it reports on** — the
  barrier-placement rule. Nothing is yielded between the sixth request and the
  `checkpoint`, so the report it returns is exactly the set the handler needs;
  the `nut.conf` pair and the service task's own changes are deliberately *not*
  notifications, because upstream gave neither a `notify`.
* **`upsmon.conf` is edited before `nut.conf`**, so the tree reads in the play's
  order and the notifying pair is the first thing under the checkpoint.

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` — Alpine, the
family upstream never supported in the role, its vars, or its CI — returns
before its first `yield`, so it emits no requests, no barriers and no report
lines at all.

## 7. Transcript

From `tests/roles/test_nut_client.py::test_ubuntu_tree_snapshot`, against the
simulated Ubuntu host seeded as the Debian package leaves `/etc/nut` — commented
`MONITOR` examples (the anchored `^MONITOR.*` cannot match them, so the line is
appended), an active `MODE=none` in `nut.conf` (which `^MODE.+` does match),
`upsmon.conf` at `0640` and `nut.conf` at `0644`. Fresh host, first pass:

```text
(root)
  wave 0
    ubuntu: Ensure NUT Client is installed. [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install nut-client
    ubuntu: Change UPSMON configuration. [changed: content /etc/nut/upsmon.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-c92dfa77c6b36cbd/content
        $ sudo sh -c 'mkdir -p /etc/nut && cp /tmp/reemote-install-c92dfa77c6b36cbd/content /etc/nut/upsmon.conf && chmod 640 /etc/nut/upsmon.conf && rm -rf /tmp/reemote-install-c92dfa77c6b36cbd'
    ubuntu: Ensure upsmon.conf mode. [no change: file /etc/nut/upsmon.conf already exists]
    ubuntu: Change NUT configuration. [changed: content /etc/nut/nut.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-7d62d462000a1dbe/content
        $ sudo sh -c 'mkdir -p /etc/nut && cp /tmp/reemote-install-7d62d462000a1dbe/content /etc/nut/nut.conf && chmod 640 /etc/nut/nut.conf && rm -rf /tmp/reemote-install-7d62d462000a1dbe'
    ubuntu: Ensure nut.conf mode.    [no change: file /etc/nut/nut.conf already exists]
    ubuntu: Ensure NUT Client is running (if configured). [changed: nut-client.service not running (None), will start; nut-client.service not enabled, will enable]
        $ sudo systemctl start nut-client.service
        $ sudo systemctl enable nut-client.service
    barrier: configure done → 1 host notified
  wave 1
    ubuntu: Restart nut-client (handler) [changed: nut-client.service already running; nut-client.service will restart]
        $ sudo systemctl restart nut-client.service
```

Note the two lines that report no change *inside* a changed run: each
`files.file` mode companion finds the file already at `0640`, because the
`transform` that did write carried the same mode and its spool-and-install
command ends in `chmod 640`. The companions earn their keep only on a pass where
the content was already right and the mode was not (§8, D4). The rerun — one
wave, no handler line anywhere:

```text
(root)
  wave 0
    ubuntu: Ensure NUT Client is installed. [no change: all packages present]
    ubuntu: Change UPSMON configuration. [no change: content already up to date (/etc/nut/upsmon.conf)]
    ubuntu: Ensure upsmon.conf mode. [no change: file /etc/nut/upsmon.conf already exists]
    ubuntu: Change NUT configuration. [no change: content already up to date (/etc/nut/nut.conf)]
    ubuntu: Ensure nut.conf mode.    [no change: file /etc/nut/nut.conf already exists]
    ubuntu: Ensure NUT Client is running (if configured). [no change: nut-client.service already running; nut-client.service already enabled]
    barrier: configure done → 0 hosts notified
```

The same inventory's Rocky host, first pass — the identical shape, `dnf` for the
package, `/etc/ups` for both files, and the `nut-monitor` unit for both the
service task and the handler:

```text
(root)
  wave 0
    rocky: Ensure NUT Client is installed. [changed: 1 package(s) to install]
        $ sudo dnf install -y nut-client
    rocky: Change UPSMON configuration. [changed: content /etc/ups/upsmon.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-208de785b88024a1/content
        $ sudo sh -c 'mkdir -p /etc/ups && cp /tmp/reemote-install-208de785b88024a1/content /etc/ups/upsmon.conf && chmod 640 /etc/ups/upsmon.conf && rm -rf /tmp/reemote-install-208de785b88024a1'
    rocky: Ensure upsmon.conf mode. [no change: file /etc/ups/upsmon.conf already exists]
    rocky: Change NUT configuration. [changed: content /etc/ups/nut.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-7af76dcad449a573/content
        $ sudo sh -c 'mkdir -p /etc/ups && cp /tmp/reemote-install-7af76dcad449a573/content /etc/ups/nut.conf && chmod 640 /etc/ups/nut.conf && rm -rf /tmp/reemote-install-7af76dcad449a573'
    rocky: Ensure nut.conf mode.    [no change: file /etc/ups/nut.conf already exists]
    rocky: Ensure NUT Client is running (if configured). [changed: nut-monitor.service not running (None), will start; nut-monitor.service not enabled, will enable]
        $ sudo systemctl start nut-monitor.service
        $ sudo systemctl enable nut-monitor.service
    barrier: configure done → 1 host notified
  wave 1
    rocky: Restart nut-monitor (handler) [changed: nut-monitor.service already running; nut-monitor.service will restart]
        $ sudo systemctl restart nut-monitor.service
```

The RedHat rerun is one wave, six no-change lines, `0 hosts notified` — the
appended `MONITOR` line is the fixpoint, so the second pass finds its own last
write already in place.

Three more shapes worth reading in
[`tests/roles/test_nut_client.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_nut_client.py):

* `test_nut_conf_change_does_not_restart` — a host whose only content change is
  `MODE=none` → `MODE=netclient` converges and restarts **nothing**, because
  upstream's `Change NUT configuration.` task has no `notify`.
* `test_upsmon_mode_drift_alone_notifies_and_converges` — content at the fixpoint,
  `upsmon.conf` at `0600`: no transform writes, yet `Ensure upsmon.conf mode.`
  reports changed and the handler runs. That is D4's companion doing the job
  Ansible's `check_file_attrs` did — a mode-only difference was a `changed`
  `lineinfile`, and `changed` notified.
* `test_stopped_state_halts_the_service_and_the_handler_still_runs` — with
  `state: stopped`, pass 1's config change notifies, and the un-gated handler's
  `restart` *starts* nut-client anyway; pass 2 stops it, pass 3 converges.
  Upstream's handler has no `when:` either, so the oscillation is the role's, not
  the port's.

### Live verification

Run for real against the demo Ubuntu host — `ubuntua`, Ubuntu 24.04.5 LTS, the
inventory's only `Ubuntu`-family entry, so the two RedHat hosts were never
contacted — twice with `examples/roles/nut_client.py` on the model defaults, then
purged.

The pre-state was a machine that had never seen NUT: 1447 installed packages,
`apt-cache policy nut-client` reporting `Installed: (none)` against candidate
`2.8.1-3.1ubuntu2`, no `/etc/nut`, `nut-client` `inactive / not-found`, no
`upsmon` on `$PATH` and nothing connected to `3493`. `apt-get install -s
nut-client` said `0 upgraded, 2 newly installed`, which is the set the run had to
reach.

The first invocation planned the whole request wave, then applied it:

```text
== Wave tree (dry preview, one wave deep) ==
(root)
  wave 0
    ubuntu: Ensure NUT Client is installed. [changed: 1 package(s) to install]
    ubuntu: Change UPSMON configuration. [changed: content /etc/nut/upsmon.conf is absent, will install]
    ubuntu: Ensure upsmon.conf mode. [changed: /etc/nut/upsmon.conf missing, will create; parent /etc/nut missing, will create]
    ubuntu: Change NUT configuration. [changed: content /etc/nut/nut.conf is absent, will install]
    ubuntu: Ensure nut.conf mode.    [changed: /etc/nut/nut.conf missing, will create; parent /etc/nut missing, will create]
    ubuntu: Ensure NUT Client is running (if configured). [changed: nut-client.service not running (inactive), will start; nut-client.service not enabled, will enable]
    barrier: configure done → unknown until run

== Wave tree (apply phase) ==
(root)
  wave 0
    ubuntu: Ensure NUT Client is installed. [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install nut-client
    ubuntu: Change UPSMON configuration. [changed: content /etc/nut/upsmon.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-c92dfa77c6b36cbd/content
        $ sudo sh -c 'mkdir -p /etc/nut && cp /tmp/reemote-install-c92dfa77c6b36cbd/content /etc/nut/upsmon.conf && chmod 640 /etc/nut/upsmon.conf && rm -rf /tmp/reemote-install-c92dfa77c6b36cbd'
    ubuntu: Ensure upsmon.conf mode. [no change: file /etc/nut/upsmon.conf already exists]
    ubuntu: Change NUT configuration. [changed: content /etc/nut/nut.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-7d62d462000a1dbe/content
        $ sudo sh -c 'mkdir -p /etc/nut && cp /tmp/reemote-install-7d62d462000a1dbe/content /etc/nut/nut.conf && chmod 640 /etc/nut/nut.conf && rm -rf /tmp/reemote-install-7d62d462000a1dbe'
    ubuntu: Ensure nut.conf mode.    [no change: file /etc/nut/nut.conf already exists]
    ubuntu: Ensure NUT Client is running (if configured). [changed: nut-client.service not running (inactive), will start; nut-client.service already enabled]
        $ sudo systemctl start nut-client.service
    barrier: configure done → 1 host notified
  wave 1
    ubuntu: Restart nut-client (handler) [changed: nut-client.service already running; nut-client.service will restart]
        $ sudo systemctl restart nut-client.service
```

Two waves, exactly the fresh-host shape the simulation pins, and the two
places where the real host differs from the seeded one are both the port's own
claims rather than exceptions to them:

* The dry preview reads `/etc/nut` as **absent** and lets both mode companions
  plan `missing, will create`, because a preview plans against the machine as it
  stands. The apply writes the package first — the install precedes the edits
  inside the same wave (D5) — so by the time each `files.transform` ran the
  packaged conffile was there, it reported `differs, will install`, and its
  spool-install command had already `chmod 640`'d the result: both companions
  report `no change: file … already exists` in a run that changed everything
  else, which is D4's companion rule proved on a real host.
* The service request's second half was a no-op — `nut-client.service already
  enabled`, one `start` rather than a `start` and an `enable` — because the
  Debian package's postinst enables the unit itself. It also revealed that
  Ubuntu 24.04 ships no `nut-client.service` at all: `systemctl show -p
  FragmentPath nut-client.service` answers `/usr/lib/systemd/system/nut-monitor.service`,
  the enable symlink lives at `nut.target.wants/nut-monitor.service`, and
  `systemctl is-enabled nut-client` reads back `alias`. Upstream's
  `vars/Debian.yml` name works only through that alias, and so does this role's —
  every `systemctl` verb it issued reached the real `nut-monitor` unit.

What the host then held: `MONITOR nut-server@127.0.0.1 1 observer password_here
secondary` appended as line 540, below the four commented `# MONITOR` examples the
anchored `^MONITOR.*` refused to match, `MODE=netclient` as line 44 of
`nut.conf` in place of the packaged `MODE=none`, both files `root:nut 0640`, the
unit `active`, and 1449 installed packages.

The second invocation, and its preview, reported one wave with all six entries
quiet and **no handler wave** — the pinned converged shape:

```text
== Wave tree (apply phase) ==
(root)
  wave 0
    ubuntu: Ensure NUT Client is installed. [no change: all packages present]
    ubuntu: Change UPSMON configuration. [no change: content already up to date (/etc/nut/upsmon.conf)]
    ubuntu: Ensure upsmon.conf mode. [no change: file /etc/nut/upsmon.conf already exists]
    ubuntu: Change NUT configuration. [no change: content already up to date (/etc/nut/nut.conf)]
    ubuntu: Ensure nut.conf mode.    [no change: file /etc/nut/nut.conf already exists]
    ubuntu: Ensure NUT Client is running (if configured). [no change: nut-client.service already running; nut-client.service already enabled]
    barrier: configure done → 0 hosts notified
```

The teardown named its packages rather than trusting autoremove: the delta
against the pre-run snapshot was exactly `libupsclient6t64:amd64` and
`nut-client`, a `purge -s` of those two reported `2 to remove` with nothing
dragged along, and the purge returned the host to 1447 packages with a name set
identical to the pre-run snapshot. `dpkg-query` finds neither name now, the unit
is `inactive / not-found` with zero `nut*` unit files, `/etc/nut` and
`/etc/systemd/system/nut.target.wants` are gone, `upsmon` is off `$PATH`, nothing
touched `3493`, and no `/tmp/reemote-*` spool directory remains.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | A host outside `"Ubuntu"`/`"RedHat"` emits **nothing at all**; upstream's declared Debian platform is answered by the `"Ubuntu"` family, Fedora's by `"RedHat"` | the family guard is the body's opening `if`, not a `when=` on each request. reemote's `family` vocabulary has no `Debian` value — Ubuntu is its apt-family name — and upstream has no Alpine support to migrate: no `vars/Alpine.yml`, no Alpine CI image, no apk reference anywhere in the role |
| D2 | `include_vars: "{{ ansible_os_family }}.yml"` becomes the frozen **`FAMILIES` table** — the config directory and the unit name — keyed by the inventory `family` | `host.family` is inventory data, so the gather Ansible performed existed only to pick a table entry; no `LinuxDistribution` fact barrier is invented. The two values it carries are the only per-family surface the role has |
| D3 | `ansible.builtin.package` becomes **one request on the family's own manager** (`apt.packages` / `dnf.packages`), for the same `nut-client` name on both | EPEL carries the identical name on both Enterprise Linux majors measured here — EPEL 9 (`nut-client-2.8.2-2.el9`) and EPEL 10 (`nut-client-2.8.2.1-0.el10_1`) — so unlike the unit the package needs no per-family spelling. The role never installs the release package and never writes `enablerepo`, so neither does this port — a site that needs EPEL composes `repo_epel` first, which is what `examples/roles/nut_client.py` does. Neither family gets a cache refresh: the only one in the repository lives in `molecule/default/converge.yml`, which is test scaffolding |
| D4 | Each `lineinfile` task becomes a **`files.transform` request carrying a pure fixpoint**, plus a paired **`files.file` mode request** for the `mode: 0640` that task asserted | the transform reproduces the module's `present` branch exactly — the LAST line matching the task's own `regexp` is replaced, an earlier match survives, nothing matches means append — but its idempotence is *content-only*: when the text already equals the target it issues no install, so a mode-only drift would never converge. Ansible's `check_file_attrs` counted that drift as `changed` and queued the handler, which is why the upsmon companion is a notifying name too |
| D5 | `lineinfile`'s default **`create: no`** (a missing `upsmon.conf` was an error or a silent no-op) has no analogue: `transform(None)` creates the file with its one line | the install precedes both edits, in the same wave, exactly as in the play, so the packaged files are there before anything reads them. On a host where they somehow are not, this role writes what the play would have written to an empty file rather than skipping the configuration |
| D6 | `ansible.builtin.service` becomes **`systemd.service`**, with the family's unit name from `FAMILIES` | both target families ship systemd and reemote models no SysV fallback. `state: restarted`/`reloaded` map to the operation's stateless verbs, which — like Ansible's service module — always report changed, so a `state: restarted` site logs a change on every pass by design. The Debian/Ubuntu name is kept verbatim even though Ubuntu 24.04's package installs no `nut-client.service` fragment: the name is an `Alias=` of `nut-monitor.service`, which the postinst also enables, so every verb reaches the real unit exactly as upstream's task did (§7, Live verification) |
| D11 | The service task carries **`reset_failed=True`** (except when `state=stopped`) | The Debian `nut-client` postinst starts `nut-monitor.service` immediately after installing, before the role has written its `upsmon.conf`; `upsmon` exits with "insufficient power configured!" five times in quick succession and systemd exhausts the unit's start-rate budget. Without the reset, the role's own `systemctl start` — which runs seconds later after the config is correct — is refused with "Start request repeated too quickly". `systemd.service(reset_failed=True)` emits `systemctl reset-failed <unit>` before the start whenever the unit is already `failed`, clearing the budget so the start succeeds. A `state=stopped` host does not want a start, so the reset is skipped there (§7, Live verification) |
| D7 | The `1` **power budget** stays a frozen constant, the four MONITOR tokens are validated as **single non-empty words**, and `type` is a **three-value `Literal`** | upstream hardcodes the budget with no variable, so the port gives it none either; but the line `upsmon` parses is six whitespace-separated fields and the play interpolated anything into four of them. Rejecting `server: "host1 host2"` at resolve time is the difference between a broken config and a broken host, and `type`'s `Literal` is what the task's `\| default('secondary')` was reaching for |
| D8 | The **credential stays a role variable** and rides only the transform's line | `password` appears in the spooled file and nowhere else — not in a request name, a log entry or `report.tree()` (asserted by `test_the_password_never_leaves_the_file_body`). The model's default is upstream's `password_here` placeholder; a site puts its real secret in its own inventory mapping. Nothing reads it from the host or from an external store |
| D9 | The handler flush is an **in-stream checkpoint**, and the notification set is **the `upsmon.conf` pair only** | `checkpoint("configure done")` + `changed_hosts(report, notifying_names(plan))` is the play's end-of-play flush. Upstream attaches `notify: restart nut-client` to `Change UPSMON configuration.` and to nothing else, so the install, the `nut.conf` pair and the service task keep their changes silent. The handler has no gate of its own beyond D10, so a `state: stopped` host whose upsmon line changed still gets its restart |
| D10 | **`when: not ansible_check_mode` is dropped**, from the service task and from the handler | reemote has no check mode. The one-wave `dry` preview is the stronger guarantee: it plans the six requests, parks on the checkpoint and never reaches the handler, so a previewed run cannot have restarted anything because nothing ran |

## 9. Scoped out

* **Alpine and any other family.** Upstream supports Debian/Ubuntu and
  RedHat/Fedora only — nothing apk-related, no OpenRC unit name — so an Alpine
  host is dropped by the guard rather than mapped onto the Debian layout (D1).
* **`nut.conf`'s other three modes, and the server side.** The role writes
  `MODE=netclient` and nothing else: it never configures `nut-server`,
  `upsd.users`, `ups.conf` driver entries or `upsc` probes, and it does not
  validate that the `server` it writes is reachable. `MODE=none` on a host that
  had it is exactly the line the role overwrites.
* **`upsmon.conf` ownership and the rest of the file.** The tasks asserted
  `mode: 0640` and nothing else, so `user=`/`group=` stay unmanaged: the packaged
  `root:nut` ownership survives, since the spool install `cp`s onto the existing
  file instead of replacing it. `MINSUPPLIES`, `SHUTDOWNCMD`, `POWERDOWNFLAG` and
  the SSL directives are outside the one managed line.
* **Repository management on EL.** EPEL carries `nut-client`; enabling it is the
  [repo_epel](repo_epel.md) role's job, not this one's (D3).
* **Check mode.** See D10 — `ansible_check_mode` has no analogue beyond the
  one-wave `dry` preview, which parks on the checkpoint rather than guessing the
  notification set; a converged rerun is the honest preview.

--->
