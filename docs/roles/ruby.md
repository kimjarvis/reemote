# ruby — Ruby runtime and gems role

| | |
| --- | --- |
| Role | [`geerlingguy.ruby`](https://github.com/geerlingguy/ansible-role-ruby) |
| Module | [`reemote.roles.ruby`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/ruby.py) |
| Runner | [`examples/roles/ruby.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/ruby.py) |
| Target | **Ubuntu, RedHat** — the two families upstream ships a `setup-*.yml`/`vars/*.yml` pair for; no Alpine file exists, so no Alpine target |
| Variables | the entry's `ruby` role mapping → `RubyVars` |

<!---
| Waves | `0`–`1` — one `FileExists` barrier: wave 0 provisions, wave 1 runs the gem loop |
| Outputs | none — the deploy returns `None`; no other role reads ruby's results |
| Extra deps | **none** — the role ships no template and reads no YAML |
| Offline test | [`tests/roles/test_ruby.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_ruby.py) |
| Factory | plain (non-`async`) — the runner calls `ruby(v)`; the one barrier lives inside the deploy body, so the factory reads no machine state and there is no factory IO |

`ruby` installs Ruby on Ubuntu and RedHat hosts and then ensures a list of
gems: the `ruby_packages` install — with the gated cache refresh on the apt half
and the package group on the dnf half — the rubygems package, the
`/etc/profile.d` script that puts the user gem `bin` directory on `$PATH`,
Bundler, and the `ruby_install_gems` loop — version pins, scopes and bindirs
alike. The role has no handlers and no command/shell tasks; its one read of
the machine is the `gem`-binary probe that gates the loop, so the stream is
the `pip` shape on either family: a `fact` barrier between the provisioning
wave and the gems.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with `yield from scoped("ruby", ruby(v))(host)`
and a run is one `run_waves` pass. The Ansible role's whole task list is that
single deploy, and its `defaults/main.yml` is `RubyVars`.

```python
yield from install(hv, profile)(host)  # wave 0 — the family's ruby packages,
    # rubygems, the package group on the dnf half, the profile script
# barrier: FileExists("/usr/bin/gem") — then wave 1 — Bundler, gems
```

## 1. What it is, and where it came from

The role's tasks map onto reemote operations plus one barrier:

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `include_vars: {{ os_family }}.yml` + `set_fact: ruby_packages` | the frozen per-family `FAMILIES` profiles at the top of the module, picked by the inventory family and reachable through the `packages` variable (D2); the family dispatch is the body's opening guard | recipe (D2) |
| `apt: update_cache=true cache_valid_time=86400` (Debian) | folded into `apt.packages(update=True, cache_valid_time=86400)` — gated on the `AptUpdateStamp` fact, and only on the apt half (D1) | covered (D1) |
| `apt:`/`yum:` `name={{ ruby_packages }}` + the second install of `ruby_rubygems_package_name` | two requests through the family's installer — `apt.packages` on Ubuntu, `dnf.packages` on RedHat — the second for `rubygems_package`, defaulted per family (D3/D4) | covered (D3) |
| the `'@development tools'` entry of `vars/RedHat.yml`'s list | its own `dnf.group` request, named exactly as `dnf group list` prints it and idempotent through the `DnfGroups` fact (D11) | covered ([#83](https://github.com/kimjarvis/reemote/issues/83) shipped) |
| `include_tasks: setup-RedHat.yml` (one `yum:` over that list) | the RedHat profile: the two `dnf.packages` requests and the group request above | covered |
| `set_fact: ruby_rubygems_package_name=rubygems-integration` (Ubuntu trusty) | dead branch — 14.04 is EOL; the override channel survives as the field | scoped out (D4) |
| `copy: src=rubygems.sh dest=/etc/profile.d/rubygems.sh mode=0644` | `files.install(content=RUBYGEMS_PROFILE_SH, …)` — the file's bytes ship as a constant, shared by both families | recipe (D5) |
| `gem: name=bundler user_install=false` (when `ruby_install_bundler`) | `gem.packages(("bundler",), user_install=False, sudo=True)`, gated by the `install_bundler` field | covered |
| `gem: …` looped over `ruby_install_gems` with `become_user` | **one `gem.packages` request per item**, scope and privilege per `user_install` (D6/D7), behind the `FileExists`-for-`gem` barrier (D9) | recipe (D6/D7/D9) |
| `include_tasks: install-from-source.yml` (default-false) | `install_from_source=True` raises at variable resolution; the sub-knobs are not fields (D8) | scoped out (D8) |
| (no `vars/Alpine.yml`, no Alpine branch) | an Alpine host returns before its first `yield` — the guard, not a missing `include_vars` file, is what silences it | out of scope |

The Ubuntu migration itself needs no new library surface: the one gap the audit
found — no `gem` module — shipped as issue #57, and zero tickets were filed for
the tasks above.

Nor does the RedHat half any more. Its one gap was the package group:
`dnf.packages` decides `changed` from the installed-packages fact, which never
reports a group, so `"Development Tools"` could not ride it (it would re-issue
on every run and fail besides). [Issue #83](https://github.com/kimjarvis/reemote/issues/83)
shipped the `dnf.group` operation those group facts were added to serve — it
reads `DnfGroups`, the installed-*names* fact — so the group is a mapped request
rather than a workaround, and dropping it back to an `act(Shell, ...)` is no
longer on the table.

What `vars/RedHat.yml` actually carries is four entries — `ruby`, `ruby-devel`,
`{{ ruby_rubygems_package_name }}` (whose upstream default is `rubygems`) and
`'@development tools'` — verified against a CentOS Stream 9 host, where all
three package names exist in `appstream` and `rubygems.noarch` is the package
that ships `/usr/bin/gem`. The two runtime names and the rubygems name are the
RedHat profile's `packages` and `rubygems_package`; the `@` entry becomes its
own variable, because a package list cannot carry a group (D11).

## 2. Install

```bash
pip install reemote           # no extra: no Jinja2, no PyYAML
```

This role needs **no** `reemote[templates]` extra: it ships no template and
reads no YAML (the `php`/`pip` precedent). SSH access with the key named in
each `connection`, and passwordless sudo (or a `privilege` section) for the
root-owned requests: the package installs, the package group, the profile
script and every system-scope gem carry `sudo=True`; a user-scope gem install
runs unprivileged as the login user.
--->

::: reemote.roles.ruby
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - ruby

**Variables:**

### Role variables (`defaults/main.yml`)

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `packages` | `tuple[str, …] \| None` | `None` — the family's `vars` list: `ruby-full`, `ruby-dev`, `build-essential`, `autogen`, `autoconf`, `libtool` on Ubuntu (`vars/Debian.yml`), `ruby`, `ruby-devel` on RedHat (D2) | `ruby_packages` |
| `rubygems_package` | `str \| None` | `None` — the family's provider: `ruby-rubygems` on Ubuntu (re-defaulted from the role's `rubygems`, which has no candidate on a current Ubuntu), `rubygems` on RedHat, upstream's own default (D3) | `ruby_rubygems_package_name` |
| `development_group` | `str \| None` | `None` — the family's group: `Development Tools` on RedHat, no group on Ubuntu. A name installs that group instead; `""` installs no group (D11) | (the `'@development tools'` entry of `ruby_packages`) |
| `install_bundler` | `bool` | `true` | `ruby_install_bundler` |
| `install_gems` | `tuple[GemSpec, …]` | `()` — each a bare name or a `{name, version, user_install, bindir}` mapping | `ruby_install_gems` |
| `install_from_source` | `bool` | `false` — `true` raises before any host is contacted (D8) | `ruby_install_from_source` |

### `ruby_install_gems` entries (`GemSpec`)

| Field | Type | Default | Ansible equivalent |
| --- | --- | --- | --- |
| `name` | `str` | required, non-empty | `item.name \| default(item)` |
| `version` | `str \| None` | `null` — rendered in reemote's `<pkg>=<version>` pin spelling, translated to gem's `<pkg>:<version>` token (D6) | `item.version \| default(omit)` |
| `user_install` | `bool` | `true` — the Ansible `gem` module's own default; `false` installs system-wide with escalation (D7) | `item.user_install \| default(omit)` |
| `bindir` | `str \| None` | `null` — where gem places the gems' executables | `item.bindir \| default(omit)` |

<!---
## 5. Run it

The role is library code; `examples/roles/ruby.py` is the runnable artifact —
a standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the
role's variables (the defaults overlaid with the entry's `ruby` role mapping,
then the call-site `overrides`), builds the deploy from the `ruby` factory and
drives it with `run_waves` — a `dry=True` preview, then the real apply —
printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import RubyVars, ruby

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(
        RubyVars, "ruby", inventory,
        overrides={"install_gems": [
            {"name": "rake", "version": "13.2.1", "user_install": False},
            "colorize",
        ]},
    )
    deploy = ruby(vars_set)                                              # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)         # parks at the barrier
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)                   # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/ruby.py
```

The call-site `RUBY_OVERRIDES` turn on the `install_gems` loop with a
version-pinned system gem and a bare user-scope gem, so the demonstration
exercises the whole stream — the package installs, the package group on the
dnf half, the profile script, Bundler and the loop — and not just the
interpreter install.

**The dry preview parks at the barrier.** `dry=True` plans wave 0 on both
targets — with the real change verdicts, because planning reads facts — and
then stops at `barrier: FileExists → unknown until run`, reading nothing and
applying nothing (the `pip` precedent).

**Run the program twice.** The second run must report no change: the packages
are installed, the cache stamp is fresh on the apt half, the package group
reads back as installed on the dnf half, the profile script already holds its
content, and every gem — in its chosen scope — is already present at its
requested version. That is the migration's idempotence claim, and the offline
suite asserts it on both families.

## 6. What it does

One deploy, two waves at most. The `FileExists` barrier closes wave 0, and the
gem loop only enters wave 1 when the answer is yes, so the shape below is what
the test pins:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `install`: the family's installer over the family's list — `apt.packages(packages, update=True, cache_valid_time=86400)` on Ubuntu, `dnf.packages(packages)` on RedHat (D1) — then the rubygems install, then `dnf.group` on the RedHat half only (D11), then `files.install(RUBYGEMS_PROFILE_SH, …)` | every value is frozen from the resolved variables and the host's `FAMILIES` profile — the role's other mid-play reads were OS facts the two paths do not need |
| — | `fact(FileExists, "/usr/bin/gem")` | gates the gem loop (D9): each `gem.packages` request reads the `GemPackages` fact *while being materialized*, and a `dry` pass materializes the whole wave before anything is applied, so on a host that starts without `gem` the loop's `gem list --local` would exit 127. `GEM_BIN` is the same path on either family — `ruby-rubygems` and `rubygems` both ship `/usr/bin/gem` |
| 1 | the optional `gem.packages(("bundler",), user_install=False)`, and per loop item one `gem.packages` request | only emitted when the barrier answers yes; with no handler and no outcome read a checkpoint would report to nobody (§4.3) |

Three rules are load-bearing:

* **The barrier, not task order, keeps `gem` provable.** Ansible sequenced the
tasks and trusted the binary to exist by the time the loop ran (D9). The
barrier's `no` answer defers the loop to the next invocation — on a live host
wave 0's own apt install has usually landed it by the time the barrier reads;
a `rubygems_package` override that ships no binary simply leaves the loop
unrun rather than crashing the run.
* **One request per loop item (D6).** The per-item knobs (`version`,
  `user_install`, `bindir`) are call-level scalars on `gem.packages`, so
  batching across different scopes would be wrong; one request per item mirrors
  the role's one-task-per-loop-iteration exactly and keeps each item's log line
  distinct.
* **Scope decides privilege (D7).** A `user_install` item runs unprivileged as
  the inventory's login user — the account the role's `become_user` defaulted
  to — and lands in that user's own gem directory; a system-scope item carries
  `sudo=True` because the system store is root-owned.

A host whose `family` is not in `FAMILIES` — an Alpine host, the third family a
shared inventory carries and the one upstream has no `vars/Alpine.yml` for —
returns before its first `yield`: no requests, no barriers, no report lines. The
guard runs *before* the variables are resolved for the host, so a skipped host
never even binds its mapping.

## 7. Transcript

From `tests/roles/test_ruby.py::test_tree_snapshot`, against the simulated
Ubuntu and RedHat hosts (nothing installed, cache stale, no `gem` binary yet)
plus an Alpine host the role never touches. Fresh hosts, provisioning pass —
note that the engine interleaves the two targets per request, that `centos`
carries no `apt` line and one line more than `web1`, and that the loop defers:

```text
(root)
  wave 0
    web1: Install ruby and other required dependencies. [changed: apt update; 6 package(s) to install]
        $ sudo apt-get update
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install ruby-full ruby-dev build-essential autogen autoconf libtool
    centos: Install ruby and other required dependencies. [changed: 2 package(s) to install]
        $ sudo dnf install -y ruby ruby-devel
    web1: Install rubygems.        [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install ruby-rubygems
    centos: Install rubygems.        [changed: 1 package(s) to install]
        $ sudo dnf install -y rubygems
    web1: Add user installed RubyGems bin directory to global $PATH. [changed: content /etc/profile.d/rubygems.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-df1e80eae4cae341/content
        $ sudo sh -c 'mkdir -p /etc/profile.d && cp /tmp/reemote-install-df1e80eae4cae341/content /etc/profile.d/rubygems.sh && chmod 644 /etc/profile.d/rubygems.sh && rm -rf /tmp/reemote-install-df1e80eae4cae341'
    centos: Install the Development Tools package group. [changed: dnf group Development Tools not installed, will install]
        $ sudo dnf group install -y --setopt=group_package_types=mandatory 'Development Tools'
    centos: Add user installed RubyGems bin directory to global $PATH. [changed: content /etc/profile.d/rubygems.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-df1e80eae4cae341/content
        $ sudo sh -c 'mkdir -p /etc/profile.d && cp /tmp/reemote-install-df1e80eae4cae341/content /etc/profile.d/rubygems.sh && chmod 644 /etc/profile.d/rubygems.sh && rm -rf /tmp/reemote-install-df1e80eae4cae341'
    barrier: FileExists → False
    barrier: FileExists → False
```

Once `/usr/bin/gem` exists — on a live host, wave 0's own rubygems install has
landed it by the time the barrier reads, on either family — the loop follows in
wave 1, and wave 0 converges, the group line among it:

```text
(root)
  wave 0
    web1: Install ruby and other required dependencies. [no change: apt update skipped, cache is fresh; all packages present]
    centos: Install ruby and other required dependencies. [no change: all packages present]
    web1: Install rubygems.        [no change: all packages present]
    centos: Install rubygems.        [no change: all packages present]
    web1: Add user installed RubyGems bin directory to global $PATH. [no change: content already up to date (/etc/profile.d/rubygems.sh)]
    centos: Install the Development Tools package group. [no change: dnf group Development Tools is already installed]
    centos: Add user installed RubyGems bin directory to global $PATH. [no change: content already up to date (/etc/profile.d/rubygems.sh)]
    barrier: FileExists → True
    barrier: FileExists → True
  wave 1
    web1: Install Bundler.         [changed: 1 package(s) to install]
        $ sudo gem install --no-user-install bundler
    centos: Install Bundler.         [changed: 1 package(s) to install]
        $ sudo gem install --no-user-install bundler
    web1: Ensure gem rake is installed. [changed: 1 package(s) to install]
        $ sudo gem install --no-user-install rake:13.2.1
    centos: Ensure gem rake is installed. [changed: 1 package(s) to install]
        $ sudo gem install --no-user-install rake:13.2.1
    web1: Ensure gem colorize is installed. [changed: 1 package(s) to install]
        $ gem install --user-install colorize
    centos: Ensure gem colorize is installed. [changed: 1 package(s) to install]
        $ gem install --user-install colorize
```

The `colorize` line runs `$ gem install --user-install colorize` with no
escalation — the user-scope item's own privilege choice (D7) — while its `rake`
neighbour names gem's `rake:13.2.1` token, translated from the request's
`rake=13.2.1` pin (D6). A further rerun reports no change on either wave of
either host, and the Alpine host appears in no tree: no record at all.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The `apt: update_cache` task (with `cache_valid_time: 86400`) folds into the first Ubuntu install as `update=True, cache_valid_time=86400`, and the RedHat install runs with no refresh kwarg | the `git` precedent: the refresh exists only to serve the install, and the `AptUpdateStamp` gate reproduces Ansible's `cache_valid_time` semantics — which `setup-RedHat.yml` never asked for, so the refresh is a per-profile field rather than an argument on the shared request |
| D2 | `include_vars` + the `Define ruby_packages` `set_fact` collapse to the frozen per-family `FAMILIES` profiles | the `include_vars: {{ os_family }}.yml` dispatch is a table lookup on the inventory family (the `htpasswd`/`clamav` idiom); the `ruby_packages` override channel survives as the `packages` field, `None` meaning "take the family's list" |
| D3 | The default `rubygems_package` is per family — `ruby-rubygems` on Ubuntu, `rubygems` on RedHat | on a current Ubuntu (verified on 24.04) the `rubygems` name has **no installation candidate**, while `ruby-rubygems` is the deb that ships `/usr/bin/gem`; on CentOS Stream 9 (verified) it is the reverse — `rubygems` is both upstream's default and the package that ships the binary. The profile answers, the field keeps the override |
| D4 | The Ubuntu-trusty `set_fact` (`rubygems-integration`) has no counterpart | 14.04 is long EOL and the default path on any supported release is what the field already defaults to |
| D5 | `copy: src=rubygems.sh` becomes `files.install` with the content frozen as a constant | reemote roles ship no `files/` tree; idempotence is content-only, exactly what the role's fixed content needs (a mode-only drift is `files.file`'s job, which the role never needed either) |
| D6 | The `gem` loop runs as **one `gem.packages` request per item**, pins spelled `<pkg>=<version>` | the per-item knobs (`version`, `user_install`, `bindir`) are call-level scalars; `gem.packages` translates reemote's shared pin spelling to gem's own `<pkg>:<version>` token |
| D7 | `become: true` + `become_user: ruby_install_gems_user` becomes scope plus privilege, and `ruby_install_gems_user` is not a variable | a `user_install` item runs unprivileged as the inventory's login user — the account the role's `become_user` defaulted to — and a system item carries `sudo=True`; reemote takes run-as users from the inventory, never from an operation |
| D8 | `ruby_install_from_source` is scoped out: the boolean fails fast, the sub-knobs are not fields | a Phase 0 default-path decision — setting `install_from_source` raises before any host is contacted, and a mapping with `ruby_version`/`workspace` gets a `RoleVarsError` naming the valid keys |
| D9 | The gem loop sits behind a `fact(FileExists, "/usr/bin/gem")` barrier the play did not have | reemote materializes each `gem.packages` request — running its `GemPackages` fact read — while planning, and a `dry` pass materializes the whole wave before anything is applied, so on a host that starts without `gem` the loop's `gem list --local` exits 127; the barrier defers the loop until the binary provably exists, and its `no` answer defers to the next invocation rather than dropping work |
| D10 | Every root-owned request carries `sudo=True`; the family guard is the body's opening `if`, ahead of the variable binding; variable validation is pydantic | wave-model shape changes (§17): the role relied on play-level `become`; an off-target host emits nothing at all; bad values raise before any host is contacted |
| D11 | `vars/RedHat.yml`'s `'@development tools'` entry becomes its own `dnf.group` request and its own `development_group` variable — a request Ubuntu never emits | a package list cannot carry a group, and `dnf.packages` gates on the installed-packages fact, which never reports one; `dnf.group` reads `DnfGroups` instead, so the line converges (`dnf group Development Tools is already installed`). The name must be spelled as `dnf group list` prints it — on EL9 `Development Tools`, whose *id* is `development` — because an id would never match the installed-names read and would re-fire every run. Upstream kept it inside `ruby_packages` only because `yum` took one list. Unset takes the family's group, a name installs that group, `""` — how an operator edited the entry out — installs none; and it is inert on Ubuntu, the `apache.enable_repos` precedent for a family-inert variable |

## 9. Scoped out

* **The build-from-source branch** (`install-from-source.yml`: `yum` build
  packages, the `stat` marker, `get_url`, `unarchive`, `command:` make loop,
  the symlinks): a Phase 0 decision — the default path is the package install.
  Setting the flag fails at resolution rather than silently skipping (D8).
* **Alpine** (and every other platform upstream's `meta` names but ships no
  `vars/*.yml` for): there is no branch to migrate, so `include_vars` had
  nothing to dispatch to and the reemote role has nothing to install. An Alpine
  host returns at the family guard — the same silence the RedHat half used to
  get before `dnf.group` shipped.
* **`ruby_install_gems_user`** as a knob: the login user *is* the run-as
  account for a user-scope install (D7); pointing gems at some other account's
  tree is what the `gem_home`/`gem_path` overrides on `gem.packages` are for.
--->
