# fail2ban — intrusion-prevention role

Installs and configures fail2ban: the distro package, the `ini_file` option
loops into `fail2ban.local`/`jail.local`/`action.d`, the auth-log file, the
service state, and the restart handler.

Adapted from Ansible role: [`robertdebock.fail2ban`](https://github.com/robertdebock/ansible-role-fail2ban)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | Ubuntu/RedHat: `2`, or `3` while the default sender is read |
| Outputs | none — the deploy returns `None` |
| Extra deps | none (`reemote[templates]` is not needed) |
| Offline test | [`tests/roles/test_fail2ban.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_fail2ban.py) |

`fail2ban` is the smallest of the migrated roles that still uses every wave
kind: one request wave, one `checkpoint` for the handler, and — only while
`sender` is unset — one `fact(HostFqdn)` wave ahead of them, the one read the
play took between tasks. Its configure stage is a *list of ini options*, not a
template: three `community.general.ini_file` loops write
`/etc/fail2ban/fail2ban.local`, `/etc/fail2ban/jail.local` and one
`/etc/fail2ban/action.d/<action>.local` per action item, each with
`mode: "0640"` and `notify: Restart fail2ban`.

The role ships no `vars/<OS>.yml` dispatch; the one family-dependent value is
`fail2ban_packages`, which freezes into the module's two package tables, and
`ansible.builtin.package` becomes `apt.packages` or `dnf.packages` behind the
same switch. `tasks/assert.yml` — ten gates run once against localhost before
the install — disappears into `Fail2banVars` (D8).

```python
sender = hv.sender
if sender is None:
    fqdn = yield fact(HostFqdn)                      # wave 0, only by default (D2)
    sender = f"root@{fqdn}" if fqdn else "root@localhost"
yield from install(hv, family)(host)                 # wave 1, one stream:
plan = configure_plan(hv, sender)                    #   install + configure
yield from configure(plan)(host)
notified = changed_hosts(yield checkpoint("configure done"), notifying_names(plan))
yield from handler(notified)(host)                   # wave 2, only when notified
```

## 1. What it is, and where it came from

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `import_tasks: assert.yml` (10 gates, `run_once`/`delegate_to: localhost`) | pydantic `Literal` fields and validators on `Fail2banVars` | deviation (D8) |
| `include_vars: {{ ansible_os_family }}.yml` (the package list) | the two frozen constants + the family guard | deviation (D1) |
| `set_fact: fail2ban_packages` fallback chain | `Fail2banVars.packages` defaulting to the family table | covered |
| `copy: src={{ fail2ban_filterd_path }} dest=filter.d/` + `when: is defined` + `notify` | **scoped out**; `filterd_path` carried inert | D9 |
| `package: name={{ fail2ban_packages }}` | `op(apt.packages, …)` on Ubuntu, `op(dnf.packages, …)` on RedHat, `sudo=True` | covered |
| `ini_file: path=fail2ban.local … loop` | `op(files.ini_option, path, section, option, value, mode="0640", sudo=True)` | covered (D4) |
| `ini_file: path=jail.local … loop` | the same, after `configure_plan` renders the base list | covered (D3, D4) |
| `ini_file: path=action.d/{{ item.action }}.local … loop` | the same, one path per action item | covered (D3, D4) |
| the loops' `mode: "0640"` on a drifted existing file | paired `op(files.file, path, mode="0640", sudo=True)` per managed file | deviation (D4) |
| the loops' `notify: Restart fail2ban` | `checkpoint("configure done")` + `changed_hosts(…, notifying_names(plan))` | deviation (D6) |
| `stat: /var/log/auth.log` + `when` + `file: state=touch` | one fact-gated `op(files.file, path=AUTH_LOG, mode="0640")` | deviation (D5) |
| `service: name=fail2ban state=started enabled=true` | `op(systemd.service, service="fail2ban", running=True, enabled=True)` | covered |
| `handlers/main.yml: service: state=restarted` | `service_handler(notified, ("fail2ban",), action="restarted")` | covered (D6) |
| `fail2ban_sender: root@{{ ansible_facts['fqdn'] }}` | `yield fact(HostFqdn)` when `sender` is unset | barrier (D2) |

Two library facts came together for this migration: `files.ini_option` (the
`ini_file` semantics, content-idempotent) was already shipped, and the
`HostFqdn` fact — `hostname -f 2>/dev/null || uname -n`, the Ansible
`fqdn`-with-`nodename`-fallback read — is new with it (D2). No remaining gap
was filed.

## 2. Install

```bash
pip install reemote     # or: uv add reemote
```

No extra: the role renders nothing — the ini writes are per-option operations,
so Jinja2 never enters. SSH access to each Ubuntu or RedHat host with the key
named in its `connection`, and passwordless sudo (or a `privilege` section in
the inventory): every request carries `sudo=True`, because reemote has no
play-level `become` — `/etc/fail2ban` and `/var/log/auth.log` are root-owned.

## 3. Variables

`Fail2banVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's
`fail2ban` role mapping, so an inventory written for the role needs no key
gymnastics.

--->

::: reemote.roles.fail2ban
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - fail2ban

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `loglevel` | `Literal["CRITICAL","ERROR","WARNING","NOTICE","INFO","DEBUG"]` | `INFO` | `fail2ban_loglevel` |
| `logtarget` | `str` | `/var/log/fail2ban.log` | `fail2ban_logtarget` |
| `ignoreself` | `Literal["false","true"]` | `true` | `fail2ban_ignoreself` |
| `ignoreip` | `tuple[str, …]` | `("127.0.0.1/8", "::1")` (D7) | `fail2ban_ignoreips` |
| `bantime` | `int` | `600` | `fail2ban_bantime` |
| `findtime` | `int` | `600` | `fail2ban_findtime` |
| `maxretry` | `int` | `5` | `fail2ban_maxretry` |
| `destemail` | `str` | `root@localhost` | `fail2ban_destemail` |
| `sender` | `str \| None` | `null` → `root@` + the `HostFqdn` barrier (D2) | `fail2ban_sender` |
| `configuration` | `tuple[IniSetting, …]` | `()` | `fail2ban_configuration` |
| `jail_configuration` | `tuple[IniSetting, …]` | `()` | `fail2ban_jail_configuration` |
| `action_configurations` | `tuple[ActionSetting, …]` | `()` | `fail2ban_action_configurations` |
| `packages` | `tuple[str, …] \| None` | `null` → per family: `(fail2ban)` / `(fail2ban, fail2ban-firewalld)` (D10) | `fail2ban_packages` |
| `filterd_path` | `str \| None` | `null` — **inert** (D9) | `fail2ban_filterd_path` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`. Sequences
are `tuple`, never `list`: the model is frozen and hashable, and a value that
reaches `op()` must hash. `filterd_path` is carried rather than dropped so an
existing inventory still binds; a test pins that it changes no request.

`IniSetting` is a frozen `{section, option, value}` triple with non-empty
`section`/`option`; `ActionSetting` adds the required non-empty `action` that
names the `action.d/<action>.local` file. An `IniSetting` `value` may be empty
— the role's asserts gate only sections and options.

## 5. Run it

The role is library code; `examples/roles/fail2ban.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json` from the current working directory,
resolves the role's variables, builds the deploy from the `fail2ban` factory
and drives it with `run_waves` — a `dry=True` one-wave preview, then the real
apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import Fail2banVars, fail2ban

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(Fail2banVars, "fail2ban", inventory)
    deploy = fail2ban(vars_set)
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/fail2ban.py
```

The shipped `inventory.json` carries no `fail2ban` role mapping, so every value
is `defaults/main.yml` as migrated — bantime `600`, loglevel `INFO`, the
localhost ignore pair — and the default sender runs the `HostFqdn` barrier, so
the dry preview parks there (`barrier: HostFqdn → unknown until run`) and
applies nothing. Set `sender` in the mapping and the preview plans the whole
request wave instead.

**Shared demo hosts.** The `security` role already installs and configures
fail2ban on the Ubuntu demo host as part of the geerlingguy.security migration
(with a `jail.local` for sshd), and the fail2ban module article provisions its
jails the same way. This role converges beside that state rather than
fighting it: its requests are content-idempotent ini writes and a mode
convergence, and the one thing a live run adds is its own notification-driven
restart where a value actually moved.

`main()` maps the failure modes (bad inventory, a rejected variable,
`CommandError`, `HostConnectionError`, `PrivilegeError`) to a one-line stderr
message and exit 1. The body itself raises nothing: unlike `apache`, there is
no probe whose answer the body branches on — the `HostFqdn` fact's guarded
command cannot fail a host that answers at all, and an empty answer falls back
to `root@localhost` (D2).

**Convergence is measured per pass.** Re-apply against a host the role already
served and every line reports `no change`: the packages are present, both ini
files match, the mode pairs find `0640`, `/var/log/auth.log` exists at the
right mode, the unit is active and enabled — so the checkpoint notifies nobody
and there is no handler wave at all. The offline suite pins that rerun, and
the tree snapshots above are its output.

### 5.1 Composing this role

`examples/roles/fail2ban.py` runs `fail2ban` on its own. The role publishes no
outputs — nothing composes it today — so a parent embeds it with plain
`yield from scoped("fail2ban", fail2ban(v))(host)` to tag its report path; see
[`examples/roles/composing_roles.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composing_roles.py)
for the composition pattern itself.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is
not appended — so the wave count is **host-dependent**:

| Wave | Item | Why |
| --- | --- | --- |
| (0) | `fact(HostFqdn)` | only while `sender` is unset — the role's `root@{{ ansible_facts['fqdn'] }}` default (D2); a host with `sender` set never parks here |
| (0, or 1) | `install` + `configure` as one stream: the package request, the ini writes with each file's paired mode convergence, the auth-log `files.file`, the started/enabled service task — closed by `checkpoint("configure done")` | no barrier may sit between a notifying request and its checkpoint, and none needs to: the driver applies each request before pulling the next, so installs precede writes that need them |
| next | `handler`: `service_handler(notified, ("fail2ban",), action="restarted")` | only on the hosts that checkpoint selected |

Three ordering rules are load-bearing:

* **The fact barrier sits ahead of every request.** A barrier between
  configure's requests and the checkpoint would split the wave and silently
  drop the earlier notifications, so the read the play took *before* the
  tasks stays first in the body.
* **The checkpoint immediately follows `configure`.** It reads the wave it
  just closed; the auth-log request and the service task are inside that wave
  but outside the notifying-name set, exactly as the role's `notify:` fields
  decide.
* **A drifted mode still notifies.** `files.ini_option` matches content only,
  so `chmod 644 /etc/fail2ban/jail.local` alone leaves the ini write a no-op —
  and it is the paired `Set … mode` request, also in the notifying set, that
  converges the file and queues the restart (D4).

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` returns before
its first `yield`, so it emits no requests, no barriers and no report lines at
all.

## 7. Transcript

From `tests/roles/test_fail2ban.py::test_first_pass_tree_is_stable`, against
a simulated Ubuntu host with default variables plus an Alpine host the role
never touches. Fresh host, first pass — the fqdn barrier is wave 0 alone:

```text
(root)
  wave 0
    barrier: HostFqdn → my-host.net
  wave 1
    ubuntu: Install fail2ban         [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y … install fail2ban
    ubuntu: Configure /etc/fail2ban/fail2ban.local [Definition] loglevel [changed: content /etc/fail2ban/fail2ban.local is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-…/content
        $ sudo sh -c 'mkdir -p /etc/fail2ban && cp … /etc/fail2ban/fail2ban.local && chmod 640 /etc/fail2ban/fail2ban.local && rm -rf …'
    ubuntu: Configure /etc/fail2ban/fail2ban.local [Definition] logtarget [changed: content /etc/fail2ban/fail2ban.local differs, will install]
        …
    ubuntu: Set /etc/fail2ban/fail2ban.local mode [no change: file /etc/fail2ban/fail2ban.local already exists]
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] ignoreself [changed: content /etc/fail2ban/jail.local is absent, will install]
        …   (the six remaining [DEFAULT] options, each a spool-install)
    ubuntu: Set /etc/fail2ban/jail.local mode [no change: file /etc/fail2ban/jail.local already exists]
    ubuntu: Ensure auth log file     [changed: /var/log/auth.log missing, will create; parent /var/log missing, will create]
        $ sudo mkdir -p /var/log
        $ sudo touch /var/log/auth.log
        $ sudo chmod 640 /var/log/auth.log
    ubuntu: Ensure fail2ban is started and enabled [changed: fail2ban.service not running (None), will start; fail2ban.service not enabled, will enable]
        $ sudo systemctl start fail2ban.service
        $ sudo systemctl enable fail2ban.service
    barrier: configure done → 1 host notified
  wave 2
    ubuntu: Restart fail2ban (handler) [changed: fail2ban.service already running; fail2ban.service will restart]
        $ sudo systemctl restart fail2ban.service
```

The spool directories are content-addressed, so the real run prints their
hashes where `…` is above, and one spool-install line pair per option is
elided; the test pins all of them. Note the two `Set … mode` lines *inside*
the wave: the ini write installed each file at 0640, so its paired
convergence no-ops — the pair is what catches drift on a later pass, not
churn on this one.

The rerun — the fqdn barrier still runs (it is a read, not a cached plan
value), the checkpoint finds nothing, and **the handler wave disappears
entirely**:

```text
(root)
  wave 0
    barrier: HostFqdn → my-host.net
  wave 1
    ubuntu: Install fail2ban         [no change: all packages present]
    ubuntu: Configure /etc/fail2ban/fail2ban.local [Definition] loglevel [no change: content already up to date (/etc/fail2ban/fail2ban.local)]
        …   (every ini write no-ops on content; every mode pair on existence)
    ubuntu: Ensure auth log file     [no change: file /var/log/auth.log already exists]
    ubuntu: Ensure fail2ban is started and enabled [no change: fail2ban.service already running; fail2ban.service already enabled]
    barrier: configure done → 0 hosts notified
```

With `sender` set, wave 0 simply is the request wave — two waves, one barrier
(`configure done`), no `HostFqdn` line anywhere. The Alpine host appears in no
tree: no barrier record, no request line.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | A host outside the `"Ubuntu"`/`"RedHat"` families emits **nothing at all** | the family guard is the body's opening `if`, not a `when=` on each request; `vars/<OS>.yml`'s one dispatchable value, the package list, freezes into two constants |
| D2 | `ansible_facts['fqdn']` became the **`HostFqdn` fact barrier**, run only when `sender` is unset | `server.Hostname` is the *short* name (`uname -n`); the new fact is the guarded `hostname -f 2>/dev/null \|\| uname -n`, the same fallback chain. If both spellings answer nothing the sender falls back to `root@localhost` — the role would have rendered a bare `root@` |
| D3 | `vars/main.yml`'s two base lists became **pure functions of the resolved variables** | `configure_plan` renders the Jinja (`str()` on ints, `" ".join` on `ignoreip`, the sender string), appends each user list after its base list, and keeps the role's last-write-wins for a repeated option |
| D4 | Each managed file gets a **paired `files.file` mode request** | `files.ini_option` is content-idempotent, so a `chmod 644` on `jail.local` would never be converged by the ini writes alone; both halves carry the notify, like `apache`'s transform/chmod pairing |
| D5 | `stat` + conditional `touch` became **one fact-gated `files.file`** | it creates and modes a missing `/var/log/auth.log` like the role, but *converges* the mode on an existing file the role would have left alone; the path stays literal on RedHat, where the distro logs to `secure` — exactly as the role does |
| D6 | The handler is the **in-stream checkpoint recipe** | `checkpoint("configure done")` → `changed_hosts(…, notifying_names(plan))` → `service_handler(…, action="restarted")`; the install, auth-log and service tasks carry no `notify` in the role, so their names are outside the gate, and `restarted` always reports changed |
| D7 | `fail2ban_ignoreips` is a **tuple, not a one-string list** | upstream defaults to `["127.0.0.1/8 ::1"]` — a space inside a string the role then `join(' ')`s; the `ignoreip` line written to `jail.local` is byte-identical either way |
| D8 | `assert.yml`'s ten gates became **pydantic validation** | the loglevel/ignoreself enums are `Literal` fields, `bantime >= -1 and != 0` / `findtime > 0` / `maxretry > 0` are field validators, the per-item `is string` gates are field types; a bad value raises `ValidationError` while the inventory resolves — before any host is contacted, not after the install |
| D9 | The `filterd_path` copy branch is **scoped out, the var inert** | reemote ships no directory-copy operation and the feature is off unless a playbook names a source tree; the variable still binds, and a test pins that it changes no request |
| D10 | The RedHat default package list is **`(fail2ban, fail2ban-firewalld)`** | Enterprise Linux 10 ships no `iptables` binary, so the stock banaction needs the firewalld integration to be functional; `packages` overrides on either family |

## 9. Scoped out

* **The `filter.d` copy branch.** See D9 — `fail2ban_filterd_path` binds and
  does nothing.
* **Non-target families.** `meta/main.yml` also lists Debian, Alpine, SUSE and
  OpenSUSE-family names: the role carries no per-family vars beyond the
  package list, so those hosts hit the family guard and emit nothing.
* **Enabling jails.** The upstream role configures only the global
  `[DEFAULT]` options; a `[sshd]` section is one
  `jail_configuration={"section": "sshd", "option": "enabled", "value": "true"}`
  item per jail, and the per-jail filter/action files stay the distro's.
* **Removing an option.** `files.ini_option` sets values; `ini_file`'s
  `state: absent` has no spelling there yet, so the role never removes a
  line.
* **Log-file lifecycle.** The role touches `/var/log/auth.log` and nothing
  else; rotation stays the distro's `logrotate` package.

--->
