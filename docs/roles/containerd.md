# containerd — containerd role

| | |
| --- | --- |
| Role | [`geerlingguy.containerd`](https://github.com/geerlingguy/ansible-role-containerd) |
| Module | [`reemote.roles.containerd`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/containerd.py) |
| Runner | [`examples/roles/containerd.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/containerd.py) |
| Target | **Ubuntu, RedHat** — hosts in the `"Ubuntu"` or `"RedHat"` OS family |
| Variables | the entry's `containerd` role mapping → `ContainerdVars` |

<!---
| Waves | `4` on a changed Ubuntu host (0–3), `6` on a fresh RedHat host (0–5, the two control fetches); one fewer once converged on either family |
| Outputs | none — the deploy returns `None`; no other role reads containerd's results |
| Extra deps | **none** — the config file is the probe's own stdout with two literal line edits, no template engine |
| Offline test | [`tests/roles/test_containerd.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_containerd.py) |
| Factory | plain (non-`async`) — the runner calls `containerd(v)`; the release read, the two RedHat fetches and the config probe are all barriers inside the body |

`containerd` installs [containerd](https://containerd.io) from the Docker CE
vendor repository and writes its default configuration. The role borrows
`geerlingguy.docker`'s repository variables wholesale — `docker_apt_repository`,
`docker_yum_repo_url`, `docker_apt_gpg_key` — so the migration carries the same
naming. On Ubuntu: the `python3-debian` dependency and the deb822 `.sources`
file with its URL-signed keyring. On RedHat: the rpm key, the `docker-ce.repo`
download with its `[docker-ce-nightly] enabled` toggle, and
`container-selinux`. Both families then share the rest of the task list — the
package, the unit's running/enabled state, the `/etc/containerd` directory, the
`containerd config default` probe whose output becomes
`/etc/containerd/config.toml` (optionally with the systemd cgroup driver turned
on), the `restart containerd` handler and its `meta: flush_handlers`.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("containerd", containerd(v))(host)` and a run is one
`run_waves` pass. The Ansible role's whole task list is that single deploy, and
its `defaults/main.yml` is `ContainerdVars`.

## 1. What it is, and where it came from

The role's eleven tasks and one handler map onto reemote operations and three
kinds of barrier:

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `include_tasks: setup-Debian.yml` / `setup-RedHat.yml` (`when: ansible_facts.os_family == …`) | the family guard as the body's opening `if`, dispatching `debian_setup` / `redhat_setup` | covered (D1) |
| `apt: name=[python3-debian]` (with the molecule cache pre-task) | `apt.packages(packages=DEPENDENCY_PACKAGES, update=True, cache_valid_time=600)` | covered (D11) |
| `deb822_repository: name=docker … signed_by_url` + `register` + the `when: changed` `apt: update_cache` | one `apt.sources_file(signed_by=<URL>, update_cache=True)` — the key is fetched control-side and `/etc/apt/keyrings/docker.asc` installed by the operation itself | covered (D3, issues #14/#17) |
| `rpm_key: url={{ docker_yum_gpg_key }}` | `control(files.fetch_url)` streams the armored key into `dnf.key(src=…, keyid="621E9F35")` — gated on the rpm keyring | deviation (D4) |
| `get_url: url={{ docker_yum_repo_url }} dest=/etc/yum.repos.d/docker-ce.repo` **and** `ini_file: [docker-ce-nightly] option=enabled` | **one** `files.install(content=apply_nightly_enabled(text, …), dest=YUM_REPOFILE, mode="0644")`, from the second `control` barrier's text | deviation (D5/D6) |
| `package: name={{ containerd_package }} state={{ containerd_package_state }}` | `apt.packages` or `dnf.packages` under one request name, `present`/`latest`/absent from the `Literal` | covered |
| `service: name=containerd state={{ … }} enabled={{ … }}` | `systemd.service(running/restarted/reloaded, enabled)` | covered |
| `file: path=/etc/containerd state=directory` + `register: containerd_dir` | `files.directory(CONFIG_DIR)`; the register is never read, so it is dropped | covered (D9) |
| `command: containerd config default` + `changed_when: false` + `register` | `yield act(Shell, command=CONFIG_PROBE, sudo=True)`, then the body's own exit-status raise | barrier (D7) |
| `copy: content={{ …stdout }} dest=/tmp/containerd_config.toml` (`changed_when: false`) and the two `lineinfile` edits on it | the control-side `apply_cgroup_systemd` of the barrier's stdout — no staging file | deviation (D8) |
| `copy: remote_src: true` → `/etc/containerd/config.toml`, `notify: restart containerd` | `files.install(content=…, dest=CONFIG_PATH, mode="0644", sudo=True)` — the one notifier | covered (D8) |
| `file: path=/tmp/containerd_config.toml state=absent` | **dropped** — nothing ever writes that path | deviation (D8) |
| `meta: flush_handlers` | `changed_hosts(yield checkpoint("configure done"), NOTIFYING)` | barrier (D10) |
| `handlers/main.yml`: `restart containerd` (`service: state=restarted`) | `service_handler(notified, (SERVICE,), action="restarted")` | covered |
| the play's `become:` (the role's own tasks carry none) | `sudo=True` per request; the run-as user from the inventory `privilege` section | deviation (D2) |
| `docker_apt_ignore_key_error: true` | **dropped** — declared in `defaults/main.yml`, read by no task | deviation (D12) |

No library gap blocked this migration, so none was filed. Every primitive the
role needs is already shipped and used by the sibling `docker` role: the deb822
write with its URL `signed_by`, the rpm key import with its `keyid` gate (issue
#25), `files.install` for both root-owned writes, and `act(Shell)` for the probe
that Ansible ran *between* tasks. The one thing the corpus had no answer for was
upstream's own `get_url` + `ini_file` pair, which never converges — see D5/D6.

## 2. Install

```bash
pip install reemote           # no extra: no Jinja2, no PyYAML
```

This role renders nothing. Its configuration file is the `containerd config
default` probe's own stdout with two literal line edits, so it never imports
[`reemote.roles._render`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/_render.py)
and needs no `reemote[templates]` extra.

SSH access with the key named in each `connection`, and passwordless sudo (or a
`privilege` section): every request carries `sudo=True`, since reemote has no
play-level `become`. The run also reaches `download.docker.com` **from the
controller**: the Ubuntu keyring body is fetched by `apt.sources_file`, and both
RedHat files are fetched by the body's `control` barriers before any host is
touched — a mirrored host with no controller egress needs `repo_url` pointed at
the mirror.

## 3. Variables

`ContainerdVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `containerd`
role mapping, so upstream's `containerd_package_state` is `package_state` there
and `docker_yum_repo_enable_nightly` is `yum_repo_enable_nightly` — the `docker_`
prefix is dropped with the role name, and the `containerd_` prefix is already the
namespace. The four URL fields default to `None` — "derive it from `repo_url` and
the gathered distribution", exactly as `defaults/main.yml` templates them.
Precedence is `model defaults < inventory role mapping < overrides`.

--->

::: reemote.roles.containerd
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - containerd

**Variables:**

### Package and service

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `package` | `str` | `containerd.io` — a single name, not a list (unlike the docker role) | `containerd_package` |
| `package_state` | `Literal["present","latest","absent"]` | `present` | `containerd_package_state` |
| `service_state` | `Literal["started","stopped","restarted","reloaded"]` | `started` | `containerd_service_state` |
| `service_enabled` | `bool` | `true` | `containerd_service_enabled` |

### Configuration

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `config_default_write` | `bool` | `true` — gates the probe barrier **and** the write it feeds | `containerd_config_default_write` |
| `config_cgroup_driver_systemd` | `bool` | `false` — the role's own comment scopes it to the gate above, so no cross-check is needed | `containerd_config_cgroup_driver_systemd` |

### Repository

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `repo_url` | `str` | `https://download.docker.com/linux` — base for all four derived URLs; a trailing slash raises | `docker_apt_repository` / `docker_yum_repo_url` inlined |
| `apt_release_channel` | `str` | `stable` — the deb822 `Components` | `docker_apt_release_channel` |
| `apt_repo_url` | `str \| None` | `null` → `{repo_url}/{distribution \| lower}` | `docker_apt_repository` |
| `apt_gpg_key` | `str \| None` | `null` → `{repo_url}/{distribution \| lower}/gpg` | `docker_apt_gpg_key` |
| `yum_repo_url` | `str \| None` | `null` → `{repo_url}/{segment}/docker-ce.repo`, the segment `fedora` or `centos` (the role's two-valued ternary: Rocky/Alma/RHEL all read `centos`) | `docker_yum_repo_url` |
| `yum_gpg_key` | `str \| None` | `null` → `{repo_url}/centos/gpg` — the centos path **literally**, as upstream writes it, even on a Fedora host | `docker_yum_gpg_key` |
| `yum_repo_enable_nightly` | `str` | `"0"` — the `enabled =` value written into `[docker-ce-nightly]`, quoted exactly as the role quotes it | `docker_yum_repo_enable_nightly` |

<!---

Validation is fail-fast, which is where the role's runtime checks move to (D12):
`package_state` and `service_state` are `Literal`s, so a typo raises
`ValidationError` — a `ValueError` — in `resolve_vars` before any host is
contacted, where upstream's generic `package`/`service` modules failed mid-play
(or quietly did the wrong thing). Every URL is http(s)-checked, because
`files.fetch_url` and the `signed_by` URL form take nothing else; `repo_url` must
not end in a slash, because the derived URLs concatenate a path segment directly;
`package`, `apt_release_channel` and `yum_repo_enable_nightly` must be non-empty,
since an empty name is a typo rather than "unset". The booleans keep pydantic's
lax parsing, which accepts exactly Ansible's truthiness literals — an inventory
written for the role can say `containerd_config_default_write: "no"` and resolve
unchanged. `extra="forbid"` plus `resolve_vars`' binding turn
`config_cgroup_dirver_systemd` into an error instead of a silently ignored key.

## 5. Run it

The role is library code; `examples/roles/containerd.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It loads
and validates `inventory.json` from the current working directory, resolves the
role's variables, builds the deploy from the `containerd` factory and drives it
with `run_waves` — a `dry=True` one-wave preview, then the real apply — printing
the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import ContainerdVars, containerd

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(
        ContainerdVars, "containerd", inventory,
        overrides={"config_cgroup_driver_systemd": True},
    )
    deploy = containerd(vars_set)                                     # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)      # one-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)                # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/containerd.py
```

The call-site `override` opens `config_cgroup_driver_systemd`, so the run shows
the interesting branch rather than a bare install: the probe's stdout is edited
control-side and the write it feeds is the request that notifies the handler.
The `dry=True` pass is a one-wave preview — containerd's first item is the
`LinuxDistribution` `fact` barrier, so the run parks there (`barrier:
LinuxDistribution → unknown until run`), reads no further state and applies
nothing.

**Run the program twice.** The second run must report no change and fire no
handler: the dependency, repository, keyring, package, unit state and directory
are all in place, and `/etc/containerd/config.toml` is byte-identical to the
transformed probe output — so `Copy config.toml to /etc/containerd` changes
nothing, the `configure done` checkpoint notifies nobody, and the handler wave
disappears. The reads are unconditional while the writes are what converge: a
converged RedHat host still fetches the key and the repo text (upstream's
unguarded `rpm_key`/`get_url` tasks did), and a converged Ubuntu host still sees
`apt.sources_file` fetch its `signed_by` key before comparing the keyring. That
is the migration's idempotence claim, and the offline suite asserts it on both
families; the live run on the demo host reproduced it exactly — same five
no-change lines, `configure done → 0 hosts notified`, handler wave absent.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so the shape below is what the test pins (Ubuntu numbering, with
RedHat's two inserted fetches in parentheses):

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `fact(LinuxDistribution)` | the Ubuntu arm needs `release_meta.VERSION_CODENAME` for the repository's `Suites` and the lower-cased name for its URL segment; the RedHat arm needs `name` for the Fedora-or-centos ternary. Everything after this barrier is a pure function of the frozen `ContainerdPlan`, and a host *declared* RedHat is re-checked against the read here |
| (1) | RedHat only: `control(files.fetch_url)` — the ASCII-armored rpm key | `dnf.key` takes key content, not a URL (D4) |
| (2) | RedHat only: `control(files.fetch_url)` again — the `docker-ce.repo` text | the toggle is applied to those bytes before the write (D5/D6). An Ubuntu stream skips both waves and numbers the rest two lower |
| 1 (3) | `debian_setup` or `redhat_setup`, then `install` — the package, the unit's state, the config directory — closed by `act(Shell, "containerd config default")` | no read sits between setup and install, so they share one wave in yield order; the probe barrier is where the play's `command` + `register` pair lived |
| 2 (4) | `configure`: the one `files.install` of the transformed probe output, closed by `checkpoint("configure done")` | the write is the role's only notifier, and the checkpoint is the `meta: flush_handlers` |
| 3 (5) | `handler`: `Restart containerd (handler)`, only where **this host** sits in the checkpoint's report | nobody notified on a converged host, so the wave disappears entirely |

Four rules are load-bearing:

* **One checkpoint, one notifying name.** `NOTIFYING` is the frozenset holding
  exactly `Copy config.toml to /etc/containerd` (D9), because upstream's three
  other candidates — the staging copy, both `lineinfile` tasks — carry
  `changed_when: false` and can never notify. The cleanest proof of that wiring
  is in the suite: from a converged host, delete only `config.toml` and the run
  changes exactly two entries, the write and the restart.
* **The probe is a barrier, not a fact.** reemote has no command *operation*, so
  the read lives at exactly the point the play ran it: `act(Shell)` returns a
  `Result` as data — a non-zero exit never raises — and the body raises
  `CommandError` itself, because the unguarded `command` task failed the play
  (D7). The raise lands after the setup wave applied and before the write it
  gated, which is where upstream's failure landed too.
* **The stream is built where it is consumed.** RedHat's key arrives as a
  barrier result and is wrapped in `io.BytesIO` immediately before the request
  that reads it. A stream is hashable but identity-compared, which is fine under
  `run_waves`' single pass per host and would not be as a module constant.
* **Nothing is gated on the config file's existence.** Upstream re-probes and
  re-copies on every play, and idempotence comes from the copy comparing bytes.
  Here it comes from `files.install` comparing content, so the second pass emits
  the same requests and changes nothing — no `fact(FileExists)` guard, unlike
  the docker role's RedHat branch.

A host whose `family` is outside **both** target families returns before its
first `yield`: no requests, no barriers, no report lines — an Alpine entry in a
shared inventory is never contacted (D1). A host *declared* RedHat whose gathered
distribution says otherwise is a mislabelled inventory, and the body raises
before its first request (the certbot/repo_epel re-check).

## 7. Transcript

From `tests/roles/test_containerd.py`, against the simulated Ubuntu 24.04 host
(`config_cgroup_driver_systemd: true`, the runner's override) plus an Alpine host
the guard never touches. The two fetch seams — `apt._fetch_url_bytes` for the
keyring, `files._fetch_url_bytes` for the RedHat pair — are patched, so nothing
leaves the process. Fresh host, first pass:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': '24', ...}
  wave 1
    ubuntu: Ensure dependencies are installed. [changed: apt update; 1 package(s) to install]
    ubuntu: Add Docker repository.   [changed: signing key from https://download.docker.com/linux/ubuntu/gpg will be installed at "/etc/apt/keyrings/docker.asc"; apt sources file "/etc/apt/sources.list.d/docker.sources" missing or outdated, will be written; apt update]
    ubuntu: Ensure containerd is installed. [changed: 1 package(s) to install]
    ubuntu: Ensure containerd is started and enabled at boot. [changed: containerd.service not running (None), will start; containerd.service not enabled, will enable]
    ubuntu: Ensure containerd config directory exists. [changed: /etc/containerd missing, will create]
    barrier: Get defaults from containerd. → {'exit_status': 0, 'stdout': 'version = 2\n...SystemdCgroup = false\n', 'stderr': ''}
  wave 2
    ubuntu: Copy config.toml to /etc/containerd [changed: content /etc/containerd/config.toml is absent, will install]
    barrier: configure done → 1 host notified
  wave 3
    ubuntu: Restart containerd (handler) [changed: containerd.service already running; containerd.service will restart]
```

The written file carries no `false` line anywhere and exactly one
`            SystemdCgroup = true` (D8) — the same edit the role made with two
`lineinfile` tasks on its staging copy. Where that line *sits* depends on the
daemon: the simulated host above replays a containerd 1.7 dump, whose
double-quoted `[plugins."io.containerd.grpc.v1.cri"…]` header is what the role's
`insertafter` regex names, so the line lands directly under it. A 2.x dump
renames the section to `[plugins.'io.containerd.cri.v1.runtime'…]` and
single-quotes the path, so the regex matches nothing and `lineinfile` appends at
end of file — which is what the live host below did.

The rerun — every barrier re-runs (they are reads, not cached plan values), the
checkpoint finds nothing, and the **handler wave disappears entirely**:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {...}
  wave 1
    ubuntu: Ensure dependencies are installed. [no change: apt update skipped, cache is fresh; all packages present]
    ubuntu: Add Docker repository.   [no change: apt sources file "/etc/apt/sources.list.d/docker.sources" is already configured]
    ubuntu: Ensure containerd is installed. [no change: all packages present]
    ubuntu: Ensure containerd is started and enabled at boot. [no change: containerd.service already running; containerd.service already enabled]
    ubuntu: Ensure containerd config directory exists. [no change: directory /etc/containerd already exists]
    barrier: Get defaults from containerd. → {...}
  wave 2
    ubuntu: Copy config.toml to /etc/containerd [no change: content already up to date (/etc/containerd/config.toml)]
    barrier: configure done → 0 hosts notified
```

The Alpine host appears in neither tree: no barrier record, no request line.

The same suite's fresh Rocky 9 host, first pass — the two control fetches close
waves 1 and 2 on their own, then the `setup-RedHat.yml` tasks run in the file's
own order before the shared install tail:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, ...}
  wave 1
    barrier: fetch_url → -----BEGIN PGP PUBLIC KEY BLOCK-----
  wave 2
    barrier: fetch_url → [docker-ce]
  wave 3
    rocky: Add Docker GPG key.      [changed: import GPG key from <stream>]
    rocky: Add Docker repository.   [changed: content /etc/yum.repos.d/docker-ce.repo is absent, will install]
    rocky: Ensure container-selinux is installed. [changed: 1 package(s) to install]
    rocky: Ensure containerd is installed. [changed: 1 package(s) to install]
    rocky: Ensure containerd is started and enabled at boot. [changed: containerd.service not running (None), will start; containerd.service not enabled, will enable]
    rocky: Ensure containerd config directory exists. [changed: /etc/containerd missing, will create]
    barrier: Get defaults from containerd. → {...}
  wave 4
    rocky: Copy config.toml to /etc/containerd [changed: content /etc/containerd/config.toml is absent, will install]
    barrier: configure done → 1 host notified
  wave 5
    rocky: Restart containerd (handler) [changed: containerd.service already running; containerd.service will restart]
```

On the rerun both fetches still happen — the barrier lines stay — but every
request no-ops on its own gate: `Add Docker GPG key. [no change: GPG key
621e9f35 already in the rpm keyring]`, `Add Docker repository. [no change:
content already up to date (/etc/yum.repos.d/docker-ce.repo)]`, and the config
write is byte-identical, so wave 5 is gone (the suite bridges the simulated
`rpm --import`'s content-hash keyid to Docker's real short id between passes — a
simulation limit, not a library bug).

### Live verification

The example program, run twice for real against the demo Ubuntu host
(`supervisor@192.168.0.181`, Ubuntu 24.04.5, containerd.io 2.4.2 already
installed by the docker role), with `config_cgroup_driver_systemd` opened by the
call-site override. Its `dry=True` preview is the one-wave park
(`barrier: LinuxDistribution → unknown until run`); the apply pass:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 4, 'release_meta': {… 'VERSION_CODENAME': 'noble', 'ID': 'ubuntu', …}}
  wave 1
    ubuntu: Ensure dependencies are installed. [changed: apt update; all packages present]
    ubuntu: Add Docker repository.   [no change: apt sources file "/etc/apt/sources.list.d/docker.sources" is already configured]
    ubuntu: Ensure containerd is installed. [no change: all packages present]
    ubuntu: Ensure containerd is started and enabled at boot. [no change: containerd.service already running; containerd.service already enabled]
    ubuntu: Ensure containerd config directory exists. [no change: directory /etc/containerd already exists]
    barrier: Get defaults from containerd. → {'exit_status': 0, 'stdout': "version = 4\n…", 'stderr': ''}
  wave 2
    ubuntu: Copy config.toml to /etc/containerd [changed: content /etc/containerd/config.toml differs, will install]
    barrier: configure done → 1 host notified
  wave 3
    ubuntu: Restart containerd (handler) [changed: containerd.service already running; containerd.service will restart]
```

The dependency line is `changed` on the strength of `apt update` alone — the
host's cache stamp was older than the folded `cache_valid_time=600` (D11) — while
every package, unit and directory read no-ops, because the host was already
halfway to the role's post-state. The config write is the only content change and
the only notifier, and the handler restarted the daemon cleanly.

The second invocation:

```text
(root)
  wave 0
    barrier: LinuxDistribution → {…}
  wave 1
    ubuntu: Ensure dependencies are installed. [no change: apt update skipped, cache is fresh; all packages present]
    ubuntu: Add Docker repository.   [no change: apt sources file "/etc/apt/sources.list.d/docker.sources" is already configured]
    ubuntu: Ensure containerd is installed. [no change: all packages present]
    ubuntu: Ensure containerd is started and enabled at boot. [no change: containerd.service already running; containerd.service already enabled]
    ubuntu: Ensure containerd config directory exists. [no change: directory /etc/containerd already exists]
    barrier: Get defaults from containerd. → {…}
  wave 2
    ubuntu: Copy config.toml to /etc/containerd [no change: content already up to date (/etc/containerd/config.toml)]
    barrier: configure done → 0 hosts notified
```

Three waves, `0 hosts notified`, no handler wave — the pinned Ubuntu shape
(4 fresh / 3 converged) reproduced on real hardware. The convergence is
worth stating precisely: `containerd config default` is a static dump, two
invocations on the host hashed identically, so the probe barrier re-ran, the
transform produced the same bytes and `files.install` compared them.

On that host the cgroup line landed as the file's **last** line (8460 bytes,
283 lines, `[stream_processors.'io.containerd.ocicrypt.decoder.v1.tar.gzip']`
being the table it falls into): containerd 2.4.2's dump carries no header the
role's `insertafter` regex names, so the `true` line was appended rather than
nested, and the daemon started with it anyway — plugin tables tolerate the
unknown key. The migration reproduces upstream's behavior instead of correcting
it, and the suite pins the 2.x dump shape end to end in
`test_cgroup_driver_on_a_v2_dump_appends_at_eof`. The host was then restored from
the snapshot taken before the run: `/etc/containerd/config.toml` back to its
original 886 bytes and hash, `containerd` and `docker` active and enabled, no
spool or backup residue left in `/tmp`.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The family parity set is `("Ubuntu", "RedHat")`, and the guard is the **body's opening `if`** | upstream ships a setup file for exactly those two (its `meta` adds Fedora/Debian/Ubuntu, its CI runs rockylinux9/ubuntu2404/debian13/fedora42, and there is no `setup-Alpine.yml`); Debian hosts map onto the `"Ubuntu"` selector but keep the *gathered* distribution name in the URL, as `{{ ansible_facts.distribution \| lower }}` did |
| D2 | The play's `become` is spelled per-request as `sudo=True` | reemote has no play, and the run-as user comes from the inventory `privilege` section |
| D3 | `deb822_repository` + `register` + the conditional `apt: update_cache` become **one** `apt.sources_file(update_cache=True)`, whose URL `signed_by` also installs the keyring | the refresh is yielded only after a real sources change (issue #14) and the keyring lands at the repo-named `/etc/apt/keyrings/docker.asc` (issue #17) — same fire-on-change rule, one fewer task. The fetch itself is unconditional: the operation reads the URL before comparing the keyring |
| D4 | `rpm_key` reads **control-side**: `files.fetch_url` feeds the armored key to `dnf.key` as a stream, with `keyid="621E9F35"` | `dnf.key` takes key content and not a URL; the `keyid` is what makes the import idempotent (issue #25), where an unguarded `rpm --import` would report a change on every pass |
| D5/D6 | `get_url` and `ini_file` collapse into **one content-gated write** | taken literally the pair never converges: `get_url` (`force: yes`, no `checksum`) compares the URL's bytes with the destination's, and the very next task has just rewritten those bytes, so every run re-downloads and re-toggles — a genuine upstream idempotence **defect**. The fetch stays control-side, the toggle becomes the pure `apply_nightly_enabled` (`ini_file`'s section-scoped `enabled = <value>` rendering, every other line byte-identical), and the result goes through `files.install` at `0644`, the task's own mode. The end state is what upstream reaches; only the `get_url` task's name survives the fold |
| D7 | `command: containerd config default` + `changed_when: false` + `register` becomes an `act(Shell)` **barrier** whose exit status the body checks | reemote has no command operation; a `Result` is data and never records a change (which is exactly `changed_when: false`), but the task still failed the play on a non-zero exit, so the body raises `CommandError` itself |
| D8 | The `/tmp/containerd_config.toml` staging copy, the two `lineinfile` edits and the `copy: remote_src: true` become **one control-side transform plus one `files.install`** | the probe's stdout is edited in memory (`apply_cgroup_systemd` reproduces both tasks: insert after the **last** line matching the `insertafter` regex, remove every exact match of the false line, both whole-line comparisons, append at EOF when no line matches) and installed directly; the staging file is never created, so the role's `Cleanup temporary file` task has nothing to remove. Because the regex names the containerd 1.x `"io.containerd.grpc.v1.cri"` path, a 2.x daemon gets the EOF append — live-verified on 2.4.2, where the `false` line is still removed and the `true` line becomes the file's last line |
| D9 | `NOTIFYING` holds exactly one request name; `register: containerd_dir` is dropped | the handler is reachable only from `Copy config.toml to /etc/containerd` — the three other `notify`-adjacent tasks carry `changed_when: false`, and the directory register is never read |
| D10 | `meta: flush_handlers` is the in-stream `checkpoint("configure done")` | `changed_hosts(report, NOTIFYING)` then `service_handler(..., action="restarted")` — no second `run()`, no two-deploy split |
| D11 | The molecule pre-task `apt: update_cache=yes cache_valid_time=600` folds into the dependency request | it is the harness's cache refresh and what makes a first install off a fresh vendor repo reliable; the stamp gate keeps it off a converged host (the packer precedent). The play's other pre-task, the `systemctl is-system-running` wait, is container scaffolding and is not migrated |
| D12 | Variable validation becomes **pydantic** validation, and `docker_apt_ignore_key_error` is dropped | the two `state` enums are `Literal`s, the URLs are http(s)-checked and the names non-empty, so a bad value raises before any host is contacted instead of mid-play; `containerd_apt_ignore_key_error` is declared upstream and read by no task, so there is no behavior for a field to drive |

## 9. Scoped out

* **Alpine and every other family.** Upstream ships no `setup-Alpine.yml`, has no
  Alpine `meta` entry and no Alpine CI, so the parity set is the two families
  above and the guard is a verdict, not a scope cut.
* **Anything in `config.toml` beyond the two cgroup lines.** The file is the
  daemon's own default output; the role edits nothing else, so neither does this
  migration. Tuning the sandbox image, the snapshotter or the registry
  configuration is a caller-side deploy — or a composing role that reads
  `ContainerdVars` and writes the file itself.
* **`docker_apt_ignore_key_error`.** A dead variable upstream (no task reads it);
  it is recorded rather than carried, and setting it changes nothing.
* **The molecule pre-tasks.** The `is-system-running` wait and the cache refresh
  are test-harness scaffolding; only the cache refresh has role-visible meaning,
  and D11 folds it into the dependency request.

--->
