# postfix — Postfix mail server role

| | |
| --- | --- |
| Role | [`geerlingguy.postfix`](https://github.com/geerlingguy/ansible-role-postfix) |
| Module | [`reemote.roles.postfix`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/postfix.py) |
| Runner | [`examples/roles/postfix.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/postfix.py) |
| Target | **Ubuntu and RedHat** — hosts in either OS family; upstream's `meta/main.yml` declares Debian and Ubuntu, its README leads with "RedHat/CentOS or Debian/Ubuntu" and its CI matrix is `rockylinux9`/`ubuntu2404`/`debian12`, while Alpine appears nowhere in the role |
| Variables | the entry's `postfix` role mapping → `PostfixVars` |

<!---
| Waves | 2 fresh / 1 converged — identical on both families (the only barrier is the handler checkpoint, so nothing else splits a wave) |
| Outputs | none — the deploy returns `None`, including on the family guard's early return |
| Extra deps | none (`reemote[templates]` is not needed — the two `main.cf` edits are pure text transforms; the role ships no `templates/`) |
| Offline test | [`tests/roles/test_postfix.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_postfix.py) |
| Factory | plain (non-`async`) — the runner calls `postfix(v)`; the role reads no remote state between its tasks, so it issues no `fact`, `act` or `control` barrier at all |

`postfix` installs and configures the Postfix MTA on Ubuntu and RHEL-family
hosts: the one `postfix` package, the two `main.cf` directives the role's
`lineinfile` loop writes (`inet_interfaces` and `inet_protocols`) and the
`0644` mode that same task asserts, the unit started and enabled, and the role's
single `restart postfix` handler.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("postfix", postfix(v))(host)` and a run is one `run_waves`
pass. The Ansible role's whole task list — three tasks, one loop of two items —
and its one handler are that single deploy; its `defaults/main.yml` is
`PostfixVars`.

This is the corpus's **minimal handler role**: five requests, one checkpoint, no
read of remote state anywhere. It is the shape `docs/migrating.md` calls a
three-line play, and the interesting part of porting it is not the operations —
it is what a `lineinfile` loop with a `regexp` actually does to a file, and which
of the five requests Ansible would have flushed a handler for.

## 1. What it is, and where it came from

Status vocabulary: **covered** (a direct operation), **barrier** (a read the
body parks on), **recipe** (a documented shape change), **deviation** (a
deliberate porting choice).

| Ansible task | reemote request | Status |
| --- | --- | --- |
| *(no `vars/<OS>.yml`, no `include_vars`)* | the frozen `FAMILIES` table, keyed by the inventory `family` | deviation (D1, D2) |
| `package: name=postfix state=present` | `apt.packages(packages=("postfix",), sudo=True)` on Ubuntu, `dnf.packages(…)` on RedHat | covered (D2) |
| `lineinfile: dest={{ postfix_config_file }} regexp="^{{ item.name }} =" line="{{ item.name }} = {{ item.value }}" mode=0644` × 2 `with_items` | two `files.transform(path, transform, mode="0644", sudo=True)` requests, each carrying the pure fixpoint for its own `regexp`/`line` pair | recipe (D3) |
| *(the same task's `mode`, on a pass where no line changed)* | a paired `files.file(path, mode="0644", sudo=True)` request, notifying | recipe (D3) |
| `notify: restart postfix` on that task | `checkpoint("configure done")` + `changed_hosts(report, notifying_names(plan))` | barrier |
| `service: name=postfix state={{ postfix_service_state }} enabled={{ postfix_service_enabled }}` | `systemd.service(service="postfix", running=…, enabled=…, sudo=True)` | covered (D5) |
| handler `service: state=restarted` (`listen: restart postfix`) | `restart_handler(notified, "postfix")` → `Restart postfix (handler)` | recipe (D6) |
| molecule `converge.yml`: `set_fact postfix_inet_protocols: ipv4` (`when: os_family == 'RedHat'`) | `{"roles": {"postfix": {"inet_protocols": "ipv4"}}}` on a RedHat inventory entry | deviation (D8) |

No library gap blocks this migration: `files.transform` is the `lineinfile`
shape (read the file's text through the spool family, apply a pure function,
install the result), `files.file` converges the mode, `systemd.service` is
fact-gated on the unit's own state, and both package managers are gated on their
installed-packages read. Nothing between the play's three tasks is a read — no
`register`, no `stat`, no version probe — so the role needs no `fact` and no
`act` barrier, and its single `checkpoint` is the whole in-stream story. What
the port does need is a decision about what `lineinfile` *means*, proven against
the module's own source rather than from memory (D3, D4).

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — the role renders nothing; each `main.cf` edit is an
f-string directive line and an anchored regexp compiled into a closure.

SSH access to each Ubuntu or RedHat host with the key named in its `connection`,
and passwordless sudo (or a `privilege` section in the inventory): every request
carries `sudo=True`, because `/etc/postfix` is root-owned and reemote has no
play-level `become`. The transfers themselves stay unprivileged — they spool
under `/tmp`, and the `cp`/`chmod` that installs `main.cf` is the elevated half.
Nothing is downloaded from a vendor site: the package comes from the distro's own
archives (`apt-get install postfix` / `dnf install -y postfix`), so a host that
can reach its normal repository is enough. On the apt side the Debian package is
interactive by default; reemote's `apt.packages` runs it with
`DEBIAN_FRONTEND=noninteractive` and the `--force-confdef`/`--force-confold`
`Dpkg` options, which is what makes an unattended `postfix` install possible at
all — and why the role must still rewrite `inet_interfaces` afterwards: a
non-interactive debconf install answers "Local only", which writes
`inet_interfaces = loopback-only`, not the `localhost` the role asks for.

## 3. Variables

`PostfixVars` is a frozen pydantic model whose fields carry bare names; the role
name passed to `resolve_vars` binds the entry's `postfix` role mapping.

--->

::: reemote.roles.postfix
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - postfix

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `config_file` | `str` | `/etc/postfix/main.cf` | `postfix_config_file` |
| `service_state` | `"started" \| "stopped" \| "restarted" \| "reloaded"` | `started` | `postfix_service_state` |
| `service_enabled` | `bool` | `true` | `postfix_service_enabled` |
| `inet_interfaces` | `str` | `localhost` | `postfix_inet_interfaces` |
| `inet_protocols` | `str` | `all` | `postfix_inet_protocols` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`, and
`extra="forbid"` plus `resolve_vars`' binding report a key that names no field,
so `inet_interface` (a typoed singular) fails before any host is contacted
rather than silently leaving the default. `service_state` is a `Literal`, because
it selects one of four `systemd.service` verbs and a fifth value has no meaning;
`service_enabled` is a plain `bool`. The two directive fields are **free-form
strings, validated by nothing here**: upstream passes them straight into the
Jinja line, and it is Postfix, not the role, that decides whether
`loopback-only`, `all`, or `192.0.2.10, localhost` is a legal value — so the
port does not invent a validator the play never had. `config_file` stays a
variable rather than a per-family constant (D7): both families ship the same
`main.cf`, and pointing it elsewhere is the documented knob it is upstream.

## 5. Run it

The role is library code; `examples/roles/postfix.py` is the runnable artifact —
a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the
role's variables, builds the deploy from the `postfix` factory and drives it with
`run_waves` — a `dry=True` preview, then the apply — printing the wave tree each
time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import PostfixVars, postfix

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(PostfixVars, "postfix", inventory)
    deploy = postfix(vars_set)                                  # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)  # one wave deep
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/postfix.py
```

The shipped `inventory.json` carries no `postfix` role mapping, so the model
defaults decide the site — upstream's `defaults/main.yml` verbatim: the
`postfix` package, `/etc/postfix/main.cf` at `0644`,
`inet_interfaces = localhost`, `inet_protocols = all`, the unit started and
enabled. The dry pass is one wave deep: the five requests are planned and
printed, and the run parks on `barrier: configure done → unknown until run`,
because the handler decision is a report the preview cannot have yet.

**Run the program twice.** The second run must report no change: the package is
installed, both directives hold their values, the file is `0644`, the unit is
running and enabled — and the checkpoint names nobody, so there is no handler
wave at all. That is the migration's idempotence claim, and the offline suite
asserts it on both families.

> **Shared demo host.** The `ubuntu` demo host also runs the other role
> examples. This role leaves `postfix` running and enabled, listening on port 25
> of `localhost` only (`inet_interfaces = localhost`), and it owns the system's
> mail transport from then on. To undo a real run:
>
> ```bash
> ssh <user>@<ubuntu-host> 'sudo systemctl disable --now postfix'
> ssh <user>@<ubuntu-host> 'sudo apt-get purge --auto-remove -y postfix'
> ```
>
> The RedHat hosts take the same two steps under `dnf`:
>
> ```bash
> ssh <user>@<redhat-host> 'sudo systemctl disable --now postfix'
> ssh <user>@<redhat-host> 'sudo dnf remove -y postfix'
> ```
>
> Neither restores the packaged `main.cf`: the edits survive a purge as conffile
> residue on Debian/Ubuntu, so a host you want pristine needs
> `sudo rm /etc/postfix/main.cf` before the purge. Where Postfix came with the
> image rather than with this role — as it does on the demo host — skip the purge
> and restore the file instead: `sudo cp -a` it aside before the run, put it back,
> and restart the unit.

## 6. What it does

One deploy. The five requests share a wave because no barrier sits between them;
the checkpoint is what makes the second one exist:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `install` (one package request on the family's manager), `configure` (the two `files.transform` edits in the loop's order, then their `files.file` mode companion), `service` (the unit's running/enabled state) — closed by `checkpoint("configure done")` | the play's task order, preserved: package, config, service. The checkpoint **is** the play's end-of-play handler flush — it reads the wave it just closed and names the hosts whose *config* changed |
| 1 | `handler`: `Restart postfix (handler)` — only on the hosts the checkpoint named | `changed_hosts(report, notifying_names(plan))`; an empty set yields no request, the wave holds no records, and the driver never appends it — which is why the rerun is one wave |

Two ordering rules are load-bearing:

* **The install precedes the edits, in the same wave.** `lineinfile` defaulted to
  `create: no`, so a host with no `main.cf` skipped the task; here the package
  request runs first exactly as it does in the play, and by the time the
  transforms read the file it exists (D4). Requests do not close waves, so this
  ordering is the role's own yield order, not a driver artefact.
* **The checkpoint immediately follows the requests it reports on** — the
  barrier-placement rule. Nothing is yielded between the fifth request and the
  `checkpoint`, so the report it returns is exactly the set the handler needs;
  the service task's own change (a start, an enable) is deliberately *not* a
  notification, because upstream gave that task no `notify`.

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` — Alpine, the
family upstream never supported in the role, its vars, or its CI — returns
before its first `yield`, so it emits no requests, no barriers and no report
lines at all.

## 7. Transcript

From `tests/roles/test_postfix.py::test_ubuntu_tree_snapshot`, against the
simulated Ubuntu host seeded as the Debian postinst leaves `main.cf` — an
active `inet_interfaces = loopback-only` the role rewrites, and an
`inet_protocols = all` that already matches. Fresh host, first pass:

```text
(root)
  wave 0
    ubuntu: Ensure postfix is installed. [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install postfix
    ubuntu: Update Postfix configuration (inet_interfaces). [changed: content /etc/postfix/main.cf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-5e9ec2de88d0040a/content
        $ sudo sh -c 'mkdir -p /etc/postfix && cp /tmp/reemote-install-5e9ec2de88d0040a/content /etc/postfix/main.cf && chmod 644 /etc/postfix/main.cf && rm -rf /tmp/reemote-install-5e9ec2de88d0040a'
    ubuntu: Update Postfix configuration (inet_protocols). [no change: content already up to date (/etc/postfix/main.cf)]
    ubuntu: Ensure postfix configuration mode. [no change: file /etc/postfix/main.cf already exists]
    ubuntu: Ensure postfix is started and enabled at boot. [changed: postfix.service not running (None), will start; postfix.service not enabled, will enable]
        $ sudo systemctl start postfix.service
        $ sudo systemctl enable postfix.service
    barrier: configure done → 1 host notified
  wave 1
    ubuntu: Restart postfix (handler) [changed: postfix.service already running; postfix.service will restart]
        $ sudo systemctl restart postfix.service
```

Note the two lines that report no change *inside* a changed run: `transform` is
content-idempotent, so a directive already set writes nothing, and the mode
companion is a no-op while the file is `0644`. Neither notifies. The rerun —
one wave, no handler line anywhere:

```text
(root)
  wave 0
    ubuntu: Ensure postfix is installed. [no change: all packages present]
    ubuntu: Update Postfix configuration (inet_interfaces). [no change: content already up to date (/etc/postfix/main.cf)]
    ubuntu: Update Postfix configuration (inet_protocols). [no change: content already up to date (/etc/postfix/main.cf)]
    ubuntu: Ensure postfix configuration mode. [no change: file /etc/postfix/main.cf already exists]
    ubuntu: Ensure postfix is started and enabled at boot. [no change: postfix.service already running; postfix.service already enabled]
    barrier: configure done → 0 hosts notified
```

The same inventory's Rocky host, first pass — the identical shape, `dnf` for the
package and **both** directives written, because the EL `main.cf` keeps
`inet_interfaces` commented out in its documentation block (the anchored
`regexp` cannot match `#inet_interfaces = …`, so the directive is appended) and
carries `inet_protocols = ipv4` (D8):

```text
(root)
  wave 0
    rocky: Ensure postfix is installed. [changed: 1 package(s) to install]
        $ sudo dnf install -y postfix
    rocky: Update Postfix configuration (inet_interfaces). [changed: content /etc/postfix/main.cf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-5e9ec2de88d0040a/content
        $ sudo sh -c 'mkdir -p /etc/postfix && cp /tmp/reemote-install-5e9ec2de88d0040a/content /etc/postfix/main.cf && chmod 644 /etc/postfix/main.cf && rm -rf /tmp/reemote-install-5e9ec2de88d0040a'
    rocky: Update Postfix configuration (inet_protocols). [changed: content /etc/postfix/main.cf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-5e9ec2de88d0040a/content
        $ sudo sh -c 'mkdir -p /etc/postfix && cp /tmp/reemote-install-5e9ec2de88d0040a/content /etc/postfix/main.cf && chmod 644 /etc/postfix/main.cf && rm -rf /tmp/reemote-install-5e9ec2de88d0040a'
    rocky: Ensure postfix configuration mode. [no change: file /etc/postfix/main.cf already exists]
    rocky: Ensure postfix is started and enabled at boot. [changed: postfix.service not running (None), will start; postfix.service not enabled, will enable]
        $ sudo systemctl start postfix.service
        $ sudo systemctl enable postfix.service
    barrier: configure done → 1 host notified
  wave 1
    rocky: Restart postfix (handler) [changed: postfix.service already running; postfix.service will restart]
        $ sudo systemctl restart postfix.service
```

The RedHat rerun is one wave, five no-change lines, `0 hosts notified` — the
appended `inet_interfaces = localhost` is the fixpoint, so the second pass finds
its own last write already in place.

The third shape worth reading is `test_mode_drift_alone_notifies_and_converges`:
with the content already at the fixpoint and the file at `0600`, no transform
writes, yet `Ensure postfix configuration mode.` reports changed and the handler
runs. That is D3's companion doing the job Ansible's `check_file_attrs` did —
a mode-only difference was a `changed` `lineinfile`, and `changed` notified.

And `test_stopped_state_halts_the_service_and_the_handler_still_runs` documents
what faithfulness costs: with `service_state: stopped`, pass 1 stops nothing that
was running, the config change notifies, and the un-gated handler's `restart`
*starts* postfix again — pass 2 stops it, pass 3 converges. Upstream's handler
has no `when:` either, so the oscillation is the role's, not the port's.

> **Live-run note (2026-11-29).** The demo Ubuntu 24.04 host already shipped
> Postfix 3.8.6 — `active`, `enabled`, `inet_interfaces = all`, mode `0644` — so
> the live pass exercised the config half rather than the install. Pass 1 planned
> the five requests, reported `all packages present`, `already up to date` for
> `inet_protocols` and `already exists` for the mode companion, and changed
> exactly one line: `inet_interfaces = all` became `localhost`, through the same
> spool-and-install command the offline tree prints, `chmod 644` included. The
> checkpoint named the host, wave 1 ran `sudo systemctl restart postfix.service`,
> and the effect was visible on the socket: `ss` went from `0.0.0.0:25`/`[::]:25`
> to `127.0.0.1:25`/`[::1]:25` — the directive doing what Postfix says it does,
> not the role inventing a listener setting. Pass 2 was the converged tree above:
> one wave, five no-change request lines, `0 hosts notified`, no handler wave — and
> its own `dry` preview already reported every line unchanged while still parking
> on `barrier: configure done → unknown until run`. The host was then restored
> from a `cp -a` backup taken before the run: the same `sha256sum` as the original
> file, port 25 listening on all addresses again, `644 root:root`, and the package
> left installed because the image shipped it.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | A host outside `"Ubuntu"`/`"RedHat"` emits **nothing at all**; upstream's declared Debian platform is answered by the `"Ubuntu"` family | the family guard is the body's opening `if`, not a `when=` on each request. reemote's `family` vocabulary has no `Debian` value — Ubuntu is its apt-family name — and upstream has no Alpine support to migrate: no `setup-Alpine.yml`, no Alpine CI image, no apk reference anywhere in the role |
| D2 | `ansible.builtin.package` becomes **one request on the family's own manager** (`apt.packages` / `dnf.packages`), chosen from a frozen table keyed by the inventory `family` | Ansible's generic dispatcher decides at run time, which is why its play needed no branch; reemote reads `host.family` from the inventory, so no `LinuxDistribution` fact barrier is invented. Neither family gets a cache refresh — upstream has no `apt: update_cache` task, and `apt-get install`/`dnf install` fetch what they need |
| D3 | Each `lineinfile` item becomes a **`files.transform` request carrying a pure fixpoint**, named for the directive it edits, plus a paired notifying **`files.file` mode request** | the transform reproduces the module's `present` branch exactly — the LAST line matching `^<directive> =` is replaced (the module overwrites its match index for every hit and breaks early only under `first_match_only`), an earlier match survives, nothing matches means append — but its idempotence is *content-only*: when the text already equals the target it issues no install, so the task's `mode: "0644"` would never converge. The companion is notifying because Ansible's `check_file_attrs` counted a mode-only drift as `changed` and queued the restart on it. Per-item names, not one shared task name, because the request name *is* the notification channel and the tree is more honest per line |
| D4 | `lineinfile`'s default **`create: no`** (a missing `main.cf` was a silent `file not present` no-op) has no analogue: `transform(None)` creates the file with both directives | the install precedes the edits, in the same wave, exactly as in the play, so the file exists before anything reads it. On a host where it somehow does not, this role writes what the play would have written to an empty file rather than skipping the config entirely — the same reliance the PostgreSQL role's `configure` has on `initdb` |
| D5 | `ansible.builtin.service` becomes **`systemd.service`** with its `running`/`enabled` pair | both target families ship systemd and reemote models no SysV fallback. `state: restarted`/`reloaded` map to the operation's stateless `restarted`/`reloaded` verbs, which — like Ansible's service module — always report changed, so a `service_state: restarted` site logs a change on every pass by design |
| D6 | The handler flush is an **in-stream checkpoint**, and the handler has no gate of its own | `checkpoint("configure done")` + `changed_hosts(report, notifying_names(plan))` is the play's end-of-play flush; only the two directive edits and their mode companion are notifying names, since neither the package task nor the service task carries a `notify`. Unlike the ClamAV role, there is no `when: postfix_service_state != 'stopped'` to port — upstream's handler is unconditional, so a `stopped` host whose config changed still restarts (and therefore starts) postfix |
| D7 | `postfix_config_file` stays a **variable**, not a per-family constant | both families ship `/etc/postfix/main.cf`, and overriding it is a documented upstream knob. Contrast the ClamAV role, whose config *paths* are hardcoded per family and non-overridable |
| D8 | Upstream's one family-specific behavior — `postfix_inet_protocols: ipv4` on RedHat — is **not baked in**: the role default is upstream's `all` on both families | that value lives in `molecule/default/converge.yml` as a RedHat `set_fact`, i.e. in the CI playbook, not in the role, and it exists because the test container has no IPv6. A real RedHat site without IPv6 sets `inet_protocols: ipv4` in its own inventory mapping — which is what the offline `IPV4-OVERRIDE` combination is pinned for |

## 9. Scoped out

* **Alpine and any other family.** Upstream supports Debian/Ubuntu and
  RedHat/CentOS only — nothing apk-related, no OpenRC unit name — so an Alpine
  host is dropped by the guard rather than mapped onto the Debian layout (D1).
* **Every other `main.cf` directive.** The role manages exactly two lines, and
  so does this port: `myhostname`, `myorigin`, `relayhost`, `mynetworks`, alias
  maps, SASL and TLS are outside its task list, so nothing here invents them.
  `postconf -i` is never run — the play edited text, and so does `transform`.
* **`main.cf` ownership and the packaging residue.** The task asserted
  `mode: 0644` and nothing else, so `user=`/`group=` stay unmanaged: the file
  keeps the `root:root` ownership the package gave it.
* **Queue and maildir management.** The role starts and enables the unit; it
  never runs `newaliases`, flushes the queue, creates addresses or touches
  `/var/spool/mail`.
* **Check mode.** `ansible_check_mode` has no analogue beyond the one-wave
  `dry` preview, which parks on the checkpoint rather than guessing the
  notification set; a converged rerun is the honest preview (§16.6).
* **IPv6-by-family guessing.** See D8 — the port does not read the host's
  address family to decide `inet_protocols`; the operator sets the variable.

--->
