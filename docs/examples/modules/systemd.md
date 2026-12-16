# Module examples: systemd

Scripts under `examples/modules/systemd/` — one per fact or operation of the
[`systemd`](../../modules/systemd.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The read-only fact-gathering examples (`systemd_systemd_status.py` reading
`SystemdStatus`, `systemd_systemd_enabled.py` reading `SystemdEnabled`,
`systemd_systemd_unit_properties.py` reading `SystemdUnitProperties`,
`systemd_systemd_unit_status.py` reading `SystemdUnitStatus`,
`systemd_systemd_failed_units.py` reading `SystemdFailedUnits`,
`systemd_systemd_timers.py` reading `SystemdTimers`,
`systemd_systemd_unit_files.py` reading `SystemdUnitFiles`,
`systemd_systemd_version.py` reading `SystemdVersion`,
`systemd_systemd_system_state.py` reading `SystemdSystemState` and
`systemd_systemd_dependencies.py` reading `SystemdDependencies`, all over
`gather_fact`) are not rendered here — they read a single fact, and the facts
themselves are documented on the
[`systemd` module page](../../modules/systemd.md).

Three facts have no dedicated read-only script: `systemd_service.py` gathers
`SystemdServiceState` (system, user-mode, named-user manager and system-manager
user-session scopes) and `SystemdServiceEnabled` (those scopes plus the global
all-users `global_scope=True` scope) directly, and `systemd_daemon_reload.py`
gathers `SystemdNeedDaemonReload` in the same non-global scopes, so those facts
are exercised alongside the operations that consume them.

Every operation example reads the inventory file named by `--inventory` (e.g.
`inventory.json`, validated up front with `validate_inventory`) and guards its
requests with `is_supported` — alone as `when=is_supported` or as part of a
guard tuple such as `when=(is_supported, has_unit)` — a stable module-level
predicate admitting only the `"Ubuntu"` and `"RedHat"` families in
`SUPPORTED_FAMILIES` (imported from `provision_systemd.py`) and reading only
static `host.family`, so hosts outside them such as the OpenRC `alpine` host are
skipped rather than failing on a missing `systemctl`. The read-only fact
examples take the same `--inventory` path and filter their host list through
`is_supported`. The sweep runs every
script live, so the state-mutating examples are written to
be self-restoring: `service` stops and disables the unit it started and enabled
and restores the snapshotted global all-users enablement of
`systemd-tmpfiles-setup` with `global_scope=True`, `preset` restores the unit's
snapshotted enable/disable state and every global all-users unit whose
state/preset mismatch it recorded with
`systemd.service(running=None, global_scope=True)`, `dropin` removes the system
and global drop-ins it wrote, `timer` removes the system and global timer files
it wrote, `tmpfiles` removes the config plus the
`/run/myapp` runtime directory it created, `sysusers` removes the config plus
the `myapp` user and group it created, and `mask` runs a full mask → no-op →
unmask cycle on the web server unit and mask → unmask cycles on the scoped
dummy unit (including the named user manager with and without `machine`), with
cleanup unmasking the web server and dummy unit in the scopes the deploy masks
in `finally` should an apply fail midway.
Each cleanup runs in a `finally` deploy even after a failed apply, and `--check`
stops after the dry plan without running it. `daemon_reload` and
`reset_failed` leave no file or service artifacts of their own — `reset_failed`
is an irreversible maintenance action, which their docstrings state. `service`
only acts on the web server where its unit is installed (see the guard note
below), and `preset` likewise reports a no-op where the unit is absent from the
`SystemdUnitFiles` table rather than issuing `systemctl preset` blindly.
System-scope `systemctl` and file-writing operations need root, so their
requests are flagged `sudo=True`; per-user manager requests need no escalation.
The drop-in, timer, tmpfiles and sysusers examples write root-owned
configuration; on the RedHat demo hosts their elevated install is blocked by
SELinux `staff_t` confinement (see the host-policy note below).

The scripts exercise `user_mode=True`, the named user manager (`user_mode=True`
with `user_name`, with and without `machine=".host"`), the system manager's
user-session view (`machine=".host"` with `user_name`, and `user_name` alone),
and `global_scope=True` where the fact or operation supports it. Machine-only
scopes without `user_name` (`machine=".host"` alone, and `user_mode=True` with
`machine=".host"` but no `user_name`) are intentionally not exercised: an
unprivileged `gather_fact` cannot authenticate the system-manager machine read,
and the user-manager machine form behaves differently across hosts.

## Standalone provisioning and teardown

`provision_systemd.py` is the directory's standalone, non-rendered prerequisite
and teardown program. It takes a required `-i`/`--inventory` path (help
"inventory file", no default; must name an existing regular file) and a required
`-p`/`--present True|False`. systemd is the baseline init system on Ubuntu and
RedHat but absent from the OpenRC Alpine family, so `SUPPORTED_FAMILIES =
("Ubuntu", "RedHat")` and both directions are explicit no-ops that contact no
host: `--present True` reports that systemd is already provided by the
distribution and `--present False` leaves it installed because removing the init
system is not a reversible supporting-software teardown. Inventory entries are
validated and listed, and hosts outside the supported families are never
contacted. Run it before the examples:

    uv run python examples/modules/systemd/provision_systemd.py --inventory inventory.json --present True

`--present False` reports the same no-op teardown. The example scripts assume
systemd is present, do not call it to provision anything, only import utility
functions (`inventory_parser`, `SUPPORTED_FAMILIES`) from it, and undo their own
changes.

## Managing a service

The service operation: `systemd.service` is the canonical home of the
operation formerly known as `server.service` (which remains a deprecated
alias). It ports the baseline's `systemd.service` and manages one unit along two
independent axes — `running` against the
[`SystemdServiceState`][reemote.modules.systemd.systemd.SystemdServiceState]
fact and `enabled` against
[`SystemdServiceEnabled`][reemote.modules.systemd.systemd.SystemdServiceEnabled]
— yielding a command only where the unit differs from the request. Either axis
can be opted out of with `None`: the final request is `running=None` —
Ansible's `state: omit` — which manages only the boot setting and leaves the
unit's running state exactly as it is. The script also shows the reemote
extensions and remaining options: a plain `reloaded=True` (`systemctl reload`)
beside `reloaded=True` with `soft_reload=True`
(`systemctl reload-or-try-restart`, gated on the unit actually running),
`restarted=True` on its own (a single `systemctl restart`) and with `sleep=1`
(split into stop / sleep / start), the
fact-gated `daemon_reload=True` and `reset_failed=True` flags, a
disable-then-enable `now=True` (`--now`) cycle, a `running=None` boot-state
re-assert, and `no_block=True`/`force=True`. It gathers
`SystemdServiceState` and `SystemdServiceEnabled` directly for the web server
unit, the global all-users `SystemdServiceEnabled` state of
`systemd-tmpfiles-setup`, and scoped reads of the static
`systemd-tmpfiles-clean` unit through `user_mode=True`, the named user manager
(`user_mode=True` with `user_name`, with and without `machine=".host"`), and
the system manager's user-session view (`machine=".host"` with `user_name`, and
`user_name` alone); the same scoped forms are requested as harmless no-ops, and
`global_scope=True` enables the all-users `systemd-tmpfiles-setup` unit
(`running=None`, with `--no-block --force`).
The managed unit is chosen per OS family by `web_server_unit` — `httpd` on the
RHEL-family RedHat hosts, `apache2` on the Debian-family `ubuntu` host — a
branch on static `host.family` that stays identical across both phases, so the
determinism guard holds even though the unit name differs per host.

The example installs nothing, so the web-server requests carry the guard tuple
`when=(is_supported, has_unit)`: `is_supported` drops hosts outside the
supported families, and `has_unit` drops a systemd host where no package ever
installed the unit — `systemctl start` there answers exit 5 `Unit ... not
found`, and `systemd.service` cannot tell that unit from a merely stopped one.
`has_unit` reads a `SystemdUnitProperties` `LoadState` snapshot (`not-found`
against `loaded`) that `main()` gathers with `gather_fact` before either deploy
runs, the same control-side-snapshot shape as the SELinux autorelabel example,
so the predicate itself stays fact-free and equal in both phases. The scoped
no-op requests carry `is_supported` or `(is_supported, has_login_user)`, and the
global request carries `(is_supported, has_prior_global)` so it runs only where
the snapshot recorded the all-users unit. The row therefore reads *skipped
where there is no webserver* rather than failed, and it acts only on the hosts
that genuinely carry the unit. A cleanup deploy in `finally` stops and disables
the unit and restores the snapshotted global enablement even after a failed
apply; `--check` never runs it. The cleanup stops/disables unconditionally, so
a web server that was already running is left stopped.

::: systemd_service
    options:
      members: []

## Reloading the daemon

The daemon-reload operation: `systemd.daemon_reload` ports the baseline's stateless
`systemctl daemon-reload` and keeps that contract in the no-unit form — it
reads no fact and always yields, so every planned reload shows as a change.
With a `unit` the operation becomes state-gated: it reads
[`SystemdNeedDaemonReload`][reemote.modules.systemd.systemd.SystemdNeedDaemonReload]
and yields the reload only while that unit's cached fragment is stale — the
idempotent companion of a `files.install` of a unit file, so a converged
second pass reports no change. The script runs both forms side by side to
show the contrast in the plan, with `no_block=True` and `force=True`. It also
gathers `SystemdNeedDaemonReload` directly before either deploy runs — for the
web server unit per family and for the static `systemd-tmpfiles-clean` unit in
the `user_mode=True`, named-user manager (with and without `machine=".host"`)
and system-manager user-session (`machine=".host"` with `user_name`, and
`user_name` alone) scopes — and issues the stateless and named-user manager
reloads. The machine-scoped forms stay state-gated on the safe unit: the
system-manager forms (`machine=".host"` with `user_name`, and `user_name`
alone) require interactive authentication for
`systemctl --machine=... daemon-reload` even under `sudo`, and the named
user's manager form (`user_mode=True` with `machine=".host"` and `user_name`)
is gated the same way, keeping each request fact-reading and no-op instead of
emitting a live command. A daemon reload leaves no file or service residue to
undo, so the example needs no cleanup pass.

::: systemd_daemon_reload
    options:
      members: []

## Masking a unit

The mask operation: `systemd.mask` is a reemote original, bidirectional and
idempotent through one present-flagged path. It reads the unit's
`UnitFileState` from
[`SystemdUnitProperties`][reemote.modules.systemd.systemd.SystemdUnitProperties]
and yields `systemctl mask` only when the unit is not already masked
(`masked=False` yields `unmask`). Masking symlinks the unit to `/dev/null` so
neither a manual start nor a dependency can activate it — stronger than
`disable`, which only clears the boot setting. The script runs a full
mask → no-op → unmask cycle on the web server unit and mask → unmask cycles on
the scoped dummy unit `reemote-example-mask` (the same shape as
`selinux.permissive_domain`) — exercising `user_mode=True`, the named user
manager (`user_mode=True` with `user_name`, with and without `machine=".host"`),
the all-users `global_scope=True` scope, and fact-reading no-op unmask requests
for the system manager's machine-scoped views — with `no_block=True` and
`force=True` on every request, so the units are restored before the deploy
finishes and a later `service`/`preset` deploy is not blocked by a lingering
mask — safe to run live. A cleanup deploy in `finally` unmasks the web server
and dummy unit in each scope the deploy masks in (httpd's system scope, the
dummy unit's login-user manager, named user manager with and without
`machine=".host"`, and global scope) should the apply fail after masking, and
`--check` never runs it; the cleanup unmask is unconditional, so a unit that
was already masked before the run would be unmasked.

::: systemd_mask
    options:
      members: []

## Clearing a failed state

The reset-failed operation: `systemd.reset_failed` is a reemote original
covering the reset-only case (the enhanced `service` keeps a `reset_failed`
flag too). It reads
[`SystemdServiceState`][reemote.modules.systemd.systemd.SystemdServiceState]
and yields `systemctl reset-failed` only when the unit's `ActiveState` is
`failed` — the recovery step before a start, since a failed unit otherwise
refuses to start. Every request sets `no_block=True` and `force=True`; the
example adds scoped no-op requests on the static, normally inactive
`systemd-tmpfiles-clean` unit through `user_mode=True`, the named user manager
(with and without `machine=".host"`) and the system manager's user-session
view, which read the fact and yield no command because the unit is not failed.
Clearing the failed state is an irreversible maintenance action (there is no
meaningful inverse that re-fails a unit) and leaves no file or service
artifacts, so the example needs no cleanup pass.

::: systemd_reset_failed
    options:
      members: []

## Host-policy prerequisite (drop-in, tmpfiles, sysusers, timer)

The drop-in, tmpfiles, sysusers and timer operations spool their file into a
dest-derived `/tmp` directory with an **unprivileged** scp transfer, then install
it with an **elevated** `sh -c` (`mkdir` + `cp` + `chmod`). The scripts are correct —
`sudo=True` is set and the transfer is never elevated — but on the RedHat demo
hosts (`web1`/`web2`) SELinux is `Enforcing` and `sudo` transitions to the
confined `staff_t` domain, which blocks the install two ways:

- the scp spool lands mode `0600` owned by the connecting user, and `staff_t`
  lacks `CAP_DAC_OVERRIDE`, so the elevated `cp` cannot read another user's
  private file (`cp: cannot open
  '/tmp/reemote-systemd-<digest>/systemd.conf' for reading:
  Permission denied`);
- creating a new `etc_t`-labelled directory such as `/etc/sysusers.d` is denied
  (`mkdir: cannot create directory '/etc/sysusers.d': Permission denied`),
  whereas the existing `systemd_unit_file_t`-labelled `/etc/systemd/system` is
  writable.

These are host-policy limits, not script defects: the same examples converge on
the unconfined `ubuntu` host. To run them on the RedHat hosts, give `sudo` an
unconfined domain (e.g. `unconfined_t`) or set SELinux permissive, then re-run.

## Installing a drop-in override

The drop-in operation: `systemd.dropin` is a reemote original that manages a
fragment under `/etc/systemd/system/<unit>.d/<filename>.conf`, overriding
selected settings of a vendor unit without editing the packaged file. It
writes only when the content differs (idempotent through the in-namespace
content fact), then chains `daemon-reload`; `restart=True` would also restart
the unit. The write follows the `dnf.repo` spool pattern — an unprivileged scp
transfer to `/tmp` then an elevated install — and the file-name parameter is
`filename`, not the reserved `op` meta-parameter `name`. The default path is
`/etc/systemd/system/<unit>.d/`; `global_scope=True` selects
`/etc/systemd/user/<unit>.d/` and performs only the file transfer/install or
removal. Global drop-ins cannot chain `daemon-reload` or `restart`, because
`systemctl --global` is a unit-file scope rather than a manager scope; the new
configuration is picked up by a later user-manager reload or login. For system
scope, `no_block` and `force` are forwarded to the chained daemon-reload and
restart commands. The example writes the httpd override twice (the second, with explicit
`daemon_reload=True`, is a no-op in apply; both pass `no_block`/`force`), and
removes it once in cleanup, installs two drop-ins on
the static `systemd-tmpfiles-clean` unit — one with `daemon_reload=False` and
`restart=True`, and one with the default `daemon_reload=None` (True in system
scope) plus `restart=True` so the write chains daemon-reload then restart — and
installs a drop-in in the all-users `global_scope=True` tree for the nonexistent
`reemote-example` unit. The example is self-restoring: a cleanup deploy in
`finally` removes the httpd, safe-unit, chain and global drop-ins again
(`present=False`; system removals also daemon-reload), even after a failed
apply. Removal deletes the drop-in file only, so an empty `.d` directory created
by the install may remain on the host.

::: systemd_dropin
    options:
      members: []

## Declaring a timer

The timer operation: `systemd.timer` is a reemote original rendering a
`/etc/systemd/system/<unit>.timer` unit file from typed fields instead of raw
content — `on_calendar` (a single systemd calendar expression or a tuple
rendered as repeated `OnCalendar=` lines), `persistent` (renders
`Persistent=true` or `Persistent=false` so missed runs are caught up after
downtime) and an optional `description` (a `[Unit]` `Description=` line). It
writes only when the rendered content differs (idempotent through the
in-namespace content fact), then chains `daemon-reload`; `present=False`
removes the unit file and reloads. The write follows the `dnf.repo` spool
pattern — an unprivileged scp transfer to `/tmp` then an elevated install — and
a bare unit name gains `.timer` while other unit suffixes are rejected.
`global_scope=True` selects `/etc/systemd/user/` and performs only the
file transfer/install or removal (no manager reload can be chained, and it
cannot be combined with `user_mode`/`machine`/`user_name`). `no_block` and
`force` are forwarded to the chained daemon-reload. The example installs a
system-scope timer twice (the second is an idempotent no-op in apply) with two
`OnCalendar=` schedules and `persistent=True`, and a global-scope timer with
`persistent=False`; neither timer is enabled or started. It is self-restoring:
a cleanup deploy in `finally` removes the system and global timer files again
(`present=False`; the system removal also daemon-reloads), even after a failed
apply.

::: systemd_timer
    options:
      members: []

## Declaring runtime files and directories

The tmpfiles operation: `systemd.tmpfiles` is a reemote original managing a
`/etc/tmpfiles.d/<filename>.conf` fragment. It writes only when the content
differs, then applies it with `systemd-tmpfiles --create` so the declared
runtime paths exist immediately rather than at the next boot. `present=False`
removes the config file only. Same spool-and-install pattern and `filename`
parameter as the drop-in; system-scope only. The example is self-restoring: a
cleanup deploy in `finally` removes the config again and deletes the
`/run/myapp` runtime directory with `files.directory(present=False)`, even after
a failed apply.

::: systemd_tmpfiles
    options:
      members: []

## Declaring system users and groups

The sysusers operation: `systemd.sysusers` is a reemote original managing a
`/etc/sysusers.d/<filename>.conf` fragment — the declarative alternative to
imperative `useradd`. It writes only when the content differs, then applies it
with `systemd-sysusers` so the declared accounts exist immediately.
`present=False` removes the config file only; it does **not** delete the
users/groups it created. Same spool-and-install pattern and `filename`
parameter; system-scope only. The example is self-restoring: a cleanup deploy in
`finally` removes the config again and deletes the `myapp` user and group with
`server.user(present=False)` and `server.group(present=False)`, even after a
failed apply.

::: systemd_sysusers
    options:
      members: []

## Applying a preset policy

The preset operation: `systemd.preset` is a reemote original applying a unit's
vendor preset policy. It reads
[`SystemdUnitFiles`][reemote.modules.systemd.systemd.SystemdUnitFiles] and
yields `systemctl preset <unit>` only when the unit's current state differs
from its preset policy; a unit already matching, or with no policy, is a no-op.
`all_units=True` would instead issue a stateless `systemctl preset-all`. The
example passes `no_block=True` and `force=True` everywhere, adds scoped no-op
requests on the static, preset-less `systemd-tmpfiles-clean` unit through
`user_mode=True`, the named user manager (`user_mode=True` with `user_name`,
with and without `machine=".host"`) and the system manager's user-session view
(`machine=".host"` with `user_name`, and `user_name` alone), applies a
single-unit all-users preset to `systemd-tmpfiles-setup` with
`global_scope=True`, and issues a global `all_units=True` preset-all. It
snapshots each supported host's `httpd` unit-file state and every global unit
whose state differs from its preset (`SystemdUnitFiles`) before deploying and
builds the cleanup deploy from that snapshot (`build_cleanup(global_restore)`):
a cleanup deploy in `finally` restores that captured enablement with
`systemd.service(running=None)` — re-enabling a unit the preset disabled or
disabling one it enabled — for httpd (under `when=(is_supported,
has_prior_state)`) and for each recorded global unit (`global_scope=True`, under
`when=is_supported`), even after a failed apply; `--check` never runs it. Hosts
where `httpd` was absent or in a state other than `enabled`/`disabled` are
skipped by the httpd cleanup guard, since there is no enablement axis to restore
there.

::: systemd_preset
    options:
      members: []