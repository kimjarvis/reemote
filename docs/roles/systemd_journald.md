# systemd_journald — journald storage role

Configures `systemd-journald`: persistent or volatile storage, the size and
retention caps, and the restart that applies them.

Adapted from Ansible role: [`linux-system-roles/journald`](https://github.com/linux-system-roles/journald)

Supported OSs: Ubuntu, RedHat

<!---
| Waves | 3 (install + tmpfiles barrier, drop-in + checkpoint, then handler); **2** once converged |
| Outputs | none — the deploy returns `None` |
| Extra deps | none — the drop-in is a settings tuple, not Jinja2 |
| Offline test | [`tests/roles/test_systemd_journald.py`](https://github.com/kimjarvis/reemote/blob/main/tests/roles/test_systemd_journald.py) |

`systemd_journald` configures the journal on Ubuntu and RedHat hosts the way the
upstream role's task list does: the `systemd` package, the running and enabled
state of `systemd-journald.service` and `systemd-journal-flush.service`, the
`/etc/systemd/journald.conf.d` drop-in directory, the persistent or volatile
journal store with its `systemd-tmpfiles --create` application, the rendered
`[Journal]` drop-in itself, and the role's single `Restart journald services`
handler.

It is a **library role**, not a script: one factory that returns a resumable
deploy, so a program composes it with `yield from scoped("journald", systemd_journald(v))(host)`
and a run is one `run_waves` pass. The whole `tasks/` tree — `set_vars`, the
persistent/volatile include pair, the template task — is that single per-host
generator, and `defaults/main.yml` plus the `assert_role_vars.yml` gates are
`JournaldVars`.

The role needed **no new library surface**: `reemote` already ships the
[`systemd_journald`](../modules/systemd_journald.md) module, and its
`config` operation is exactly the role's template task — a spool-and-install
drop-in writer, idempotent on the whole file content, with the notification
flag `restarted` the role's handler shape needs switched off (D5).

## 1. What it is, and where it came from

| Ansible task | reemote request | Status |
| --- | --- | --- |
| `package: name=systemd state=present` | `apt.packages` / `dnf.packages(packages=("systemd",), sudo=True)` | covered |
| `systemd: name={{ item }} state=… enabled=true` (loop, two units) | one `systemd.service(running=True, enabled=True, sudo=True)` per unit | covered |
| `file: path=__journald_dropin_dir state=directory mode=0755` | `files.directory(DROPIN_DIR, mode="0755", …)` | covered |
| `file: path=<journal store> mode=2755 group=systemd-journal` | `files.directory(mode="2755", group="systemd-journal")` | covered |
| `command: systemd-tmpfiles --create --prefix=…` | `yield act(Shell, command=…, sudo=True)` closing wave 0, with the fail check in the body | barrier |
| `template: src=journald.conf.j2 … notify: Restart journald services` | `systemd_journald.config(settings=dropin_settings(hv), dropin_name=…, restarted=False)` | covered (D4/D5) |
| `handlers: systemd: state=restarted` (both units) | `changed_hosts(yield checkpoint("configure done"), …)` → `restart_handler(notified, SERVICES)` | recipe |
| `assert:` non-negativity of the eight size/count vars | `Field(default=0, ge=0)` constraints on `JournaldVars` | recipe |
| `setup` subset + `include_vars` dispatch, `assert_role_vars.yml` type gates | the frozen constants, the inventory `family`, the pydantic model | deviation (D7) |
| `ostree` probe and `use:` package override | — | scoped out (D2) |
| `transactional-update` branch, `reboot` task and its fail gate | — (the var still binds, inert) | scoped out (D2) |
| `sr_fingerprint` module (begin/success telemetry) | — | dropped (D3) |
| `debug:` warning for `journald_sync_interval` in volatile mode | — (the template gate behind it is kept) | deviation (D6) |

No library gap blocked this migration, so none was filed: every task maps onto
a shipped operation, and the two reads the play took between tasks — nothing,
on the default path — need no `fact` barrier at all.

## 2. Install

```bash
pip install reemote           # no extra: nothing here imports jinja2 or pyyaml
```

The template became a settings tuple: `dropin_settings` reproduces every Jinja
gate of `journald.conf.j2` as a plain function of the variables, and the
`systemd_journald.config` operation renders the `[Journal]` section from it.
That is why this role — unlike `systemd` or `apache` — needs no
`reemote[templates]`.

SSH access to each Ubuntu or RedHat host with the key named in its
`connection`, and passwordless sudo (or a `privilege` section in the
inventory): every request carries `sudo=True`, because `/etc/systemd` and
`/var/log/journal` are root-owned and the tmpfiles run needs `CAP_SETUID`.

## 3. Variables

`JournaldVars` is a frozen pydantic model (`extra="forbid"`) whose fields carry
bare names; the role name passed to `resolve_vars` binds the entry's `journald`
role mapping, so an inventory written for the upstream role needs only the
`journald_` prefixes dropped.

--->

::: reemote.roles.systemd_journald
    options:
      show_root_heading: false
      show_root_toc_entry: false
      members:
        - systemd_journald

**Variables:**

| Field | Type | Default | Upstream var |
| --- | --- | --- | --- |
| `persistent` | `bool` | `false` | `journald_persistent` |
| `max_disk_size` | `int` (MiB, `ge=0`) | `0` — no line | `journald_max_disk_size` |
| `max_files` | `int` (`ge=0`) | `0` — no line | `journald_max_files` |
| `max_file_size` | `int` (MiB, `ge=0`) | `0` — no line | `journald_max_file_size` |
| `per_user` | `bool` | `false` | `journald_per_user` |
| `compression` | `bool` | `true` | `journald_compression` |
| `sync_interval` | `int` (minutes, `ge=0`) | `0` — no line | `journald_sync_interval` |
| `forward_to_syslog` | `bool` | `false` | `journald_forward_to_syslog` |
| `rate_limit_interval_sec` | `int` (seconds, `ge=0`) | `30` | `journald_rate_limit_interval_sec` |
| `rate_limit_burst` | `int` (`ge=0`) | `10000` | `journald_rate_limit_burst` |
| `keep_free` | `int` (MiB, `ge=0`) | `0` — no line | `journald_keep_free` |
| `max_retention` | `int` (minutes, `ge=0`) | `0` — no line | `journald_max_retention` |
| `transactional_update_reboot_ok` | `bool \| None` | `null` — **inert** (D2) | `journald_transactional_update_reboot_ok` |

<!---
Precedence is `model defaults < inventory role mapping < overrides`. Zero is the
role's own sentinel for *render no line* — the template wraps every size, count
and time setting in `| int != 0` gates and `dropin_settings` reproduces them —
so the defaults describe an untouched `journald.conf`, except the four lines
the template always renders (`Storage`, `Compress`, `ForwardToSyslog`, the
rate-limit pair). The eight `assert_role_vars.yml` non-negativity gates are
`Field(ge=0)` constraints, so a negative value raises `ValidationError` (a
`ValueError`) while the inventory is resolved, before any host is contacted.

## 5. Run it

The role is library code; `examples/roles/systemd_journald.py` is the runnable
artifact — a standalone program with its own `main()`, no shared runner. It
loads and validates `inventory.json` from the current working directory,
resolves the role's variables (the defaults overlaid with the entry's
`journald` role mapping, then the call-site `overrides`), builds the deploy
from the `systemd_journald` factory and drives it with `run_waves` — a
`dry=True` preview, then the real apply — printing the wave tree each time:

```python
from reemote import resolve_vars, run_waves, validate_inventory
from reemote.roles import JournaldVars, systemd_journald

JOURNALD_OVERRIDES = {"persistent": True, "max_disk_size": 512}

async def main() -> None:
    inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
    validate_inventory(inventory)
    vars_set = resolve_vars(JournaldVars, "journald", inventory, overrides=JOURNALD_OVERRIDES)
    deploy = systemd_journald(vars_set)
    report, _hosts = await run_waves(inventory, deploy, dry=True)   # preview
    print(report.tree())
    report, _hosts = await run_waves(inventory, deploy)             # the real apply
    print(report.tree())
```

From the repository root:

```bash
uv run python examples/roles/systemd_journald.py
```

The `dry=True` pass is a **one-wave** preview here and nothing more: every
host parks on the `systemd-tmpfiles` action barrier that closes wave 0, and a
dry pass never runs a barrier, so the drop-in is not even planned
(`barrier: Apply tmpfiles.d snippet on the log store → unknown until run`).
That is honest — the tmpfiles result is a read the body branches on — and it
is the one place this role's preview is thinner than the `systemd` role's.

`main()` prints the wave tree and maps the failure modes (bad inventory,
`ValueError` from a rejected variable or the tmpfiles fail gate,
`CommandError`, `HostConnectionError`, `PrivilegeError`, `OSError`,
`TypeError`) to a one-line stderr message and exit 1, and ends with an undo
pass that removes the demo drop-in with the same `config` operation,
`present=False`.

**Run the program twice.** The second run must report no change: both
directories and the units converge, the drop-in is byte-identical, so the
checkpoint notifies no handler and journald stays up. That is the migration's
idempotence claim, and the offline suite asserts it.

> **Shared demo host.** The example switches the real journal to persistent
> storage. The undo pass removes the drop-in and restarts the daemon, which
> returns it to the vendor configuration; the directories it created stay.

## 6. What it does

One deploy. Each barrier closes its own wave, and a wave with no records is
not appended — so the wave count is **host-dependent**:

| Wave | Item | Why |
| --- | --- | --- |
| 0 | `install` (the family's package op), `enable_services` (two `systemd.service` requests), `configure_dirs` (two `files.directory` requests), then `act(Shell, "systemd-tmpfiles --create --prefix=<store> …", sudo=True)` | the barrier is the role's `command:` task, and it *orders*: the snippet is applied to the directory the same wave just created. Its non-zero exit is data, so the body raises `ValueError` itself |
| 1 | `configure` — the one `systemd_journald.config` drop-in request — closed by `checkpoint("configure done")` | the checkpoint **is** the role's `notify:` line: it reads the wave it just closed |
| 2 | `restart_handler(notified, SERVICES)` — one `systemd.service(restarted=True)` per journald unit, only on notified hosts | `meta: flush_handlers` becomes in-stream ordering; a converged pass notifies nobody, the wave has no records, and it is not appended |

Three ordering rules are load-bearing:

* **The tmpfiles barrier sits between the directories and the drop-in.** The
  upstream role runs it inside the same include as the directory task; here it
  closes that wave, so `Storage=persistent` is never read by a daemon whose
  store has no tmpfiles-managed ACLs yet.
* **The checkpoint immediately follows `configure`.** A checkpoint placed
  after the handler wave would read the handlers' entries instead and notify
  nobody.
* **The restart rides the handler, not the operation.** `restarted=False` on
  the config request (D5) keeps the restart at the end of the run like
  Ansible's notify-at-play-end flush — and covers *both* services, which the
  operation's journald-only restart cannot.

A host whose `host.family` is outside `TARGET_FAMILIES` (`"Ubuntu"`,
`"RedHat"`) returns before its first `yield`, so it emits no requests, no
barriers and no report lines at all.

## 7. Transcript

From `tests/roles/test_systemd_journald.py`, against a simulated Ubuntu host
and a RedHat host sharing one `journald` mapping (the defaults, so the volatile
branch), plus an Alpine host the role never touches. Fresh hosts, first pass —
the stream is family-neutral, so every `ubuntu` line is followed by an
identical `web1` line, interleaved request by request:

```text
(root)
  wave 0
    ubuntu: Ensure required packages are installed [no change: all packages present]
    web1: Ensure required packages are installed [no change: all packages present]
    ubuntu: Ensure systemd-journald.service is running and enabled [no change: systemd-journald.service already running; systemd-journald.service already enabled]
    web1: Ensure systemd-journald.service is running and enabled [no change: systemd-journald.service already running; systemd-journald.service already enabled]
    ubuntu: Ensure systemd-journal-flush.service is running and enabled [no change: systemd-journal-flush.service already running; systemd-journal-flush.service already enabled]
    web1: Ensure systemd-journal-flush.service is running and enabled [no change: systemd-journal-flush.service already running; systemd-journal-flush.service already enabled]
    ubuntu: Create journald configuration drop-in directory [changed: /etc/systemd/journald.conf.d missing, will create]
        $ sudo mkdir -p /etc/systemd/journald.conf.d
        $ sudo chmod 755 /etc/systemd/journald.conf.d
        $ sudo chown root:root /etc/systemd/journald.conf.d
    web1: Create journald configuration drop-in directory [changed: /etc/systemd/journald.conf.d missing, will create]
        $ …
    ubuntu: Ensure volatile log store exists [changed: /run/log/journal missing, will create]
        $ sudo mkdir -p /run/log/journal
        $ sudo chmod 2755 /run/log/journal
        $ sudo chown root:systemd-journal /run/log/journal
    web1: Ensure volatile log store exists [changed: /run/log/journal missing, will create]
        $ …
    barrier: Apply tmpfiles.d snippet on the log store → {'exit_status': 0, 'stdout': '', 'stderr': ''}
    barrier: Apply tmpfiles.d snippet on the log store → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 1
    ubuntu: Deploy journald configuration drop-in [changed: /etc/systemd/journald.conf.d/99-linux-system-roles-journald.conf missing or differs, will write]
        $ scp <journald drop-in> -> /tmp/reemote-journald-…/journald.conf
        $ sudo sh -c 'mkdir -p /etc/systemd/journald.conf.d && install -m 0644 … && rm -rf …'
    web1: Deploy journald configuration drop-in [changed: … will write]
        $ …
    barrier: configure done → 2 hosts notified
    barrier: configure done → 2 hosts notified
  wave 2
    ubuntu: Restart systemd-journald.service (handler) [changed: systemd-journald.service already running; systemd-journald.service will restart]
        $ sudo systemctl restart systemd-journald.service
    web1: Restart systemd-journald.service (handler) [changed: … will restart]
        $ …
    ubuntu: Restart systemd-journal-flush.service (handler) [changed: systemd-journal-flush.service already running; systemd-journal-flush.service will restart]
        $ sudo systemctl restart systemd-journal-flush.service
    web1: Restart systemd-journal-flush.service (handler) [changed: … will restart]
        $ …
```

The spool directory is content-addressed, so the real run shows its hash where
`…` is above; the test pins it.

The rerun — nothing changed, so the checkpoint notifies no handler and **the
entire handler wave disappears**, while the tmpfiles barrier still runs (it is
a real read, not a cached plan value):

```text
(root)
  wave 0
    ubuntu: Ensure required packages are installed [no change: all packages present]
    … (four more no-change requests, both directories [no change: directory … already exists])
    barrier: Apply tmpfiles.d snippet on the log store → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 1
    ubuntu: Deploy journald configuration drop-in [no change: /etc/systemd/journald.conf.d/99-linux-system-roles-journald.conf already present]
    web1: Deploy journald configuration drop-in [no change: … already present]
    barrier: configure done → 0 hosts notified
    barrier: configure done → 0 hosts notified
```

The Alpine host appears in no tree: no barrier record, no request line.

## 8. Deliberate deviations from the Ansible role

| # | Deviation | Why |
| --- | --- | --- |
| D1 | The host-family guard is the body's opening `if`, not a `when:` per task | the role is family-neutral (everything is `systemd`); the guard only names the *tested* platforms. An off-target host emits no requests, no barriers and no log lines at all |
| D2 | The ostree and transactional-update branches are scoped out | neither image type exists on the target families. `transactional_update_reboot_ok` is carried so an existing inventory still binds, and does nothing |
| D3 | `sr_fingerprint` telemetry is dropped | nothing in reemote writes a role-run record; re-inventing one would be a library gap, not a mapping |
| D4 | The drop-in is `config()`'s sorted `[Journal]` section, not the Jinja template | same settings lines, each one gated exactly as the template gates them — but *sorted* and without the `Ansible managed` / `system_role:journald` comment header. systemd reads the section order- and comment-insensitively, and whole-file idempotence is what converges the run |
| D5 | `restarted=False` on the config request; the restart rides the handler | the operation restarts only `systemd-journald.service`, inline in the write wave; the role's handler restarts **both** units at play end. Switching the built-in off keeps the Ansible ordering and coverage |
| D6 | The volatile-mode `sync_interval` debug warning is not emitted | reemote has no warn channel — but the template gate behind it is kept faithfully: `SyncIntervalSec` renders on the persistent branch only, so a volatile run silently ignores it, exactly like the role |
| D7 | No `setup`/`include_vars` fact machinery and no `fact` barrier | the family comes from the inventory, every consumed constant is frozen in the module, and the target path reads no remote fact — the one read the play took between tasks is the tmpfiles `act` |
| — | The eight `assert:` tasks are `Field(ge=0)` constraints | a negative value fails while the inventory is resolved, before any host is contacted, rather than as a mid-play assert |

## 9. Scoped out

* **Ostree / image-based systems.** See D2. The `stat /run/ostree-booted`
  probe, the `ansible.posix.rhel_rpm_ostree` package use and the
  `/sbin/transactional-update` branch with its `reboot` task have no
  counterpart on Ubuntu or RHEL proper.
* **`sr_fingerprint` telemetry.** See D3.
* **Non-target families.** Fedora and the RHEL clones would work unchanged —
  the stream never branches inside `("Ubuntu", "RedHat")` — but they are
  untested, so they stay outside `TARGET_FAMILIES` until someone runs them.
* **Vacuuming and flushing the journal.** The upstream role only *configures*;
  the library's `systemd_journald.vacuum` / `rotate` / `flush` operations are
  one `op()` each if you want them in your own deploy.
* **`Storage=auto` tuning beyond the vars.** The role has no knob the model
  does not carry; anything else belongs in an unmanaged drop-in of your own —
  the role only owns `99-linux-system-roles-journald.conf`.

--->
