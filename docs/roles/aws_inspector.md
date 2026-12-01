# aws_inspector — install and configure the AWS Inspector agent

| | |
| --- | --- |
| Role | [`geerlingguy.aws-inspector`](https://github.com/geerlingguy/ansible-role-aws-inspector) |
| Module | [`reemote.roles.aws_inspector`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/aws_inspector.py) |
| Example | [`examples/roles/aws_inspector.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/aws_inspector.py) |
| Target | **Ubuntu, RedHat** — hosts in either OS family (D1) |
| Variables | the entry's `aws_inspector` role mapping → `AwsInspectorVars` |

<!---
| Waves | 4 fresh / 3 converged (1 under `role_test_mode`) — the installer's wave only opens while the `creates:` gate is still open |
| Outputs | `None` — no composing role in the corpus consumes an output |
| Extra deps | none — the proxy fragment is a plain f-string render, not Jinja2 (D3) |
| Offline test | [`tests/roles/test_aws_inspector.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_aws_inspector.py) |

`aws_inspector` installs the AWS Inspector agent (`awsagent`) on Ubuntu and RHEL
hosts: download the vendor installer, optionally write the
`/etc/init.d/awsagent.env` proxy fragment (the role's only notifying task and the
source of its single handler), run that installer behind its own `creates:` gate,
and manage the unit's running and enabled state. The upstream
`tasks/main.yml` is four tasks and `handlers/main.yml` one service restart — all
five land in **one** per-host generator, and the two reads Ansible took between
tasks (the `creates:` stat and the handler-notification set) are barriers inside
that generator:

```python
yield from install(hv)(host)                        # wave 0: files.download (+ proxy)
wave_report = yield checkpoint("configure done")    # the notify: read
notified = changed_hosts(wave_report, NOTIFYING)
if not hv.role_test_mode:
    installed = yield fact(FileExists, path=INIT_SCRIPT)   # the creates: gate
    if not installed:
        yield act(Shell, command=f"bash {hv.installer_dest}", sudo=True)
    yield from service_task(hv)(host)               # wave 3: systemd.service
yield from handler(notified)(host)                  # same wave, notified hosts only
```

Nothing is gathered into a module-level snapshot first and the deploy is never
split in two: the `FileExists` read happens *after* wave 0 has applied, so the
branch runs on the machine's real state, and the checkpoint hands the body the
same `ApplyReport` type `run()` returns, so `changed_hosts` reads it unchanged.

## 1. What it is, and where it came from

Status vocabulary: **covered** (a direct operation), **barrier** (a fact/act/read
the body needs), **recipe** (a documented shape change), **deviation** (a
deliberate porting choice).

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `get_url: url={{ aws_inspector_url }} dest={{ aws_inspector_installer_dest }}` | `files.download(url=…, dest=…, mode="0644", sudo=True)` — the fetch runs on the **controller** | recipe (D2) |
| `template: src=awsagent.env.j2 dest=/etc/init.d/awsagent.env owner/group=root mode: '0644'`, `when: aws_inspector_proxy_enabled` | `render_agent_env(hv)` → `files.install(content=…, dest=ENV_PATH, user="root", group="root", mode="0644", sudo=True)`, behind a plain `if` | recipe (D3, D5) |
| `notify: restart awsagent` | `wave_report = yield checkpoint("configure done")` → `changed_hosts(wave_report, NOTIFYING)` | barrier (D7) |
| `command: bash "{{ aws_inspector_installer_dest }}"`, `args: creates: /etc/init.d/awsagent`, `when: not aws_inspector_role_test_mode` | `fact(FileExists, path=INIT_SCRIPT)` gating `act(Shell, command=f"bash {hv.installer_dest}", sudo=True)`, with the `Result` fail-checked in the body | barrier (D4, D5) |
| `service: name=awsagent state={{ awsagent_state }} enabled: true`, `when: not aws_inspector_role_test_mode` | `systemd.service(SERVICE, running=…, restarted=…, reloaded=…, enabled=hv.enabled, sudo=True)` | covered (D6) |
| `handlers/main.yml`: `service: name=awsagent state=restarted` | `service_handler(notified, (SERVICE,), action="restarted")`, the body's last sub-deploy | recipe (D7) |
| `meta/main.yml` (Debian/Ubuntu) vs README "RedHat/CentOS or Debian/Ubuntu" vs CI `centos7` + `ubuntu1804` | `TARGET_FAMILIES = ("Ubuntu", "RedHat")` and the body's opening guard | deviation (D1) |
| `defaults/main.yml` value gates (`awsagent_state`, the two `when:` flags) | `AwsInspectorVars` fields — a `Literal` plus field validators, applied in `resolve_vars` | deviation (D8) |

No library gap blocked this migration, so none was filed: `files.download`
already carries `get_url`'s control-side-fetch-plus-content-idempotence and the
spool-and-install write (the `converting-inplace-to-spool-install` family),
`files.install(content=…)` is the template task's landing, `FileExists` is the
shipped `stat` the `creates:` gate needs, and `Shell` through an `act` barrier is
the corpus's standard command form (the `php_xdebug` and `daemonize` precedents).
The default path *and* the opt-in `proxy_enabled` branch are both mapped; what is
left out is named in §9.

## 2. Install

```bash
pip install reemote
```

No extra: the role renders no Jinja2 and reads no YAML — `awsagent.env.j2` is
three `export` lines, so it ports to an f-string (D3), the `php`/`mailhog` case.
SSH access to each target with the key named in its `connection`, and
passwordless sudo (or a `privilege` section in the inventory): every request and
the installer action carry `sudo=True`, because reemote has no play-level
`become`.

Egress matters twice, and asymmetrically (D2). The **controller** needs outbound
HTTPS to `inspector-agent.amazonaws.com`, because `files.download` fetches the
installer there and spools it to the host. The **host** needs no download, but
running the vendor installer registers the agent with AWS Inspector for the
instance's role and region — so outside EC2 that run fails, which is exactly what
upstream means by `aws_inspector_role_test_mode`.

-->

::: reemote.roles.aws_inspector
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - aws_inspector

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `url` | `str` | `https://inspector-agent.amazonaws.com/linux/latest/install` — the vendor's rolling "latest" installer; must be `http(s)` | `aws_inspector_url` |
| `installer_dest` | `str` | `/tmp/aws_inspector_agent_installer` — where the installer lands; must be absolute | `aws_inspector_installer_dest` |
| `state` | `Literal` | `started` — one of `started`, `stopped`, `restarted`, `reloaded` | `awsagent_state` |
| `enabled` | `bool` | `True` — honored, where the upstream task hardcodes `enabled: true` (D6) | `awsagent_enabled` |
| `role_test_mode` | `bool` | `False` — when true, tasks 3 and 4 are skipped (the README's non-EC2 setting) | `aws_inspector_role_test_mode` |
| `proxy_enabled` | `bool` | `False` — the only notifying branch; writes `/etc/init.d/awsagent.env` (D5, D7) | `aws_inspector_proxy_enabled` |
| `https_proxy` | `str` | `127.0.0.1:8080` — first `export` line; must be non-empty | `aws_inspector_https_proxy` |
| `http_proxy` | `str` | `127.0.0.1:8080` — second `export` line | `aws_inspector_http_proxy` |
| `no_proxy` | `str` | `169.254.169.254` — the link-local address, i.e. the instance metadata service | `aws_inspector_no_proxy` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`. The model is
frozen (so it stays hashable through the body) and `extra="forbid"`, so a typo in
the inventory mapping — `proxy_enbled` — raises `RoleVarsError` naming the key
instead of being silently ignored. Every field is a scalar; the role carries no
sequence, so nothing needs the tuple-not-list rule. The validators are the reason
a bad value fails before any host is contacted: `url` must be `http(s)` (that is
what `files.download` accepts), `installer_dest` absolute (a relative one would
run from wherever the shell landed), and each proxy value non-empty (an empty one
renders an invalid `export` line). The unit name, the init-script path and the env
path are module constants (`SERVICE`, `INIT_SCRIPT`, `ENV_PATH`), not knobs — they
are the vendor's own, so a site that needs different ones has a different agent.

## 5. Run it

The role is library code; `examples/roles/aws_inspector.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It loads
and validates `inventory.json` from the current working directory, resolves the
role's variables (the model defaults overlaid with each entry's `aws_inspector`
role mapping), builds the deploy from the `aws_inspector` factory and drives it
with `run_waves` — a `dry=True` one-wave preview, then the real apply — printing
the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import AwsInspectorVars, aws_inspector

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    for entry in inventory:
        entry.setdefault("roles", {}).setdefault("aws_inspector", {}).setdefault(
            "role_test_mode", True
        )
    vars_set = resolve_vars(AwsInspectorVars, "aws_inspector", inventory)
    deploy = aws_inspector(vars_set)
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/aws_inspector.py
```

The nine model defaults are the upstream role's own `defaults/main.yml`. The
example adds one non-EC2-safe inventory default: where an entry omits
`roles.aws_inspector.role_test_mode`, it supplies `True`, upstream's documented
setting for hosts outside EC2. An explicit `False` is preserved and opts that
host into the real vendor installer and service management; that path requires
EC2 instance metadata plus AWS Inspector registration prerequisites for the
account and region. A site that wants the proxy branch sets `proxy_enabled`
(plus its three values) in the inventory's `aws_inspector` mapping, or passes
`overrides={"proxy_enabled": True}`. `main()` maps the role's failure modes (bad
inventory, `ValueError` from a rejected variable *or* from the vendor installer
exiting non-zero, `CommandError`, `HostConnectionError`, `PrivilegeError`,
`OSError`, `TypeError`) to a one-line stderr message and exit 1.

**Run the program twice.** The second run must report no change: the installer
content matches what the control-side fetch returns and the handler queues only
on a proxy-fragment rewrite. Under the default non-EC2 test mode there is no
installer or service wave; with an explicit real-install opt-in, the init
script also exists so the installer act is never emitted, and the unit is
already running and enabled. That is the migration's idempotence claim, and the
offline suite asserts both modes against persistent simulated hosts.

> **Shared demo host.** The `ubuntu` demo host also runs the other role examples.
> This role leaves the installer in `/tmp`, the vendor init script and env
> fragment under `/etc/init.d`, and a registered `awsagent` unit. To undo a real
> run:
>
> ```bash
> ssh <user>@<ubuntu-host> 'sudo rm -f /tmp/aws_inspector_agent_installer /etc/init.d/awsagent.env /etc/init.d/awsagent && sudo systemctl disable awsagent 2>/dev/null; true'
> ```
>
> Upstream's README says to set `aws_inspector_role_test_mode: true` off EC2;
> the example now does that by default without overriding an explicit inventory
> choice. The default demo run is therefore a download/checkpoint/convergence
> preview, not an agent registration.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so the wave count is **host-dependent**, which is the point of the
barrier model:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `install`: `files.download` of the installer, then `files.install` of the proxy fragment **when `proxy_enabled`** — closed by `checkpoint("configure done")` | the checkpoint **is** the `notify: restart awsagent` read: it reports exactly the wave that carried the notifying request, which is why it must sit immediately after `install` |
| 1 | `fact(FileExists, path=/etc/init.d/awsagent)` — skipped entirely under `role_test_mode` | the upstream `creates:` gate, re-read *after* wave 0 applied, so a host that installed the agent on an earlier pass closes the gate |
| 2 | `act(Shell, "bash <installer>", sudo=True)` — **only while the gate is open** | a converged host never reaches this wave; the body fail-checks the `Result` and raises, because an act never raises on a non-zero exit |
| 3 | `service_task`: `systemd.service` for `awsagent`, then `handler` on the notified hosts | no barrier separates the two, so the handler rides the service wave instead of opening a fifth one — Ansible runs handlers at the end of the play, after the last task |

Three ordering rules are load-bearing:

* **The checkpoint follows the notifying stage, not the whole play.** Placed
  after the service wave it would close that wave instead and read the service's
  entries — `Configure proxy if necessary` would no longer be in the report, and
  the handler would silently notify nobody (the two-checkpoints-in-a-row trap).
* **The `FileExists` gate sits after the download.** The installer has to be on
  the disk before `bash` can run it, and the init script is what says whether it
  already ran — so the read closes wave 1 and the act lands in wave 2.
* **`role_test_mode` skips waves 1 and 2 outright, but not the handler.**
  Upstream's `when:` guards cover tasks 3 and 4 only, and its handlers still run
  at the end of the play: under `role_test_mode` the stream is the download, the
  checkpoint, and (if the fragment changed) the restart.

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` returns before its
first `yield`, so it emits no requests, no barriers and no report lines at all.

## 7. Transcript

Pinned from `tests/roles/test_aws_inspector.py`, over the shipped three-host
inventory: the Ubuntu target, a RedHat twin on bare defaults (family parity), and
an Alpine host that appears nowhere. Nothing is installed yet. Fresh hosts, first
pass — download, the checkpoint, the open gate, the installer, the unit:

```text
(root)
  wave 0
    ubuntu: Download AWS Inspector agent installer. [changed: content /tmp/aws_inspector_agent_installer is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-65953a3c4c25c709/content
        $ sudo sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-65953a3c4c25c709/content /tmp/aws_inspector_agent_installer && chmod 644 /tmp/aws_inspector_agent_installer && rm -rf /tmp/reemote-install-65953a3c4c25c709'
    web1: Download AWS Inspector agent installer. [changed: content /tmp/aws_inspector_agent_installer is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-65953a3c4c25c709/content
        $ sudo sh -c 'mkdir -p /tmp && cp /tmp/reemote-install-65953a3c4c25c709/content /tmp/aws_inspector_agent_installer && chmod 644 /tmp/aws_inspector_agent_installer && rm -rf /tmp/reemote-install-65953a3c4c25c709'
    barrier: configure done → 2 hosts notified
    barrier: configure done → 2 hosts notified
  wave 1
    barrier: FileExists → False
    barrier: FileExists → False
  wave 2
    barrier: Ensure AWS Inspector agent is installed. → {'exit_status': 0, 'stdout': '', 'stderr': ''}
    barrier: Ensure AWS Inspector agent is installed. → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 3
    ubuntu: Ensure awsagent service is running. [changed: awsagent.service not running (None), will start; awsagent.service not enabled, will enable]
        $ sudo systemctl start awsagent.service
        $ sudo systemctl enable awsagent.service
    web1: Ensure awsagent service is running. [changed: awsagent.service not running (None), will start; awsagent.service not enabled, will enable]
        $ sudo systemctl start awsagent.service
        $ sudo systemctl enable awsagent.service
```

Each host's barrier lines print separately (the tree renders one record per host),
and the checkpoint's `N hosts notified` is the raw wave outcome — the hosts that
changed *anything* in wave 0 — while the `NOTIFYING` name filter is the body's own
`changed_hosts` read, visible here only through the handler's absence: the default
path never notified, so no `Restart awsagent (handler)` line follows.

The rerun — the download no-ops on content while still re-fetching it (D2), the
gate is closed so **the installer wave disappears entirely**, and the service
reads back unchanged (three waves, no change anywhere):

```text
(root)
  wave 0
    ubuntu: Download AWS Inspector agent installer. [no change: content already up to date (/tmp/aws_inspector_agent_installer)]
    web1: Download AWS Inspector agent installer. [no change: content already up to date (/tmp/aws_inspector_agent_installer)]
    barrier: configure done → 0 hosts notified
    barrier: configure done → 0 hosts notified
  wave 1
    barrier: FileExists → True
    barrier: FileExists → True
  wave 2
    ubuntu: Ensure awsagent service is running. [no change: awsagent.service already running; awsagent.service already enabled]
    web1: Ensure awsagent service is running. [no change: awsagent.service already running; awsagent.service already enabled]
```

With `proxy_enabled` the fragment joins wave 0 (root-owned, mode `0644`,
byte-identical to an Ansible render of `awsagent.env.j2`) and the notification
fires, so the run ends with the handler in the *service* wave — the tree's tail:

```text
    ubuntu: Restart awsagent (handler) [changed: awsagent.service already running; awsagent.service will restart]
        $ sudo systemctl restart awsagent.service
```

The next pass rewrites nothing, `NOTIFYING` matches no change, and that line is
gone. A `dry=True` preview prints wave 0's planned download and then parks on the
checkpoint — the gate, the installer and the unit are `unknown until run`.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | Target families are `("Ubuntu", "RedHat")`, and the guard is the body's opening `if` | upstream's `meta/main.yml` declares only Debian/Ubuntu, but its README opens "RedHat/CentOS or Debian/Ubuntu" and its CI matrix tests `centos7` beside `ubuntu1804`; the installer is one self-detecting vendor script with no per-family task dispatch to freeze, so both families run the identical stream (the tests pin that parity). The project's `family` field has three values, so a Debian host is declared `"Ubuntu"`. An off-family host emits nothing at all — no requests, no barriers, no log lines |
| D2 | `get_url` downloads **control-side** | `files.download` fetches with the controller's HTTP client and spools the body to the host, where Ansible downloads on the target. The controller therefore needs egress to `inspector-agent.amazonaws.com` and the host needs none for this step. The write is pinned to mode `0644` (`get_url` would leave the umask), which is inert here because the script is always run via `bash <path>` as root. The "latest" URL carries no checksum, so every pass re-fetches it to compare content — a converged host fetches and installs nothing |
| D3 | `template: awsagent.env.j2` becomes an f-string render | the file is three `export` lines of pure substitution, so Jinja2 would buy nothing and would make the role need the `reemote[templates]` extra. `test_render_agent_env_is_byte_identical_to_the_template` pins the render against the upstream bytes (three lines, one trailing newline), the `php`/`mailhog` precedent |
| D4 | `command:` + `creates:` becomes a `fact(FileExists)` gate on an `act(Shell)` | reemote has no command *operation*: a command is an action, and inside a role an action is an `act` barrier. A barrier never raises — the `Result` is data — so the body reads `exit_status` and raises `ValueError` itself, which reproduces the unguarded Ansible task's fail-the-play behavior (and its ordering: a failed install never reaches the service wave). The validated absolute `installer_dest` needs no shell quoting |
| D5 | The three `when:` guards become plain `if` statements | an Ansible skip still prints `skipping: [host]` and appears in `changed_when` bookkeeping; here a skipped branch contributes no request and no record at all, which is what the report's shape then asserts (`role_test_mode` collapses the run to a single wave) |
| D6 | `enabled` is honored, not hardcoded | the upstream service task writes `enabled: true` while `defaults/main.yml` ships `awsagent_enabled: true` that no task reads. The role keeps the default (`True`, so the default path is byte-for-byte the upstream behavior) but binds the variable, so an operator who sets it to `false` now gets what the name always promised |
| D7 | The handler is the in-stream checkpoint pattern | `notified = changed_hosts(yield checkpoint("configure done"), NOTIFYING)`, then `service_handler(notified, (SERVICE,), action="restarted")` as the body's last sub-deploy — no two-deploy split, no snapshot dict. `restarted` acts on a *running* unit and starts a stopped one, matching Ansible's `service` module; an empty set yields no request, which is Ansible's unnotified no-op for free |
| D8 | The role's value gates become pydantic validation | `state` is a `Literal`, `url`/`installer_dest`/the proxy values carry field validators, and `extra="forbid"` catches a mistyped key. All of it runs in `resolve_vars`, so a bad value fails with a named error before any host is contacted, instead of mid-play on task 3 |

## 9. Scoped out

* **Alpine.** The question "does upstream support Alpine?" answers itself: no.
  There is no musl/openrc path in the role, no `apk` task, and no `vars/`
  dispatch to port — the agent is a glibc-linked vendor script installed by a
  script that talks to `systemd`. So the guard excludes the family rather than
  mapping it, and the `alpine` inventory entry is a silence witness in the tests.
* **The Debian family proper.** The inventory's `family` field offers
  `RedHat`/`Ubuntu`/`Alpine`; a Debian host is declared `Ubuntu` and gets the
  identical stream (nothing in the role is Ubuntu-specific). No separate selector
  exists to add.
* **AWS-side registration.** Upstream's README notes the account must have AWS
  Inspector enabled for the region; the role never touches the AWS API and neither
  does this migration. That is what `role_test_mode` exists for.
* **Uninstallation.** `state: stopped` stops and (with `enabled: false`) disables
  the unit; there is no upstream task that removes the agent, so the port ships
  none — that would be a new feature, not a migration.
* **Checksum pinning.** `get_url` would accept a `checksum:`; the vendor's URL is
  a rolling "latest" with no published digest, so the role pins nothing and
  compares content instead (D2).

-->
