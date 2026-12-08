# rustup — Rust toolchain role

Installs the Rust toolchain from system packages and manages Cargo crates.

Adapted from Ansible role: [`hurricanehrndz.rustup`](https://github.com/hurricanehrndz/ansible-rustup)

Supported OSs: Ubuntu (the `rustup` deb ships from 24.04 onward — D8), RedHat

<!---
| Waves | `2` on a target host (wave 0 the packages, a `fact(FileExists)` barrier, wave 1 the crates — plus the toolchain on Ubuntu); `1` while the family's binary is absent |
| Outputs | none — the deploy returns `None` |
| Extra deps | none (nothing is templated) |
| Offline test | [`tests/roles/test_rustup.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_rustup.py) |
| Factory | plain (non-`async`) — the runner calls `rustup(v)`; nothing is fetched or read outside the operations |

`rustup` installs the Rust toolchain on Ubuntu and RedHat hosts: the
build-prerequisite packages from the role's per-OS vars files, the family's Rust
packages (the `rustup` deb on Ubuntu, from 24.04 noble onward — D8; the
AppStream `rust`, `cargo`, `rustfmt`
and `clippy` RPMs on RedHat — D2), the default toolchain (`rustup toolchain
install` + `rustup default`, Ubuntu only — D7) and a list of `cargo install`
crates. It is a **library role**, not a script: one factory that returns a
resumable deploy, so a program composes it with
`yield from scoped("rustup", rustup(v))(host)` and a run is one
`run_waves` pass. The Ansible role's whole task list is that single deploy, and
its `defaults/main.yml` (plus `vars/Debian.yml`/`vars/RedHat.yml`) is
`RustupVars`.

The shape claim for this role (design doc §18.9, the `ruby` D9 shape): **one
`fact(FileExists)` barrier and up to two request waves.** Every *inter-task*
read the Ansible play took — the `rustup default | sed` active-toolchain probe,
the `cargo install --list` crate probe — is an idempotence read the shipped
operations already take inside themselves, so those need no barrier. But the
binary `stat` gate does: reemote plans a whole wave before applying it, so the
toolchain and crate requests — whose reads invoke `rustup`/`cargo` — must not be
planned against a host where the packages have not yet installed the binary. The
`FileExists` barrier closes the provisioning wave and defers those reads to a
wave that is only planned once the family's binary — `/usr/bin/rustup` on
Ubuntu, `/usr/bin/cargo` on RedHat — exists.

## 1. What it is, and where it came from

The role's tasks map onto reemote operations:

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `include_vars: vars/{{ ansible_os_family }}.yml` | per-family constants (`UBUNTU_REQUIREMENTS`/`REDHAT_REQUIREMENTS`) + an `apt`/`dnf` choice under one request name | recipe (D1) |
| `package: name={{ rustup_packages }}` (become) | `op(apt/dnf.packages, name="Install Rust build requirements", packages=…, sudo=True)` | covered |
| `stat: {{ home }}/.cargo/bin/rustup` + `when` gate | `fact(FileExists, TOOLCHAIN_BINS[family])` — the D4 barrier gating the toolchain/crate wave | deviation (D2/D4/D7) |
| `command: curl https://sh.rustup.rs -sSf \| sh -s -- -y` (env `RUSTUP_HOME`/`CARGO_HOME`) | `op(apt/dnf.packages, name="Install Rust packages", packages=("rustup",) / the AppStream set, sudo=True)` | deviation (D2) |
| `shell: rustup default \| sed …` probe + `register` + `when: active != desired` | subsumed by `rustup.toolchains`' own `RustupToolchains` read | deviation (D4) |
| `command: rustup default {{ rustup_default_version }}` | `op(rustup_mod.toolchains, name="Set default toolchain", toolchains=(default_version,), default=default_version)` — Ubuntu only | covered (D7) |
| `shell: cargo install --list \| awk … \|\| cargo install {{ item }}` loop | `op(cargo.packages, name="Install cargo crates", packages=cargo_crates)` | covered |
| `become_user: {{ rustup_user }}` block | dropped — the connecting user, per the inventory `privilege` section | deviation (D3) |
| empty `handlers/main.yml` | no checkpoint, nothing to notify | covered |

The migration surfaced **no new library gaps** — the `rustup` and `cargo`
modules and the `apt`/`dnf` package operations already cover every task.

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — nothing is templated. The Rust toolchain comes from
the distribution's own packages (D2), so the target needs egress to the distro
mirrors for the two package requests, to `static.rust-lang.org` for
`rustup toolchain install` (Ubuntu only, D7) and to `crates.io` for
`cargo install`; the `gcc`/`make` requirement packages are what the crate
builds compile with. SSH access to each Ubuntu or RedHat host with passwordless
sudo (or a `privilege` section in the inventory): both package requests carry
`sudo=True`, because reemote has no play-level `become`; the rustup/cargo
requests run unprivileged against the connecting user's own
`~/.rustup`/`~/.cargo`.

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
| `packages` | `tuple[str, ...] \| None` | `none` → the family table | *(none — replaces the curl-install task)* |
| `default_version` | `str` | `stable` (Ubuntu only, D7) | `rustup_default_version` |
| `cargo_crates` | `tuple[str, ...]` | `["fd-find", "ripgrep"]` | `rustup_cargo_crates` |

<!---

Precedence is `model defaults < inventory role mapping < overrides`. Both
package defaults are `null`, meaning "use the family table": Ubuntu gets
`curl, gcc, make, acl` requirements (`vars/Debian.yml`) and the `rustup` deb,
RedHat `curl, gcc, make` (`vars/RedHat.yml`) and the AppStream `rust`, `cargo`,
`rustfmt`, `clippy` set (D2); an explicit tuple overrides the table for every
host, an empty tuple skips the request. Because `dnf.packages` accepts
`<name>=<version>` specs, `packages` is also how a RedHat host pins its compiler
version (D7). An empty `cargo_crates` is the Ansible `when: … is defined` gate
— no request at all. Validation is fail-fast: `default_version` must be a
non-empty string, and `extra="forbid"` plus `resolve_vars`' binding report a
key that names no field — including upstream's `rustup_user`, which D3 drops (a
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
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # parks at the barrier
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/rustup.py
```

The `dry=True` pass previews wave 0 — both package requests' idempotence reads
materialize, naming exactly which packages would change — and then **parks at
the `FileExists` barrier** (`barrier: FileExists → unknown until run`), so the
toolchain and crate reads are never issued against a host that might not have
the binary yet. Nothing is mutated.

Both passes sit behind a read-only pre-deploy gate: `main` runs `apt-cache policy
rustup` on each Ubuntu host and drops any entry whose `Candidate:` names no
version — the deb ships only from 24.04 noble onward (D8), and jammy answers with
no stanza at all, so an ungated jammy host is the `apt` exit 100 the sweep hit as
class 43. RedHat is always kept, and a fleet with no target family at all still
runs its no-op deploy.

**Run the program twice.** The second run must report no change: the packages
are installed, the `RustupToolchains` read already answers "stable is the
default" (Ubuntu), and the crates are in `cargo install --list`. That is the
migration's idempotence claim, and the offline suite asserts it.

## 6. What it does

One deploy, up to two waves on every target host — the `FileExists` barrier
closes wave 0, wave 1 (the read-dependent requests) runs only once the binary is
there:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `apt/dnf.packages` (requirements) → `apt/dnf.packages` (the family's Rust packages) | the provisioning; each request's name dispatches per family (`dnf` on RedHat, `apt` on Ubuntu) under the same request name |
| — | `fact(FileExists, TOOLCHAIN_BINS[family])` | the D4 barrier: does the binary exist now that the packages landed it — `/usr/bin/rustup` on Ubuntu, `/usr/bin/cargo` on RedHat? In a dry pass the run previews wave 0 and parks here |
| 1 | `rustup.toolchains` (default, Ubuntu only) → `cargo.packages` (crates) | only emitted when the barrier answers true — their `RustupToolchains`/`CargoPackages` reads invoke the just-installed binaries |

There is **no checkpoint and no handler**: the role ships no `handlers/main.yml`
and nothing reads an outcome. A host outside the `"Ubuntu"`/`"RedHat"` target
families returns before its first `yield`, so it emits no requests, no barriers
and no report lines at all.

## 7. Transcript

From `tests/roles/test_rustup.py`, against the simulated Ubuntu (`ubuntu`) and
CentOS (`web1`) targets — one inventory, one `run_waves` pass each, captured with
`report.tree()`. The dry pass previews wave 0 and parks at the barrier
(`unknown until run`), so no toolchain or crate read is issued against a host
that may not have the binary yet:

```text
(root)
  wave 0
    ubuntu: Install Rust build requirements [changed: 4 package(s) to install]
    web1: Install Rust build requirements [changed: 3 package(s) to install]
    ubuntu: Install Rust packages    [changed: 1 package(s) to install]
    web1: Install Rust packages    [changed: 4 package(s) to install]
    barrier: FileExists → unknown until run
    barrier: FileExists → unknown until run
```

The apply runs wave 0, reads the barrier as true (the packages landed the
family's binary), then plans wave 1 — and here the per-family dispatch is
visible: `web1` asks `dnf` for the AppStream set instead of the `rustup` deb
(D2), and emits no `Set default toolchain` request at all (D7):

```text
(root)
  wave 0
    ubuntu: Install Rust build requirements [changed: 4 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install curl gcc make acl
    web1: Install Rust build requirements [changed: 3 package(s) to install]
        $ sudo dnf install -y curl gcc make
    ubuntu: Install Rust packages    [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install rustup
    web1: Install Rust packages    [changed: 4 package(s) to install]
        $ sudo dnf install -y rust cargo rustfmt clippy
    barrier: FileExists → True
    barrier: FileExists → True
  wave 1
    ubuntu: Set default toolchain    [changed: toolchain stable not installed, will install; default is unset, will set stable]
        $ rustup toolchain install stable
        $ rustup default stable
    web1: Install cargo crates     [changed: 2 package(s) to install]
        $ cargo install fd-find ripgrep
    ubuntu: Install cargo crates     [changed: 2 package(s) to install]
        $ cargo install fd-find ripgrep
```

The rerun — every read now answers "already there", no command is issued. No
line reports a change:

```text
(root)
  wave 0
    ubuntu: Install Rust build requirements [no change: all packages present]
    web1: Install Rust build requirements [no change: all packages present]
    ubuntu: Install Rust packages    [no change: all packages present]
    web1: Install Rust packages    [no change: all packages present]
    barrier: FileExists → True
    barrier: FileExists → True
  wave 1
    ubuntu: Set default toolchain    [no change: toolchains stable already installed; default already stable]
    web1: Install cargo crates     [no change: all packages present]
    ubuntu: Install cargo crates     [no change: all packages present]
```

The Alpine host (`db1` in the test inventory) appears in no tree: no record, no
request line, because the family guard returns before the first `yield`. The
RedHat wave is not only simulated — `sudo dnf install -y rust cargo rustfmt
clippy` and the `cargo install` crate wave were run live against a CentOS Stream
9 target, converging in two passes with the toolchain request absent.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The `include_vars` family dispatch becomes per-family constants plus an `apt`/`dnf` choice under one request name; the guard's target set is exactly `Ubuntu`/`RedHat` | upstream ships `vars/Debian.yml` and `vars/RedHat.yml` and CI-tests those families only; Archlinux/Darwin have no reemote equivalent (the family vocabulary is RedHat/Ubuntu/Alpine, the transport is SSH to Linux) and Alpine is unsupported upstream, so parity excludes it |
| D2 | Rust is provisioned by the **system packages** — the `rustup` deb on Ubuntu, the AppStream `rust`, `cargo`, `rustfmt` and `clippy` RPMs on RedHat — not by `curl https://sh.rustup.rs \| sh` | the home install lands `rustup`/`cargo` in `~/.cargo/bin`, off the non-login SSH exec PATH; an `op(env=…)` prefix reaches only the *sent* commands, not the operations' internal fact reads, so a home-installed rustup would fail every idempotence read with `CommandNotFoundError`. The distro package keeps the binaries on the PATH (the `examples/modules/rustup/provision_rustup.py` precedent). **Why RedHat has no `rustup` to ask for (verified live on CentOS Stream 9):** no Enterprise Linux 9 repository ships a `rustup` RPM — `dnf repoquery --enablerepo='*' rustup` and `repoquery --whatprovides usr/bin/rustup` both answer nothing across baseos, appstream, CRB, EPEL, EPEL-next and Remi (with `epel-release` installed and `epel`/`epel-next` enabled), the canonical EPEL9 mirror carries neither the package nor a provider of the file, and `sudo dnf install -y rustup` fails with `Unable to find a match: rustup`. AppStream does ship the compiler quartet and it provides `/usr/bin/cargo`, which is what the crate wave needs, so that is the family table — and it needs no extra repository at all |
| D3 | Everything runs as the **connecting user**; `rustup_user`/`become_user` is dropped (and rejected at resolution time) | reemote takes run-as identities from the inventory `privilege` section, never from a role variable; toolchains and crates install into the connecting user's `~/.rustup`/`~/.cargo` — where the role's own suffix defaults already pointed |
| D4 | The default-toolchain and crate requests sit behind a `fact(FileExists, TOOLCHAIN_BINS[family])` barrier the play did not have — `/usr/bin/rustup` on Ubuntu, `/usr/bin/cargo` on RedHat | reemote plans a whole wave before applying it, so those requests' internal `RustupToolchains`/`CargoPackages` reads (which invoke `rustup`/`cargo`) would run against a host where the binary is not yet installed; the barrier defers wave 1 until the packages have landed it, and a dry pass parks here rather than probing a fresh host |
| D5 | The requirement list keeps `curl`/`gcc`/`make` (+ `acl` on Debian-family) but the curl-install's own prerequisites are the package's dependency problem | the distro deb/rpm declares what it needs to run; what it does *not* declare is the compiler toolchain `cargo install` needs to build crates, so that part stays |
| D6 | Every elevated request carries `sudo=True` explicitly; the rustup/cargo requests stay unprivileged | the role relies on play-level `become` for packages and `become_user` for the rest; reemote has neither, and the per-user-home model (D3) means the toolchain requests must *not* elevate |
| D7 | The default-toolchain request is **Ubuntu-only**; `default_version` is not consulted on RedHat | upstream's `rustup_default_version` selects a rustup alias such as `stable`, and EL packaging has no equivalent mechanism — AppStream ships one compiler version at a time and installs no `rustup` binary, so `rustup.toolchains` would exit 127 there. A RedHat host pins its toolchain version through `packages` instead (`packages=("rust=1.98.1", "cargo=1.98.1")`; `dnf.packages` accepts `<name>=<version>` specs). The crate install runs on both families, since it needs only `cargo` |
| D8 | The Ubuntu package list is **not** release-gated: `UBUNTU_PACKAGES` asks for the `rustup` deb on every Ubuntu host, and the role takes no `LinuxDistribution` read to route around releases that lack it | the deb only ships from Ubuntu 24.04 noble onward — measured live, noble prints `Candidate: 1.26.0-5ubuntu0.1`, resolute `Candidate: 1.27.1-8`, and jammy (22.04) prints **nothing at all**, because an unknown package name gets no `apt-cache policy` stanza. On jammy the wave 0 `apt` request therefore exits 100 with `Unable to locate package rustup` (issue #123's class 43). Upstream had no such floor, since `curl https://sh.rustup.rs \| sh` (D2) runs on any release. Adding a release read would break the role's own shape claim — §18.9's *one* `FileExists` barrier (D4) — so the caller narrows the inventory instead: `examples/roles/rustup.py` probes `apt-cache policy rustup` and skips the blocked hosts, and `UBUNTU_RUSTUP_DEB_MAJOR` in `examples/modules/rustup/provision_rustup.py` shows the static-download route for an older Ubuntu |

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
* **Installing rustup via `sh.rustup.rs`.** Replaced by the system packages
  (D2); a caller who wants the upstream install can yield their own `act(Shell)`
  request before the role's toolchain wave in a composing deploy.
* **Rustup toolchain aliases on RedHat.** AppStream packages one compiler
  version and no `rustup` binary, so there is no alias to select (D7): pin the
  version through `packages`, or install `rustup` yourself and yield the
  `rustup.toolchains` request in your own deploy.

--->
