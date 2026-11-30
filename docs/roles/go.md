# go — Go role

| | |
| --- | --- |
| Role | [`geerlingguy.go`](https://github.com/geerlingguy/ansible-role-go) |
| Module | [`reemote.roles.go`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/go.py) |
| Runner | [`examples/roles/go.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/go.py) |
| Target | **Ubuntu** and **RedHat** — hosts in either family, which covers all four platforms `meta/main.yml` declares (Ubuntu, Debian, Fedora, Amazon); Alpine is nowhere in the role |
| Variables | the entry's `go` role mapping → `GoVars` |

<!---
| Waves | exactly `2` on every pass — the `act(Shell)` version probe, then the requests its answer selects — and `1` on a dry pass, which parks on that probe |
| Outputs | none — the deploy returns `None` |
| Extra deps | none (`reemote[templates]` is not needed — nothing is templated; the role ships no `templates/`) |
| Offline test | [`tests/roles/test_go.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_go.py) |
| Factory | plain (non-`async`) — the runner calls `go(v)`; the tarball fetch lives *inside* `files.download`, and the role's one barrier is the version probe |

`go` installs [Go](https://go.dev), the language toolchain, on Ubuntu and RedHat
hosts from Google's release tarball: the probe that decides whether anything has
to happen, the removal of a stale tree, the checksum-verified tarball staged
under `download_dest` and unpacked into `/usr/local`, and the `/etc/profile.d`
line that puts `/usr/local/go/bin` on the system `$PATH`.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("go", go(v))(host)` and a run is one `run_waves` pass. The
Ansible role's whole task list is that single deploy — five tasks, no handlers,
no templates, no `vars/<OS>.yml` — and its `defaults/main.yml` is `GoVars`.

The stream is one barrier and one request wave:

```python
probe = yield act(Shell, command="/usr/local/go/bin/go version")  # wave 0
if probe["exit_status"] == 0 and plan.version not in probe["stdout"]:
    yield from remove(plan)(host)                                 # wave 1
if probe["exit_status"] != 0 or plan.version not in probe["stdout"]:
    yield from unpack(plan)(host)                                 # wave 1
yield from profile()(host)                                        # wave 1
```

A fresh host, a stale host and a converged host all run two waves; what differs
is which requests wave 1 holds.

## 1. What it is, and where it came from

The role's tasks map onto reemote operations and one barrier:

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| *(no upstream OS dispatch — `tasks/main.yml` never reads `ansible_os_family`, and there is no `vars/<OS>.yml`)* | frozen Linux constants plus the `TARGET_FAMILIES` guard (Ubuntu, RedHat) (D1); the tarball and URL formulas become `go_tarball` and `resolve_download_url` | deviation (D1) |
| `command: /usr/local/go/bin/go version` + `ignore_errors: true` + `changed_when: false` + `register: go_version_result` | `yield act(Shell, command=PROBE_COMMAND, name=PROBE_NAME)` — the `Result` is data (exit 127 for a missing binary, never an exception), and an action records no change (D2) | deviation (D2) |
| `file: state=absent path=/usr/local/go` (`when:` succeeded and version absent) | `files.directory(GO_ROOT, present=False, sudo=True)`, reached by an `if` on the same record (D5) | deviation |
| `get_url: url=… dest={{ go_download_dest }}/{{ go_tarball }} checksum="sha256:{{ go_checksum }}"` | `files.download(url=…, dest=plan.staged, checksum=f"sha256:{…}", mode="0644", sudo=True)` — control-side fetch (D3) | deviation |
| `unarchive: src={{ go_download_dest }}/{{ go_tarball }} dest=/usr/local copy: no` | `files.unarchive(src=plan.staged, dest=EXTRACT_DEST, sudo=True)` — the archive's *remote path* as `src`, and no `creates` (D4, D6) | deviation |
| `copy: dest=/etc/profile.d/go-path.sh content: \|-` | `files.install(content=PROFILE_CONTENT, dest=PROFILE_PATH, mode="0644", user="root", group="root", sudo=True)` — unterminated bytes (D7) | covered (recipe) |
| `handlers/main.yml` | absent upstream — no checkpoint, no handler; installing a compiler restarts nothing | n/a |

The migration surfaced **no new library gaps**. `act` is the barrier the
`command` + `register` + two `when:` pair was written for; `files.download`,
`files.unarchive` and `files.install` are the spool-and-install equivalents of
`get_url`, `unarchive: copy: no` and `copy: content=`; `files.directory` is what
`state: absent` means for a tree. The two upstream tasks that consume remote
state mid-play — the apt-cache refresh in the molecule `pre_task` (needed only
because CI containers start with an empty index; the role itself installs no
package) and the `go version` smoke test in the same playbook, which injects
`/usr/local/go/bin` into `PATH` rather than sourcing the profile the role just
wrote — live outside `tasks/main.yml` and have no place in the body.

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — the role renders nothing; the archive name, the URL and
the staged path are plain f-strings, and the profile file is one module constant.

The tarball is fetched **control-side** by `files.download`, so the control
machine needs outbound HTTPS to `dl.google.com` (or to whatever host
`download_url` points at); the target downloads nothing. SSH access to each
target host with passwordless sudo (or a `privilege` section in the inventory):
every request carries `sudo=True`, because `/usr/local` and `/etc/profile.d` are
root-owned and reemote has no play-level `become` (D8). The version probe runs
**unprivileged** — a `0755` toolchain binary is world-executable, and Ansible
ran it that way too — and the spool transfers stay unprivileged regardless, since
transfers never elevate.

## 3. Variables

`GoVars` is a frozen pydantic model whose fields carry bare names; the role name
passed to `resolve_vars` binds the entry's `go` role mapping.

--->

::: reemote.roles.go
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - go

**Variables:**

| Field | Type | Default | Ansible name |
| --- | --- | --- | --- |
| `version` | `str` | `1.17.3` | `go_version` |
| `platform` | `str` | `linux` | `go_platform` |
| `arch` | `str` | `amd64` | `go_arch` |
| `checksum` | `str \| None` | `550f9845451c0c94be679faf116291e7807a8d78b43149f9506c1b15eb89008c` | `go_checksum` |
| `download_dest` | `str` | `/usr/local/src` | `go_download_dest` |
| `download_url` | `str \| None` | `null` → `https://dl.google.com/go/<tarball>` | `go_download_url` |

<!---

The two derived defaults stay derived: `go_tarball: go{{ go_version }}.{{
go_platform }}-{{ go_arch }}.tar.gz` is :func:`~reemote.roles.go.go_tarball`, and
`go_download_url` is :func:`~reemote.roles.go.resolve_download_url` — the
override wins if it is set, otherwise the base plus that name. Both are functions
rather than fields because a field would let the two halves of the name disagree
with the URL that fetches it.

Precedence is `model defaults < inventory role mapping < overrides`. Validation is
fail-fast, before any host is contacted: `version`, `platform` and `arch` must be
plain name components (non-empty, no `/`, no leading `.`, surrounding whitespace
stripped) because all three are interpolated into the archive name *and* the URL;
`checksum` is `null` or 64 hex characters — an upstream-style `sha256:` prefix is
folded away case-insensitively, so a digest copied straight out of a `get_url`
task or Google's checksum file is accepted, and the prefix is added again for the
operation; `download_dest` must be absolute (a trailing `/` is stripped);
`download_url` must be an http(s) URL that ends in a `.tar.gz` name; and
`extra="forbid"` plus `resolve_vars`' binding report a key that names no field.

`version` and `checksum` are one unit, not two knobs. Upstream's README says it
flatly: "If changing the version, platform, or architecture, you will also need to
update this checksum, too." The role can enforce the *shape* of a digest but not
which digest belongs to which release, so bumping `version` alone fails at the
download with `checksum mismatch` — which is the correct outcome for a tarball
nobody verified. The default pair is upstream's own 2021 pin, kept verbatim; pass
both (as the runner does) to install a current release.

## 5. Run it

The role is library code; `examples/roles/go.py` is the runnable artifact — a
standalone program with its own `main()`, no shared runner. It loads and validates
`inventory.json` from the current working directory, resolves the role's variables
(the defaults overlaid with the entry's `go` role mapping, then the call-site
`overrides`), builds the deploy from the `go` factory and drives it with
`run_waves` — a `dry=True` preview, then the apply, then a converged rerun —
printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import GoVars, go

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(GoVars, "go", inventory, overrides=GO_OVERRIDES)
    deploy = go(vars_set)                                        # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)  # parks on the probe
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)            # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/go.py
```

The call-site `GO_OVERRIDES` pins `version` and `checksum` together to the pair
Google publishes for the current stable release, because the role's own default is
upstream's 2021 pin and a demonstration that means to produce a usable toolchain
asks for something newer. `platform`, `arch`, `download_dest` and `download_url`
stay out, which shows a partial override keeping the rest of `defaults/main.yml`
intact.

The `dry=True` pass is a **one-wave preview**: the version probe is the first
thing the body yields, so the run parks there (`barrier: Check if Go is already
installed. → unknown until run`) and plans nothing behind it — every request in
wave 1 is chosen by what that probe answers. That is the honest shape of a
probe-gated role, the same parking `java` and `helm` show at their first barrier.

**Run the program twice.** The second run must report no change: the probe now
answers with the installed release, so the removal and the download pair are
skipped *before they are planned* — the tarball is not fetched a second time — and
only the profile request remains, reporting no change because its content already
matches. That is the migration's idempotence claim, and the offline suite asserts
it, including the two branches a re-run cannot reach: a stale tree that is removed
and rebuilt, and a `version` bump that reinstalls rather than upgrades in place.

## 6. What it does

One deploy. The probe closes its own wave, and a wave with no records is not
appended — so two waves is what every pass runs, and what the test pins:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `act(Shell, "/usr/local/go/bin/go version")` | the role's `command` + `ignore_errors` + `register` task; the barrier hands its `Result` back to the body, which is where both `when:` clauses now live |
| 1 | `files.directory(present=False)` — only when a *different* Go is installed; `files.download` + `files.unarchive` — only when the banner misses the wanted version; `files.install` — always | the role's remaining four tasks in task order; the body ends, so the wave closes with the stream |

Four rules are load-bearing:

* **The wave count never moves.** A fresh host, a host with a stale release and a
  converged host all run two waves — only the contents of wave 1 differ. A
  converged host's single line is the profile write, and it reports no change.
* **The download and the extraction stay two requests, in one wave.**
  `run_waves` materializes and applies each request before pulling the next, so
  `files.download` really has landed the tarball by the time `files.unarchive`
  reads it as a remote `src` (D4). That ordering is also why removing the stale
  tree ahead of them takes effect first.
* **No checkpoint.** The role ships no `handlers/main.yml` and no `register`
  outcome is read a second time, so nothing consumes an `ApplyReport` — the probe
  is an `act`, which leaves no report record and notifies nobody.
* **The guard is the whole family story.** `TARGET_FAMILIES = ("Ubuntu",
  "RedHat")` is read once, at the body's opening `if`; no request is
  family-specific, so an Ubuntu host and a Rocky host emit byte-identical
  streams. A host outside them returns before its first `yield` and appears in no
  wave at all.

## 7. Transcript

From `tests/roles/test_go.py`, against the simulated Ubuntu target plus an Alpine
host the role never touches. Fresh host, first pass (the tarball is fetched
control-side, spooled unprivileged and installed elevated, then extracted in the
same wave):

```text
(root)
  wave 0
    barrier: Check if Go is already installed. → {'exit_status': 127, 'stdout': '', 'stderr': 'bash: line 1: /usr/local/go/bin/go: No such file or directory'}
  wave 1
    ubuntu: Download Go.             [changed: content /usr/local/src/go1.17.3.linux-amd64.tar.gz is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-ef31026d6843333b/content
        $ sudo sh -c 'mkdir -p /usr/local/src && cp /tmp/reemote-install-ef31026d6843333b/content /usr/local/src/go1.17.3.linux-amd64.tar.gz && chmod 644 /usr/local/src/go1.17.3.linux-amd64.tar.gz && rm -rf /tmp/reemote-install-ef31026d6843333b'
    ubuntu: Extract Go.              [changed: will extract /usr/local/src/go1.17.3.linux-amd64.tar.gz into /usr/local]
        $ sudo tar -xz -f /usr/local/src/go1.17.3.linux-amd64.tar.gz -C /usr/local
    ubuntu: Add Go to to system-wide $PATH. [changed: content /etc/profile.d/go-path.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-4ded7147da586f2a/content
        $ sudo sh -c 'mkdir -p /etc/profile.d && cp /tmp/reemote-install-4ded7147da586f2a/content /etc/profile.d/go-path.sh && chown root:root /etc/profile.d/go-path.sh && chmod 644 /etc/profile.d/go-path.sh && rm -rf /tmp/reemote-install-4ded7147da586f2a'
```

The rerun — the probe names the installed release, so the download pair is never
planned and the profile line is the only one left:

```text
(root)
  wave 0
    barrier: Check if Go is already installed. → {'exit_status': 0, 'stdout': 'go version go1.17.3 linux/amd64\n', 'stderr': ''}
  wave 1
    ubuntu: Add Go to to system-wide $PATH. [no change: content already up to date (/etc/profile.d/go-path.sh)]
```

A host running a *different* release is the role's second branch: the probe
succeeds, the version gate misses, and the removal leads wave 1 (the RedHat
target, to show the family guard is the only place the family is read):

```text
(root)
  wave 0
    barrier: Check if Go is already installed. → {'exit_status': 0, 'stdout': 'go version go1.16.5 linux/amd64\n', 'stderr': ''}
  wave 1
    rocky: Remove current installation. [changed: /usr/local/go present, will remove]
        $ sudo rm -rf /usr/local/go
    rocky: Download Go.             [changed: content /usr/local/src/go1.17.3.linux-amd64.tar.gz is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-ef31026d6843333b/content
        $ sudo sh -c 'mkdir -p /usr/local/src && cp /tmp/reemote-install-ef31026d6843333b/content /usr/local/src/go1.17.3.linux-amd64.tar.gz && chmod 644 /usr/local/src/go1.17.3.linux-amd64.tar.gz && rm -rf /tmp/reemote-install-ef31026d6843333b'
    rocky: Extract Go.              [changed: will extract /usr/local/src/go1.17.3.linux-amd64.tar.gz into /usr/local]
        $ sudo tar -xz -f /usr/local/src/go1.17.3.linux-amd64.tar.gz -C /usr/local
    rocky: Add Go to to system-wide $PATH. [changed: content /etc/profile.d/go-path.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-4ded7147da586f2a/content
        $ sudo sh -c 'mkdir -p /etc/profile.d && cp /tmp/reemote-install-4ded7147da586f2a/content /etc/profile.d/go-path.sh && chown root:root /etc/profile.d/go-path.sh && chmod 644 /etc/profile.d/go-path.sh && rm -rf /tmp/reemote-install-4ded7147da586f2a'
```

The dry pass parks at the probe — one wave, nothing fetched, no command sent:

```text
(root)
  wave 0
    barrier: Check if Go is already installed. → unknown until run
```

The Alpine host appears in none of the trees: no barrier record, no request line,
and the canned fetch is never called for it. A RedHat host's tree is the Ubuntu
one with the host name changed — the suite pins both and compares them after
neutralizing the names.

### Live verification

Run for real against the demo Ubuntu host — `ubuntu`, Ubuntu 24.04.5 LTS on
x86_64, the inventory's only entry — twice with `examples/roles/go.py`, then torn
down. The pre-state was a machine that had never seen Go: 1450 installed packages,
no `/usr/local/go`, no `/etc/profile.d/go-path.sh`, `/usr/local/src` holding only
`package.xml` and `xdebug-3.3.2`, and `command -v go` empty. The runner pins
`version: "1.27.4"` with the digest `go.dev/dl` publishes for it, so the fetched
tarball is 70,680,823 bytes rather than the role's 2021 default.

The first invocation planned one wave and applied two:

```text
== Wave tree (dry preview, parked on the probe) ==
(root)
  wave 0
    barrier: Check if Go is already installed. → unknown until run

== Wave tree (apply phase) ==
(root)
  wave 0
    barrier: Check if Go is already installed. → {'exit_status': 127, 'stdout': '', 'stderr': 'bash: line 1: /usr/local/go/bin/go: No such file or directory\n'}
  wave 1
    ubuntu: Download Go.             [changed: content /usr/local/src/go1.27.4.linux-amd64.tar.gz is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-c2f3682814e345b9/content
        $ sudo sh -c 'mkdir -p /usr/local/src && cp /tmp/reemote-install-c2f3682814e345b9/content /usr/local/src/go1.27.4.linux-amd64.tar.gz && chmod 644 /usr/local/src/go1.27.4.linux-amd64.tar.gz && rm -rf /tmp/reemote-install-c2f3682814e345b9'
    ubuntu: Extract Go.              [changed: will extract /usr/local/src/go1.27.4.linux-amd64.tar.gz into /usr/local]
        $ sudo tar -xz -f /usr/local/src/go1.27.4.linux-amd64.tar.gz -C /usr/local
    ubuntu: Add Go to to system-wide $PATH. [changed: content /etc/profile.d/go-path.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-4ded7147da586f2a/content
        $ sudo sh -c 'mkdir -p /etc/profile.d && cp /tmp/reemote-install-4ded7147da586f2a/content /etc/profile.d/go-path.sh && chown root:root /etc/profile.d/go-path.sh && chmod 644 /etc/profile.d/go-path.sh && rm -rf /tmp/reemote-install-4ded7147da586f2a'
```

The second — and its preview — is the converged tree above, one line in wave 1 and
no command issued: the probe answered `{'exit_status': 0, 'stdout': 'go version
go1.27.4 linux/amd64\n', 'stderr': ''}`, so the download pair was skipped before it
was planned and the profile write reported `no change: content already up to date
(/etc/profile.d/go-path.sh)`.

**Two live differences from the simulation, and neither is a defect.** The real
probe's `stderr` ends in a newline where the test's canned record does not — the
simulator returns the string the test wrote, the shell returns what
`bash: …: No such file or directory` prints — and the gate is a substring test on
`stdout`, so an absent binary still reads exactly as upstream's `is failed` did.
The tarball's spool directory is a different digest for the same reason it is a
different file: `/tmp/reemote-install-<sha1 of the destination>` names
`go1.27.4.linux-amd64.tar.gz` here and `go1.17.3.linux-amd64.tar.gz` in the test,
while the profile's `4ded7147da586f2a` is identical in both, its destination never
changing.

Three claims the offline suite pins were then read back off the machine:

* `bash -lc "go version"` answers `go version go1.27.4 linux/amd64` — the profile
  file does the job the upstream role wrote it for. Upstream's own molecule task
  could not make that assertion; it injects `/usr/local/go/bin:$PATH` into the
  command instead of relying on the file.
* `wc -c /etc/profile.d/go-path.sh` is **35** and `od -c` ends on `b i n`, so the
  managed file really is one unterminated line (D7); owner `root:root`, mode `644`.
* `/usr/local/src/go1.27.4.linux-amd64.tar.gz` is still there beside the two
  pre-existing entries (D4), and no `/tmp/reemote-install-*` directory survived the
  two installs that used them.

A third run, with `version` overridden to the partial `"1.27"`, reproduced the
substring gate live: the banner contains `1.27`, so the pass emitted the same
single no-change profile line and fetched nothing — the behaviour that makes
`1.17` match an installed `1.17.3`.

Teardown removed the three paths the role owns (`sudo rm -rf /usr/local/go
/etc/profile.d/go-path.sh /usr/local/src/go1.27.4.linux-amd64.tar.gz`). Afterwards
`go: command not found`, all three paths are gone, `/usr/local/src` holds only
`package.xml` and `xdebug-3.3.2` again, `ls /tmp/reemote-*` finds nothing, and the
`dpkg-query` name list hashes identically to the pre-run snapshot (1450 names, md5
`88d0f4b7f9e75738973eafd055bb4bfd` both before and after) — as it must, since this
role installs no package at all.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The `meta/main.yml` platform list (Fedora, Amazon, Debian, Ubuntu) freezes to the `TARGET_FAMILIES` guard (Ubuntu, RedHat), with **zero** OS dispatch beyond it | the inventory names two families for those four platforms, and upstream has nothing to dispatch on: no `vars/<OS>.yml`, no `ansible_os_family` reference, no templated path — every one of the five tasks is a `command`/`file`/`get_url`/`unarchive`/`copy` that behaves identically on apt and dnf machines, so a `fact(LinuxDistribution)` barrier would be read by nobody |
| D2 | `command: /usr/local/go/bin/go version` with `ignore_errors: true`, `changed_when: false` and `register` becomes `yield act(Shell, command=…)`, and the two `when:` clauses become `if` statements on that record | a `Result` is data — exit 127 from a missing binary is the empty-`stdout` reading Ansible's `is failed` tested for, never an exception — and an action records no change, which is exactly what `changed_when: false` asked for. The probe is the role's only barrier, so the whole play still fits one `run_waves` pass |
| D3 | `get_url` downloads on the *target*; `files.download` fetches **control-side** and spools the bytes to the host | reemote's URL operations are control-side by design (the `kubectl`/`helm`/`node_exporter` stance): the controller needs egress to `dl.google.com`, the host downloads nothing, and one fetch serves a fan-out. `checksum: "sha256:{{ go_checksum }}"` carries over verbatim |
| D4 | `get_url` + `unarchive: copy: no` stay **two** requests, unlike `daemonize` and `packer`, which collapse such a pair into one URL-sourced `files.unarchive` | `go_download_dest` exists in `defaults/main.yml` for exactly one reason — to say where the tarball is staged — and a collapsed request would delete that variable's meaning while also cleaning the archive up. The remote-path `src` is what `copy: no` means, and the tarball is left under `download_dest` just as the role leaves it |
| D5 | `file: state=absent` on `/usr/local/go` maps to `files.directory(present=False)`, not `files.file` | Ansible's generic `file` module removes whatever the path is; reemote splits the two types and `files.file` refuses a non-regular path ("exists and is not a file") unless `force=True` — and `/usr/local/go` is a tree. `files.directory` reads the `Directory` fact, so a vanished path issues no command at all |
| D6 | Idempotence is the version probe alone: `files.unarchive` gets no `creates=` | that is literally what the role wrote — the `unarchive` task has no `creates`, only the shared `when:`. So **bumping `version` does reinstall**: the probe misses, the old tree is removed and the new tarball is unpacked. Contrast `packer`, whose `creates` gate is upstream's own and which therefore never upgrades (its D7) |
| D7 | `copy: content: \|-` becomes the spool-and-install `files.install` with `mode="0644"` (Ansible's `copy` default), `user`/`group` `root` | the bytes are upstream's including the *absent* final newline: `\|-` strips it, so the managed file is one unterminated line (35 bytes) and the content comparison converges on exactly that. The `chown` in the install command is why this line differs from the tarball's, which is staged with no ownership request |
| D8 | Every request is flagged `sudo=True`, though no upstream task carries `become` | reemote has no play-level `become`, and `/usr/local` and `/etc/profile.d` are root-owned. The run-as identity comes from the inventory `privilege` section, never from an operation argument; the probe runs unprivileged since a `0755` toolchain binary is world-executable, and transfers never elevate regardless |

## 9. Scoped out

* **Alpine.** Upstream's `meta` declares no Alpine platform, the molecule matrix
  runs Debian- and RedHat-family images, and the role would work there anyway
  (nothing is packaged) — but parity follows what upstream claims, so the guard
  drops the family rather than inventing a third arm.
* **A `darwin`/`windows` target.** `go_platform` is overridable and Google ships
  those builds, but reemote drives Linux hosts only and the paths
  (`/usr/local/go`, `/etc/profile.d/go-path.sh`) are Linux's. The field stays
  configurable because the archive name is derived from it.
* **Architecture detection.** `arch` is a plain default: the role reads no
  `ansible_architecture`, so neither does the migration. Set it per host in the
  inventory mapping (with that build's digest) instead of adding a `fact` the
  upstream role never consulted.
* **Version-pinned upgrades and the leftover tarball.** The probe gate is
  upstream's whole idempotence story (D6), and `download_dest` keeps the archive by
  design (D4). Deleting it afterwards, or verifying an *installed* tree's
  integrity rather than its banner, would be a different role.
* **The molecule provisioner's apt-cache refresh and its `go version` smoke test.**
  Both live in `molecule/default/converge.yml`, not `tasks/main.yml`. The refresh
  serves a CI container's empty index — this role installs no package, so it has
  nothing to feed, unlike `packer` (whose D2 folds that pre_task in); the smoke
  test injects `PATH` itself rather than relying on the profile file, and a program
  that wants one adds its own `act(Shell, ...)` after the deploy.

--->
