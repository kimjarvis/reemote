# zabbix_agent — Zabbix agent role

Installs and configures the Zabbix monitoring agent.

Adapted from Ansible role: [`dj-wasabi/ansible-zabbix-agent`](https://github.com/dj-wasabi/ansible-zabbix-agent)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | 5 on a fresh host, 4 once converged — **the same counts on both families**, because RedHat's gated metadata clean substitutes for Ubuntu's `FindFiles` wave (D15) |
| Outputs | none — the deploy returns `None` on every path |
| Extra deps | **`reemote[templates]`** (jinja2 renders `zabbix_agentd.conf`) |
| Offline test | [`tests/roles/test_zabbix_agent.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_zabbix_agent.py) |
| Factory | **`async def`** — the corpus's second; the runner must `await zabbix_agent(v)` |

`zabbix_agent` installs and configures the Zabbix 4.x agent on Ubuntu and RedHat
hosts: the vendor apt keyring and repository lines (with the old-source purge) on
the Debian side, the two `/etc/yum.repos.d` vendor files and the metadata clean
they authorize on the RedHat side, then the agent packages, the optional apt pin,
the SELinux permissive gate — plus the `zabbix_run_sudo` boolean on RedHat — the
rendered `/etc/zabbix/zabbix_agentd.conf`, the TLS-PSK file when asked for, the
include directory, the service's enabled/running state, and the role's single
`restart zabbix-agent` handler.

It is the corpus's second **async factory** (after `datadog`): the signing-key
download is one inventory-wide constant URL, so it happens in the factory — once,
and even under `dry` — and the reads the Ansible play took between its task
files live as barriers inside the one per-host generator:

```python
key_text = await files.fetch_url(REPO_KEY_URL)      # the factory, control-side

if host.family == "RedHat":
    info = yield fact(LinuxDistribution)            # wave 0 — the EL major, the name
    yield from repositories(plan, hv)(host)         # wave 1 — the two dnf.repo writes
    repo_report = yield checkpoint("repository setup done")
    refresh = host.name in changed_hosts(repo_report, yum_repo_names())
    yield from redhat_install(plan, hv, refresh)(host)   # the clean only if a file moved
else:
    codename = hv.distribution_release or (yield fact(LsbRelease))["codename"]
    found = yield fact(FindFiles, SOURCES_DIR, fname=SOURCES_PATTERN)   # the purge read, gated on src_reinstall
    yield from install(plan, hv, stream)(host)
result = yield act(Shell, command=GETENFORCE_PROBE, sudo=True)      # exit status is data
if plan.family == "RedHat" and hv.selinux_allow_run_sudo and enforcing:
    yield op(selinux.boolean, bool_name=RUN_SUDO_BOOLEAN, value="on", persistent=True, …)
yield from configure(hv, conf, selinux_active)(host)
notified = changed_hosts(yield checkpoint("configure done"), NOTIFYING_NAMES)
yield from service_handler(notified, (SERVICE_NAME,), action="restarted")(host)
```

Both families share the probe, the configure wave and the handler; each reads the
distribution fact its own task file needed, and the guard is a two-family test — an
Alpine entry returns before the first `yield`, exactly as it did when the role was
Ubuntu-only.

## 1. What it is, and where it came from

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `include_vars: vars/<OS>.yml`, the `zabbix_agent_os_family` dispatch | the frozen `vars/Debian.yml` / `vars/RedHat.yml` constants (byte-identical for the service and conf names), one two-family guard | deviation (D1) |
| `apt_key: url=... state=present` | factory `files.fetch_url` → `apt.key(src=stream, keyid=…)` | deviation (D3) |
| `find: repo_zabbix_com_zabbix*.list` + `file: state=absent` loop | `yield fact(FindFiles, …)` → one `files.file(present=False)` per stale path, both reads and writes gated on `repo` *and* `src_reinstall` | barrier (D8) |
| `apt_repository: deb …/ubuntu focal main` (and `deb-src`, `update_cache: yes`) | `apt.repo(src=…, update_cache=True)` ×2 | covered (D2) |
| `copy: content=… dest=/etc/apt/preferences.d/…` (apt priority) | `files.directory` + `files.install(content=…)` | covered |
| `apt: name={{ zabbix_agent_packages }}` + `environment:` proxy | `apt.packages(…, env=…)` via `op`'s meta-parameters | covered (D5) |
| `service: enabled=yes use=service` (the Debian-stage enable) | `systemd.service(enabled=True, running=None)` | covered |
| `include_tasks: tasks/RedHat.yml` | `repositories()` + `redhat_install()`, chosen from the same `plan.family` | covered (D1) |
| the five `set_fact` majors (Amazon NA/2018/2, Fedora, XCP-ng) | pure `redhat_major()` over the read name and major, with `distribution_major_version` as the override | covered (D20) |
| `yum_repository:` looped over `zabbix_repo_yum` (eight keys, `priority: 1`, `register:`) | two `dnf.repo(src=…)` writes named with the loop item; six keys written, `priority` dropped | deviation (D14, D18) |
| `shell: yum clean all`, `when: yum_repo_installed.changed` | `checkpoint("repository setup done")` → `changed_hosts` → `dnf.clean(what="all")` | barrier (D15) |
| `package:` ×3 (`zabbix_agent_package`/`_sender_`/`_get_`) + `environment:` | one `dnf.packages` over the trio (`epel_packages`' two names when `repo: epel`), `env=` from D5 | covered (D17) |
| `package: policycoreutils-python`, `when: selinux and major in [6,7]` | a gated `dnf.packages` on the **effective** major | covered (D20) |
| `package: python3-policycoreutils on RHEL8`, `when: … == "8"` | a second gated `dnf.packages` on the **raw fact** major | covered (D20) |
| `package: selinux-policy-targeted`, `when: zabbix_selinux` | a third `dnf.packages`, on the user variable alone | covered (D9) |
| `service: enabled=yes` (the RedHat-stage enable) | the same `systemd.service(enabled=True, running=None)`, under the role's own task name | covered |
| `stat` + `command: getenforce` + `set_fact` chain | `yield act(Shell, "test -x … && getenforce")` | barrier (D6) |
| `seboolean: name=zabbix_run_sudo`, `when: ansible_selinux.status == "enabled"` | the same probe's verdict → `selinux.boolean(bool_name=…, persistent=True)` | deviation (D16) |
| `selinux_permissive: name=zabbix_agent_t` | `selinux.permissive_domain(domain=…)` | covered (D9) |
| `copy: zabbix_agent_tlspskfile` (+ its directory task, which does not notify) | `files.directory` + `files.install(mode="0400")` | covered |
| `template: zabbix_agentd.conf.j2` | control-side Jinja2 render → `files.install(content=…)` | recipe (D13) |
| `file: state=directory` (the include dir) | `files.directory(mode="0750")` | covered |
| `service: state=started enabled=yes` (final) | `systemd.service(running=True, enabled=True)` | covered |
| `handlers/main.yml: restart zabbix-agent` + the tasks' `notify` | `checkpoint("configure done")` → `changed_hosts` → `service_handler` | deviation (D7) |
| the Linux.yml IP `set_fact` chain (`listeninterface`, `listenip`) | `listenip` verbatim; `listeninterface` raises | deviation (D10) |
| `userparameters` copy + scripts-tree lookup | raises — no library operation (issue [#67](https://github.com/kimjarvis/reemote/issues/67)) | GAP (D11) |
| the Docker, TLS-PSK-auto, iptables, firewalld and Zabbix API branches | raise when their knob is set; the API operations now ship in `reemote.zabbix` (issue [#72](https://github.com/kimjarvis/reemote/issues/72)), only the role's own branch wiring is scoped out | GAP (D11) |

One **new** gap came out of this migration and was filed rather than worked
around: the Zabbix API branch (`zabbix_api_create_hosts`/`hostgroup`, the whole
`zabbix_host` module surface) had no reemote operations — issue
[#72](https://github.com/kimjarvis/reemote/issues/72), since resolved by the
`reemote.zabbix` namespace; the role's own API-branch wiring stays scoped out
(D11). The branch is default-off, so it never blocked the Ubuntu default path.

Widening to `tasks/RedHat.yml` surfaced **no new gap either**: every task in that
file maps to a shipped operation. The one key the looped `yum_repository` task
carries that `dnf.repo` cannot write — `priority: 1` — is already
[issue #84](https://github.com/kimjarvis/reemote/issues/84), the varnish precedent;
the role uses the supported six keys rather than hand-building the `.repo` text to
smuggle a seventh, so nothing blocks the migration and no workaround lives in the
module (D14).

## 2. Install

```bash
pip install "reemote[templates]"    # or: uv add "reemote[templates]"
```

`jinja2` is the only extra. The template renders through
`reemote/roles/_render.py`, imported *inside* the render function, so
`import reemote.roles` stays clean without the extra.

The **control** machine needs egress to `repo.zabbix.com` (the signing-key
download happens in the factory, before any host is contacted, and its gate is
inventory-wide — a RedHat-only inventory downloads the apt keyring text too,
because `VarsSet` exposes no family view: D19); each target needs egress to the
same host for its own manager, `apt` or `dnf`. SSH access with passwordless sudo
(or a `privilege` section): every request carries `sudo=True`, because reemote has
no play-level `become`. A RedHat host that asks for the SELinux tasks needs
`semanage` and `setsebool`, which is what the three SELinux package tasks install
before the two SELinux operations run — on EL8 and older. Past that the dispatch has
no branch at all (D20), so a current Enterprise Linux host reads
`semanage permissive -l` with whatever the image happens to ship — CentOS Stream 9
carries the binary, AlmaLinux 10.3 does not; `examples/roles/zabbix_agent.py` installs
`policycoreutils-python-utils` itself for that reason (§5).

## 3. Variables

`ZabbixAgentVars` is a frozen pydantic model (`extra="forbid"`) whose fields
carry bare names; the role name passed to `resolve_vars` binds the entry's
`zabbix_agent` role mapping, so `zabbix_agent_server` in an existing inventory
sets `server` — no key gymnastics.

--->

::: reemote.roles.zabbix_agent
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - zabbix_agent

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `version` | `str` | `4.4` | `zabbix_version` / `zabbix_agent_version` |
| `repo` | `str` | `zabbix` | `zabbix_repo` |
| `distribution_release` | `str \| None` | `null` → the `LsbRelease` read — **Ubuntu only**, the RedHat URL needs no codename | `zabbix_agent_distribution_release` |
| `distribution_major_version` | `str \| None` | `null` → the `LinuxDistribution` read's major, after the role's own `set_fact` overrides — **RedHat only** (D20) | `zabbix_agent_distribution_major_version` |
| `src_reinstall` | `bool` | `true` — **Ubuntu only** (the purge sweep's gate, D8) | `zabbix_agent_src_reinstall` |
| `packages` | `tuple[str, …]` | `("zabbix-agent", "zabbix-sender", "zabbix-get")` | `zabbix_agent_packages` |
| `package_state` | `Literal["present","latest","absent"]` | `present` | `zabbix_agent_package_state` |
| `install_recommends` | `bool` | `false` — **Ubuntu only**, `apt`'s `--no-install-recommends` | `zabbix_apt_install_recommends` |
| `apt_priority` | `int \| None` | `null` — **Ubuntu only** (the preferences file) | `zabbix_agent_apt_priority` |
| `http_proxy` / `https_proxy` | `str \| None` | `null` | `zabbix_http_proxy` / `zabbix_https_proxy` |
| `selinux` | `bool` | `false` | `zabbix_selinux` |
| `selinux_allow_run_sudo` | `bool` | `false` — **RedHat only**, inert on Debian as upstream's is (D16) | `selinux_allow_zabbix_run_sudo` |
| `pidfile` | `str` | `/var/run/zabbix/zabbix_agentd.pid` | `zabbix_agent_pidfile` |
| `logfile` | `str` | `/var/log/zabbix/zabbix_agentd.log` | `zabbix_agent_logfile` |
| `logfilesize` | `int` | `100` | `zabbix_agent_logfilesize` |
| `debuglevel` | `int` | `3` | `zabbix_agent_debuglevel` |
| `sourceip` | `str \| None` | `null` | `zabbix_agent_sourceip` |
| `enableremotecommands` | `int` | `0` | `zabbix_agent_enableremotecommands` |
| `logremotecommands` | `int` | `0` | `zabbix_agent_logremotecommands` |
| `server` | `str` | `""` | `zabbix_agent_server` |
| `serveractive` | `str` | `""` | `zabbix_agent_serveractive` |
| `listenport` | `int` | `10050` | `zabbix_agent_listenport` |
| `listenip` | `str \| None` | `null` | `zabbix_agent_listenip` |
| `listeninterface` | `str \| None` | `null` — **raises if set** (D10) | `zabbix_agent_listeninterface` |
| `startagents` | `int` | `3` | `zabbix_agent_startagents` |
| `hostname` | `str \| None` | `null` → the host's inventory name | `zabbix_agent_hostname` |
| `hostnameitem` | `str \| None` | `null` | `zabbix_agent_hostnameitem` |
| `hostmetadata` | `str \| None` | `null` | `zabbix_agent_hostmetadata` |
| `hostmetadataitem` | `str \| None` | `null` | `zabbix_agent_hostmetadataitem` |
| `refreshactivechecks` | `int` | `120` | `zabbix_agent_refreshactivechecks` |
| `buffersend` | `int` | `5` | `zabbix_agent_buffersend` |
| `buffersize` | `int` | `100` | `zabbix_agent_buffersize` |
| `maxlinespersecond` | `int` | `100` | `zabbix_agent_maxlinespersecond` |
| `zabbix_alias` | `str \| None` | `null` | `zabbix_agent_zabbix_alias` |
| `timeout` | `int` | `3` | `zabbix_agent_timeout` |
| `allowroot` | `int` | `0` | `zabbix_agent_allowroot` |
| `runas_user` | `str \| None` | `null` | `zabbix_agent_runas_user` |
| `include` | `str` | `/etc/zabbix/zabbix_agentd.d` | `zabbix_agent_include` |
| `unsafeuserparameters` | `int` | `0` | `zabbix_agent_unsafeuserparameters` |
| `loadmodulepath` | `str` | `${libdir}/modules` | `zabbix_agent_loadmodulepath` |
| `loadmodule` | `str \| None` | `null` | `zabbix_agent_loadmodule` |
| `tlsconnect` / `tlsaccept` | `str \| None` | `null` | `zabbix_agent_tlsconnect` / `…tlsaccept` |
| `tlscafile` / `tlscrlfile` | `str \| None` | `null` | `zabbix_agent_tlscafile` / `…tlscrlfile` |
| `tlsservercertissuer` / `tlsservercertsubject` | `str \| None` | `null` | `zabbix_agent_tlsservercert…` |
| `tlscertfile` / `tlskeyfile` | `str \| None` | `null` | `zabbix_agent_tlscertfile` / `…tlskeyfile` |
| `tlspskidentity` | `str \| None` | `null` | `zabbix_agent_tlspskidentity` |
| `tlspskfile` | `str \| None` | `null` | `zabbix_agent_tlspskfile` |
| `tlspsk_secret` | `str \| None` | `null` | `zabbix_agent_tlspsk_secret` |
| `tlspsk_auto` | `bool` | `false` — **raises if true** (D11) | `zabbix_agent_tlspsk_auto` |
| `userparameters` | `tuple[Any, …]` | `()` — **raises if non-empty** (D11) | `zabbix_agent_userparameters` |
| `docker` | `bool` | `false` — **raises if true** (D11) | `zabbix_agent_docker` |
| `firewall_enable` / `firewalld_enable` | `bool` | `false` — **raise if true** (D11) | `zabbix_agent_firewall…_enable` |
| `api_create_hostgroup` / `api_create_hosts` | `bool` | `false` — **raise if true** (D11, #72) | `zabbix_api_create_…` |
| `force_apt_get`, `jmx_listenport`, `install_pip_packages`, `become_on_localhost`, `version_patch` | — | carried, **inert** | same names |

<!---
Precedence is `model defaults < inventory role mapping < overrides`. Sequences
are `tuple`, never `list`: the model is frozen and hashable, and a value that
reaches `op()` must hash. The role's *empty-string* defaults become `""` only
for the two keys the template renders unconditionally (`server`,
`serveractive`); everything else the template gates on `is defined and` is
`None`. The inert knobs are carried rather than dropped so an existing
inventory still binds — `force_apt_get` is already reemote's truth, and the
other four were only read by branches that are out of scope.

Two RedHat inputs are deliberately **absent** as fields. `zabbix_repo_yum` — the
list of repository dicts the `yum_repository` task loops over — is frozen as
`REDHAT_REPOSITORIES` (D18): a free-form list of mappings is not something a typed
role var can validate faithfully, and the migration writes exactly the two files
the role ships. `zabbix_agent_package`, `zabbix_sender_package` and
`zabbix_get_package` fold into the single `packages` field (D17), which is also
what `zabbix_agent_packages` sets on the Debian side. Neither name binds: like the
API-only variables below, an inventory key for either is rejected by
`resolve_vars`' typo rule rather than silently ignored.

The API-only variables (`zabbix_url`, `zabbix_api_user`, `zabbix_host_groups`,
`zabbix_macros`, …) are **not** fields at all: the typo rule rejects them at
`resolve_vars` time, before any host is contacted — the operations exist in
`reemote.zabbix` (#72), but nothing inside this role consumes them yet (D11).

## 5. Run it

The role is library code; `examples/roles/zabbix_agent.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json`, resolves the role's variables (overlaid
with the `repo: "other"`/`version: "7.0"` pair the demo hosts need), **awaits**
the async factory, and drives the deploy with `run_waves` — a `dry=True`
one-wave preview, then the real apply. The repository/prerequisite requests
lead the deploy, ahead of the composed role stage — one `apt.repo` per Ubuntu suite the
inventory's lanes name, so how many there are depends on the roster:

```python
from reemote import (gather_fact, op, resolve_vars, run_waves, scoped,
                     server, validate_inventory)
from reemote.modules import apt, dnf, files
from reemote.roles import ZabbixAgentVars, zabbix_agent

# (family, release) -> the Ubuntu suite the deb line names; None on RedHat, whose
# baseurl leaves $releasever for dnf. Measured on repo.zabbix.com, December 2026.
ZABBIX_LANES = {("Ubuntu", "jammy"): "jammy", ("Ubuntu", "noble"): "noble",
                ("Ubuntu", "resolute"): "resolute",
                ("RedHat", "9"): None, ("RedHat", "10"): None}

ZABBIX_OVERRIDES = {"version": "7.0", "repo": "other",
                    "server": "192.168.1.10", "serveractive": "192.168.1.10"}

def zabbix_apt_line(suite):
    return f"deb http://repo.zabbix.com/zabbix/7.0/ubuntu {suite} main"

def is_ubuntu(host):                             # static: only host.family
    return host.family == "Ubuntu"

def is_redhat(host):
    return host.family == "RedHat"

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    # select_zabbix_lanes: one server.LinuxDistribution read per Ubuntu/RedHat
    # host, keyed into ZABBIX_LANES (codename on apt, major on dnf), returning
    # (armed, lanes, skipped). `inventory` — and so the undo pass — is armed from
    # the gate's output, so a host with no proven archive is contacted by neither.
    inventory, lanes, skipped = await select_zabbix_lanes(inventory)
    if not inventory:
        return                                   # nothing proven: nothing contacted
    # ZABBIX_UBUNTU_SUITES is derived from the table, so the two cannot drift; a
    # suite only gets a request when some armed host actually runs it.
    lane_requests = tuple(
        (suite, frozenset(n for n, _label, s in lanes if s == suite))
        for suite in ZABBIX_UBUNTU_SUITES if any(s == suite for _n, _l, s in lanes))
    vars_set = resolve_vars(ZabbixAgentVars, "zabbix_agent", inventory,
                            overrides=ZABBIX_OVERRIDES)
    key_text = await files.fetch_url("http://repo.zabbix.com/zabbix-official-repo.key")
    deploy_role = await zabbix_agent(vars_set)   # async factory: fetches the key

    def deploy(host):
        yield op(apt.key, name="Install the Zabbix repository key",
                 src=io.BytesIO(key_text.encode("utf-8")),
                 dest="/etc/apt/trusted.gpg.d/zabbix-official-repo.gpg",
                 keyid="A14FE591", sudo=True, when=is_ubuntu)
        for suite, names in lane_requests:
            yield op(apt.repo, name=f"Add the Zabbix Ubuntu repository ({suite})",
                     src=zabbix_apt_line(suite),
                     filename="repo_zabbix_com_zabbix_7_0_ubuntu", update_cache=True,
                     sudo=True, when=hosts_in_lane(names))  # host.name in names
        yield op(dnf.packages,                # the role's SELinux stage reads semanage
                 name="Install the SELinux policy tooling the role's read needs",
                 packages=("policycoreutils-python-utils",), sudo=True, when=is_redhat)
        yield op(dnf.repo, name="Add the Zabbix RHEL repository", src="zabbix",
                 description="Zabbix Official Repository - $basearch",
                 baseurl="http://repo.zabbix.com/zabbix/7.0/rhel/$releasever/$basearch/",
                 gpgcheck=False, sudo=True, when=is_redhat)
        yield op(dnf.packages, name="Install the Zabbix agent packages from the vendor repository",
                 packages=("zabbix-agent", "zabbix-sender", "zabbix-get"),
                 repos=("zabbix",), sudo=True, when=is_redhat)
        yield from scoped("zabbix_agent", deploy_role)(host)

    report, _hosts = await run_waves(inventory, deploy, dry=True)
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)
    print(report.tree())
```

The last of them is not decoration, and EPEL's own Zabbix is the reason on
either major — in two different shapes. On EPEL 9 `zabbix-agent` is a Zabbix 6.0
(`1:6.0.48-1.el9`) whose epoch outranks the vendor's un-epochled `7.0.32`, so the
role's own unscoped request resolves the agent to EPEL — which requires EPEL's
`zabbix` package, still the owner of `/usr/bin/zabbix_get` and
`/usr/bin/zabbix_sender`, and the transaction fails its test with `file
/usr/bin/zabbix_sender conflicts between attempted installs`. On EPEL 10 there is no
`zabbix-agent` package at all: the archive publishes the dotted `zabbix7.0-agent`,
which *provides* the plain name, so an unscoped request takes EPEL's stream wherever
the vendor is not in the transaction — and there the vendor wins only on a release
comparison (`7.0.32-release2` over `7.0.32-1`), not on the name. `repos=("zabbix",)`
settles both without consulting either: it renders `--disablerepo='*'
--enablerepo=zabbix`, installs the three vendor packages, and the role's request then
reads them as present.

**The lane table is what widened this row.** A single `ZABBIX_CODENAME = "noble"`
constant used to write 24.04's suite for every apt host, and the guard that kept the
example honest contacted each host, read its codename and dropped the two that
disagreed — so `jammy` and `resolute` never ran and this row carried one Ubuntu cell.
`select_zabbix_lanes` decides the same question control-side from a frozen
`(family, release)` table instead: three Ubuntu suites and two EL majors, each measured
against `repo.zabbix.com` in December 2026 (`jammy`/`noble`/`resolute` publish the trio
as `1:7.0.32-2+ubuntu<release>`, `rhel/9` and `rhel/10` as `0:7.0.32-release2`, whose
`baseurl` needs no literal because dnf expands `$releasever`). A pair with no row is
skipped by name rather than handed another release's line, where the trio resolves and
then dies on `E: Unable to correct problems, you have held broken packages`. The
2026-12-09 pass ran every lane the table names: `ubuntu22`, `ubuntu24` and `ubuntu26`
each planned exactly their own `deb` line and took
`Debian | Installing zabbix-agent [changed: 3 package(s) to install]`, and `centos9`
and `alma10` resolved the trio through `--disablerepo='*' --enablerepo=zabbix`. All
five then undid themselves, repo file, keyring, packages, rendered conf and permissive
domain included, and were read back clean.

**The tooling request exists because the role stops short of it.** Upstream has no
policycoreutils branch past EL8 (D20, §9), so a current Enterprise Linux host reads
`semanage permissive -l` with whatever the image happens to ship — CentOS Stream 9
carries the binary, AlmaLinux 10.3 does not, and there the read reported no refusal at
all: it exited 127 and took the deploy down with a `CommandError`. The example installs
the tool itself, unscoped and before the vendor repo file is written, so the name
resolves from the release's own archives:
`policycoreutils-python-utils` (`3.6-9.el9` on CentOS Stream 9, `3.11-1.el10` from
AlmaLinux 10.3's appstream). Presence is fact-based, so the host that already carries
it plans `no change: all packages present`. It is the one thing installed here that the
undo pass does not hand back: the package belongs to the release, not to Zabbix.

From the repository root:

```bash
uv run python examples/roles/zabbix_agent.py
```

**The async factory's IO runs even under `dry`**: the one key download happens
for a preview (D19). The `dry=True` pass then parks on each host's first barrier —
`barrier: LsbRelease → unknown until run` on Ubuntu, `barrier: LinuxDistribution →
unknown until run` on RedHat — and plans nothing further.

**Run the program twice.** The second pass must report no package, repository or
configuration change and queue no restart: on Ubuntu the keyring and the lane's
one repository line exist — the suites that host was not given plan as no-ops — and on
RedHat the `/etc/yum.repos.d` file is byte-identical and the vendor trio is installed,
the rendered conf is byte-identical, the unit is
running and enabled — and the handler wave is simply *gone*, the checkpoint's
notification read proving itself. One line is the documented exception: on an
enforcing RedHat host `Allow zabbix_agent to start (SELinux)` reports a change on
every pass, because its `PermissiveDomains` read is the unprivileged
`semanage permissive -l` — which those hosts refuse with `ValueError: SELinux
policy is not managed or store cannot be accessed`, so an existing exemption is
invisible to it. The request is `semanage permissive -a`, a no-op once the domain
is exempt, and its name is deliberately outside `NOTIFYING_NAMES` (D7), so the
handler stays away. That is the migration's idempotence claim, and the offline
suite asserts it on both families (with the `AptKeys` stub fingerprint bridged
between passes, the same documented seam datadog carries).

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so a fresh host runs five waves and a converged one four, on **either
family**:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | Ubuntu: `fact(LsbRelease)`; RedHat: `fact(LinuxDistribution)` | the codename feeding the repository line and the `sign_keys` row on the apt side — skipped entirely when `distribution_release` overrides it; on the dnf side the major version feeding the vendor base URL and the SELinux package gates, plus the distribution name the role's `set_fact` overrides key off |
| 1 | Ubuntu: `fact(FindFiles, SOURCES_DIR, fname=SOURCES_PATTERN)`; RedHat: the two `dnf.repo` writes, closed by `checkpoint("repository setup done")` | each family's one read between the repository stages — the role's `find` before its removal loop on the apt side, and on the other the closed wave that alone can say whether a `.repo` file moved (D15). Both are conditional on the vendor repo, and Ubuntu's on `src_reinstall` too |
| 2 | the family's install stage — Ubuntu: the keyring, the stale-source removals, both repository lines (the second carrying the refresh), the pin, the packages, the enable; RedHat: the gated `dnf.clean`, the trio, the SELinux packages, the enable — closed by `act(Shell, "test -x /usr/sbin/getenforce && getenforce")` | the probe can only run after its wave's packages, so it *ends* the install wave instead of starting one |
| 3 | `configure` — on RedHat led by the `zabbix_run_sudo` boolean — the SELinux exemption, the PSK pair, the rendered conf, the include dir, the final service task — closed by `checkpoint("configure done")` | the checkpoint **is** the role's `notify`: it reads the wave it just closed and names the hosts whose `Configure zabbix-agent` / `Place TLS PSK File` entries changed |
| 4 | `service_handler(notified, ("zabbix-agent",), action="restarted")` | only on the hosts that checkpoint selected — the wave vanishes once converged |

Four ordering rules are load-bearing:

* **The purge read precedes the purge writes.** The `FindFiles` barrier ends
  wave 1, so the removal requests in wave 2 name paths the host actually
  reported — sorted, so the order never follows `find`'s traversal — and the
  managed file is filtered out in Python (the role's `excludes`), never
  removed.
* **The two families still need the same number of waves.** Ubuntu spends wave 1
  reading which source files to purge; RedHat spends it writing the two vendor
  files and closing the wave that gates the clean. Both install in wave 2, so the
  fresh pass is five waves and the converged one four on either side — and a
  converged RedHat host issues no clean at all, because the stateless
  `dnf.clean` only follows a `.repo` write that actually changed (D15).
* **The probe rides the install wave, not the configure one.** D9's asymmetry
  falls out of this for free: the policycoreutils requests — Ubuntu's one, and on
  RedHat both the EL6/7 and EL8 variants plus `selinux-policy-targeted` — install
  on the *user variable* alone (the probe has not answered yet, exactly as in the
  role), while the permissive-domain task and the sudo boolean read variable
  **or** probe.
* **The checkpoint immediately follows `configure`.** The final service task is
  deliberately *not* in `NOTIFYING_NAMES` — the role's service task carries no
  `notify`, so a start-state change alone never restarts the agent. RedHat's
  first checkpoint exists only for D15's gate and notifies nobody.

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` returns before its
first `yield`, so it emits no requests, no barriers and no report lines at all.

## 7. Transcript

From `tests/roles/test_zabbix_agent.py::test_tree_snapshot`, against a simulated
Ubuntu host (stock focal, one stale 4.2 source) and a Rocky 8 one sharing the same
single `zabbix_agent` role mapping (`server`/`serveractive` set, every other
variable at its default), plus an Alpine host the role never touches. The key
download is patched offline. The two targets interleave through the shared waves;
here are the Ubuntu lines of the first pass — the `scp` spool directories are
content-addressed, so `…` stands where the real run (and the test) show hashes:

```text
(root)
  wave 0
    barrier: LsbRelease → {'id': 'Ubuntu', 'description': 'Ubuntu 20.04.6 LTS', 'release': '20.04', 'codename': 'focal'}
  wave 1
    barrier: FindFiles → ['/etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_2_ubuntu.list']
  wave 2
    ubuntu: Debian | Install gpg key [changed: install GPG key from <stream> to /etc/apt/trusted.gpg.d/zabbix-official-repo.gpg]
        $ scp <stream> -> /tmp/reemote-apt-key-…/key.gpg
        $ sudo sh -c 'mkdir -p /etc/apt/trusted.gpg.d && if grep -q ''…''BEGIN PGP PUBLIC KEY BLOCK''…'' …; then gpg --batch --yes --dearmor -o /etc/apt/trusted.gpg.d/zabbix-official-repo.gpg …; fi && chmod 0644 … && rm -rf …'
    ubuntu: Debian | Remove unecessary zabbix repository /etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_2_ubuntu.list [changed: /etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_2_ubuntu.list present, will remove]
        $ sudo rm -f /etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_2_ubuntu.list
    ubuntu: Debian | Installing deb repository Ubuntu [changed: apt repo "deb http://repo.zabbix.com/zabbix/4.4/ubuntu focal main" missing, will be added to /etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_4_ubuntu.list]
        $ scp <apt sources> -> /tmp/reemote-apt-repo-…/repo
        $ sudo sh -c 'mkdir -p /etc/apt/sources.list.d && cp … && chmod 0644 … && rm -rf …'
    ubuntu: Debian | Installing deb-src repository Ubuntu [changed: apt repo "deb-src http://repo.zabbix.com/zabbix/4.4/ubuntu focal main" missing, will be added to /etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_4_ubuntu.list; apt update]
        $ scp <apt sources> -> /tmp/reemote-apt-repo-…/repo
        $ sudo sh -c '…'
        $ sudo apt-get update
    ubuntu: Debian | Installing zabbix-agent [changed: 3 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install --no-install-recommends zabbix-agent zabbix-sender zabbix-get
    ubuntu: Debian | Enable the service [changed: zabbix-agent.service active state left alone; zabbix-agent.service not enabled, will enable]
        $ sudo systemctl enable zabbix-agent.service
    barrier: Collect getenforce output → {'exit_status': 1, 'stdout': '', 'stderr': ''}
  wave 3
    ubuntu: Configure zabbix-agent   [changed: content /etc/zabbix/zabbix_agentd.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-…/content
        $ sudo sh -c 'mkdir -p /etc/zabbix && cp … /etc/zabbix/zabbix_agentd.conf && chown root:root … && chmod 644 … && rm -rf …'
    ubuntu: Create include dir zabbix-agent [changed: /etc/zabbix/zabbix_agentd.d missing, will create]
        $ sudo mkdir -p /etc/zabbix/zabbix_agentd.d
        $ sudo chmod 750 /etc/zabbix/zabbix_agentd.d
        $ sudo chown root:zabbix /etc/zabbix/zabbix_agentd.d
    ubuntu: Make sure the zabbix-agent service is running [changed: zabbix-agent.service not running (None), will start; zabbix-agent.service already enabled]
        $ sudo systemctl start zabbix-agent.service
    barrier: configure done → 2 hosts notified
  wave 4
    ubuntu: Restart zabbix-agent (handler) [changed: zabbix-agent.service already running; zabbix-agent.service will restart]
        $ sudo systemctl restart zabbix-agent.service
```

(The barrier lines print the closed wave's merged count, and both targets were busy
in wave 3 — which is why an Ubuntu-only checkpoint reads `2 hosts notified` here
while only the Ubuntu host's own names are ever in its set.)

The getenforce barrier prints its `Result` dict verbatim — exit 1 on Ubuntu is
*data*, not a failure (D6). The rerun — the reads still run (they are reads),
every request no-ops, and **the handler wave disappears entirely**:

```text
(root)
  wave 0
    barrier: LsbRelease → {'id': 'Ubuntu', …, 'codename': 'focal'}
  wave 1
    barrier: FindFiles → ['/etc/apt/sources.list.d/repo_zabbix_com_zabbix_4_4_ubuntu.list']
  wave 2
    ubuntu: Debian | Install gpg key [no change: GPG key A14FE591 already in an apt keyring]
    ubuntu: Debian | Installing deb repository Ubuntu [no change: apt repo "deb http://repo.zabbix.com/zabbix/4.4/ubuntu focal main" exists]
    ubuntu: Debian | Installing deb-src repository Ubuntu [no change: apt repo "deb-src http://repo.zabbix.com/zabbix/4.4/ubuntu focal main" exists]
    ubuntu: Debian | Installing zabbix-agent [no change: all packages present]
    ubuntu: Debian | Enable the service [no change: zabbix-agent.service active state left alone; zabbix-agent.service already enabled]
    barrier: Collect getenforce output → {'exit_status': 1, 'stdout': '', 'stderr': ''}
  wave 3
    ubuntu: Configure zabbix-agent   [no change: content already up to date (/etc/zabbix/zabbix_agentd.conf)]
    ubuntu: Create include dir zabbix-agent [no change: directory /etc/zabbix/zabbix_agentd.d already exists]
    ubuntu: Make sure the zabbix-agent service is running [no change: zabbix-agent.service already running; zabbix-agent.service already enabled]
    barrier: configure done → 0 hosts notified
```

The Rocky 8 lines of that same first pass, in the same waves — the reason the two
families need the same wave count. Its wave 1 is writes rather than a read, closed
by the checkpoint that authorizes the clean, and the rest of `tasks/RedHat.yml`
then shares wave 2 with Ubuntu's apt block:

```text
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': '8', 'minor': '10', 'release_meta': {'ID': 'rocky', …}}
  wave 1
    web1: RedHat | Install basic repo file (zabbix) [changed: repo file /etc/yum.repos.d/zabbix.repo missing or differs from the desired content]
        $ scp <repo file> -> /tmp/reemote-dnf-repo-…/repo
        $ sudo sh -c 'mkdir -p /etc/yum.repos.d && cp … /etc/yum.repos.d/zabbix.repo && chmod 0644 … && rm -rf …'
    web1: RedHat | Install basic repo file (zabbix-non-supported) [changed: repo file /etc/yum.repos.d/zabbix-non-supported.repo missing or differs from the desired content]
        $ scp <repo file> -> /tmp/reemote-dnf-repo-…/repo
        $ sudo sh -c '…'
    barrier: repository setup done → 1 host notified
  wave 2
    web1: Do a yum clean           [changed: dnf clean all]
        $ sudo dnf clean all
    web1: RedHat | Installing zabbix-agent [changed: 3 package(s) to install]
        $ sudo dnf install -y zabbix-agent zabbix-sender zabbix-get
    web1: RedHat | Enable the service [changed: zabbix-agent.service active state left alone; zabbix-agent.service not enabled, will enable]
        $ sudo systemctl enable zabbix-agent.service
    barrier: Collect getenforce output → {'exit_status': 0, 'stdout': 'Enforcing\n', 'stderr': ''}
  wave 3
    web1: Allow zabbix_agent to start (SELinux) [changed: domain 'zabbix_agent_t' enforcing, will make permissive]
        $ sudo semanage permissive -a zabbix_agent_t
    web1: Configure zabbix-agent   [changed: content /etc/zabbix/zabbix_agentd.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-…/content
        $ sudo sh -c '…'
    web1: Create include dir zabbix-agent [changed: /etc/zabbix/zabbix_agentd.d missing, will create]
        $ sudo mkdir -p /etc/zabbix/zabbix_agentd.d
        $ sudo chmod 750 /etc/zabbix/zabbix_agentd.d
        $ sudo chown root:zabbix /etc/zabbix/zabbix_agentd.d
    web1: Make sure the zabbix-agent service is running [changed: zabbix-agent.service not running (None), will start; zabbix-agent.service already enabled]
        $ sudo systemctl start zabbix-agent.service
    barrier: configure done → 2 hosts notified
  wave 4
    web1: Restart zabbix-agent (handler) [changed: zabbix-agent.service already running; zabbix-agent.service will restart]
        $ sudo systemctl restart zabbix-agent.service
```

Three things to read in that block. The converged pass carries **no `Do a yum
clean` line at all** — the two `.repo` writes reported no change, so D15's gate
stays shut and both families converge to the same four waves. No `selinux` variable
is set, so the three SELinux package tasks stay closed while the permissive-domain
request still opens on the probe's `Enforcing` alone (D9); with `selinux: true` the
EL8 host gains `python3-policycoreutils` and `selinux-policy-targeted`, and an EL6/7
one the legacy `policycoreutils-python` instead (D20). And `Allow zabbix to run sudo
commands (SELinux)` is absent because its knob defaults to false (D16).

The **lines above are the simulated host's**, not a live run: the snapshot test is
what carries the role's own RedHat wave shape, `repo: "zabbix"` included. On the live
hosts the example overrides that knob to `"other"`, so the repository wave disappears
outright — no two `.repo` writes, no `repository setup done` checkpoint and no
`Do a yum clean` at all (D15) — and the role's stage runs one wave shorter: its release
read in wave 0, install and enable in wave 1, the SELinux exemption and the configure
tasks in wave 2, the handler in wave 3, with the example's own `dnf.repo` and trio
install ahead of it in the `(root)` wave. Verified on `centos9` and `alma10` on
2026-12-09. The Alpine host appears in no tree: no barrier record, no request line —
and since the release gate drops the other families before the deploy, in no plan tree
of the example either.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | A host outside the `"Ubuntu"` and `"RedHat"` families emits **nothing at all** | the family guard is the body's opening `if` over `TARGET_FAMILIES`; each target runs its own task file's frozen constants, and the role's Debian-but-not-Ubuntu, Linux Mint, SUSE, Windows and macOS branches stay frozen away. XCP-ng and Sangoma are remapped onto `tasks/RedHat.yml` by `tasks/main.yml` — and their `vars` files are byte-identical — so those hosts are served whenever the inventory declares `RedHat`. The template's three Windows gates never fire because the OS-family variable is never `"Windows"` here |
| D2 | The apt refresh rides `apt.repo(update_cache=True)` on the last repository line | the role's `cache_valid_time: 0` refreshed the index on *every* run — a permanently changed task; this shape refreshes only when a sources file actually changed |
| D3 | `apt_key:` becomes factory-side `files.fetch_url` + per-host `apt.key(stream, keyid=…)` | idempotent through the `AptKeys` fact (issue #53) instead of the deprecated `apt-key`; the keyring lands in `/etc/apt/trusted.gpg.d` under a fixed name — global trust, matching `apt_key`'s semantics, so the repository lines stay byte-identical to the role's |
| D4 | The `sign_keys` table is frozen from `vars/zabbix.yml`, and an unknown (version, codename) pair **raises** | the 4.4-era table has no jammy/noble rows; a `ValueError` naming the override beats Ansible's undefined-key failure inside the `apt_key` task |
| D5 | The tasks' `environment:` blocks become `op`'s `env=` meta-parameter | issue #66; omitted exactly where the role used `default(omit)` |
| D6 | The getenforce `stat` + `command` + `set_fact` chain becomes one `act` barrier | a non-zero exit is data — the missing binary and the disabled daemon both read as "no SELinux" — and `changed_when: false` is inherent to a barrier |
| D7 | The handler is the checkpoint pattern; its `enabled: yes` is not reproduced inside `service_handler` | the install stage's enable task and the final service task already converge `enabled` on every host; the `firewalld-reload` command handler is scoped out with its notifying tasks |
| D8 | The repository purge is `fact(FindFiles)` + a Python filter, one removal request per stale path | faithful to the role's `find` → `file: state=absent` loop with `excludes` and its compound `when` (`repo`, `src_reinstall`); the paths sort, and the managed file is never in the removal set |
| D9 | The SELinux ordering quirk is **preserved**, not smoothed over | the policycoreutils install in the Debian stage sees only the user-set `selinux` variable (the probe has not run yet, exactly as in the role), while the permissive-domain task runs on variable **or** probe verdict |
| D10 | The `Linux.yml` IP `set_fact` chain is out of scope | it only feeds the API branch; `listenip` is honoured verbatim and `listeninterface` raises rather than silently ignoring it |
| D11 | The scoped-out branches **raise**, never silently drop | `docker`, `tlspsk_auto`, `firewall_enable`, `firewalld_enable`, `api_create_hosts`/`hostgroup` and a non-empty `userparameters` each name their replacement path (#67, #72); the API-only variables are not fields at all — the `resolve_vars` typo rule rejects them, `extra="forbid"` covers call-site overrides |
| D12 | `hostname` defaults to the reemote host name; unset `server`/`serveractive` render `Server=` | the role's `inventory_hostname` default maps directly, and its literal empty-default rendering is what the template produced too |
| D13 | The template is carried **verbatim** and rendered control-side | through `reemote.roles._render` with Ansible's `comment` filter and a `version_compare` *test* registered — the systemd role precedent; `ansible_managed` is frozen to its default text |
| D14 | `dnf.repo` writes six of the looped `yum_repository` task's keys, so the `priority: 1` both `zabbix_repo_yum` entries carry is dropped | [issue #84](https://github.com/kimjarvis/reemote/issues/84), the varnish precedent. Nothing else is lost: the entries use no other unsupported key, and the vendor repo is the only source for these packages, so no yum-priorities tie-break is needed for the transaction to resolve |
| D15 | `shell: yum clean all` (`when: yum_repo_installed.changed`) becomes `dnf.clean` behind `checkpoint("repository setup done")` | the operation is stateless and always reports a change, so only a closed wave can say whether a `.repo` file moved. A converged RedHat host emits no clean at all, which is why its wave count matches Ubuntu's |
| D16 | The `seboolean` task's gate reads the getenforce **probe**, not `ansible_selinux.status` | D6's read is the same condition the role's own `set_fact` tests (`Enforcing`/`Permissive`). Since the probe is the gate's only input, the boolean moves to the wave right after it — still ahead of `Linux.yml`'s configure tasks, which is the role's own file order |
| D17 | Upstream's three RedHat package variables and the Debian `zabbix_agent_packages` list share **one** `packages` field | the EPEL `set_fact` block is a pure derivation (`epel_packages`) that replaces the field with the two names EPEL really publishes — `zabbix<version>-agent`, dot kept, plus its stream package, because EPEL has never shipped a `-sender` or a `-get` subpackage — exactly the variable the RedHat task then reads |
| D18 | `zabbix_repo_yum` is frozen as `REDHAT_REPOSITORIES` rather than modelled as a variable | an overridable list of repository dicts is free-form input, and, like the API-only variables of D11, an inventory key for it is rejected by `resolve_vars`' typo rule rather than silently ignored |
| D19 | The factory's one control-side key fetch is inventory-wide | `VarsSet` exposes no family view, so a RedHat-only inventory still downloads the apt keyring text it never installs. The RedHat `gpgkey` is a `file://` path the vendor package ships, needing no fetch of its own |
| D20 | The EL dispatch reproduces both of upstream's asymmetries | the EL6/7 policycoreutils gate reads the overridable `zabbix_agent_distribution_major_version` while the EL8 one reads the raw fact, and no branch covers EL9+ — so a current Enterprise Linux host gets `selinux-policy-targeted` and no policycoreutils at all. Faithful, not fixed |

## 9. Scoped out

* **Alpine.** Upstream ships no `vars/Alpine.yml` and no `tasks/Alpine.yml`, so an
  Alpine host is silent rather than served.
* **The remaining families.** The role's Debian-but-not-Ubuntu, Linux Mint, Suse,
  Windows and macOS task files are not migrated; `vars/Debian.yml`,
  `vars/RedHat.yml` and the byte-identical `vars/Sangoma.yml` become frozen
  constants.
* **EL9 and newer SELinux packages.** Upstream has no branch past the EL8
  policycoreutils task, so a current Enterprise Linux host installs
  `selinux-policy-targeted` and no policycoreutils — reproduced exactly (D20),
  not corrected.
* **The Zabbix API branch.** `zabbix_api_create_hosts`/`hostgroup` and every
  `zabbix_url`-family variable — the operations ship in `reemote.zabbix`
  (resolved #72), but the role's own wiring of them is scoped out (D11).
* **Docker containers, TLS-PSK auto-generation, iptables/firewalld opening
  port 10050, and `userparameters`** (whose scripts-tree lookup has no library
  pair, #67). Each knob raises when set (D11).
* **`src_reinstall` beyond the purge.** The variable gates the find-and-remove
  sweep; a full repo *re*-install (purge + hold + re-add) is not reproduced —
  the managed lines are simply rewritten idempotently.
* **Downgrading the agent.** `package_state: absent` removes the packages; the
  role has no downgrade orchestration and neither does this migration.

--->
