# samba — Samba file-server role

| | |
| --- | --- |
| Role | [`geerlingguy.samba`](https://github.com/geerlingguy/ansible-role-samba) |
| Module | [`reemote.roles.samba`](https://github.com/kimjarvis/reemote/blob/main/src/reemote/roles/samba.py) |
| Runner | [`examples/roles/samba.py`](https://github.com/kimjarvis/reemote/blob/main/examples/roles/samba.py) |
| Target | **Ubuntu, RedHat** — hosts in the `"Ubuntu"` and `"RedHat"` OS families |
| Variables | the entry's `samba` role mapping → `SambaVars` |

<!---
| Waves | `1` on a changing pass **and** `1` once converged — both families, no barrier at all |
| Outputs | none — the deploy returns `None`; no other role reads samba's results |
| Extra deps | none — nothing is rendered, so no `reemote[templates]` |
| Offline test | [`tests/roles/test_samba.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_samba.py) |
| Factory | plain (non-`async`) — the runner calls `samba(v)`; the body yields two requests and stops |

`samba` installs the Samba server packages on Ubuntu and RedHat hosts and starts
and enables the family's SMB daemon — `smbd` on Debian/Ubuntu, `smb` on
RHEL/CentOS/Fedora. That is the whole role: two tasks, no template, no fact, no
loop, and one handler that nothing notifies.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with `yield from scoped("samba", samba(v))(host)`
and a run is one `run_waves` pass. The Ansible role's task list *is* that single
deploy, and the one variable `include_vars` brings in is `SambaVars`.

This is the corpus's **barrier-free** role (design doc §18.13, the sibling of
`git` and `nodejs`): every input is a resolved variable or a frozen constant, so
the stream carries no `fact`, no `act`, no `checkpoint` and no `control` — one
wave holding two requests, on either pass, on either family. The stream is:

```python
yield from install(host.family)(host)             # wave 0, request 1 — apt or dnf
yield from start_service(samba_daemon(hv, host.family))(host)   # wave 0, request 2
```

## 1. What it is, and where it came from

The role's tasks map onto reemote requests; its handler maps onto nothing, which
is the faithful reading:

| Ansible task | reemote stage | Status |
| --- | --- | --- |
| `include_vars: "{{ ansible_facts.os_family }}.yml"` | the frozen `DAEMONS` table — `smbd` for `"Ubuntu"`, `smb` for `"RedHat"` — keyed by the inventory-declared `host.family`, so the dispatch needs no gather | recipe |
| `package: name=[samba, samba-client, samba-common, cifs-utils]` `when:` RedHat family | `dnf.packages(REDHAT_PACKAGES)` under the verbatim name `Ensure Samba-related packages are installed (RedHat).` | covered |
| `apt: name=[samba, samba-common]` `when:` Debian family | `apt.packages(DEBIAN_PACKAGES)` under `Ensure Samba-related packages are installed (Debian).` | covered |
| `package: name=[samba, samba-client, cifs-utils]` `when:` Suse family | **not migrated** (D2) — `Host.family` is the closed set `RedHat`/`Ubuntu`/`Alpine` and the corpus ships no zypper modules, so no host can reach it | scoped out |
| `service: name={{ samba_daemon }} state=started enabled=yes` | `systemd.service(service=<family unit>, running=True, enabled=True)` under `Ensure Samba is running and set to start on boot.` | covered |
| `handlers/main.yml: restart smb` (`service: state=restarted`) | **absent** (D3) — no task in `tasks/main.yml` carries `notify:` or `listen:`, so Ansible never runs it; with no live handler there is no `checkpoint` either | deviation |

No library gap blocks this migration — the audit filed zero tickets.
`apt.packages`, `dnf.packages` and `systemd.service` all ship, and the role reads
nothing mid-play, so there is no barrier to place at all.

## 2. Install

```bash
pip install reemote   # or: uv add reemote
```

No extra: the role renders nothing. `vars/<OS>.yml` carries a single scalar and
both package lists are literals in `tasks/main.yml`, so there is no Jinja2 or
YAML in the path — unlike the sibling [`memcached`](memcached.md), whose
`memcached-<OS>.conf.j2` needs `reemote[templates]`.

SSH access to each Ubuntu or RedHat host with the key named in its
`connection`, and passwordless sudo (or a `privilege` section in the
inventory): both requests carry `sudo=True`, because reemote has no play-level
`become`. Note what the role does **not** do: it opens no firewall port and
exports no share. The upstream README's only "Requirements" line says Samba
needs 137-139/445 open and points at a separate firewall role, so starting the
daemon on a host that has not firewalled those ports makes it reachable.
--->

::: reemote.roles.samba
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - samba

**Variables:**

### Role variables (`vars/<OS>.yml`)

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `daemon` | `str \| None` | `None` — the family's `vars/<OS>.yml` applies: `smbd` (Ubuntu), `smb` (RedHat) | `samba_daemon` |

<!---
Precedence is `model defaults < inventory role mapping < overrides`. The role has
one field because the role has one variable, and upstream documents none — the
README says "Role Variables: `None`" — since `samba_daemon` arrives through
`include_vars` rather than `defaults/main.yml`. It is still a variable in every
precedence sense: `-e samba_daemon=nmb` beat `include_vars`, and the mapping's
`daemon` beats this table (D4). Validation is fail-fast at `resolve_vars`, before
any host is contacted: an empty string is rejected as a typo rather than read as
"unset", and a key naming no field — `packages`, say — raises `RoleVarsError`
naming the valid keys.

## 5. Run it

The role is library code; `examples/roles/samba.py` is the runnable artifact — a
standalone program with its own `main()`, no shared runner. It loads and
validates `inventory.json` from the current working directory, resolves the
role's variables (the defaults overlaid with the entry's `samba` role mapping),
builds the deploy from the `samba` factory and drives it with `run_waves` — a
`dry=True` preview, then the real apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import SambaVars, samba

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(SambaVars, "samba", inventory)
    deploy = samba(vars_set)                                       # plain factory
    report, _hosts = await run_waves(inventory, deploy, dry=True)  # the whole one-wave plan
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)            # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/samba.py
```

The `dry=True` pass is not one-wave-deep-but-parked here, because there is no
barrier to park at: the preview plans **both** requests on every target host and
applies nothing, showing each request's reason without any command line. That is
the opposite of the sibling [`php_redis`](php_redis.md), whose dry run stops at
its very first item, the `LinuxDistribution` read
(`barrier: LinuxDistribution → unknown until run`).

**Run the program twice.** The second run must report no change: the packages are
installed, the unit is running and enabled — and there is no handler wave to
disappear, because the role never had a live one. That is the migration's
idempotence claim, and the offline suite asserts it on both families.

## 6. What it does

One deploy, one wave. A wave with no records is not appended, and nothing here
opens a second one:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `install`: `apt.packages(("samba", "samba-common"))` on Ubuntu, `dnf.packages(("samba", "samba-client", "samba-common", "cifs-utils"))` on RedHat, under the family's verbatim task name; then `start_service`: `systemd.service(service="smbd"\|"smb", running=True, enabled=True)` | every input is a resolved variable or a frozen per-family constant, so the whole task list is one pure request wave — no read sits between the two tasks, and the unit exists by the time `systemctl` is asked about it because requests apply in yield order |

Three rules are load-bearing:

* **There are no barriers, and that is the claim.** No `fact(LinuxDistribution)`:
  `vars/<OS>.yml` splits by OS family only, and the inventory declares the
  family, so `DAEMONS` is a two-key table (the memcached reasoning). No `act`:
  the role shells nothing. No `checkpoint`: it exists to read a notification for
  a handler, and this role has no live handler. Adding any of them would be a
  speculative add — and a checkpoint whose set is provably empty prints
  `→ 0 hosts notified` forever, which is a barrier Ansible's play-end flush never
  shows.
* **Both requests are idempotent on their own facts.** `apt.packages`/`dnf.packages`
  compare against the installed-package read, and `systemd.service` gates on the
  unit's active state and its enablement symlink, so a host with the packages
  present but the daemon stopped changes only the second request — pinned as its
  own tree below. The mirror case is real too: on live Ubuntu the packages
  arrive *with* the unit running and enabled, so the first pass changes only the
  install (§7), and that shape is pinned as well.
* **The unit is managed as named.** `smbd` on Debian/Ubuntu, `smb` on
  RHEL/CentOS/Fedora, and nothing else: `nmbd`/`nmb` (NetBIOS) and `smb`'s
  counterpart on Ubuntu are not touched, exactly as upstream's single
  `{{ samba_daemon }}` has it. No `daemon_reload` precedes the request, because
  the role writes no unit file.

A host whose `family` is neither `"Ubuntu"` nor `"RedHat"` returns before its
first `yield`: no requests, no barriers, no report lines — Alpine entries in a
shared inventory are never contacted.

## 7. Transcript

From `tests/roles/test_samba.py`, against its two-host inventory — a simulated
Ubuntu host and an Alpine host the role never touches — plus the one-host RedHat
inventory. No between-pass bridge is needed: the simulation's own mutators
maintain the package and service stores the second pass reads. Fresh host,
first pass — one wave, the apt install and then `smbd` started and enabled:

```text
(root)
  wave 0
    ubuntu: Ensure Samba-related packages are installed (Debian). [changed: 2 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install samba samba-common
    ubuntu: Ensure Samba is running and set to start on boot. [changed: smbd.service not running (None), will start; smbd.service not enabled, will enable]
        $ sudo systemctl start smbd.service
        $ sudo systemctl enable smbd.service
```

The rerun — the same single wave, both entries quiet, no handler line anywhere
because there is no handler to fire:

```text
(root)
  wave 0
    ubuntu: Ensure Samba-related packages are installed (Debian). [no change: all packages present]
    ubuntu: Ensure Samba is running and set to start on boot. [no change: smbd.service already running; smbd.service already enabled]
```

The dry preview, which plans the entire stream rather than parking at a barrier:

```text
(root)
  wave 0
    ubuntu: Ensure Samba-related packages are installed (Debian). [changed: 2 package(s) to install]
    ubuntu: Ensure Samba is running and set to start on boot. [changed: smbd.service not running (None), will start; smbd.service not enabled, will enable]
```

The RedHat branch — same one wave, the generic `package:` task resolved to dnf,
its four-package list, and `smb` instead of `smbd`:

```text
(root)
  wave 0
    rocky: Ensure Samba-related packages are installed (RedHat). [changed: 4 package(s) to install]
        $ sudo dnf install -y samba samba-client samba-common cifs-utils
    rocky: Ensure Samba is running and set to start on boot. [changed: smb.service not running (None), will start; smb.service not enabled, will enable]
        $ sudo systemctl start smb.service
        $ sudo systemctl enable smb.service
```

```text
(root)
  wave 0
    rocky: Ensure Samba-related packages are installed (RedHat). [no change: all packages present]
    rocky: Ensure Samba is running and set to start on boot. [no change: smb.service already running; smb.service already enabled]
```

Setting the mapping's `daemon` to `nmb` changes one string in the second request
and nothing else — the pinned `DAEMON_OVERRIDE_TREE` shows `systemctl start
nmb.service` behind an unchanged install list. The Alpine host appears in no tree
at all: no barrier record, no request line, and its simulated state stays empty.

### Live verification

Run for real against the demo Ubuntu host — `ubuntua`, Ubuntu 24.04.5 LTS, the
inventory's only entry — twice with `examples/roles/samba.py`, then torn down.

The pre-state was a machine that had never seen Samba: 1447 installed packages,
`dpkg -l 'samba*'` empty, `smbd` and `nmb` both `inactive / not-found`, no unit
files, no listener on 137/138/139/445, no `/etc/samba` and no `/var/lib/samba`.
`apt-get install -s samba samba-common` said `0 upgraded, 28 newly installed`,
which is the number the run had to reach.

The first invocation planned the whole one-wave stream and then applied it:

```text
== Wave tree (dry preview, the whole one-wave plan) ==
(root)
  wave 0
    ubuntu: Ensure Samba-related packages are installed (Debian). [changed: 2 package(s) to install]
    ubuntu: Ensure Samba is running and set to start on boot. [changed: smbd.service not running (inactive), will start; smbd.service not enabled, will enable]

== Wave tree (apply phase) ==
(root)
  wave 0
    ubuntu: Ensure Samba-related packages are installed (Debian). [changed: 2 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install samba samba-common
    ubuntu: Ensure Samba is running and set to start on boot. [no change: smbd.service already running; smbd.service already enabled]
```

The second pass — and its preview — reported one wave with both entries quiet:

```text
== Wave tree (apply phase) ==
(root)
  wave 0
    ubuntu: Ensure Samba-related packages are installed (Debian). [no change: all packages present]
    ubuntu: Ensure Samba is running and set to start on boot. [no change: smbd.service already running; smbd.service already enabled]
```

**One live difference from the simulated first pass, and it is not a defect.**
The preview said `will start`/`will enable`; the apply said `no change`. Ubuntu's
`samba` maintainer script enables and starts `smbd.service` while the package is
being unpacked, and the wave applies its requests in yield order, so the service
read happened after the unit was already up — the same answer Ansible's
`service: state=started enabled=yes` would have returned for that task on that
host. The simulation has no maintainer scripts, which is why its pinned first
pass starts the unit. Seeding the live state into the simulation reproduces the
live tree verbatim (`test_running_unit_without_packages_changes_only_the_install`
/ `POSTINST_STARTED_TREE`), so both shapes are covered rather than one of them
being idealised.

What the host looked like afterwards: 1475 packages (1447 + the 28 the simulation
promised, and the `apt history` `Install:` line names exactly those 28),
`smbd: active / enabled` with `FragmentPath=/usr/lib/systemd/system/smbd.service`,
listeners on `0.0.0.0:139`, `0.0.0.0:445` (and `::`) plus 137/138 UDP on every
address — the README's port note, reproduced on a real machine. Enabling
`smbd.service` also left `nmb: active / alias` behind, because the Debian unit
pulls its sibling in; the role names one unit and manages no other, exactly as
upstream's single `{{ samba_daemon }}` did. `/etc/samba/smb.conf` was the
packaged 8917-byte file, still carrying the archive's own mtime — the role issues
no file request at all, so dpkg unpacked it and nothing else touched it.

Teardown stopped both units, then purged exactly the recorded 28 package names
after a simulation that confirmed nothing else would be dragged along
(`0 upgraded, 0 newly installed, 28 to remove`). Final state: 1447 packages and
`IDENTICAL_PACKAGE_SET` against the pre-run `dpkg -l` name list, no samba entry
left in `dpkg -l`, no `smb*`/`nmb*` unit files, no listener on 137-139/445,
`/etc/samba` and `/var/lib/samba` both gone, `apache2`/`nginx`/`php8.3-fpm`/
`redis-server`/`memcached` still `active / enabled` on 80/443/8080/11211, the
untouched `/etc/nginx/nginx.conf` still hashing `e9ae40a7ba2d…` and no
`/tmp/reemote-*` spool residue.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | `include_vars` and the two `when: ansible_facts.os_family == …` guards become the body's opening family check plus one `host.family` branch | the inventory declares the family, so the dispatch is a table lookup and a guard rather than a gather; the upstream task names are kept verbatim, periods included, because a log entry and any future notification are keyed by them |
| D2 | The `Suse` install task and `vars/Suse.yml` are **not migrated** | upstream supports SLES/openSUSE (its `meta/main.yml` lists both) but reemote's inventory `family` is the closed set `RedHat`/`Ubuntu`/`Alpine` and the corpus ships no zypper modules, so such a host cannot be declared at all — a library boundary rather than a migration gap |
| D3 | `restart smb` is **absent**, and so are the checkpoint and notification set that would carry it | `handlers/main.yml` defines it and no task notifies it, so Ansible never runs it; the migration reproduces that outcome exactly — a changed install never restarts a running daemon — instead of inventing a `notify:` or emitting a barrier that could only ever report `0 hosts notified` (the `nginx` dead-handler precedent) |
| D4 | `samba_daemon` becomes `SambaVars.daemon`, defaulting to `None` | the README documents no role variables, and `samba_daemon` comes from `include_vars`; `None` mirrors Ansible's "not defined" so the family's `DAEMONS` entry applies, and an explicit key wins exactly as `-e samba_daemon=…` (extra-vars precedence) won over `include_vars` |
| D5 | No apt cache refresh | the `apt: update_cache=yes` task upstream lives in `molecule/default/converge.yml` as a `pre_task` — test scaffolding, not role behaviour — so the Ubuntu pass is two requests, unlike the sibling `memcached` role whose refresh is in `tasks/main.yml` and *is* reproduced |
| D6 | The implicit variable assumptions become `SambaVars` validation, and the family guard the body's opening `if` | an empty `daemon` and an unknown mapping key are rejected at `resolve_vars` time, before any host is contacted; an off-target host emits nothing at all — no `when:`, no `[skipped]` lines |
| D7 | The service request is issued on the same wave as the install, in task order | Ansible ran them as two tasks of one play; reemote applies a wave's requests in yield order, so `systemctl` is asked about the unit only after the packages that ship it are installed — no extra barrier is needed to sequence them |

## 9. Scoped out

* **Alpine**: upstream has no Alpine branch to migrate — no `vars/Alpine.yml` for
  the `include_vars` dispatch, no `when:` that matches, so the role would abort on
  the unguarded service task's undefined `samba_daemon`. Excluding it is family
  parity, not scope.
* **SLES/openSUSE**: the third family upstream added (D2). It is outside what
  reemote can express today — no `family` value, no zypper modules — so it is
  recorded rather than silently dropped, and a future widening of the inventory
  schema is the place it would land.
* **Shares, users and the firewall**: the role configures none of them. The
  packaged `/etc/samba/smb.conf` is left exactly as the package shipped it (8917
  bytes of commented examples on Ubuntu 24.04, still dated by the archive on the
  live run), no `testparm` is run, no `smbpasswd` entry is created and no port is
  opened; the README defers firewalls to `geerlingguy.firewall`, migrated
  separately as [`firewall`](firewall.md).
* **Molecule scaffolding**: `molecule/default/*`, the CI matrix and the
  `release.yml`/`stale.yml` workflows stay in the Ansible repository; they are
  test harness, not role behaviour.
--->
