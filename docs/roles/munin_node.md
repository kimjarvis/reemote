# munin_node — Munin node monitoring role

| | |
| --- | --- |
| Role | [`geerlingguy.munin-node`](https://github.com/geerlingguy/ansible-role-munin-node) |
| Module | [`reemote.roles.munin_node`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/munin_node.py) |
| Runner | [`examples/roles/munin_node.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/munin_node.py) |
| Target | **Ubuntu, RedHat** — hosts in the `"Ubuntu"` and `"RedHat"` OS families |
| Variables | the entry's `munin_node` role mapping → `MuninNodeVars` |

<!---
| Waves | `2` on a changing pass (the whole task list, then the handler), `1` once converged — both families, one checkpoint, no facts |
| Outputs | none — the deploy returns `None`; no other role reads munin-node's results |
| Extra deps | **`reemote[templates]`** (jinja2 renders `munin-node.conf.j2` and `plugin-conf.j2`) |
| Offline test | [`tests/roles/test_munin_node.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_munin_node.py) |
| Factory | plain (non-`async`) — the runner calls `munin_node(v)`; both renders are control-side Python inside the body, not barriers |

`munin_node` installs the `munin-node` package on Ubuntu and RedHat hosts, writes
the two files the role templates — `/etc/munin/munin-node.conf` and
`/etc/munin/plugin-conf.d/zzz-ansible.conf` — installs or downloads the extra
plugins the inventory lists into `/usr/share/munin/plugins/`, links the plugins to
enable into `/etc/munin/plugins/`, and starts and enables the service; a
configuration or plugin change queues the role's one handler,
`restart munin-node`.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("munin_node", munin_node(v))(host)` and a run is one
`run_waves` pass. The Ansible role's whole task list *and* its handler are that
single deploy, and its `defaults/main.yml` is `MuninNodeVars`.

This is the corpus's other **checkpoint-only role** (the `memcached` shape,
design doc §18.13): the only read the play took between tasks was
`include_vars`, which froze to two constant tables, so there is no `fact`, `act`
or `control` barrier left to place. The stream is:

```python
plan = munin_node_plan(hv, host.family)      # the two renders, the plugin paths
yield from install(plan)(host)               # apt or dnf, by family
yield from configure(plan)(host)             # files + links, all one wave
yield from start(plan)(host)                 # systemd.service running+enabled
wave_report = yield checkpoint("configure done")
notified = changed_hosts(wave_report, notifying_names(plan))
yield from handler(notified)(host)           # the restart, or nothing
```

The load-bearing shape claim is that **the loops add requests, not barriers**.
Upstream's three plugin loops were three tasks of one play, each with its own
`when:` over the item's keys; here they are nine-plus request lines in the same
wave as the two config writes, in the same order, and the checkpoint that closes
the wave reads all of them.

## 1. What it is, and where it came from

Status vocabulary: **covered** (a direct operation), **barrier** (a read the
body parks on), **recipe** (a documented shape change), **deviation** (a
deliberate porting choice).

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `include_vars: "{{ ansible_facts.os_family }}.yml"` | frozen `LOG_BY_FAMILY` / `PID_BY_FAMILY` tables keyed by the inventory-declared `host.family`, so the dispatch needs no gather | recipe (D4) |
| `yum: name=munin-node enablerepo=epel` (`when:` RedHat) | `dnf.packages(packages=("munin-node",), enable_repos=("epel",), sudo=True)` under the task's own name | covered (D10) |
| `apt: name=munin-node state=present` (`when:` Debian) | `apt.packages(packages=("munin-node",), sudo=True)` | covered |
| `template: munin-node.conf.j2 dest=/etc/munin/munin-node.conf` `owner/group/mode`, `notify:` | control-side Jinja2 render → `files.install(content=…, dest=CONF_PATH, user="root", group="root", mode="0644")` + a `files.file` metadata companion; both names notify | recipe (D3) |
| `template: plugin-conf.j2 dest=…/plugin-conf.d/zzz-ansible.conf` `notify:` | the same pair against the second destination | recipe (D2/D3) |
| `copy: src={{ item.src }} dest=…{{ item.src\|basename }} mode=0755` `when: item.src is defined` | the controller reads `Path(item.src)` while the plan is built (D5) → `files.install(content=…, mode="0755")` + companion | recipe (D5) |
| `get_url: url={{ item.remote_src }} dest=… mode=0755` `when: item.remote_src is defined` | `files.download(url=…, dest=…, mode="0755", sudo=True)` + companion | covered |
| `file: path=…{{ item.name }} src=…{{ item.plugin\|default(item.name) }} state=link` | `files.link(path=…, target=…, sudo=True)`; the `plugin or name` fallback is resolved in the plan | covered (D6; no mode on a symlink) |
| `service: name=munin-node state=started enabled=yes` | `systemd.service(service="munin-node", running=True, enabled=True)` — its name is deliberately *absent* from the notifying set | covered |
| `handlers/main.yml: restart munin-node` (`service: state=restarted`) | `wave_report = yield checkpoint("configure done")` → `changed_hosts(…, notifying_names(plan))` → `restart_handler(notified, "munin-node")` | barrier |
| loop-item `notify:` on per-item task names | `notifying_names(plan)` enumerates those names from the same frozen plan the requests are built from | recipe |
| the `include_vars` + `when: ansible_facts.os_family == …` dispatch | the body's opening family guard and one `host.family` branch inside `install` | recipe (D1) |

No library gap blocks this migration — the audit filed zero tickets. Every
construct is a shipped operation: `files.install`/`files.download`/`files.file`/
`files.link` carry the write family, `dnf.packages`' `enable_repos` is Ansible's
additive `enablerepo=`, and `systemd.service` covers the two service tasks. The
role ships no Alpine branch — no `vars/Alpine.yml`, no `apk` task, no Alpine
platform in `meta/main.yml` and none in its CI matrix — so an Alpine host is
dropped by the guard rather than mapped onto the apt layout.

## 2. Install

```bash
pip install "reemote[templates]"   # or: uv add "reemote[templates]"
```

`jinja2` is the only extra: `munin-node.conf.j2` needs `{% if %}` and three
`{% for %}` loops, and `plugin-conf.j2` an `items() | list` walk, so neither is a
plain f-string. The import enters only through `reemote.roles._render`, *inside*
the two render functions, so `import reemote.roles` stays clean without the extra
and a missing `jinja2` surfaces at render time rather than at import time.

SSH access to each Ubuntu or RedHat host with the key named in its
`connection`, and passwordless sudo (or a `privilege` section in the inventory):
every request carries `sudo=True`, because reemote has no play-level `become`.
The writes are all spool-and-install, so the transfers themselves never elevate —
the rendered text is copied to a `/tmp/reemote-install-*` directory and the
elevated `sh -c` installs it.

Two things the target must already have: the `munin-node` package must be
**findable** (on RedHat that means the EPEL *release* package is installed —
upstream only scopes `enablerepo=epel` and points at `geerlingguy.repo-epel`, so
compose the shipped [`repo_epel`](repo_epel.md) role first; D10), and for a
`remote_src` plugin the **controller** needs egress to that URL, since
`files.download` fetches on the controller and installs over SSH.

## 3. Variables

`MuninNodeVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `munin_node`
role mapping, and every default below is upstream's `defaults/main.yml` verbatim
(the `munin_node_` prefix dropped — the two path variables renamed, D8).

--->

::: reemote.roles.munin_node
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - munin_node

**Variables:**

### Role variables (`defaults/main.yml`)

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `bind_host` | `str` | `*` — every interface, which only makes sense with an `allowed_ips` grant | `munin_node_bind_host` |
| `bind_port` | `str` | `4949` — an `int` is accepted and stringified, so both spellings render the same `port` line | `munin_node_bind_port` |
| `host_name` | `str` | `""` — empty renders **no** `host_name` line at all | `munin_node_host_name` |
| `allowed_ips` | `tuple[str, …]` | `("^127\\.0\\.0\\.1$", "^::1$")` — one `allow` line each; the only access control munin understands without the `Net::CIDR` perl module | `munin_node_allowed_ips` |
| `allowed_cidrs` | `tuple[str, …]` | `()` — `cidr_allow` lines | `munin_node_allowed_cidrs` |
| `denied_cidrs` | `tuple[str, …]` | `()` — `cidr_deny` lines, which take precedence | `munin_node_denied_cidrs` |
| `plugin_src_path` | `str` | `/usr/share/munin/plugins/` — the trailing slash is part of the value (D8/D9) | `munin_plugin_src_path` |
| `plugin_dest_path` | `str` | `/etc/munin/plugins/` — the directory of enabled plugins | `munin_plugin_dest_path` |
| `plugins` | `tuple[MuninPlugin, …]` | `()` — the plugins to enable by symlink | `munin_node_plugins` |
| `install_plugins` | `tuple[MuninInstallPlugin, …]` | `()` — the plugins to install from a controller file or a URL | `munin_node_install_plugins` |
| `config` | `dict[str, dict[str, Any]]` | `{}` — the `[section]` blocks of `plugin-conf.d/zzz-ansible.conf`; an empty mapping still writes a 0-byte fragment (D11) | `munin_node_config` |
| `log` | `str \| None` | `None` — the family's `vars/<OS>.yml` entry applies: `/var/log/munin/munin-node.log` (Ubuntu), `/var/log/munin-node/munin-node.log` (RedHat) | `munin_node_log` |
| `pid` | `str \| None` | `None` — `/var/run/munin/munin-node.pid` on both families | `munin_node_pid` |

<!---
Precedence is `model defaults < inventory role mapping < overrides`, and
`extra="forbid"` plus `resolve_vars`' binding report a key that names no field, so
a typo (`plugns`) fails before any host is contacted. Sequences are `tuple`,
never `list`: the model is frozen and hashable, and a value that reaches `op()`
must hash.

`log` and `pid` have no `defaults/main.yml` entry at all — upstream read them
from `vars/<OS>.yml`. `None` therefore means "not defined", and the render
substitutes the family's table entry; an explicit key wins over it, exactly as a
play or extra variable won over `include_vars` in Ansible's precedence (D4). The
other validation is typo-catching: `bind_host`, `bind_port`, both plugin paths,
`log` and `pid` must be non-empty strings, and `MuninPlugin.name` /
`MuninPlugin.plugin` / `MuninInstallPlugin.src` / `MuninInstallPlugin.remote_src`
reject `""` rather than treating it as unset (D6).

### 3.1 Plugin mapping fields

`plugins` items are `MuninPlugin` (`extra="forbid"`, frozen) — the symlink to
create.

| Field | Required | Rendered as |
| --- | --- | --- |
| `name` | **yes**, non-empty | the basename under `plugin_dest_path`, and the target basename when `plugin` is unset |
| `plugin` | no (`None`) | the source plugin's basename under `plugin_src_path` — the README's `if_eth0` → `if_` case |

`install_plugins` items are `MuninInstallPlugin` — the file to install. Exactly
the two keys the role's two loop tasks read, and a model validator requires at
least one of them: an item with neither was silently skipped twice upstream, and
here it is a `ValidationError` at `resolve_vars` time.

| Field | Required | Becomes |
| --- | --- | --- |
| `src` | one of the two | a **controller-side** path read while the plan is built (D5); its basename is the installed file's name |
| `remote_src` | one of the two | an `http(s)` URL fetched control-side by `files.download`; its basename is the installed file's name |

An item carrying both keys does both, upstream's behaviour kept verbatim: the
local copy first, then the download, landing two files with different basenames
(D7).

## 5. Run it

The role is library code; `examples/roles/munin_node.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It loads
and validates `inventory.json` from the current working directory, resolves the
role's variables (the defaults overlaid with the entry's `munin_node` role
mapping, then the call-site `overrides`), builds the deploy from the `munin_node`
factory and drives it with `run_waves` — a `dry=True` preview, then the real
apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, scoped, validate_inventory
from reemote.roles import EpelVars, MuninNodeVars, munin_node, repo_epel

MUNIN_NODE_OVERRIDES = {
    "plugins": (
        {"name": "uptime"},
        {"name": "if_eth0", "plugin": "if_"},
    ),
    "config": {"ps_test": {"env.regex": "bash", "env.name": "bash"}},
    "install_plugins": (
        {
            "remote_src": "https://raw.githubusercontent.com/"
            "ohitz/phpfpm-multi-munin-plugin/master/phpfpm-multi"
        },
    ),
    "allowed_ips": (r"^127\.0\.0\.1$", r"^::1$", r"^192\.168\.0\."),
}

def is_redhat(host):                            # static: only host.family
    return host.family == "RedHat"

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(
        MuninNodeVars, "munin_node", inventory, overrides=MUNIN_NODE_OVERRIDES
    )
    epel_vars = resolve_vars(EpelVars, "epel", inventory)          # the prerequisite

    def deploy(host):
        if is_redhat(host):                                       # repo_epel raises elsewhere
            yield from scoped("epel", repo_epel(epel_vars))(host)
        yield from scoped("munin_node", munin_node(vars_set))(host)

    report, _hosts = await run_waves(inventory, deploy, dry=True)       # parks at the checkpoint
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)                 # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/munin_node.py
```

The overrides are the upstream README's own worked example: the two enable cases
(the identity link `uptime`, and `if_eth0` pointing at the packaged `if_`), one
`[ps_test]` plugin-conf section, one plugin downloaded from a URL, and one extra
`allow` regexp for the munin master's address. The runner also composes the EPEL
prerequisite: on a RedHat-family host `scoped("epel", repo_epel(epel_vars))`
runs ahead of the role, so the `enablerepo=epel` package request finds the
repository (D10's compose-first guidance, the `elasticsearch_curator`
example's pattern). The dry pass is *not* empty: the
role's first items are requests, so the preview plans every configure line on
each target host — the package, both config writes with their companions, the
download, the two symlinks, the service — and then parks on
`barrier: configure done → unknown until run`. The handler wave is **absent from
the preview**, because whether it runs is decided by what the wave actually
changed; nothing is applied.

**Run the program twice.** The second run must report no change: the package is
installed, both files are byte-identical with root:root `0644` metadata, the extra
plugin matches the fetched bytes at `0755`, both symlinks exist, and the unit is
running and enabled — so the checkpoint notifies nobody and the handler wave never
appears. That is the migration's idempotence claim, and the offline suite asserts
it on both families.

> **Shared demo host.** munin-node binds TCP `4949` on every interface once
> started, and no other role example uses that port. The example's `allowed_ips`
> grants the demo LAN, which is exactly the configuration you should *not* ship —
> pin `bind_host` and the allow list to your real master. To undo a real run:
>
> ```bash
> ssh <user>@<ubuntu-host> 'sudo systemctl disable --now munin-node'
> ssh <user>@<ubuntu-host> 'sudo apt-get purge --auto-remove -y munin-node'
> ssh <user>@<ubuntu-host> 'sudo rm -rf /etc/munin /var/log/munin /usr/share/munin/plugins/phpfpm-multi'
> ```
>
> The RedHat hosts take the equivalent under `dnf`, with `/var/log/munin-node`
> (the unit ships no conffiles to purge):
>
> ```bash
> ssh <user>@<redhat-host> 'sudo systemctl disable --now munin-node'
> ssh <user>@<redhat-host> 'sudo dnf remove -y munin-node'
> ssh <user>@<redhat-host> 'sudo rm -rf /etc/munin /var/log/munin-node'
> ```

## 6. What it does

One deploy. The checkpoint closes the request wave, and a wave with no records is
not appended — so the stream is **two waves on a fresh host and one once
converged**, the same shape on both families:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `install`: one package request, `apt.packages` on Ubuntu or `dnf.packages(enable_repos=("epel",))` on RedHat → `configure`: `files.install` + `files.file` for each of the two config files, then per `src` item a `files.install` + companion, then per `remote_src` item a `files.download` + companion, then one `files.link` per enabled plugin → `start`: `systemd.service(running=True, enabled=True)` — then `checkpoint("configure done")` | every input is a resolved variable or a frozen per-family constant, so the whole task list is one pure request wave — six entries per host on the default path, ten with every stage of the role live; the checkpoint reads its outcome |
| 1 | `handler`: `restart_handler(notified, "munin-node")` — a request only on the hosts the checkpoint selected | the role's one `notify:` channel; an empty notification set emits no request, the wave holds no records, and the driver never appends it — which is why the rerun is one wave shorter |

Four rules are load-bearing:

* **The checkpoint is the only barrier — and there are no facts at all.** The
  role's between-task read was `include_vars`, whose output depends on the OS
  family, and reemote's inventory *declares* the family, so the dispatch is a
  table lookup (`LOG_BY_FAMILY`/`PID_BY_FAMILY`) and no `LinuxDistribution`
  barrier survives (the memcached/nginx precedent, unlike java). The loop items
  need one either: `files.link` does not probe its target's existence, so a
  plugin's file and its symlink ride the same wave, applied in yield order — the
  file lands first, exactly as the two upstream tasks sequenced them.
* **The checkpoint immediately follows `start` (§4.3).** Nothing is yielded
  between the service request and the `checkpoint`, so the report it returns is
  exactly the set the handler needs; a second checkpoint would close the empty
  handler wave and notify nobody.
* **The notifying set is enumerated from the plan, and it excludes two names.**
  `notifying_names(plan)` returns the two config-write names, their two companion
  names, and — per item — the install/download names, their companions and the
  link names. Upstream put `notify` on both templates and all three loops but on
  **neither** the package task nor the final `service` task, so
  `Ensure munin-node is installed (…)` and `Ensure munin-node is running` are
  deliberately silent: installing the package or starting a stopped unit does not
  queue a restart. Each name is tested individually.
* **The companion pair is a first-pass no-op by design, and it notifies.**
  `files.install`/`files.download` are idempotent on *content* only, so a
  root:root `0644` drift on unchanged content would never converge; the paired
  `files.file` request fixes it and — like Ansible's template/copy/get_url
  modules reporting a change on owner/group/mode drift — notifies the handler too
  (D3). The offline test pins both directions of the drift pair.

A host whose `family` is neither `"Ubuntu"` nor `"RedHat"` returns before its
first `yield`: no requests, no barriers, no report lines — Alpine entries in a
shared inventory are never contacted.

## 7. Transcript

From `tests/roles/test_munin_node.py`, against its three-host inventory — a
simulated Ubuntu host and a simulated RedHat host, both targeted, plus an Alpine
host the role never touches. No between-pass bridge is needed: the simulation's
own mutators maintain every seam the second pass reads. Fresh hosts, first pass —
the default path (no plugins configured), both families in one wave:

```text
(root)
  wave 0
    ubuntu: Ensure munin-node is installed (Debian) [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install munin-node
    web1: Ensure munin-node is installed (RedHat) [changed: 1 package(s) to install]
        $ sudo dnf install -y --enablerepo=epel munin-node
    ubuntu: Copy munin-node configuration [changed: content /etc/munin/munin-node.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-bffb79db5c070c70/content
        $ sudo sh -c 'mkdir -p /etc/munin && cp /tmp/reemote-install-bffb79db5c070c70/content /etc/munin/munin-node.conf && chown root:root /etc/munin/munin-node.conf && chmod 644 /etc/munin/munin-node.conf && rm -rf /tmp/reemote-install-bffb79db5c070c70'
    web1: Copy munin-node configuration [changed: content /etc/munin/munin-node.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-bffb79db5c070c70/content
        $ sudo sh -c 'mkdir -p /etc/munin && cp /tmp/reemote-install-bffb79db5c070c70/content /etc/munin/munin-node.conf && chown root:root /etc/munin/munin-node.conf && chmod 644 /etc/munin/munin-node.conf && rm -rf /tmp/reemote-install-bffb79db5c070c70'
    ubuntu: Set munin-node configuration attributes [no change: file /etc/munin/munin-node.conf already exists]
    web1: Set munin-node configuration attributes [no change: file /etc/munin/munin-node.conf already exists]
    ubuntu: Generate plugin configuration [changed: content /etc/munin/plugin-conf.d/zzz-ansible.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-e8c63a8c210ceabb/content
        $ sudo sh -c 'mkdir -p /etc/munin/plugin-conf.d && cp /tmp/reemote-install-e8c63a8c210ceabb/content /etc/munin/plugin-conf.d/zzz-ansible.conf && chown root:root /etc/munin/plugin-conf.d/zzz-ansible.conf && chmod 644 /etc/munin/plugin-conf.d/zzz-ansible.conf && rm -rf /tmp/reemote-install-e8c63a8c210ceabb'
    web1: Generate plugin configuration [changed: content /etc/munin/plugin-conf.d/zzz-ansible.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-e8c63a8c210ceabb/content
        $ sudo sh -c 'mkdir -p /etc/munin/plugin-conf.d && cp /tmp/reemote-install-e8c63a8c210ceabb/content /etc/munin/plugin-conf.d/zzz-ansible.conf && chown root:root /etc/munin/plugin-conf.d/zzz-ansible.conf && chmod 644 /etc/munin/plugin-conf.d/zzz-ansible.conf && rm -rf /tmp/reemote-install-e8c63a8c210ceabb'
    ubuntu: Set plugin configuration attributes [no change: file /etc/munin/plugin-conf.d/zzz-ansible.conf already exists]
    web1: Set plugin configuration attributes [no change: file /etc/munin/plugin-conf.d/zzz-ansible.conf already exists]
    ubuntu: Ensure munin-node is running [changed: munin-node.service not running (None), will start; munin-node.service not enabled, will enable]
        $ sudo systemctl start munin-node.service
        $ sudo systemctl enable munin-node.service
    web1: Ensure munin-node is running [changed: munin-node.service not running (None), will start; munin-node.service not enabled, will enable]
        $ sudo systemctl start munin-node.service
        $ sudo systemctl enable munin-node.service
    barrier: configure done → 2 hosts notified
    barrier: configure done → 2 hosts notified
  wave 1
    ubuntu: Restart munin-node (handler) [changed: munin-node.service already running; munin-node.service will restart]
        $ sudo systemctl restart munin-node.service
    web1: Restart munin-node (handler) [changed: munin-node.service already running; munin-node.service will restart]
        $ sudo systemctl restart munin-node.service
```

Read the two `configure done → 2 hosts notified` lines as the play's end-of-play
`notify` flush: one record per host, since the barrier is inside each host's
generator. The rerun — still one wave, every request a no-op, **the handler wave
gone**:

```text
(root)
  wave 0
    ubuntu: Ensure munin-node is installed (Debian) [no change: all packages present]
    web1: Ensure munin-node is installed (RedHat) [no change: all packages present]
    ubuntu: Copy munin-node configuration [no change: content already up to date (/etc/munin/munin-node.conf)]
    web1: Copy munin-node configuration [no change: content already up to date (/etc/munin/munin-node.conf)]
    ubuntu: Set munin-node configuration attributes [no change: file /etc/munin/munin-node.conf already exists]
    web1: Set munin-node configuration attributes [no change: file /etc/munin/munin-node.conf already exists]
    ubuntu: Generate plugin configuration [no change: content already up to date (/etc/munin/plugin-conf.d/zzz-ansible.conf)]
    web1: Generate plugin configuration [no change: content already up to date (/etc/munin/plugin-conf.d/zzz-ansible.conf)]
    ubuntu: Set plugin configuration attributes [no change: file /etc/munin/plugin-conf.d/zzz-ansible.conf already exists]
    web1: Set plugin configuration attributes [no change: file /etc/munin/plugin-conf.d/zzz-ansible.conf already exists]
    ubuntu: Ensure munin-node is running [no change: munin-node.service already running; munin-node.service already enabled]
    web1: Ensure munin-node is running [no change: munin-node.service already running; munin-node.service already enabled]
    barrier: configure done → 0 hosts notified
    barrier: configure done → 0 hosts notified
```

With every stage of the role configured — the README's own set, the same four
overrides the example passes — wave 0 grows by four entries per host and keeps
the order the upstream tasks had: the download, then its companion, then the two
`Enable additional plugin …` links, `uptime` before `if_eth0`.

```text
    ubuntu: Install extra remote plugin phpfpm-multi [changed: content /usr/share/munin/plugins/phpfpm-multi is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-bacbe4706dbba46d/content
        $ sudo sh -c 'mkdir -p /usr/share/munin/plugins && cp /tmp/reemote-install-bacbe4706dbba46d/content /usr/share/munin/plugins/phpfpm-multi && chmod 755 /usr/share/munin/plugins/phpfpm-multi && rm -rf /tmp/reemote-install-bacbe4706dbba46d'
    ubuntu: Enable additional plugin uptime [changed: /etc/munin/plugins/uptime missing, will create; parent /etc/munin/plugins missing, will create]
        $ sudo mkdir -p /etc/munin/plugins
        $ sudo ln -s /usr/share/munin/plugins/uptime /etc/munin/plugins/uptime
    ubuntu: Enable additional plugin if_eth0 [changed: /etc/munin/plugins/if_eth0 missing, will create]
        $ sudo ln -s /usr/share/munin/plugins/if_ /etc/munin/plugins/if_eth0
```

Note the two shapes that are *not* there: no `chown` on the plugin install (the
upstream task set only a mode, so the elevated install's root owner applies) and
no mode on either link — `files.link` has no `mode`, as Ansible's `file` module
had none that took effect on a symlink. The rerun of that configuration is one
wave again, with `link /etc/munin/plugins/uptime already exists` and
`content already up to date (/usr/share/munin/plugins/phpfpm-multi)`, and
`0 hosts notified` (pinned as `RICH_FIRST_PASS_TREE`/`RICH_CONVERGED_TREE`).

The dry preview is the same wave with two differences: the barrier prints
`barrier: configure done → unknown until run` — the notification needs a real
apply report — and the metadata companions report their own absence rather than
sitting silent, since on an empty simulation the file they will describe is not
there yet:

```text
    ubuntu: Set munin-node configuration attributes [changed: /etc/munin/munin-node.conf missing, will create; parent /etc/munin missing, will create]
```

Three more shapes are worth reading in the test file.
`test_conf_metadata_drift_converges_and_notifies`: content at the fixpoint but the
file at `0600` — `Copy munin-node configuration` writes nothing, yet
`Set munin-node configuration attributes` reports changed and the restart runs,
D3's companion doing the job Ansible's `template` did. The neighbouring drift
pairs pin the same behaviour for the plugin fragment
(`test_plugin_conf_content_drift_notifies`) and for a symlink that points at the
wrong target (`test_plugin_link_drift_repoints_and_notifies`).
`test_only_the_package_moving_does_not_notify` and
`test_only_the_service_moving_does_not_notify`: a pass where only one of the two
silent names changes emits no handler wave at all, because neither is in
`notifying_names`.

### Live verification

Run for real against the demo Ubuntu host — `ubuntua`, Ubuntu 24.04.5 LTS, the
inventory's only entry, so the RedHat demo hosts were never contacted — twice with
`examples/roles/munin_node.py`, with the README's own plugin set (the
`phpfpm-multi` download and the `uptime`/`if_eth0` links), then torn down.

The pre-state was a machine that had never seen Munin: 1447 installed packages,
`dpkg -l '*munin*'` empty, `munin-node` `inactive / not-found` with no unit file,
no `/etc/munin`, no `/usr/share/munin` and no `/var/log/munin`, nothing listening
on `4949`. `apt-get install -s munin-node` said `0 upgraded, 20 newly installed`,
which is the set the run had to reach.

The first invocation planned the whole request wave, then applied it:

```text
== Wave tree (dry preview, one wave deep) ==
(root)
  wave 0
    ubuntu: Ensure munin-node is installed (Debian) [changed: 1 package(s) to install]
    ubuntu: Copy munin-node configuration [changed: content /etc/munin/munin-node.conf is absent, will install]
    ubuntu: Set munin-node configuration attributes [changed: /etc/munin/munin-node.conf missing, will create; parent /etc/munin missing, will create]
    ubuntu: Generate plugin configuration [changed: content /etc/munin/plugin-conf.d/zzz-ansible.conf is absent, will install]
    ubuntu: Set plugin configuration attributes [changed: /etc/munin/plugin-conf.d/zzz-ansible.conf missing, will create; parent /etc/munin/plugin-conf.d missing, will create]
    ubuntu: Install extra remote plugin phpfpm-multi [changed: content /usr/share/munin/plugins/phpfpm-multi is absent, will install]
    ubuntu: Set extra remote plugin phpfpm-multi attributes [changed: /usr/share/munin/plugins/phpfpm-multi missing, will create; parent /usr/share/munin/plugins missing, will create]
    ubuntu: Enable additional plugin uptime [changed: /etc/munin/plugins/uptime missing, will create; parent /etc/munin/plugins missing, will create]
    ubuntu: Enable additional plugin if_eth0 [changed: /etc/munin/plugins/if_eth0 missing, will create; parent /etc/munin/plugins missing, will create]
    ubuntu: Ensure munin-node is running [changed: munin-node.service not running (inactive), will start; munin-node.service not enabled, will enable]
    barrier: configure done → unknown until run
```

The apply is the same wave plus the handler wave the checkpoint selected — two
waves, exactly the fresh-host shape the simulation pins. Three of the `$` command
lines are quoted below; the two spool installs whose command already appears
verbatim in the simulated transcript are not repeated here.

```text
== Wave tree (apply phase) ==
(root)
  wave 0
    ubuntu: Ensure munin-node is installed (Debian) [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install munin-node
    ubuntu: Copy munin-node configuration [changed: content /etc/munin/munin-node.conf differs, will install]
    ubuntu: Set munin-node configuration attributes [no change: file /etc/munin/munin-node.conf already exists]
    ubuntu: Generate plugin configuration [changed: content /etc/munin/plugin-conf.d/zzz-ansible.conf is absent, will install]
    ubuntu: Set plugin configuration attributes [no change: file /etc/munin/plugin-conf.d/zzz-ansible.conf already exists]
    ubuntu: Install extra remote plugin phpfpm-multi [changed: content /usr/share/munin/plugins/phpfpm-multi is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-bacbe4706dbba46d/content
        $ sudo sh -c 'mkdir -p /usr/share/munin/plugins && cp /tmp/reemote-install-bacbe4706dbba46d/content /usr/share/munin/plugins/phpfpm-multi && chmod 755 /usr/share/munin/plugins/phpfpm-multi && rm -rf /tmp/reemote-install-bacbe4706dbba46d'
    ubuntu: Set extra remote plugin phpfpm-multi attributes [no change: file /usr/share/munin/plugins/phpfpm-multi already exists]
    ubuntu: Enable additional plugin uptime [no change: link /etc/munin/plugins/uptime already exists]
    ubuntu: Enable additional plugin if_eth0 [no change: link /etc/munin/plugins/if_eth0 already exists]
    ubuntu: Ensure munin-node is running [no change: munin-node.service already running; munin-node.service already enabled]
    barrier: configure done → 1 host notified
  wave 1
    ubuntu: Restart munin-node (handler) [changed: munin-node.service already running; munin-node.service will restart]
        $ sudo systemctl restart munin-node.service
```

The second pass, and its preview, reported one wave with all ten entries quiet and
**no handler wave** — the pinned converged shape:

```text
== Wave tree (apply phase) ==
(root)
  wave 0
    ubuntu: Ensure munin-node is installed (Debian) [no change: all packages present]
    ubuntu: Copy munin-node configuration [no change: content already up to date (/etc/munin/munin-node.conf)]
    ubuntu: Set munin-node configuration attributes [no change: file /etc/munin/munin-node.conf already exists]
    ubuntu: Generate plugin configuration [no change: content already up to date (/etc/munin/plugin-conf.d/zzz-ansible.conf)]
    ubuntu: Set plugin configuration attributes [no change: file /etc/munin/plugin-conf.d/zzz-ansible.conf already exists]
    ubuntu: Install extra remote plugin phpfpm-multi [no change: content already up to date (/usr/share/munin/plugins/phpfpm-multi)]
    ubuntu: Set extra remote plugin phpfpm-multi attributes [no change: file /usr/share/munin/plugins/phpfpm-multi already exists]
    ubuntu: Enable additional plugin uptime [no change: link /etc/munin/plugins/uptime already exists]
    ubuntu: Enable additional plugin if_eth0 [no change: link /etc/munin/plugins/if_eth0 already exists]
    ubuntu: Ensure munin-node is running [no change: munin-node.service already running; munin-node.service already enabled]
    barrier: configure done → 0 hosts notified
```

**Three live differences from the simulated first pass, none a defect.** Ubuntu's
`munin-node` package ships `/etc/munin/munin-node.conf` as a conffile, so by the
time the config write ran the target *existed* and `files.install` reported
`differs, will install` instead of `is absent, will install` — the wave order the
role yields (package, then configs) is what makes the difference, and the write is
still content-driven: pass two called it `already up to date`. The same package's
postinst auto-enables a plugin set that already includes `uptime` and a per-interface
`if_eth0`, so both `Enable additional plugin …` links were no-ops rather than
creations; a host whose links point elsewhere is still repointed, which the drift
pair pins. And the postinst started *and* enabled `munin-node.service`, so
`Ensure munin-node is running` reported `no change` where the preview had said
`will start`/`will enable` — the samba postinst delta again. The handler still
fired, because the notification channel is the two config writes, not the service:
had upstream's `notify` hung off the package or service task instead, this run
would have restarted nothing.

The effects were checked on the host, not only in the report: `munin-node.service`
active and enabled, `ss -ltnp` holding `*:4949`, `/etc/munin/munin-node.conf` and
`/etc/munin/plugin-conf.d/zzz-ansible.conf` both `root:root 0644`,
`/usr/share/munin/plugins/phpfpm-multi` 6815 bytes at `0755`, and
`/var/log/munin` owned `munin:adm`. `/var/log/apt/history.log` records exactly the
one command line the role issued.

Teardown reversed it in the same session — stop and disable the unit, purge the four
`munin*` packages and then the 16 remaining auto-installed dependencies by exact
name, and remove the role's paths — and the host verified back to its pre-state:
1447 packages with a name set **identical** to the snapshot taken before the run,
no `munin*` package, `inactive`/`not-found`, `0 unit files listed`, no `4949`
listener, and `/etc/munin`, `/var/log/munin` and `/usr/share/munin` all gone.
`/etc/nginx/nginx.conf`'s digest was unchanged and apache2, nginx, php8.3-fpm,
redis-server and memcached were still active and enabled, and no `/tmp/reemote-*`
spool directory survived either pass.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The `when: ansible_facts.os_family == …` guards become the body's opening family check; a host outside `"Ubuntu"`/`"RedHat"` returns before its first `yield` | the family guard is the body's opening `if`, not a `when:` on every task — such a host emits no requests, no barriers and no `[skipped]` lines. Upstream's task names, the `(Debian)`/`(RedHat)` suffix included, are kept verbatim because a log entry and a notification are keyed by them |
| D2 | The plugin fragment lands at `plugin-conf.d/zzz-ansible.conf`, not the README's `plugin-conf.d/ansible.conf` | the task's `dest:` wins over the documentation, and the `zzz-` prefix is what makes the fragment sort last when munin merges the `plugin-conf.d` files — the role's own override precedence |
| D3 | A `files.file` metadata companion is **added** after every content write, and each companion's name **notifies** | `files.install`/`files.download` are idempotent on content only, so a root:root mode or owner drift would never converge; Ansible's `template`/`copy`/`get_url` enforce owner, group and mode on every run and report `changed` — and so notify — on metadata drift (the java/memcached companion precedent) |
| D4 | `vars/Debian.yml` and `vars/RedHat.yml` become the frozen `LOG_BY_FAMILY`/`PID_BY_FAMILY` tables | the inventory declares the family, so `include_vars` is a table lookup and no `LinuxDistribution` gather survives. Because those files sat *below* play and extra variables in Ansible's precedence, `log` and `pid` are optional fields: `None` means "not defined" and the family entry applies, an explicit key wins |
| D5 | `copy: src=` names a **controller-side path**, not a file under the role's `files/` directory | a library role has no such directory, so the body reads `Path(item.src)` while building the plan (the logstash SSL-pair precedent). A missing file is a `FileNotFoundError` before any host is contacted, not a mid-deploy failure; content is text when it decodes as UTF-8 and raw bytes otherwise — the rule `files.download` applies to a fetched body — so a script plugin converges through its contents and a compiled one through its digest |
| D6 | An empty `plugin` is rejected by the model instead of linking against the plugin directory | `item.plugin \| default(item.name)` fires only when `plugin` is *undefined*, so upstream an explicit `plugin: ""` produced a link to `…/plugins/` itself. `None` means undefined here; `""` is a `ValidationError` |
| D7 | The two loops over `install_plugins` stay two passes | the role ran its `copy` task over every item with a `src` and only then its `get_url` task over every item with a `remote_src`, so a mixed list installs all local plugins before any downloaded one. The order is kept, and an item carrying both keys lands two files |
| D8 | `munin_plugin_src_path`/`munin_plugin_dest_path` become `plugin_src_path`/`plugin_dest_path` | the only pair in the role that dropped `node` from the prefix; inside the `munin_node` role mapping every key is bare anyway, so this is the prefix drop plus consistency, not a new name |
| D9 | Both paths are concatenated, not joined | the defaults carry the trailing slash and a custom value must too, exactly as the task strings had it (`dest={{ munin_plugin_src_path }}{{ item.src \| basename }}`); a caller who drops the slash gets `/usr/share/muninplugins`, faithfully |
| D10 | EPEL is assumed, never installed | upstream only writes `enablerepo=epel` and its README points at `geerlingguy.repo-epel`. `dnf.packages(enable_repos=("epel",))` is the additive `enablerepo=` spelling; a caller that needs the release package composes the shipped [`repo_epel`](repo_epel.md) role first |
| D11 | An empty `config` still writes a 0-byte `zzz-ansible.conf` | the `template` task ran unconditionally and the template renders to nothing for an empty mapping, so the fragment exists and is empty — the file, not its absence, is the managed target |
| D12 | The handler is unconditional on the notified hosts, and the molecule `pre_tasks` are not migrated | `restarted` always reports changed, faithful to `service: state=restarted`. The `apt: update_cache` refresh and the `netcat`/`nc` test packages live in `molecule/default/converge.yml` — test scaffolding, not role behaviour — and `meta/main.yml`'s `dependencies` is empty, so neither produces a request |

## 9. Scoped out

* **Alpine and any other family.** Upstream ships tasks and `vars/` files for
  Debian and RedHat only — no `setup-Alpine.yml`, no `apk` task, zero `alpine`
  references anywhere — so an Alpine host is dropped by the guard rather than
  mapped onto the apt layout (D1).
* **The munin *master*.** The role — and therefore this migration — manages the
  node endpoint only. `allowed_ips` grants a master access to this node; nothing
  installs a master, polls one, or verifies that the grant reaches.
* **Removing plugins.** `plugins` creates symlinks and `install_plugins` writes
  files; neither list is a desired-state assertion, so dropping an entry leaves
  the link or the installed plugin in place — exactly as upstream's
  `file: state=link` did. Deleting is the caller's own `files.file` request with
  `state="absent"`.
* **The template's fixed lines.** `log_level 4`, `background 1`, `setsid 1`,
  `user`/`group root` and the seven `ignore_file` regexps are literal lines of
  `munin-node.conf.j2`; upstream exposed no variable for any of them, so neither
  does this role. A site that needs them changed renders its own text and writes
  it with a `files.install` of its own.
* **`Net::CIDR` and the firewall.** The `cidr_allow`/`cidr_deny` lines are written
  on the assumption that the perl module is installed — munin ignores them
  otherwise, as the template's own comment says — and the role opens no port:
  upstream defers that to `geerlingguy.firewall`, migrated separately as
  [`firewall`](firewall.md).
* **Check mode.** `ansible_check_mode` has no analogue beyond the one-wave `dry`
  preview, which plans every request and parks on the checkpoint rather than
  guessing what the notification would have been.
--->
