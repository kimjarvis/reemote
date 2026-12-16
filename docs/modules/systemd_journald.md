# systemd_journald module

The `systemd_journald` module reads systemd-journald's effective configuration,
storage, disk usage and verification state, and manages drop-ins, persistence and
`journalctl` maintenance without installing the daemon. It does not replace
package or [`systemd`](systemd.md) service management; compose those operations
first.

## Facts

::: reemote.modules.systemd_journald.systemd_journald
    options:
      show_root_heading: false
      members:
        - JournaldConfig
        - JournaldDiskUsage
        - JournaldStorageMode
        - JournaldVerifyStatus

## Operations

::: reemote.modules.systemd_journald.systemd_journald
    options:
      show_root_heading: false
      members:
        - config
        - persistent
        - vacuum
        - rotate
        - flush

<!---

`JournaldConfig` reads `systemd-analyze cat-config systemd/journald.conf`, with a
plain `cat` fallback for older hosts. Only assignments in `[Journal]` sections are
retained; later files and assignments win. The result includes vendor and runtime
drop-ins on real hosts, while the simulation models the admin-managed main file and
`/etc/systemd/journald.conf.d/*.conf`.

`JournaldDiskUsage` parses `journalctl --disk-usage` into bytes, returning `None`
when no journals are available. `JournaldStorageMode` combines the effective
`Storage=` setting with the presence of `/var/log/journal`: explicit
`persistent`, `volatile` and `none` values are authoritative, while `auto`
resolves to `persistent` when the directory exists and `volatile` otherwise.
`JournaldVerifyStatus` converts `journalctl --verify` into a boolean marker so a
corrupt or absent journal reports `False` rather than turning the read into a
failed command.

`config` manages one complete drop-in under
`/etc/systemd/journald.conf.d/`, defaulting to `99-reemote.conf`. `settings` is an
ordered tuple of `(key, value)` pairs rather than a dict because operation
arguments must be hashable; duplicate keys collapse with the last value winning.
The rendered file is sorted by key and compared as a whole, so stale settings are
removed rather than merged. `present=False` removes the file. A changed write or
removal restarts `systemd-journald.service` unless `restarted=False`.

Writes follow the spool-and-install pattern: an unprivileged transfer places the
content at a destination-derived `/tmp` path, then an elevated `sh -c` creates the
drop-in directory, installs the file `0644`, and removes the spool. The request
must therefore be flagged `sudo=True`; the transfer itself remains unprivileged.

`persistent` reconciles both halves of persistent storage. Enabling it repairs
`/var/log/journal` to `root:systemd-journal` mode `2755`, manages a dedicated
`99-reemote-persistent.conf` containing `Storage=persistent`, restarts journald
when that file changes, and flushes runtime journals when enabling storage or
repairing the directory. Disabling it manages `Storage=volatile`, restarts
journald when needed, then removes the persistent directory. The dedicated
drop-in keeps this decision separate from a user-managed `config()` drop-in and
is reconciled even when another file currently supplies the same effective
value. If a later drop-in overrides the managed file's `Storage=` value, the
operation raises `ValueError` instead of repeatedly writing a file that cannot
take effect.

`vacuum` maps its options to `journalctl --vacuum-size`, `--vacuum-time` and
`--vacuum-files`. A size limit is fact-gated by `JournaldDiskUsage` and is skipped
when current usage is already within the threshold. Age and count limits are
intentionally stateless because the proposed fact set exposes no archive
inventory; `journalctl` applies those limits and removes only eligible archived
files. At least one limit is required.

`rotate` and `flush` are explicit maintenance actions and always yield
`journalctl --rotate` or `journalctl --flush`. They are not declarative state, so a
repeated request performs the action again.

All mutations require root: flag their requests `sudo=True`. The facts are
read-only and need no elevation.

## Examples

The scripts under
[`examples/modules/systemd_journald/`](../examples/modules/systemd_journald.md)
cover all four facts and all five operations. They read the inventory file named
by `--inventory` (e.g. `inventory.json`), assume systemd-journald is already
present on Ubuntu and RedHat (the standalone `provision_systemd_journald.py
--inventory inventory.json --present True` is an explicit no-op), guard on
`is_supported` to skip the Alpine host, and connect for real; the offline pytest
suite never executes them against those hosts. The operation examples stop after
the dry plan with `--check` (the read-only facts script makes no changes and has
no such switch). The `config` example writes the default `99-reemote.conf`
drop-in twice and a custom-named `98-reemote-no-restart.conf` drop-in with
`restarted=False`; the `config` and `persistent` enable examples snapshot
pre-existing drop-ins, the drop-in directory, journald's running state (and, for
`persistent`, `/var/log/journal`) before applying, failing closed on non-regular
or unreadable paths and on any service state other than `active`/`inactive`, and
restore that captured state in a cleanup pass -- restoring pre-existing content
and metadata, removing only files or directories the example itself created,
restoring the journald configuration before touching `/var/log/journal`, stopping
journald before directory restoration when something actually changed, and
restoring journald's captured running state last without a spurious restart when
nothing changed. The `vacuum` example exercises size, time and file-count limits,
while the `persistent_disable` (`enabled=False`, which removes `/var/log/journal`),
`vacuum`, `rotate` and `flush` examples are irreversible maintenance actions.

-->
