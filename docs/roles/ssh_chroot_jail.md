# ssh_chroot_jail — SSH chroot jail role

Builds an OpenSSH chroot jail for a group of users.

Adapted from Ansible role: [`geerlingguy.ssh-chroot-jail`](https://github.com/geerlingguy/ansible-role-ssh-chroot-jail)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | 7 on a fresh jail / 3 converged — waves 1 and 4 each drop out when their own gate is satisfied, so the count is the host's |
| Outputs | none — the deploy returns `None`, including on the family guard's early return |
| Extra deps | none (`reemote[templates]` is not needed — both templates render in plain Python, D4) |
| Offline test | [`tests/roles/test_ssh_chroot_jail.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_ssh_chroot_jail.py) |
| Factory | plain (non-`async`) — the runner calls `ssh_chroot_jail(v)`; nothing is fetched control-side |

`ssh_chroot_jail` builds the chroot jail that OpenSSH confines one group of
accounts to: the jail's base directories, its four device nodes, the `l2chroot`
helper, the binaries copied inside (and the shared libraries each one needs), the
`/etc` files the shells read, the group, the `Match group` block in
`/etc/ssh/sshd_config`, and the jailed accounts with their homes.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with
`yield from scoped("ssh_chroot_jail", ssh_chroot_jail(v))(host)` and a run is one
`run_waves` pass. The Ansible role's task list — two files, fourteen tasks — and
its four handlers are that single deploy; its `defaults/main.yml` is
`SshChrootJailVars`.

## 1. What it is, and where it came from

The role's tasks and handlers map onto reemote stages:

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `include_vars: "{{ ansible_facts.os_family }}.yml"` | the frozen `FAMILY_PROFILES` table keyed by `host.family`, behind the `TARGET_FAMILIES` guard | deviation (D1) |
| molecule `pre_tasks` (index refresh, then `ed nano vim coreutils openssh-*`) | `apt.packages(update=True, cache_valid_time=600)` / `dnf.packages`, folded in as the role's own first request | deviation (D11) |
| `file: path={{ jail }}/{{ item }} state: directory recurse=…` (9 items) | `files.directory(recursive=hv.dirs_recurse)` — one request per directory | covered |
| `command: mknod …` + `args.creates:` (4 items) | one `fact(files.DirectoryEntries)` of `<jail>/dev`, then one `act(Shell, "mknod … && mknod …")` for what is missing | recipe (D2) |
| `template: src=ssh-chroot.conf.j2` + `when: service_mgr == 'systemd'` | `files.install(content=render_tmpfiles(…))`; the gate is frozen true | deviation (D3, D4) |
| `template: src={{ ssh_chroot_l2chroot_template }} mode=0755` | `files.install(content=render_l2chroot(…), mode="0755")`, with the variable restricted to the bundled template | deviation (D4, D13) |
| `copy: remote_src=true mode={{ item.mode }}` (33 items) | `files.copy(overwrite=True, mode=entry.mode)` per binary, its `src` taken from one `act(Shell)` `readlink -f` barrier that runs before the copies are planned | deviation (D6, D17) |
| `group: name={{ group }} state: present` | `server.group` | covered |
| `blockinfile: path=/etc/ssh/sshd_config insertafter: EOF` | `files.transform(sshd_block_transform(block), mode=<profile default>)` | recipe (D5) |
| `include_tasks: jail-user.yml` → `user:` + `register: user_task` | `server.user(append=True, create_home=…)` per account, its name the notification channel | covered |
| `file: path={{ jail }}{{ home }} owner/group/mode` (`when: item.home is defined`) | `files.directory(user=…, group=…, mode="0755")`, skipped when the entry has no home | covered |
| `command: cp -r -n /etc/skel/. …` + `become_user` + `failed_when: false` + `when: user_task.changed` | one `act(Shell)` root copy plus `chown -R`, on one `sh -c` carrier, gated per account by reading the checkpoint's report; its exit status is read and never raised | recipe (D9, D10) |
| handler `restart ssh daemon` (`service: state: restarted`) | `service_handler` with `action="restarted"`, the unit name from the profile | covered |
| handler `copy ssh-chroot-jail extra items` (6 items) | `files.copy(overwrite=True)` per item, its `src` from the same `readlink -f` barrier as the binaries, in the handler wave | deviation (D6, D17) |
| handler `add binary libs via l2chroot` (32 `command:` items + `when: item.l2chroot`) | one `act(Shell)` `set -e` loop over the flagged bins, on an `sh -c` carrier | recipe (D8) |
| handler `copy extra libraries for whoami` (`shell:` + `when: '/usr/bin/whoami' in bins`) | one `act(Shell)` `cp <lib64>/libns* …`, gated on the bin list | covered |
| play-level `become` | `sudo=True` on every request and barrier; a transfer's spool stays unprivileged | deviation (D12) |

The migration needed **no new library gap work**. The four `args.creates:` gates —
the one construct in the role that a barrier-free `run()` program had to split its
deploy over — are answered by the shipped `files.DirectoryEntries` fact, and every
other task is a shipped operation, action or handler factory. The role does need
three of the four barriers: an `act` per command task — plus the one the copy
lists need for their sources (D17) — a `fact` for the device listing, and a
`checkpoint` whose single report is read for three separate gates.

## 2. Install

```bash
pip install reemote          # or: uv add reemote
```

No `reemote[templates]` — the tmpfiles config is one formatted line per device and
the `l2chroot` script is carried verbatim with its single placeholder substituted,
so neither `jinja2` nor `pyyaml` is imported (D4).

SSH access to each target with passwordless sudo (or an inventory `privilege`
section): the jail root, `/etc/ssh`, `/etc/tmpfiles.d` and `/usr/local/bin` are all
root-owned and reemote has no play-level `become` (D12).

**Read this before running it against a login you care about.** The role appends a
`Match group` block to `/etc/ssh/sshd_config` and its handler restarts the daemon.
A `Match` block only affects members of the jailed group, so an empty `users` list
is inert — but as soon as you list an account, that account's login happens
*inside* the jail: `ChrootDirectory` requires the jail and every path above it to be
root-owned and not group- or world-writable, and the jail's `/etc/passwd` is a
snapshot the handler copies, so it goes stale the moment the host's changes. Both
are the upstream role's own behaviour. Add one account, log in as it, then add the
rest.

## 3. Variables

`SshChrootJailVars` is a frozen pydantic model whose fields carry bare names; the
role name passed to `resolve_vars` binds the entry's `ssh_chroot_jail` role
mapping.

--->

::: reemote.roles.ssh_chroot_jail
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - ssh_chroot_jail

**Variables:**

| Field | Type | Default | Ansible name |
| --- | --- | --- | --- |
| `jail_path` | `str` | `/var/jail` | `ssh_chroot_jail_path` |
| `group_name` | `str` | `ssh_jailed` | `ssh_chroot_jail_group_name` |
| `users` | `tuple[JailUserSpec, ...]` | `()` | `ssh_chroot_jail_users` |
| `dirs` | `tuple[str, ...]` | the nine jail directories (the profile's library directory is added at plan time, D18) | `ssh_chroot_jail_dirs` |
| `devs` | `tuple[JailDeviceSpec, ...]` | `null`, `random`, `urandom`, `zero` | `ssh_chroot_jail_devs` |
| `bins` | `tuple[JailBinSpec, ...]` | the 33 binaries of `defaults/main.yml` | `ssh_chroot_bins` |
| `tmpfiles_conf_path` | `str` | `/etc/tmpfiles.d/ssh-chroot.conf` | `ssh_chroot_tmpfiles_conf_path` |
| `l2chroot_template` | `str` | `l2chroot.j2` (the only accepted value) | `ssh_chroot_l2chroot_template` |
| `l2chroot_path` | `str` | `/usr/local/bin/l2chroot` | `ssh_chroot_l2chroot_path` |
| `copy_extra_items` | `tuple[str, ...]` | the six `/etc` files | `ssh_chroot_copy_extra_items` |
| `sshd_jail_config` | `str` | `""` — derived from `group_name` and `jail_path` | `ssh_chroot_sshd_chroot_jail_config` |
| `dirs_recurse` | `bool` | `True` | `ssh_chroot_jail_dirs_recurse` |

<!---

### 3.1 Device entries (`devs`)

One `ssh_chroot_jail_devs` item is a `JailDeviceSpec`:

| Field | Type | Default | Ansible name |
| --- | --- | --- | --- |
| `dev` | `str` | required | `item.dev` |
| `major` | `str` | required | `item.major` |
| `minor` | `str` | required | `item.minor` |
| `type` | `"c"`, `"b"` or `"p"` | `c` | `item.type \| default('c')` |

`major`/`minor` accept ints (`coerce_numbers_to_str`), because upstream quotes
them and `mknod` takes digits either way. Any `type` outside `c`/`b`/`p` is
rejected — upstream's own comment warns that anything else may error out in
`mknod` and `systemd-tmpfiles`.

### 3.2 Binary entries (`bins`)

One `ssh_chroot_bins` item is a `JailBinSpec`, or a bare string:

| Field | Type | Default | Ansible name |
| --- | --- | --- | --- |
| `bin` | `str` | required | `item.bin \| default(item)` |
| `mode` | `str` | `0755` | `item.mode \| default('0755')` |
| `l2chroot` | `bool` | `True` | `item.l2chroot` |

The role's list mixes both shapes — `- /bin/cp` and
`- {bin: /usr/bin/which, l2chroot: false}` — and the tasks resolve the difference
with `item.bin | default(item)`. The model normalises the string form into the
field, so the rest of the role only ever sees a spec. `l2chroot: false` is the
knob that keeps `/usr/bin/which` out of the library-copy loop: it is a symlink
whose target the jail already has. `mode` is where the commented-out upstream
example puts a setuid binary at `4755`.

### 3.3 Account entries (`users`)

One `ssh_chroot_jail_users` item is a `JailUserSpec`:

| Field | Type | Default | Ansible name |
| --- | --- | --- | --- |
| `name` | `str` | required | `item.name` |
| `home` | `str \| None` | `None` | `item.home` |
| `shell` | `str \| None` | `None` | `item.shell \| default(omit)` |
| `groups` | `tuple[str, ...] \| None` | `None` | `item.groups \| default(omit)` |
| `password` | `str \| None` | `None` | `item.password \| default(omit)` |
| `createhome` | `bool` | `True` | `item.createhome \| default(omit)` |

`home` is the account's home **as sshd sees it once `ChrootDirectory` applies**,
i.e. relative to the jail — the task templates `{{ jail }}{{ item.home }}` — so
`/home/foo` means `<jail>/home/foo`. Omitting it is the documented opt-out: the
`file` and skeleton tasks are skipped and `useradd` picks its own default.
`password` is the *encrypted* hash, exactly as Ansible's `user` module takes it.
`None` on `shell`/`groups`/`password` is `omit` — an existing value is left alone.

### 3.4 Precedence and validation

Precedence is `model defaults < inventory role mapping < overrides`. Validation is
fail-fast, before any host is contacted: `extra="forbid"` plus `resolve_vars`'
binding report a key that names no field, `l2chroot_template` accepts only the
bundled name (D13), and an account name or home carrying a newline or a null byte
is refused — the name reaches `useradd` and a `chown`, the home is interpolated
into a path, so a separator in either would build a command nobody asked for.

`ssh_daemon` and `lib64_path` are deliberately **absent** from the model: upstream
takes them from `vars/<os_family>.yml`, which `include_vars` sets above any
inventory value, so they are frozen `FamilyProfile` fields (D1). The same goes for
`ssh_chroot_jail_group_users_defaults` and
`ssh_chroot_jail_group_local`, which reach no task at all (D15).

## 5. Run it

The role is library code; `examples/roles/ssh_chroot_jail.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It loads
and validates `inventory.json` from the current working directory, resolves the
role's variables, builds the deploy from the `ssh_chroot_jail` factory and drives
it with `run_waves` — a `dry=True` preview, then the apply — printing the wave
tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import SshChrootJailVars, ssh_chroot_jail

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(
        SshChrootJailVars, "ssh_chroot_jail", inventory, overrides=JAIL_OVERRIDES
    )
    deploy = ssh_chroot_jail(vars_set)                              # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)    # one wave deep
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)              # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/ssh_chroot_jail.py
```

The `dry=True` pass is **one wave deep**: `run_waves` plans the prerequisite
install and the jail directories — the nine of `ssh_chroot_jail_dirs`, plus on
Ubuntu the profile's library directory the `libns` handler copies into (D18) —
parks on the `DirectoryEntries` barrier
(`barrier: DirectoryEntries → unknown until run`) and stops. Nothing in a preview
can say whether the devices will be created or sshd restarted, because both
answers are reads the body has not performed yet.

**Run the program twice.** The second pass must report no change and emit no
command: the directories exist, all four device nodes are listed in `<jail>/dev`
so the `mknod` barrier is never yielded, every binary is present at its asserted
mode, the `Match` block is already fenced in the config, the group and the account
match, no notification is raised so no handler runs, and the checkpoint reports
`0 hosts notified`. That is the migration's idempotence claim, and the offline
suite pins both trees.

The shipped example deliberately passes an empty `users` — it builds and proves the
jail without confining a real account. Add one to the inventory mapping to see the
account, home and skeleton waves.

## 6. What it does

One deploy, up to seven waves:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | the prerequisite package install + one `files.directory` per jail dir, closed by `fact(DirectoryEntries)` on `<jail>/dev` | the role's first two task groups; the listing answers all four `creates:` gates in one read (D2). The list is the nine vars directories plus the family profile's library directory, so the `libns` copy has a destination (D18) — ten requests on Ubuntu, nine on RedHat |
| 1 | `act(Shell)` — `mknod … && mknod …` for the missing devices only | a command task whose `register`ed result the body needs; **absent when every device is there** |
| 2 | `act(Shell)` — one `readlink -f` per copy source (bins and extra items), on an `sh -c` carrier | `files.copy` takes a regular file as its source and five of the default 33 binaries are distro symlinks — AlmaLinux 10 additionally ships `/etc/nsswitch.conf` as an authselect link — so the names have to be read before the copies can be planned; **runs on every pass, converged included** (D17) |
| 3 | `files.install` × 2 (tmpfiles, `l2chroot`), `files.copy` × 33, `server.group`, `files.transform`, then the accounts and their in-jail homes | the rest of `tasks/main.yml` in task order — one wave, since a wave applies its requests one per step against a fresh fact cache and so sees each other's effects |
| — | `checkpoint("jail tasks done")` | one report, read three ways: the binary loop's three handlers, the sshd block's restart, and each account's own skeleton gate (D10) |
| 4 | `act(Shell)` — `cp -r -n /etc/skel/. …; chown -R …` on one carrier, for the accounts that were created | a *task*, not a handler: upstream runs it before the play's handlers flush; **absent when no account changed** |
| 5 | `Restart ssh (handler)`, the six extra-item `files.copy` requests, then the `add binary libs via l2chroot` `act` | the handlers in `handlers/main.yml`'s **definition** order (D7); the 32 `command:` items are one loop (D8) |
| 6 | `copy extra libraries for whoami` `act` — `cp <lib64>/libns* …` | the last handler, gated on `/usr/bin/whoami` being in the bin list |

Fresh and converged therefore differ by four waves, and the two optional ones drop
out independently: a host that only needs a new `Match` block runs the directory
wave, the resolver read, the population wave with its checkpoint, and a
restart-only handler wave.
Each handler channel is independent — `restart ssh daemon` is notified by the
config alone, the three population handlers by the binary copies alone — so an
sshd-only change restarts ssh and copies nothing. A host outside
`TARGET_FAMILIES = ("Ubuntu", "RedHat")` returns before its first `yield`: no
requests, no barriers, no report lines, and not even a variables lookup (the guard
precedes `v.for_host`, so a host with no role mapping is still answered).

## 7. Transcript

From `tests/roles/test_ssh_chroot_jail.py`, against a simulated Ubuntu (`ubuntu`),
RedHat (`rocky`) and Alpine (`db1`) host, with one jailed account `foo` whose home
is `/home/foo`. The Alpine host appears in no tree below. `rocky` mirrors every
`ubuntu` line except where the family profile differs — its unit is
`sshd.service`, its `sshd_config` install is `chmod 600`, its library glob is
`/usr/lib64`. `ubuntu`, first pass; the repeated per-binary lines are elided:

```text
(root)
  wave 0
    ubuntu: Install the packages the jail's binary list needs. [changed: apt update; 6 package(s) to install]
        $ sudo apt-get update
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install ed nano vim coreutils openssh-server openssh-client
    ubuntu: Ensure jail directories exist. (/var/jail/bin) [changed: /var/jail/bin missing, will create]
        $ sudo mkdir -p /var/jail/bin
    …one request per jail directory, ten in all…
    ubuntu: Ensure jail directories exist. (/var/jail/lib/x86_64-linux-gnu) [changed: /var/jail/lib/x86_64-linux-gnu missing, will create]
        $ sudo mkdir -p /var/jail/lib/x86_64-linux-gnu
    barrier: DirectoryEntries → []
  wave 1
    barrier: Ensure jail devices exist. → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 2
    barrier: Resolve the jail's symlinked sources. → {'exit_status': 0, 'stdout': '/bin/cp\n/bin/sh\n…one line per source…\n', 'stderr': ''}
  wave 3
    ubuntu: Ensure jail devices get created after reboot [changed: content /etc/tmpfiles.d/ssh-chroot.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-…/content
        $ sudo sh -c 'mkdir -p /etc/tmpfiles.d && cp /tmp/reemote-install-…/content /etc/tmpfiles.d/ssh-chroot.conf && chown root:root /etc/tmpfiles.d/ssh-chroot.conf && chmod 644 /etc/tmpfiles.d/ssh-chroot.conf && rm -rf /tmp/reemote-install-…'
    ubuntu: Ensure l2chroot is installed. [changed: content /usr/local/bin/l2chroot is absent, will install]
        $ sudo sh -c 'mkdir -p /usr/local/bin && cp … /usr/local/bin/l2chroot && chown root:root /usr/local/bin/l2chroot && chmod 755 /usr/local/bin/l2chroot && rm -rf …'
    ubuntu: Ensure binaries are copied into the jail. (/bin/cp) [changed: will copy /bin/cp to /var/jail/bin/cp]
        $ sudo cp -r -f /bin/cp /var/jail/bin/cp
        $ sudo chmod 755 /var/jail/bin/cp
    …one request per binary, 33 in all…
    ubuntu: Ensure an ssh jail group exists. [changed: group ssh_jailed absent, will create]
        $ sudo groupadd ssh_jailed
    ubuntu: Ensure SSHD config contains jail configuration. [changed: content /etc/ssh/sshd_config differs, will install]
        $ sudo sh -c 'mkdir -p /etc/ssh && cp /tmp/reemote-install-…/content /etc/ssh/sshd_config && chmod 644 /etc/ssh/sshd_config && rm -rf …'
    ubuntu: Ensure jailed user exists. (foo) [changed: user foo absent, will create; home /home/foo missing, will create]
        $ sudo useradd -d /home/foo -s /bin/bash -m foo
        $ sudo mkdir -p /home/foo
        $ sudo chown foo:foo /home/foo
    ubuntu: Ensure jailed user has a homedir inside the jail. (foo) [changed: /var/jail/home/foo missing, will create]
        $ sudo mkdir -p /var/jail/home/foo
        $ sudo chmod 755 /var/jail/home/foo
        $ sudo chown foo:foo /var/jail/home/foo
    barrier: jail tasks done → 2 hosts notified
  wave 4
    barrier: Ensure account skeleton files are copied into jailed user's home. → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 5
    ubuntu: Restart ssh (handler)    [changed: ssh.service not running (None), will start]
        $ sudo systemctl start ssh.service
    ubuntu: copy ssh-chroot-jail extra items (/etc/hosts) [changed: will copy /etc/hosts to /var/jail/etc/hosts]
        $ sudo cp -r -f /etc/hosts /var/jail/etc/hosts
    …the other five extra items…
    barrier: add binary libs via l2chroot → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 6
    barrier: copy extra libraries for whoami → {'exit_status': 0, 'stdout': '', 'stderr': ''}
```

`barrier: jail tasks done → 2 hosts notified` is the whole-wave slice: both
`ubuntu` and `rocky` changed, and each host's handler body then acts only because
*its own* name is in that set. The five `act` barriers are the role's command and
shell tasks — four of them plus the binary-source resolver — and their scripts are
exactly the loops the handlers expanded per item (D8). Four of them are compound
lines, so each rides an `sh -c` carrier under the single `sudo`:

```text
sudo sh -c 'mknod -m 0666 /var/jail/dev/null c 1 3 && mknod -m 0666 /var/jail/dev/random c 5 0 && mknod -m 0666 /var/jail/dev/urandom c 1 5 && mknod -m 0666 /var/jail/dev/zero c 1 8'
sudo sh -c 'for bin in /bin/cp /bin/sh /bin/bash … /usr/bin/groups /etc/hosts /etc/passwd … /etc/nsswitch.conf; do if [ -L "$bin" ]; then readlink -f "$bin" 2>/dev/null || echo "$bin"; else echo "$bin"; fi; done'
sudo sh -c 'cp -r -n /etc/skel/. /var/jail/home/foo; chown -R foo:foo /var/jail/home/foo'
sudo sh -c 'set -e; for bin in /bin/cp /bin/sh /bin/bash … /usr/bin/whoami /usr/bin/groups; do /usr/local/bin/l2chroot "$bin"; done'
sudo cp /lib/x86_64-linux-gnu/libns* /var/jail//lib/x86_64-linux-gnu/      # rocky: sudo cp /usr/lib64/libns* /var/jail//usr/lib64/
```

The double slash on the last line is upstream's own
`{{ ssh_chroot_jail_path }}/{{ lib64_path }}/` (D16), and that line carries no
carrier because it is a single command — `sudo` already covers all of it, and its
`libns*` glob expands in the login user's shell, which is enough for a
world-readable library directory. The destination it writes into is the jail's own
library directory, created in the wave above rather than left to the `l2chroot`
script's `mkdir -p` (D18). The rerun — three waves, every line `no change`,
and one shell: the resolver read, which the copies need whatever changed next.

```text
(root)
  wave 0
    ubuntu: Install the packages the jail's binary list needs. [no change: apt update skipped, cache is fresh; all packages present]
    ubuntu: Ensure jail directories exist. (/var/jail/bin) [no change: directory /var/jail/bin already exists]
    …the other nine directories…
    barrier: DirectoryEntries → [{'name': 'null', 'type': 'character'}, {'name': 'random', 'type': 'character'}, {'name': 'urandom', 'type': 'character'}, {'name': 'zero', 'type': 'character'}]
  wave 1
    barrier: Resolve the jail's symlinked sources. → {'exit_status': 0, 'stdout': '/bin/cp\n/bin/sh\n…one line per source…\n', 'stderr': ''}
  wave 2
    ubuntu: Ensure jail devices get created after reboot [no change: content already up to date (/etc/tmpfiles.d/ssh-chroot.conf)]
    ubuntu: Ensure l2chroot is installed. [no change: content already up to date (/usr/local/bin/l2chroot)]
    ubuntu: Ensure binaries are copied into the jail. (/bin/cp) [no change: /var/jail/bin/cp already exists]
    …the other 32 binaries…
    ubuntu: Ensure an ssh jail group exists. [no change: group ssh_jailed already present]
    ubuntu: Ensure SSHD config contains jail configuration. [no change: content already up to date (/etc/ssh/sshd_config)]
    ubuntu: Ensure jailed user exists. (foo) [no change: user foo already as requested; directory /home/foo already exists]
    ubuntu: Ensure jailed user has a homedir inside the jail. (foo) [no change: directory /var/jail/home/foo already exists]
    barrier: jail tasks done → 0 hosts notified
```

There is no second `mknod` (the listing found all four nodes), no skeleton `act`
(no account changed) and no handler wave (nothing was notified); the resolver is
the one command a converged host still runs, and it changes nothing. The dry pass
plans wave 0 and parks:

```text
(root)
  wave 0
    ubuntu: Install the packages the jail's binary list needs. [changed: apt update; 6 package(s) to install]
    ubuntu: Ensure jail directories exist. (/var/jail/bin) [changed: /var/jail/bin missing, will create]
    …one request per jail directory…
    barrier: DirectoryEntries → unknown until run
```

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | `include_vars: "{{ ansible_facts.os_family }}.yml"` becomes the frozen `FAMILY_PROFILES` table, and the family guard replaces the role's implicit "this file exists" failure | the inventory's declared family answers the same question and nothing on either path interpolates a version, so no `fact` barrier is needed. Ansible's `"Debian"` is reemote's `"Ubuntu"`. `ssh_daemon` and `lib64_path` come from the profile, exactly as upstream's two vars files supply them. Alpine has no upstream vars file, so the guard drops it rather than failing like `include_vars` would |
| D2 | `command: mknod …` with four `args.creates:` gates becomes one `fact(DirectoryEntries)` listing of `<jail>/dev` plus one `act(Shell)` for the devices it did not find | one read answers all four gates, and a converged host — all four present — emits no barrier at all instead of four `stat`s and four skipped commands. The listing needs no elevation: the jail is root-owned `0755`, which is what `ChrootDirectory` requires anyway |
| D3 | `when: ansible_facts.service_mgr == 'systemd'` is frozen to true | no `service_mgr` fact ships (issue #51) and every image upstream tests — ubuntu2404, debian12, rockylinux9 — is systemd, so the tmpfiles block is always written. The gate is recorded, not implemented |
| D4 | Both templates render in plain Python | `ssh-chroot.conf.j2` is one line per device, and `l2chroot.j2` interpolates exactly one variable, so the script is carried verbatim with `str.replace` — its own `awk '{ print $3 }'` blocks make an f-string unsafe. The role therefore needs no `reemote[templates]` |
| D5 | `blockinfile` becomes `files.transform` with a role-local block transform, fenced by `# BEGIN/END REEMOTE BLOCK` instead of Ansible's `ANSIBLE MANAGED BLOCK` marker; `insertafter: EOF` is the append branch | reemote ships no `blockinfile`. The task asserts no mode, but a transform always installs one, so the profile's distro-shipped `sshd_config` mode is passed — Ubuntu `0644`, RedHat `0600` — which leaves the file where the distribution put it |
| D6 | `copy: remote_src: true` becomes `files.copy(overwrite=True)` | Ansible's `force` defaults to yes, and the jail's `/etc/passwd` deliberately drifts from the host's (the role adds the jailed account to it), so the sha1 mismatch the operation raises without the flag is Ansible's overwrite case, not an error |
| D7 | The four handlers keep `handlers/main.yml`'s *definition* order, not notification order; `restart ssh daemon` is a `service_handler` and the three command-bodied handlers are in-stream `act(Shell)` barriers | that is what Ansible's flush does. `reload_handler` is never used — its verb acts only on an already-running unit, and `mknod`/`l2chroot`/`cp` are commands, not units. Because an `act` result is data, the body raises `CommandError` itself on a non-zero exit, which is what failed the play upstream |
| D8 | The 32 `command: l2chroot <bin>` items and the four `mknod` items each collapse into **one** `act` barrier — a `set -e` shell loop, and an `&&`-chain, each wrapped in `sh -c` | every barrier closes a wave, so one barrier per item would turn a single handler into thirty-two waves. `set -e` keeps the loop's abort-at-first-failure semantics, as does `&&` for the devices. The carrier is not decoration: `Shell` renders `sudo` as a bare prefix and `sudo` elevates only the first command of a compound line, so `sudo mknod a && mknod b` creates the first node as root and fails the second with `Permission denied` |
| D9 | The skeleton copy ran `become_user: <the new account>`; here it runs as root, followed by `chown -R <user>:<user>` | reemote's actions elevate only to the inventory's run-as user. The final ownership is identical with one fewer privilege hop — and the `sh -c` carrier is what makes "identical" true, since a bare `sudo cp …; chown …` would leave the `chown` running unprivileged. The task's `failed_when: false` is kept — the status is read and never raised — and the items are `;`-separated so one account's failure does not hide the others' |
| D10 | `register: user_task` + `when: user_task.changed` is answered by reading the tasks checkpoint once per user name | the copy then lands *after* the wave that created the account rather than inside it, which is also what Ansible's task ordering did |
| D11 | molecule's `pre_tasks` (the index refresh and the `ed`/`nano`/`vim`/`coreutils`/`openssh` install) are folded into the role as its own first request | `files.copy` validates each source, so a minimal image with no `/bin/ed` would abort the binary loop the way it aborts upstream. The package names are the pre_tasks' own, per family |
| D12 | The play-level `become` becomes an explicit `sudo=True` on every request and barrier | reemote has no play-level `become`, and the jail root, `/etc/ssh`, `/etc/tmpfiles.d` and `/usr/local/bin` are root-owned. A transfer's spool stays unprivileged in `/tmp`; only the install elevates |
| D13 | `ssh_chroot_l2chroot_template` accepts only the bundled `l2chroot.j2` | any other value raises while the variables are resolved, because a custom template is a Jinja2 file this role takes on no dependency for |
| D14 | `ssh_chroot_jail_dirs_recurse` maps onto `files.directory(recursive=…)` | which applies recursion only to an asserted mode or owner — and this task asserts neither, so the flag is carried faithfully and changes no command |
| D15 | `ssh_chroot_jail_group_users_defaults` and `ssh_chroot_jail_group_local` are not modelled | neither reaches a task; they appear only in `defaults/main.yml` and its own comments. Carrying them would mean accepting a variable that silently does nothing, so the `extra="forbid"` model rejects the key and `resolve_vars` names every valid one instead |
| D16 | Upstream's `shell: "cp {{ lib64_path }}/libns* {{ jail }}/{{ lib64_path }}/"` keeps its double slash | the string is reproduced verbatim, `mkdir -p`-style redundant separators and all: `cp` resolves `/var/jail//lib/x86_64-linux-gnu/` exactly as it does the tidier form, and "fixing" it would make the emitted command differ from the role's for no gain |
| D17 | Both copy lists — the binaries and the handler's extra items — are preceded by one `act(Shell)` barrier that runs `readlink -f` over them and hands each `files.copy` the path behind the link | Ansible's `copy: remote_src: true` follows a symlinked `src`, and so does `cp` — but `files.copy` validates its source as a *file*, and a symlink reads as neither a file nor a directory, so `/bin/sh` (→ `dash`), `/usr/bin/awk` (→ `gawk`), `/usr/bin/vim`, `/usr/bin/vi` and `/usr/bin/which` (→ `debianutils`) would each abort the run on a Debian-family host. AlmaLinux 10 additionally ships `/etc/nsswitch.conf` as an authselect symlink, which aborted the December sweep's run (issue #120) — the extra items now ride the same barrier. Reading the targets once, in one barrier, keeps the copies themselves unchanged; the cost is one wave on every pass, since the names are needed before the requests can be planned |
| D18 | The plan appends the family profile's `lib64_path`, relative to the jail root, to `ssh_chroot_jail_dirs`, so the `copy extra libraries for whoami` destination is a convergent `files.directory` request of the provisioning wave | upstream never created that directory: the handler relied on the `l2chroot` handler before it having `mkdir -p`'d every library directory it copied into, and that cover is release-dependent. `ldd` names `/lib/x86_64-linux-gnu` on Ubuntu 22.04 and 24.04 but `/usr/lib/x86_64-linux-gnu` on 26.04 — verified live on all three — so on the newer release the script builds the `usr` half of the jail's library tree, the `cp` target is never made and the handler aborts with `No such file or directory` (issue #123's class 44). Asking for the directory explicitly costs one extra request on Ubuntu only — `/usr/lib64` is already a `ssh_chroot_jail_dirs` entry, so the RedHat request set is unchanged, and the wave count is the same seven |

## 9. Scoped out

* **Alpine.** There is nothing to scope out so much as nothing to migrate: the
  upstream role has no `vars/Alpine.yml`, no apk package task and no Alpine CI job,
  so `include_vars` would fail on the first line of its task list. The family guard
  drops an Alpine host before it even resolves that host's variables.
* **Non-systemd service managers** (D3) — Upstream's `service_mgr` gate implies an
  OpenRC/upstart branch; the role ships no such code, and reemote has no
  `service_mgr` fact.
* **A custom `l2chroot` template** (D13). Rendering one would mean taking the
  `templates` extra for a file the repository does not ship.
* **Keeping the jail's `/etc/passwd` in sync.** The `copy ssh-chroot-jail extra
  items` handler snapshots the six `/etc` files whenever a binary changes, which is
  upstream's behaviour and the reason a jailed shell can `id` you. A watch, a cron
  renewal or an in-jail `nsswitch` rework would be an improvement, not a migration.
* **Login verification.** The role builds the jail; it cannot prove an account can
  log in through it, and the two requirements sshd imposes (root-owned, not
  group/world-writable on every path above the jail) are the operator's. The
  offline suite asserts the *config* lands, not that a session works.
* **Removing a jail.** No task in the role deletes anything, so no `state: absent`
  arm exists here either. Tear the jail down by hand — `rm -rf <jail>`, drop the
  fenced block, `groupdel`, `userdel` — or compose the operations in your own
  deploy.

--->
