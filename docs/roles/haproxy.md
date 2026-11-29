# haproxy — HAProxy load-balancer role

| | |
| --- | --- |
| Role | [`geerlingguy.haproxy`](https://github.com/geerlingguy/ansible-role-haproxy) |
| Module | [`reemote.roles.haproxy`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/haproxy.py) |
| Example | [`examples/roles/haproxy.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/haproxy.py) |
| Target | **Ubuntu, RedHat** — hosts in the `"Ubuntu"` and `"RedHat"` OS families |
| Variables | the entry's `haproxy` role mapping → `HaproxyVars` |

<!---
| Waves | **Ubuntu: 4 fresh / 3 converged; RedHat: 3 fresh / 2 converged** — Ubuntu's extra wave is the `/etc/default/haproxy` existence read (D4) |
| Outputs | none — the deploy returns `None` for every host, including on the family guard's early return |
| Extra deps | **`reemote[templates]`** (jinja2 renders `haproxy.cfg.j2`) |
| Offline test | [`tests/roles/test_haproxy.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_haproxy.py) |

`haproxy` installs and configures HAProxy on Ubuntu and RHEL-family hosts: the
one `haproxy` package, the Debian `ENABLED=1` line the play wrote into
`/etc/default/haproxy`, the rendered `/etc/haproxy/haproxy.cfg` — validated by
`haproxy -c` itself before it lands — `0644` on that file, the unit started and
enabled at boot, and the role's single `restart haproxy` handler.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("haproxy", haproxy(v))(host)` and a run is one `run_waves`
pass. The Ansible role's whole task list — six tasks, one of them a `set_fact` —
and its one handler are that single deploy; its `defaults/main.yml` is
`HaproxyVars`.

This is the corpus's **validated-template role**: the config is rendered
control-side from upstream's `templates/haproxy.cfg.j2` — embedded verbatim,
byte-for-byte — and installed behind the role's own `validate:` command, so a
file HAProxy would refuse never reaches `/etc/haproxy`. Two of the play's reads
become barriers *inside* the body, and both depend on the install that precedes
them:

```python
yield from install(profile)(host)                       # wave 0
edit_enabled = yield fact(FileExists, path=DEFAULTS_FILE)   # Ubuntu only (D4)
result = yield act(Shell, command="haproxy -v", name="haproxy -v")
version = parse_haproxy_version(result["stdout"])            # the set_fact (D5)
plan = configure_plan(hv, host.family, version, edit_enabled)
yield from configure(plan)(host)                        # the config wave
notified = changed_hosts(yield checkpoint("configure done"), notifying_names(plan))
yield from handler(plan, notified)(host)                 # the handler wave, or none
```

The version the probe returns is not cosmetic: the template's
`haproxy_version is version('1.4', '<=')` line switches the `defaults` block
between the modern `timeout connect/client/server` spelling and the pre-1.5
`contimeout`/`clitimeout`/`srvtimeout` one, so the render genuinely depends on
state read from the host after the package landed. That is the whole reason this
role cannot be a flat list of requests.

## 1. What it is, and where it came from

Status vocabulary: **covered** (a direct operation), **barrier** (a read the
body parks on), **recipe** (a documented shape change), **deviation** (a
deliberate porting choice).

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `package: name=haproxy state=present` | `apt.packages(packages=("haproxy",), sudo=True)` on Ubuntu, `dnf.packages(…)` on RedHat | covered (D2) |
| `lineinfile: dest=/etc/default/haproxy regexp="^ENABLED.+$" line="ENABLED=1"` `when: ansible_facts.os_family == 'Debian'` | `yield fact(FileExists, path=DEFAULTS_FILE)` (Ubuntu only), then a conditional `files.transform(path, transform=enable_haproxy, sudo=True)` | barrier (D4) |
| `command: haproxy -v` + `register` (`changed_when: false`, `check_mode: false`) | `yield act(Shell, command="haproxy -v", name="haproxy -v")` | barrier (D5) |
| `set_fact: haproxy_version: '{{ … \| regex_replace("^HA-?Proxy version (…).*$", "\1") }}'` | `parse_haproxy_version(result["stdout"])`, the same regex and the same first line | recipe (D5) |
| the template's `haproxy_version is version('1.4', '<=')` | `version_compare` registered as the environment's `version` test | deviation (D5) |
| `template: src={{ haproxy_template }} dest=/etc/haproxy/haproxy.cfg mode=0644 validate="haproxy -f %s -c -q"` | control-side Jinja2 render → `files.install(content=…, dest=…, mode="0644", validate="haproxy -f {spool} -c -q", sudo=True)` | covered (D6) |
| *(the same task's `mode: 0644`, on a pass where the content already matched)* | a paired `files.file(path, mode="0644", sudo=True)` request, notifying | recipe (D7) |
| `notify: restart haproxy` on that task | `checkpoint("configure done")` + `changed_hosts(report, notifying_names(plan))` | barrier (D9) |
| `service: name=haproxy state=started enabled=yes` | `systemd.service(service="haproxy", running=True, enabled=True, sudo=True)` | covered (D8) |
| handler `service: name=haproxy state=restarted` (`listen: restart haproxy`) | `restart_handler(notified, "haproxy")` → `Restart haproxy (handler)` | recipe (D9) |
| the template's `ansible_facts.os_family == 'Debian'` `errorfile` block | `FamilyProfile.os_family`, fed into the render context as `ansible_facts` | deviation (D3) |
| molecule `converge.yml`: `apt: update_cache=yes cache_valid_time=600` pre-task | *(not migrated — a CI playbook task, not a role task; see D2)* | deviation |

No library gap blocks this migration: `files.install` already carries the
`template` task's `validate:` hook (spool, check elevated, then install),
`files.transform` is the `lineinfile` shape, `FileExists` is the `stat`, and the
`act` barrier runs `haproxy -v` with its exit status as data. The role ships no
`vars/` directory and no `include_vars`, so there is no OS dispatch to
reproduce — one package name, one config path and one unit name on both
families. What the port does have to decide, and prove against the module
sources, is what `lineinfile`'s default `create: no` did on a host whose
haproxy package no longer ships `/etc/default/haproxy` (D4) and what Ansible's
`version` test considers `1.4.24 vs 1.4` (D5).

## 2. Install

```bash
pip install "reemote[templates]"     # or: uv add "reemote[templates]"
```

`jinja2` is the only extra. The base library imports neither `jinja2` nor
`pyyaml` — they enter through `reemote/roles/_render.py`, and `haproxy` imports
that module *inside* `_template_environment`, so `import reemote.roles` stays
clean without the extra and a missing `jinja2` surfaces at render time rather
than at import time.

SSH access to each Ubuntu or RedHat host with the key named in its `connection`,
and passwordless sudo (or a `privilege` section in the inventory): every request
carries `sudo=True`, because `/etc/haproxy` is root-owned and reemote has no
play-level `become`. The transfers themselves stay unprivileged — content is
spooled under `/tmp`, and it is the spooled file that `haproxy -f … -c -q`
validates and that the elevated `cp`/`chmod` installs. The `haproxy -v` probe
runs on the host too, unprivileged, exactly as upstream runs it: an action
barrier, not a controller-side call. Nothing is downloaded from a vendor site —
the package comes from the distro's own archives, and reemote's `apt.packages`
supplies the `DEBIAN_FRONTEND=noninteractive` plus
`--force-confdef`/`--force-confold` options that make an unattended `haproxy`
install possible.

## 3. Variables

`HaproxyVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `haproxy`
role mapping, and every default below is upstream's `defaults/main.yml` verbatim.

--->

::: reemote.roles.haproxy
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - haproxy

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `socket` | `str` | `/var/lib/haproxy/stats` — `""` drops the `stats socket` line | `haproxy_socket` |
| `chroot` | `str` | `/var/lib/haproxy` — `""` drops the `chroot` line | `haproxy_chroot` |
| `user` | `str` | `haproxy` | `haproxy_user` |
| `group` | `str` | `haproxy` | `haproxy_group` |
| `frontend_name` | `str` | `hafrontend` | `haproxy_frontend_name` |
| `frontend_bind_address` | `str` | `*` | `haproxy_frontend_bind_address` |
| `frontend_port` | `int` | `80` | `haproxy_frontend_port` |
| `frontend_mode` | `str` | `http` | `haproxy_frontend_mode` |
| `backend_name` | `str` | `habackend` | `haproxy_backend_name` |
| `backend_mode` | `str` | `http` | `haproxy_backend_mode` |
| `backend_balance_method` | `str` | `roundrobin` | `haproxy_backend_balance_method` |
| `backend_httpchk` | `str` | `HEAD / HTTP/1.1\r\nHost:localhost` — literal backslashes; `""` drops the `option httpchk` line | `haproxy_backend_httpchk` |
| `backend_servers` | `tuple[BackendServer, …]` | `()` | `haproxy_backend_servers` |
| `global_vars` | `tuple[str, …]` | `()` | `haproxy_global_vars` |
| `connect_timeout` | `int` | `5000` | `haproxy_connect_timeout` |
| `client_timeout` | `int` | `50000` | `haproxy_client_timeout` |
| `server_timeout` | `int` | `50000` | `haproxy_server_timeout` |
| `template` | `str` | `haproxy.cfg.j2` (bundled) — any other value is a controller-side path | `haproxy_template` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`, and
`extra="forbid"` plus `resolve_vars`' binding report a key that names no field,
so `frontend_port` (a typo) fails before any host is contacted rather than
silently leaving `80` in place. Sequences are `tuple`, never `list`: the model is
frozen and hashable, and a value that reaches `op()` must hash.

Three of these are **sentinels, not strings**: upstream's template gates
`{% if haproxy_socket != '' %}`, `{% if haproxy_chroot != '' %}` and
`{% if haproxy_backend_httpchk != '' %}`, so the empty string switches a whole
`global`/`backend` line off — it is not a value that reaches HAProxy. The
molecule playbook uses exactly that (`haproxy_socket: ''`, `haproxy_chroot: ''`,
`haproxy_user: root`, `haproxy_group: root`) to run the role inside a container,
and an inventory can do the same here. `backend_httpchk` keeps upstream's
literal backslashes: its YAML default is *single*-quoted, so `\r\n` reaches
HAProxy as two two-character escapes for its own parser to expand, never as a
real line break — and a current HAProxy refuses them (2.8.30 on Ubuntu 24.04
does; see the live-run note in §7), which is why `examples/roles/haproxy.py`
overrides the field rather than the role dropping the default.

`template` follows the role's own convention, the way the nginx and apache roles
do: `haproxy.cfg.j2` is the text embedded in the module, and **any other value
is a controller-side path**, read by `render_config` at build time. That read is
ordinary Python inside the body, not a `control` barrier, so a custom template
costs no extra wave — and because the render environment's loader holds the
bundled text under its own name, a custom template can
`{% include "haproxy.cfg.j2" %}` it and add to it.

Timeouts are `int` because upstream's are, and the template interpolates them
bare: `5000` renders as `timeout connect 5000`, which HAProxy reads as
milliseconds. A site wanting `5s` sets the field to the string it wants
rendered — the field is validated, not converted.

### 3.1 Backend server mapping fields

`backend_servers` items are `BackendServer` (`extra="forbid"`, frozen), dumped
back to dicts for the render context so the template's `backend.name` lookup
behaves as it did under Ansible's `with_items`.

| Field | Required | Rendered as |
| --- | --- | --- |
| `name` | **yes**, non-empty | the `server` line's name and its `cookie` value |
| `address` | **yes**, non-empty | the `host:port` the front-end balances toward |

Anything else in a mapping is rejected rather than ignored — upstream's list
items carry exactly these two keys, so a third (`port: 8080`) is a typo, not a
knob.

## 5. Run it

The role is library code; `examples/roles/haproxy.py` is the runnable artifact —
a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the
role's variables (the defaults overlaid with the entry's `haproxy` role mapping,
then the call-site `overrides`), builds the deploy from the `haproxy` factory and
drives it with `run_waves` — a `dry=True` one-wave preview, then the real apply —
printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import HaproxyVars, haproxy

HAPROXY_OVERRIDES = {
    "frontend_port": 8080,
    "backend_servers": ({"name": "app1", "address": "127.0.0.1:3000"},),
}

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(HaproxyVars, "haproxy", inventory, overrides=HAPROXY_OVERRIDES)
    deploy = haproxy(vars_set)                                      # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # one wave deep
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/haproxy.py
```

The shipped `inventory.json` carries no `haproxy` role mapping, so the
overrides decide three things. `frontend_port: 8080` moves the front-end off the
port the demo hosts already serve HTTP on, one `backend_servers` entry gives the
`habackend` a `server` line — upstream's default list is empty, and while
`haproxy -c` accepts a server-less backend with a warning, a config with nowhere
to balance is not a useful demo — and `backend_httpchk: HEAD / HTTP/1.1` is the
same check spelled the way a current HAProxy accepts (§3). Everything else stays
at upstream's defaults: `hafrontend`/`habackend` in `http` mode, `roundrobin`,
the `/var/lib/haproxy` chroot and stats socket, and the bundled template.

The `dry=True` pass is one wave deep, and where it stops is **family-dependent**:
an Ubuntu host plans the install, gathers facts over SSH, and parks on
`barrier: FileExists → unknown until run`, while a RedHat host — which never
reads `/etc/default/haproxy` — parks one step later on
`barrier: haproxy -v → unknown until run`. Neither preview fakes the config wave
it cannot yet build (§16.6). The Alpine entry of the shipped inventory appears in
no wave at all: the family guard is the body's opening `if`.

**Run the program twice.** The second run must report no change and queue no
handler: the package is installed, the `ENABLED` line is there (Ubuntu), the
rendered `haproxy.cfg` is byte-identical and `0644`, and the unit is running and
enabled. That is the migration's idempotence claim, and the offline suite asserts
it on both families.

`main()` maps the role's failure modes (bad inventory, `ValueError` from a
rejected variable, a failed `haproxy -v` probe or an unreadable banner,
`CommandError` — including the config validator's refusal —,
`HostConnectionError`, `PrivilegeError`, `OSError`, `TypeError`) to a one-line
stderr message and exit 1.

> **Shared demo host.** The `ubuntu` demo host runs the other role examples too,
> and it serves HTTP on `80` (nginx) *and* on `8080` (apache2) already — which is
> why the override above uses `8080` and why a live run stops apache2 first,
> then puts it back. After a real run HAProxy is `active` and `enabled`, owning
> `:8080`, with `/etc/haproxy/haproxy.cfg` replaced by the rendered file (a
> purge does not restore the packaged one) and `/var/lib/haproxy/stats` as its
> socket. To undo a real run:
>
> ```bash
> ssh <user>@<ubuntu-host> 'sudo systemctl disable --now haproxy'
> ssh <user>@<ubuntu-host> 'sudo apt-get purge --auto-remove -y haproxy'
> ssh <user>@<ubuntu-host> 'sudo rm -rf /etc/haproxy'
> ```
>
> The RedHat hosts take the equivalent under `dnf`:
>
> ```bash
> ssh <user>@<redhat-host> 'sudo systemctl disable --now haproxy'
> ssh <user>@<redhat-host> 'sudo dnf remove -y haproxy'
> ```

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so the wave count is **host-dependent**, one wave lower on RedHat and
one lower again once a host has converged:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `install`: one package request on the family's manager (`apt.packages` / `dnf.packages`) — closed, **on Ubuntu only**, by `fact(FileExists, path="/etc/default/haproxy")` | the read belongs *after* the install: the package is what owns that file, and a modern Ubuntu haproxy no longer ships it (D4). RedHat emits no such read, so its probe barrier closes wave 0 |
| 1 (Ubuntu) / 0 (RedHat) | `act(Shell, command="haproxy -v")` | the `register`ed probe, run after the install because it reads the binary the install landed (D5). Its `Result` is data; the body turns a non-zero exit back into the failure Ansible reported |
| then | `configure`: on Ubuntu the gated `ENABLED=1` `files.transform`, then the rendered `files.install` behind `haproxy -c`, its `files.file` mode companion, and `systemd.service(running=True, enabled=True)`; on RedHat the same three without the transform — closed by `checkpoint("configure done")` | the play's task order, preserved: defaults, config, service. The checkpoint **is** the play's end-of-play `notify` flush — it reads the wave it just closed and names the hosts whose *config* changed |
| last | `handler`: `Restart haproxy (handler)` — only on the hosts the checkpoint named | `changed_hosts(report, notifying_names(plan))`; an empty set yields no request, the wave holds no records, and the driver never appends it — which is why the rerun is one wave shorter |

Three ordering rules are load-bearing:

* **Both reads sit after the install, and the render after both.** Requests in
  one wave are not executed before the wave's barrier — so the probe could not
  see a binary installed in the same wave, and `configure_plan` needs the version
  and the `ENABLED` gate in hand before it renders. That is why this role is
  three barriers deep rather than one.
* **The checkpoint immediately follows `configure`.** Nothing is yielded between
  the service request and the `checkpoint`, so the report it returns is exactly
  the set the handler needs. A barrier placed *inside* `configure` would split
  the wave and silently drop the earlier notifications.
* **Only the config and its mode companion notify.** `notifying_names` is
  `(CONFIG_NAME, MODE_NAME)`: the install, the `ENABLED=1` edit and the service
  task carry no `notify` upstream, so a host whose only change is the Debian
  `ENABLED` line converges *without* a restart wave. That is a test, not an
  assumption.

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` — Alpine, the
family upstream never supported in the role, its defaults, or its CI — returns
before its first `yield`, so it emits no requests, no barriers and no report
lines at all.

## 7. Transcript

From `tests/roles/test_haproxy.py::test_ubuntu_tree_snapshot`, against the
simulated Ubuntu host seeded the way the packaged config leaves it (an existing
`/etc/haproxy/haproxy.cfg` and a `/etc/default/haproxy` whose `ENABLED` line is
still commented out), with `haproxy -v` answering `2.9.5`. Fresh host, first
pass:

```text
(root)
  wave 0
    ubuntu: Ensure HAProxy is installed. [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install haproxy
    barrier: FileExists → True
  wave 1
    barrier: haproxy -v → {'exit_status': 0, 'stdout': 'HA-Proxy version 2.9.5-1ubuntu3 2024/01/01\nCopyright 2000-2024 HAProxy Technologies, Inc.\n', 'stderr': ''}
  wave 2
    ubuntu: Ensure HAProxy is enabled (so init script will start it on Debian). [changed: content /etc/default/haproxy differs, will install]
        $ scp <files install> -> /tmp/reemote-install-712c6896b8209f08/content
        $ sudo sh -c 'mkdir -p /etc/default && cp /tmp/reemote-install-712c6896b8209f08/content /etc/default/haproxy && chmod 644 /etc/default/haproxy && rm -rf /tmp/reemote-install-712c6896b8209f08'
    ubuntu: Copy HAProxy configuration in place. [changed: content /etc/haproxy/haproxy.cfg differs, will install]
        $ scp <files install> -> /tmp/reemote-install-128476fe6cceb9c9/content
        $ sudo haproxy -f /tmp/reemote-install-128476fe6cceb9c9/content -c -q
        $ sudo sh -c 'mkdir -p /etc/haproxy && cp /tmp/reemote-install-128476fe6cceb9c9/content /etc/haproxy/haproxy.cfg && chmod 644 /etc/haproxy/haproxy.cfg && rm -rf /tmp/reemote-install-128476fe6cceb9c9'
    ubuntu: Ensure HAProxy configuration mode. [no change: file /etc/haproxy/haproxy.cfg already exists]
    ubuntu: Ensure HAProxy is started and enabled on boot. [changed: haproxy.service not running (None), will start; haproxy.service not enabled, will enable]
        $ sudo systemctl start haproxy.service
        $ sudo systemctl enable haproxy.service
    barrier: configure done → 1 host notified
  wave 3
    ubuntu: Restart haproxy (handler) [changed: haproxy.service already running; haproxy.service will restart]
        $ sudo systemctl restart haproxy.service

```

Read the two barrier lines as the role's two reads of host state: the
`FileExists` answer is what lets the `ENABLED=1` transform be emitted at all
(D4), and the probe's stdout is what the config was rendered against (D5). Note
the validator line inside the config request — `sudo haproxy -f
/tmp/reemote-install-…/content -c -q` runs **before** the `cp`, so a file
HAProxy refuses aborts the install with `CommandError` and leaves
`/etc/haproxy/haproxy.cfg` untouched; and note that the mode companion reports
`no change` in a changed run, because the file is already `0644`. The rerun —
three waves, no handler line anywhere:

```text
(root)
  wave 0
    ubuntu: Ensure HAProxy is installed. [no change: all packages present]
    barrier: FileExists → True
  wave 1
    barrier: haproxy -v → {'exit_status': 0, 'stdout': 'HA-Proxy version 2.9.5-1ubuntu3 2024/01/01\nCopyright 2000-2024 HAProxy Technologies, Inc.\n', 'stderr': ''}
  wave 2
    ubuntu: Ensure HAProxy is enabled (so init script will start it on Debian). [no change: content already up to date (/etc/default/haproxy)]
    ubuntu: Copy HAProxy configuration in place. [no change: content already up to date (/etc/haproxy/haproxy.cfg)]
    ubuntu: Ensure HAProxy configuration mode. [no change: file /etc/haproxy/haproxy.cfg already exists]
    ubuntu: Ensure HAProxy is started and enabled on boot. [no change: haproxy.service already running; haproxy.service already enabled]
    barrier: configure done → 0 hosts notified

```

The same inventory's Rocky host, first pass — the identical shape, `dnf` for the
package, no `ENABLED=1` request at all, and one wave fewer:

```text
(root)
  wave 0
    rocky: Ensure HAProxy is installed. [changed: 1 package(s) to install]
        $ sudo dnf install -y haproxy
    barrier: haproxy -v → {'exit_status': 0, 'stdout': 'HA-Proxy version 2.9.5-1ubuntu3 2024/01/01\nCopyright 2000-2024 HAProxy Technologies, Inc.\n', 'stderr': ''}
  wave 1
    rocky: Copy HAProxy configuration in place. [changed: content /etc/haproxy/haproxy.cfg differs, will install]
        $ scp <files install> -> /tmp/reemote-install-128476fe6cceb9c9/content
        $ sudo haproxy -f /tmp/reemote-install-128476fe6cceb9c9/content -c -q
        $ sudo sh -c 'mkdir -p /etc/haproxy && cp /tmp/reemote-install-128476fe6cceb9c9/content /etc/haproxy/haproxy.cfg && chmod 644 /etc/haproxy/haproxy.cfg && rm -rf /tmp/reemote-install-128476fe6cceb9c9'
    rocky: Ensure HAProxy configuration mode. [no change: file /etc/haproxy/haproxy.cfg already exists]
    rocky: Ensure HAProxy is started and enabled on boot. [changed: haproxy.service not running (None), will start; haproxy.service not enabled, will enable]
        $ sudo systemctl start haproxy.service
        $ sudo systemctl enable haproxy.service
    barrier: configure done → 1 host notified
  wave 2
    rocky: Restart haproxy (handler) [changed: haproxy.service already running; haproxy.service will restart]
        $ sudo systemctl restart haproxy.service

```

The RedHat rerun is two waves, every request a no-op, `0 hosts notified`:

```text
(root)
  wave 0
    rocky: Ensure HAProxy is installed. [no change: all packages present]
    barrier: haproxy -v → {'exit_status': 0, 'stdout': 'HA-Proxy version 2.9.5-1ubuntu3 2024/01/01\nCopyright 2000-2024 HAProxy Technologies, Inc.\n', 'stderr': ''}
  wave 1
    rocky: Copy HAProxy configuration in place. [no change: content already up to date (/etc/haproxy/haproxy.cfg)]
    rocky: Ensure HAProxy configuration mode. [no change: file /etc/haproxy/haproxy.cfg already exists]
    rocky: Ensure HAProxy is started and enabled on boot. [no change: haproxy.service already running; haproxy.service already enabled]
    barrier: configure done → 0 hosts notified

```

Two more shapes are worth reading in the test file.
`test_mode_drift_alone_notifies_and_converges`: with the content already at the
fixpoint and the file at `0600`, the install writes nothing, yet
`Ensure HAProxy configuration mode.` reports changed and the handler runs —
D7's companion doing the job Ansible's `check_file_attrs` did.
`test_failed_validation_preserves_the_running_config`: `files.install`'s validator
exiting non-zero surfaces as a `CommandError` naming the `haproxy -c` command,
and the target file keeps its previous content — the running config survives a
config the binary refuses.

> **Live-run note (2026-11-29).** The demo Ubuntu 24.04 host had no HAProxy at
> all — no package, no `/etc/haproxy`, no unit, no `haproxy` user — and apache2
> owned `:8080`, so the run stopped it and put it back afterwards. The first
> attempt, with upstream's own `backend_httpchk` default, is the most instructive
> output this role has produced: the package installed, `FileExists` answered
> `True` (the 24.04 package still ships `/etc/default/haproxy`), the transform
> appended `ENABLED=1` to a file whose only `ENABLED` text had been commented
> out — and then the role's *own* validator refused the rendered config:
> `sudo haproxy -f /tmp/reemote-install-…/content -c -q` exited 1 with
> `'option httpchk' : hiding headers or body at the end of the version string is
> unsupported. Use 'http-check send' directive instead.` `CommandError` ended the
> run and `/etc/haproxy/haproxy.cfg` stayed the packaged file. Ansible's
> `template` task carries the same `validate:` line, so the play fails the same
> way on the same host: that is upstream's single-quoted `\r\n` meeting HAProxy
> 2.8.30, not a porting artefact — and the abort is D6 working exactly as
> intended. With the example's override, pass 1 ran the four-wave tree above:
> the probe banner
> `HAProxy version 2.8.30-0ubuntu0.24.04.2 2026-10-27` parsed to `2.8.30`
> and rendered the modern `timeout connect` block, the `ENABLED` transform
> reported `no change` — the fixpoint, on a file the first run had edited — the
> config landed through the same spool commands the pin prints (933 bytes at
> `0644`, `root:root`), and `Ensure HAProxy is started and enabled on boot.` said
> `already running; already enabled`, because the Debian postinst both starts
> and enables the unit. The checkpoint still named the host — the *config* had
> changed — so wave 3 ran `sudo systemctl restart haproxy.service`, after which
> `haproxy` held `0.0.0.0:8080` and answered `503` for the dead backend, the
> documented scope note in action: the check is written into the config, never
> probed by the role. Pass 2 was the converged tree — three waves, every request
> `no change`, `0 hosts notified`, no handler line — and its own dry preview
> parked on `barrier: FileExists → unknown until run`. Restore was the pair in §5
> plus `rm -rf /etc/haproxy /var/lib/haproxy`: the package, its directory, its
> conffile and its user were gone, the `/tmp` spool was cleaned by the install
> itself, and apache2 came back on `8080` with nginx untouched on `80`, both
> `active` and `enabled`.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | A host outside `"Ubuntu"`/`"RedHat"` emits **nothing at all**; upstream's `Debian` gate is answered by the `"Ubuntu"` family | the family guard is the body's opening `if`, not a `when=` on each request. reemote's `family` vocabulary has no `Debian` value — Ubuntu is its apt-family name, so the same branch covers a Debian host. Alpine is dropped because upstream never supported it: no apk reference, no OpenRC task, no `vars/Alpine.yml`, and the CI matrix is `rockylinux9`/`ubuntu2404` |
| D2 | `ansible.builtin.package` becomes **one request on the family's own manager** (`apt.packages` / `dnf.packages`), chosen from a frozen table keyed by the inventory `family`, with **no cache refresh** | Ansible's generic dispatcher decides at run time, which is why its play needed no branch; reemote reads `host.family` from the inventory, so no `LinuxDistribution` fact barrier is invented. Upstream has no `apt: update_cache` task — the one in `molecule/default/converge.yml` is a CI pre-task, not part of the role, so a site needing a refresh runs `apt.update` in its own program |
| D3 | The template's `ansible_facts.os_family == 'Debian'` lookup is answered from `FamilyProfile.os_family` rather than by rewriting the gate | `os_family` is Ansible's spelling (`Debian`/`RedHat`), carried in the frozen table so the embedded template stays byte-identical to upstream's file — sha `22776b03…`, pinned by a test. That `{% if %}` is not decoration: Debian/Ubuntu ship `/etc/haproxy/errors/*.http`, RHEL does not, so the seven `errorfile` lines would make a validated config point at files that do not exist |
| D4 | The Debian `lineinfile` task is **gated by a `FileExists` barrier** instead of running unconditionally | `lineinfile` defaults to `create: no`, so on a host with no `/etc/default/haproxy` — which is what recent Debian and Ubuntu haproxy packages ship — the task was a silent no-op. An unconditional `files.transform` would *create* that file, so the existence question is asked in the stream and the edit is emitted only when the file is there. That one read is why Ubuntu carries an extra wave on both passes |
| D5 | `command: haproxy -v` + `register` + `set_fact` becomes an **`act` barrier whose `Result` the body interprets**, and the template's `version` test gets a port | a barrier never raises on a non-zero exit — the `Result` is data — so the body re-raises what Ansible reported: `ValueError` for a non-zero exit, and `ValueError` for a first line the role's own `^HA-?Proxy version (\d+(\.\d+)*)` regex cannot read. `version_compare` reproduces `LooseVersion` for these inputs, including the case that surprises people: `1.4.24` is **greater** than `1.4`, so a 1.4.x series binary still takes the modern `timeout connect` branch — pinned by a parity test, because an implementation that compared `("1","4","24")` as a string would not |
| D6 | The `template` task becomes a **control-side Jinja2 render** handed to `files.install` with `validate="haproxy -f {spool} -c -q"` | the exact form of upstream's `validate: haproxy -f %s -c -q`: the spooled file is checked elevated and a non-zero exit aborts before the target is touched. The environment comes from `reemote.roles._render.jinja2_environment` — Ansible's whitespace defaults, `trim_blocks` included, `StrictUndefined` — plus the `version` test, which is what makes the output byte-identical to an Ansible render. Rendering is why this role needs `reemote[templates]` |
| D7 | A paired `files.file(mode="0644")` request accompanies the install | `files.install` is content-idempotent — a mode-only drift does not re-install — while Ansible's `check_file_attrs` counted one as `changed` and queued the handler. The companion converges the `0644` the task asserts and notifies for the same reason |
| D8 | `service: name=haproxy state=started enabled=yes` becomes **`systemd.service(running=True, enabled=True)`** | both families ship systemd and reemote models no SysV fallback. Upstream has no `haproxy_service_state` variable, so this role has no `service_state` field either — the task was unconditional, and it stays so |
| D9 | The handler's `notify` flush is an **in-stream checkpoint**, and the handler has no gate of its own | `checkpoint("configure done")` + `changed_hosts(report, notifying_names(plan))` is the play's end-of-play flush. Only the config install and its mode companion are notifying names — the install, the `ENABLED=1` edit and the service task have no `notify` upstream. `handlers/main.yml` is a bare `service: state=restarted`, so `restart_handler` emits exactly that, and `restarted` always reports changed, faithful to Ansible |

## 9. Scoped out

* **Alpine and any other family.** Upstream supports Ubuntu/Debian and
  RedHat/CentOS only — nothing apk-related, no OpenRC unit name — so an Alpine
  host is dropped by the guard rather than mapped onto the Debian layout (D1).
* **The `ENABLED=1` file's existence.** The role edits
  `/etc/default/haproxy` when the package ships it and says nothing when it does
  not; this port is faithful to that, including the systemd-era reality that the
  line no longer controls anything on a modern Ubuntu (D4). It does not create
  the file, and it does not touch `/etc/sysconfig/haproxy`, which upstream never
  reads.
* **`/var/lib/haproxy`, the chroot and the socket.** The template *references*
  them; the role never creates the directory, the socket or the chroot, and the
  `haproxy` user and group come from the package. A site that needs them managed
  adds `files.directory` and `users.*` requests of its own.
* **Frontend/backend objects beyond the template's vocabulary.** No `use_backend`
  rules, ACLs, `listen` sections, multiple frontends, SSL termination or
  `stick-table`: upstream's template is one frontend, one backend and a `server`
  line per list item, and this role renders exactly that file. Extra lines go in
  through `global_vars` (the `global` block) or a custom `template`.
* **Syslog.** The rendered `global` block logs to `/dev/log`; nothing here
  installs or configures rsyslog, so whether those lines land in a file is the
  host's business, as it was upstream's.
* **Backend health.** `option httpchk` and `check` are written into the config,
  but the role never probes them. The example's backend points at a port that may
  well be closed — HAProxy reports the server `DOWN`, the config still validates,
  and the role still converges.
* **File ownership.** The task asserted `mode: 0644` and nothing else, so
  `user=`/`group=` stay unmanaged: both files keep the `root:root` ownership the
  package gave them.
* **Check mode.** `ansible_check_mode` has no analogue beyond the one-wave
  `dry` preview, which parks on the family's first barrier rather than guessing
  the render it cannot yet build (§16.6).

--->
