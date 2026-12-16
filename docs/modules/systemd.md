# systemd module

The `systemd` module is reemote's canonical home for systemd — `systemctl` unit
state and enabled facts, manager, target and unit-file facts, and operations for
services, timers, drop-ins, daemon reloads and unit management. It does not install
systemd or drive a non-systemd init system; use [`openrc`](openrc.md) on Alpine
and package-manager operations for installation.

<!---

The `systemd` namespace is the canonical home for systemd visibility and
control. The per-unit `SystemdServiceState`/`SystemdServiceEnabled` facts, the
`service` operation and the `unit_name` normalization helper were relocated
here from `server`, which re-exports them for backward compatibility (its
`service` is now a deprecated alias) and keeps `server.wait_service`, polling
the relocated `SystemdServiceState`.

Beyond the two the baseline ports (`SystemdStatus`/`SystemdEnabled` facts and the
`service`/`daemon_reload` operations), the namespace adds eight original facts
and seven original operations. Manager-oriented `systemctl` facts and operations
accept `user_mode`/`machine`/`user_name` to target the per-user manager, a named
machine, or a specific user's session. `global_scope=True` is deliberately
narrower: it is supported only by the `SystemdServiceEnabled` and
`SystemdUnitFiles` unit-file facts, and by the `enable`, `disable`, `mask`,
`unmask`, `preset` and `preset-all` unit-file actions. The file-based `dropin`
and `timer` operations also accept `global_scope=True`, but only to manage
`/etc/systemd/user/` files without chaining a manager reload; `tmpfiles` and
`sysusers` reject it. It cannot be combined with `user_mode`, `machine` or
`user_name`.

`SystemdUnitStatus` is the full companion to `SystemdUnitProperties`: it returns
every `systemctl show` property as a raw string, preserving multiline `Exec*`
values. Operations that emit `SystemctlCommand` also accept `no_block`
(`--no-block`) and `force` (`--force`), rendered before the action. The existing
`now` flag remains action-relative (`enable --now`) for manager scope, but is
rejected with `global_scope` because it turns a unit-file change into a runtime
operation. Runtime and manager commands — including `show`, `daemon-reload`,
`start`, `stop`, `restart`, `reload` and `reset-failed` — never render
`systemctl --global`.

Operations are idempotent through facts: they read the current state and yield a
command descriptor only when it differs from the request — `daemon_reload` with
a `unit` included, gated on the `SystemdNeedDaemonReload` read (the no-unit form
stays the baseline's stateless reload). That read answers two different kinds of
pending, because `NeedDaemonReload` alone answers only one: the *staleness* of
the fragment systemd loaded, and the load roots compared against
`FragmentPath`/`DropInPaths` for a *newly shadowing* unit file or drop-in — an
`/etc/systemd/system` override of a unit the manager still runs from `/usr/lib`,
which systemd reports as not reload-pending until the search path is re-resolved
(issue #75). A fresh unit name is pending neither way: systemd loads it lazily
on `start`/`enable`, so no reload is issued. After the reload the answers all go
back to `no`, which is what lets a handler request carry `daemon_reload=True` and
still converge. In `service`, each of the two managed axes has an opt-out
sentinel: `enabled=None` leaves the boot setting alone and `running=None`
(Ansible's `state: omit`) leaves the active state alone, so one request can
reconcile exactly the half the operator declared. With `global_scope=True`,
`service` manages only that enabled/disabled axis: `running` must be `None`, and
restart, reload, daemon-reload, reset-failed, `now` and `sleep` options must be
left unset.

The four file-based operations (`dropin`/`tmpfiles`/`sysusers`/`timer`) write
root-owned `/etc/...` paths through an unprivileged spool transfer followed by
an elevated install (the `dnf.repo` pattern), and need `sudo=True`. `timer`
renders a `.timer` unit file from typed `on_calendar` (one expression or a
tuple rendered as repeated `OnCalendar=` lines) and `persistent` (`Persistent=true`
or `false`) fields, with an optional `description`; a bare unit name gains
`.timer` and other unit suffixes are rejected. `dropin(global_scope=True)` and
`timer(global_scope=True)` manage `/etc/systemd/user/` as file-only changes:
they cannot chain a manager reload (or restart, for a drop-in), or combine
global scope with `user_mode`, `machine` or `user_name`, so the change takes
effect on a later user-manager reload or login. `tmpfiles` and `sysusers` are
system-scope only and reject `global_scope=True`.
Per-user manager config file management is a `files.edit` recipe instead. Their
file-name parameter is `filename`, not `name`: `name` is a reserved `op`
meta-parameter consumed by the driver and never forwarded to the operation.

--->

::: reemote.modules.systemd.systemd
    options:
      show_root_heading: false
      members:
        - SystemdDependencies
        - SystemdEnabled
        - SystemdFailedUnit
        - SystemdFailedUnits
        - SystemdNeedDaemonReload
        - SystemdServiceEnabled
        - SystemdServiceState
        - SystemdStatus
        - SystemdSystemState
        - SystemdTimer
        - SystemdTimers
        - SystemdUnitFile
        - SystemdUnitFiles
        - SystemdUnitProperties
        - SystemdUnitStatus
        - SystemdVersion
        - SystemdVersionInfo
        - daemon_reload
        - dropin
        - mask
        - preset
        - reset_failed
        - service
        - sysusers
        - timer
        - tmpfiles
        - unit_name
