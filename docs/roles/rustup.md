# rustup — Rust toolchain role

| | |
| --- | --- |
| Role | [`hurricanehrndz.rustup`](https://github.com/hurricanehrndz/ansible-rustup) |
| Module | [`reemote.roles.rustup`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/rustup.py) |
| Runner | [`examples/roles/rustup.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/rustup.py) |
| Target | **Ubuntu, RedHat** — hosts in the `"Ubuntu"` or `"RedHat"` OS family (Alpine is unsupported upstream) |
| Variables | the entry's `rustup` role mapping → `RustupVars` |

<!---
| Waves | `2` on a target host (wave 0 the packages, a `fact(FileExists)` barrier, wave 1 the toolchain + crates); `1` while the binary is absent |
| Outputs | none — the deploy returns `None` |
| Extra deps | none (nothing is templated) |
| Offline test | [`tests/roles/test_rustup.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_rustup.py) |
| Factory | plain (non-`async`) — the runner calls `rustup(v)`; nothing is fetched or read outside the operations |

`rustup` installs the Rust toolchain manager on Ubuntu and RedHat hosts: the
build-prerequisite packages from the role's per-OS vars files, the `rustup`
package itself, the default toolchain (`rustup toolchain install` + `rustup
default`) and a list of `cargo install` crates. It is a **library role**, not a
script: one factory that returns a resumable deploy, so a program composes it
with `yield from scoped("rustup", rustup(v))(host)` and a run is one
`run_waves` pass. The Ansible role's whole task list is that single deploy, and
its `defaults/main.yml` (plus `vars/Debian.yml`/`vars/RedHat.yml`) is
`RustupVars`.

The shape claim for this role (design doc §18.9, the `ruby` D9 shape): **one
`fact(FileExists)` barrier and up to two request waves.** Every *inter-task*
read the Ansible play took — the `rustup default | sed` active-toolchain probe,
the `cargo install --list` crate probe — is an idempotence read the shipped
operations already take inside themselves, so those need no barrier. But the
`rustup`-binary `stat` gate does: reemote plans a whole wave before applying it,
so the toolchain and crate requests — whose reads invoke `rustup`/`cargo` — must
not be planned against a host where the package has not yet installed the binary.
The `FileExists` barrier closes the provisioning wave and defers those reads to a
wave that is only planned once `rustup` exists.

## 1. What it is, and where it came from

The role's tasks map onto reemote operations:

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `include_vars: vars/{{ ansible_os_family }}.yml` | per-family constants (`UBUNTU_REQUIREMENTS`/`REDHAT_REQUIREMENTS`) + an `apt`/`dnf` choice under one request name | recipe (D1) |
| `package: name={{ rustup_packages }}` (become) | `op(apt/dnf.packages, name="Install rustup system requirements", packages=…, sudo=True)` | covered |
| `stat: {{ home }}/.cargo/bin/rustup` + `when` gate | `fact(FileExists, /usr/bin/rustup)` — the D4 barrier gating the toolchain/crate wave | deviation (D2/D4) |
| `command: curl https://sh.rustup.rs -sSf \| sh -s -- -y` (env `RUSTUP_HOME`/`CARGO_HOME`) | `op(apt/dnf.packages, name="Install rustup", packages=("rustup",), sudo=True)` | deviation (D2) |
| `shell: rustup default \| sed …` probe + `register` + `when: active != desired` | subsumed by `rustup.toolchains`' own `RustupToolchains` read | deviation (D4) |
| `command: rustup default {{ rustup_default_version }}` | `op(rustup_mod.toolchains, name="Set default toolchain", toolchains=(default_version,), default=default_version)` | covered |
| `shell: cargo install --list \| awk … \|\| cargo install {{ item }}` loop | `op(cargo.packages, name="Install cargo crates", packages=cargo_crates)` | covered |
| `become_user: {{ rustup_user }}` block | dropped — the connecting user, per the inventory `privilege` section | deviation (D3) |
| empty `handlers/main.yml` | no checkpoint, nothing to notify | covered |

The migration surfaced **no new library gaps** — the `rustup` and `cargo`
modules and the `apt`/`dnf` package operations already cover every task.

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — nothing is templated. The rustup binary comes from the
distribution's own package (D2), so the target needs egress to the distro
mirrors for the two package requests, to `static.rust-lang.org` for
`rustup toolchain install` and to `crates.io` for `cargo install`; the
`gcc`/`make` requirement packages are what the crate builds compile with. SSH
access to each Ubuntu or RedHat host with passwordless sudo (or a `privilege`
section in the inventory): both package requests carry `sudo=True`, because
reemote has no play-level `become`; the rustup/cargo requests run unprivileged
against the connecting user's own `~/.rustup`/`~/.cargo`.

## 3. Variables

`RustupVars` is a frozen pydantic model whose fields carry bare names; the role
name passed to `resolve_vars` binds the entry's `rustup` role mapping.

--->

::: reemote.roles.rustup
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - rustup

**Variables:**

| Field | Type | Default | Ansible name |
| --- | --- | --- | --- |
| `requirements` | `tuple[str, ...] \| None` | `none` → the family table | `rustup_packages` (`vars/Debian.yml`, `vars/RedHat.yml`) |
| `packages` | `tuple[str, ...]` | `["rustup"]` | *(none — replaces the curl-install task)* |
| `default_version` | `str` | `stable` | `rustup_default_version` |
| `cargo_crates` | `tuple[str, ...]` | `["fd-find", "ripgrep"]` | `rustup_cargo_crates` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`. The
requirement default is `null`, meaning "use the family table" — Ubuntu gets
`curl, gcc, make, acl` (`vars/Debian.yml`), RedHat gets `curl, gcc, make`
(`vars/RedHat.yml`); an explicit tuple overrides both, an empty tuple skips the
request. An empty `cargo_crates` is the Ansible `when: … is defined` gate — no
request at all. Validation is fail-fast: `default_version` must be a non-empty
string, and `extra="forbid"` plus `resolve_vars`' binding report a key that
names no field — including upstream's `rustup_user`, which D3 drops (a
`rustup_user` mapping raises `RoleVarsError` rather than being silently
ignored).

## 5. Run it

The role is library code; `examples/roles/rustup.py` is the runnable artifact —
a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the
role's variables, builds the deploy from the `rustup` factory and drives it with
`run_waves` — a `dry=True` preview, then the real apply — printing the wave tree
each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import RustupVars, rustup

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(RustupVars, "rustup", inventory)
    deploy = rustup(vars_set)                                       # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # whole-wave preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/rustup.py
```

The `dry=True` pass plans the *whole* wave rather than parking at a barrier:
with no barriers in the body, every operation's idempotence read materializes
against the dry host, so the preview names exactly which packages, toolchains
or crates would change. Nothing is mutated.

**Run the program twice.** The second run must report no change: the packages
are installed, the `RustupToolchains` read already answers "stable is the
default", and the crates are in `cargo install --list`. That is the migration's
idempotence claim, and the offline suite asserts it.

## 6. What it does

One deploy, up to two waves on every target host — the `FileExists` barrier
closes wave 0, wave 1 (the read-dependent requests) runs only once the binary is
there:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `apt/dnf.packages` (requirements) → `apt/dnf.packages` (rustup) | the provisioning; each request's name dispatches per family (`dnf` on RedHat, `apt` on Ubuntu) under the same request name |
| — | `fact(FileExists, /usr/bin/rustup)` | the D4 barrier: does the binary exist now that the package landed it? In a dry pass the run previews wave 0 and parks here |
| 1 | `rustup.toolchains` (default) → `cargo.packages` (crates) | only emitted when the barrier answers true — their `RustupToolchains`/`CargoPackages` reads invoke the just-installed binaries |

There is **no checkpoint and no handler**: the role ships no `handlers/main.yml`
and nothing reads an outcome. A host outside the `"Ubuntu"`/`"RedHat"` target
families returns before its first `yield`, so it emits no requests, no barriers
and no report lines at all.

## 7. Transcript

From `tests/roles/test_rustup.py`, against the simulated Ubuntu (`ubuntu`) and
CentOS (`web1`) targets plus an Alpine host the role never touches. Fresh host,
first pass (every item genuinely absent, so everything changes):

```text
(root)
  wave 0
    ubuntu: Install rustup system requirements [changed: will install acl, curl, gcc, make]
        $ sudo apt-get install -y acl curl gcc make
    ubuntu: Install rustup                     [changed: will install rustup]
        $ sudo apt-get install -y rustup
  wave 0
    barrier: FileExists → True
  wave 1
    ubuntu: Set default toolchain              [changed: will install stable and set it default]
        $ rustup toolchain install stable
        $ rustup default stable
    ubuntu: Install cargo crates               [changed: will install fd-find, ripgrep]
        $ cargo install fd-find ripgrep
```

The rerun — every read now answers "already there", no command is issued. No
line reports a change:

```text
(root)
  wave 0
    ubuntu: Install rustup system requirements [no change: packages already installed]
    ubuntu: Install rustup                     [no change: packages already installed]
  wave 0
    barrier: FileExists → True
  wave 1
    ubuntu: Set default toolchain              [no change: stable is installed and default]
    ubuntu: Install cargo crates               [no change: crates already installed]
```

The dry pass previews only wave 0 and parks at the barrier (`barrier: FileExists
→ unknown until run`), so the toolchain/crate reads never run — the shape that
makes the fresh-host live run safe. The Alpine host appears in neither tree: no
record, no request line. The CentOS host shows the same two waves through `dnf`
— the same request names, its own requirement table (no `acl`), the same
converged rerun.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The `include_vars` family dispatch becomes per-family constants plus an `apt`/`dnf` choice under one request name; the guard's target set is exactly `Ubuntu`/`RedHat` | upstream ships `vars/Debian.yml` and `vars/RedHat.yml` and CI-tests those families only; Archlinux/Darwin have no reemote equivalent (the family vocabulary is RedHat/Ubuntu/Alpine, the transport is SSH to Linux) and Alpine is unsupported upstream, so parity excludes it |
| D2 | The rustup binary is provisioned by the **system package**, not `curl https://sh.rustup.rs \| sh` | the home install lands `rustup`/`cargo` in `~/.cargo/bin`, off the non-login SSH exec PATH; an `op(env=…)` prefix reaches only the *sent* commands, not the operations' internal fact reads, so a home-installed rustup would fail every idempotence read with `CommandNotFoundError`. The distro package keeps both binaries on the PATH (the `examples/modules/rustup/provision_rustup.py` precedent). **RedHat caveat (verified live):** unlike Ubuntu's `universe`, base RHEL/CentOS repositories carry no `rustup` package — it lives in EPEL — so a RedHat target needs the EPEL repo enabled first (the [`repo_epel`](repo_epel.md) role); this role does not manage repositories and leaves that to the caller |
| D3 | Everything runs as the **connecting user**; `rustup_user`/`become_user` is dropped (and rejected at resolution time) | reemote takes run-as identities from the inventory `privilege` section, never from a role variable; toolchains and crates install into the connecting user's `~/.rustup`/`~/.cargo` — where the role's own suffix defaults already pointed |
| D4 | The default-toolchain and crate requests sit behind a `fact(FileExists, /usr/bin/rustup)` barrier the play did not have | reemote plans a whole wave before applying it, so those requests' internal `RustupToolchains`/`CargoPackages` reads (which invoke `rustup`/`cargo`) would run against a host where the binary is not yet installed; the barrier defers wave 1 until the package has landed it, and a dry pass parks here rather than probing a fresh host |
| D5 | The requirement list keeps `curl`/`gcc`/`make` (+ `acl` on Debian-family) but the curl-install's own prerequisites are the package's dependency problem | the distro deb/rpm declares what it needs to run; what it does *not* declare is the compiler toolchain `cargo install` needs to build crates, so that part stays |
| D6 | Every elevated request carries `sudo=True` explicitly; the rustup/cargo requests stay unprivileged | the role relies on play-level `become` for packages and `become_user` for the rest; reemote has neither, and the per-user-home model (D3) means the toolchain requests must *not* elevate |

## 9. Scoped out

* **Alpine.** Upstream ships no `vars/Alpine.yml` and CI-tests no Alpine
  instance, so the family is outside the parity set and the guard skips it —
  deliberately narrower coverage of the inventory's three-family vocabulary.
* **Archlinux and Darwin.** Supported upstream, inexpressible in reemote
  (Linux-only family vocabulary, SSH transport); an off-target host is skipped
  silently rather than mapped.
* **Per-user rustup homes** (`rustup_user`, `rustup_home_suffix`,
  `rustup_cargo_home_suffix`). With D3's connecting-user model the homes are
  the user's own `~/.rustup`/`~/.cargo` — the same place the role's suffix
  defaults pointed — so the variables need no fields; a caller who wants
  another tree passes `rustup_home`/`cargo_home` straight to the operations in
  their own deploy.
* **Installing rustup via `sh.rustup.rs`.** Replaced by the system package
  (D2); a caller who wants the upstream install can yield their own `act(Shell)`
  request before the role's toolchain wave in a composing deploy.

--->
