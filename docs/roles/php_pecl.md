# php_pecl — PHP PECL extension role

| | |
| --- | --- |
| Role | [`geerlingguy.php-pecl`](https://github.com/geerlingguy/ansible-role-php-pecl) |
| Module | [`reemote.roles.php_pecl`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/php_pecl.py) |
| Example | [`examples/roles/php_pecl.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/php_pecl.py) |
| Target | **Ubuntu** and **RedHat** — hosts in those two OS families |
| Variables | the entry's `php_pecl` role mapping → `PhpPeclVars` |

<!---
| Waves | 1–2 (the request + first act close wave 0; each further act closes its own) |
| Outputs | none — the body returns `None` on every path |
| Extra deps | none — the role renders nothing |
| Offline test | [`tests/roles/test_php_pecl.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_php_pecl.py) |

`php_pecl` installs PECL extensions with the `pecl` command the host already
has — the two tasks the upstream role has, and nothing else: no config file, no
service, no handler.

This is the **shortest** migration in the PHP family. Upstream's whole task list
is an `include_vars` that resolves a single package name, one gated `package`
task, and one `shell:` task looped over a list. There is no `handlers/main.yml`
to reach into (unlike its `php-mysql` sibling), so there is no `checkpoint` and
no notification set — the loop of extension installs is simply the tail of the
stream, each one an `act(Shell)` barrier:

```python
hv = v.for_host(host)
if host.family not in TARGET_FAMILIES:
    return
if hv.install_pecl:                                     # the only request (D3)
    yield from install_package(host.family, hv.package or PECL_PACKAGE)(host)
for extension in hv.extensions:                         # one act per item (D4)
    result = yield act(Shell, command=pecl_install_command(hv, extension),
                       name=extension_install_name(extension), sudo=True)
    if not pecl_succeeded(result["stdout"]):            # the stdout gate (D6)
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])
```

There is no `fact(LinuxDistribution)` barrier either: the upstream `include_vars`
resolved one variable, the package name, and every branch reachable on a target
family agrees on `php-pear`, so the read would be an action with no consequence
(D1, D2).

## 1. What it is, and where it came from

| Ansible task | reemote target | Status |
| --- | --- | --- |
| `include_vars` with `with_first_found: [distribution-major, distribution, os_family]` | the body's opening family check + one frozen `PECL_PACKAGE` constant | recipe (D1) |
| `vars/Debian-8.yml`'s `php_pecl_package: php-pecl` | out of scope — unreachable on Ubuntu/RedHat; reachable as the `package` override | scoped out (D1) |
| `package: name={{ php_pecl_package }}` (`when: php_pecl_install_pecl`) | `op(apt.packages, …)` on Ubuntu, `op(dnf.packages, …)` on RedHat, under the upstream task name | covered (D3) |
| `shell: "yes '' \| pecl install {{ item }}"` + `register: pecl_result` | one `act(Shell, …)` barrier per extension; the body reads its `Result` | barrier (D4) |
| `changed_when: pecl_result is succeeded` | an `act` records no report entry, so nothing reports changed | deviation (D5) |
| `failed_when: not (('already installed' in stdout) or ('install ok:' in stdout))` | `pecl_succeeded(stdout)` checked in-body; otherwise `CommandError` | deviation (D6) |
| raw `{{ item }}` interpolation into `shell:` | `shlex.quote` on the extension name | deviation (D7) |
| the `geerlingguy.php` Galaxy dependency | an operator prerequisite (compose `php` first, or set `install_pecl: true`) | deviation (D8) |
| the role's implicit variable assumptions | pydantic validation on `PhpPeclVars` | deviation (D9) |

No library gap blocked this migration, so none was filed: reemote has no
command *operation*, so the looped `shell:` task becomes `act(Shell)` barriers —
the same resolution `logstash`'s `logstash-plugin install` loop and every other
command-bodied role reached. The `Result` is data, so the body applies
upstream's own `failed_when` predicate itself.

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — the role ships no templates and renders nothing; the
command is one f-string.

SSH access to each target host with the key named in its `connection`, and
passwordless sudo (or a `privilege` section in the inventory): the package
request and every extension act carry `sudo=True`, because installing a PECL
extension writes into the system PHP extension directory — the role's README runs
the whole play with `become`.

**A toolchain is a prerequisite, not part of the role.** Building a C extension
(`redis`, `xdebug`, `apcu`, …) runs `phpize`/`configure`/`make` behind `pecl`, so
`php-dev` and a compiler must already be present — upstream supplies them with
its molecule `build-essential`/`@Development tools` pre-tasks and its
`geerlingguy.php` dependency. This role installs none of that; see D8. The
example mirrors the molecule shape: it plans one small package request ahead of
the role, so the demo run stages its own build prerequisites.

## 3. Variables

`PhpPeclVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `php_pecl`
role mapping, so Ansible's `php_pecl_install_pecl` is simply `install_pecl`
there.

--->

::: reemote.roles.php_pecl
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - php_pecl

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `install_pecl` | `bool` | `false` — gates the only request (D3) | `php_pecl_install_pecl` |
| `package` | `str \| None` | `None` (`php-pear`) | `php_pecl_package` |
| `install_command` | `str` | `"pecl install"` | `php_pecl_install_command` |
| `extensions` | `tuple[str, ...]` | `()` | `php_pecl_extensions` |

<!---

Precedence is `model defaults < inventory role mapping < overrides>`. Validation
is fail-fast, before any host is contacted (D9): `install_command` must be a
single non-empty shell line, every `extensions` entry a non-blank word with no
whitespace, and `extra="forbid"` plus `resolve_vars`' binding report a key that
names no field.

### 3.1 The family dispatch

| Family | Package (no override) | Install op | Extension command |
| --- | --- | --- | --- |
| Ubuntu | `php-pear` | `apt.packages` | `yes '' \| pecl install <ext>` |
| RedHat | `php-pear` | `dnf.packages` | `yes '' \| pecl install <ext>` |

The package name is the same string on both families — which is *why* there is
no distribution barrier (D2). The two families differ only in which manager the
gated `package:` task resolves to (D3); the `shell:` loop is byte-identical
everywhere.

## 5. Run it

The role is library code; `examples/roles/php_pecl.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json` from the current working directory,
resolves the role's variables (with call-site `overrides` that turn the inert
default into the upstream molecule's `install_pecl: true, extensions: [redis]`),
builds the deploy from the `php_pecl` factory and drives it with `run_waves` — a
`dry=True` preview, then the apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, scoped, validate_inventory
from reemote.roles import PhpPeclVars, php_pecl

def build_prereqs(host):                        # molecule's pre-task, in one request
    ...  # one apt.packages/dnf.packages request for the family's build packages

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(PhpPeclVars, "php_pecl", inventory,
                            overrides={"install_pecl": True, "extensions": ["redis"]})

    def deploy(host):
        yield from scoped("build", build_prereqs)(host)   # the toolchain comes first
        yield from scoped("php_pecl", php_pecl(vars_set))(host)

    report, _hosts = await run_waves(inventory, deploy, dry=True)  # preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)           # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/php_pecl.py
```

The `dry=True` pass plans the gated package request and then parks at the first
extension barrier (`barrier: Install PECL libaries (redis) → unknown until run`)
— no `pecl` command runs during the preview.

**Shared demo hosts.** Building an extension is slow and needs the toolchain
described in §2, so the example stages it: `scoped("build", build_prereqs)`
plans one package request (`build-essential`/`php-dev` on Ubuntu,
`gcc`/`make`/`php-devel` on RedHat) ahead of the role, mirroring molecule's
pre-task. On a host where that request cannot land, the `pecl` build fails,
prints no success marker, and the role raises `CommandError` naming the command —
the correct, noisy version of upstream's silent `failed_when`.

**Run the program twice.** The second run's *report* changes nothing (the package
is installed and an `act` records nothing), but the extension command still runs
again — `pecl` itself answers `already installed`. That is the migration's
faithfulness claim, and the offline suite asserts the doubled `ran_shells` with
an empty `changed_entries` on both families (D5).

### 5.1 Composing this role

`examples/roles/php_pecl.py` runs `php_pecl` on its own. To use it as a
*component* of a larger deploy, see
[`examples/roles/composing_roles.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/composing_roles.py):
a parent per-host generator embeds the role with
`yield from scoped("php_pecl", php_pecl(v))(host)`. The role publishes no
outputs — nothing in the corpus consumes any — so it returns `None` on every
path, the family-guard one included. Composing it *after* `php` (or `repo_remi`
on RedHat) is the deployment that mirrors the upstream dependency chain (D8).

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is not
appended — so the wave count is **host-dependent**:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | (only on the `install_pecl` gate) the family's `apt.packages`/`dnf.packages` install, then the **first** extension `act(Shell)` | the request is the role's only log line; the act is the barrier that closes this wave (whether or not a request precedes it) |
| 1..*n* | one `act(Shell)` per remaining extension | each act closes its own wave; a host with one extension has no wave 1 at all |

Two ordering facts are load-bearing:

* **There is no checkpoint.** The role ships no handlers, so unlike
  `php_mysql` there is no `notify` to read and no `changed_hosts` step — the
  acts are the tail.
* **The acts run on every pass, converged included.** `pecl install` of an
  already-installed extension is how upstream reported "changed" forever; the
  `already installed` marker is what the body reads to call it a success (D5,
  D6). A build that prints neither marker raises `CommandError` before the next
  extension runs.

A host whose `host.family` is neither `"Ubuntu"` nor `"RedHat"` returns before
its first `yield`, so it emits no requests, no barriers and no report lines at
all — including Alpine, which the upstream role never supported.

## 7. Transcript

From `tests/roles/test_php_pecl.py::test_tree_snapshot_both_families`, against
a simulated Ubuntu host (`install_pecl: true, extensions: [redis, apcu]`) and a
simulated Rocky host (`extensions: [redis]`). Fresh Ubuntu host, first pass:

```text
(root)
  wave 0
    ubuntu: Ensure pecl is installed (if configured) [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php-pear
    barrier: Install PECL libaries (redis) → {'exit_status': 0, 'stdout': 'redis extension already installed', 'stderr': ''}
  wave 1
    barrier: Install PECL libaries (apcu) → {'exit_status': 0, 'stdout': 'apcu extension already installed', 'stderr': ''}
```

The rerun — the package request converges, but **both extension commands run
again** (their barriers are identical to the first pass, only the install line
reports `no change`):

```text
(root)
  wave 0
    ubuntu: Ensure pecl is installed (if configured) [no change: all packages present]
    barrier: Install PECL libaries (redis) → {'exit_status': 0, 'stdout': 'redis extension already installed', 'stderr': ''}
  wave 1
    barrier: Install PECL libaries (apcu) → {'exit_status': 0, 'stdout': 'apcu extension already installed', 'stderr': ''}
```

The RedHat first pass differs only in the module line — the static
`vars/RedHat.yml` name through `dnf`:

```text
(root)
  wave 0
    rocky: Ensure pecl is installed (if configured) [changed: 1 package(s) to install]
        $ sudo dnf install -y php-pear
    barrier: Install PECL libaries (redis) → {'exit_status': 0, 'stdout': 'redis extension already installed', 'stderr': ''}
```

With `install_pecl: false` (the default) there is no package request at all:
wave 0 holds only the first extension's barrier. With the fully-default
variables (no package, no extensions) the host emits zero records and prints an
empty tree. An Alpine host appears in no tree: no barrier record, no request
line.

**Live-run note (2026-11-29).** A two-pass run against the shipped Ubuntu 24.04
demo host (`supervisor@192.168.0.181`) exercised both gates: with the toolchain
staged, `pecl install redis` built, printed `install ok:`, and the second pass
re-ran it to an `already installed` marker with no report change; `php-pear` and
the built extension were then restored off the host.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The `include_vars` `with_first_found` chain collapses to one frozen `PECL_PACKAGE` | on both target families the first matching file (`Ubuntu.yml`/`RedHat.yml`) says `php-pear`; the EOL `Debian-8.yml` (`php-pecl`) is unreachable on a target release and is scoped out, reachable instead as the `package` override |
| D2 | No `LinuxDistribution` barrier | a role that resolved a per-version package name (`php_mysql`) needs the facts; this one's answer is the same string everywhere, so the read would be an action with no consequence |
| D3 | The generic `package:` module becomes the family's own manager | `apt.packages` on Ubuntu, `dnf.packages` on RedHat, both under the upstream task name `Ensure pecl is installed (if configured)`; the Ansible `when: php_pecl_install_pecl` gate lives at the call site, not on the request |
| D4 | The extension loop becomes in-stream `act(Shell)` barriers, and the `notify` becomes nothing | reemote has no command *operation*; the role ships no `handlers/main.yml`, so there is no notification set to feed and the acts are simply the tail (the `logstash` precedent) |
| D5 | `changed_when: pecl_result is succeeded` is dropped | Ansible truthiness on the registered dict is always true — the task reported changed on every run. An `act` records no report entry, so nothing reports it; the visible behaviour (the command runs every pass) is unchanged |
| D6 | `failed_when` becomes the stdout-marker test alone | Ansible's `failed_when` *replaces* the return-code gate: an exit 1 printing `install ok:` succeeded for the play. The body reproduces exactly that predicate and raises `CommandError` otherwise, carrying the real exit status and stderr |
| D7 | The extension name is shell-quoted | the `yes ''` half is byte-identical; quoting removes a word-splitting hazard for a name the field validator rejects outright anyway |
| D8 | `pecl` must already be on the host | upstream expresses it as a Galaxy dependency on `geerlingguy.php`, which reemote cannot install: `php` is Ubuntu-only while this role must run its RedHat branch too (the `php_mysql` conclusion). Compose `php` first, or set `install_pecl: true` |
| D9 | The role's implicit variable assumptions become pydantic validation | `install_command` must be a single shell line, every `extensions` entry a non-blank word, and a bad value raises `ValidationError` — a `ValueError`, so the runner maps it — before any host is contacted |

## 9. Scoped out

* **Non-target families.** Alpine (never supported upstream — no
  `vars/Alpine.yml`, no `apk` package, absent from the CI matrix) is guarded
  out. Plain **Debian** hosts ride the same `Debian.yml` path upstream, but the
  agreed migration target is the Ubuntu and RedHat families, so a
  `"Debian"`-declared host is guarded out too; extending `TARGET_FAMILIES` is a
  one-constant change since Ubuntu already carries the Debian branch.
* **The full PHP dependency.** This role installs only extensions, like
  upstream. PHP itself, the PEAR/PECL channel and the compiler are the `php`
  (and `repo_remi`) roles' work; composing them is the equivalent of the role's
  `dependencies: [{role: geerlingguy.php}]` meta entry.
* **The `pecl` package install on old Debian.** The `Debian-8.yml`
  `php_pecl_package: php-pecl` spelling is unreachable on a target release; an
  operator who needs it sets `package: php-pecl` rather than the role carrying a
  per-version table.
* **Channel/version pinning.** Upstream installs whatever `pecl install <ext>`
  resolves to (latest stable); pinning a specific version or a
  `channel/package-version` string is left to the `extensions` entry itself,
  exactly as upstream's free-form list allowed.

--->
