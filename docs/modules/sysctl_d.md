# sysctl_d module

The `sysctl_d` module manages Linux `sysctl.d` drop-in configuration and exposes
read-only facts for comparing persisted settings with the live kernel. It is a
separate namespace from [`sysctl`](sysctl.md): use `sysctl` for its combined
runtime-and-persistence `setting` operation, and `sysctl_d` when the drop-in
files themselves are the resource being managed. The module is supported on the
`"Ubuntu"` and `"RedHat"` host OS families only; Alpine is outside the
supported set.

The facts list direct `*.conf` children of one directory, parse one file, or read
all available runtime parameters. The operations reconcile a whole file, edit
one assignment while preserving surrounding content, reload configuration, or
prune files outside an explicit allowlist.

## Configuration precedence

The whole-system reload — `reload(file=None)`, and the reload that follows a removal
in `file` and `prune` — reads configuration in this order, with later assignments
overriding earlier ones:

1. `/etc/sysctl.d/*.conf` (administrator overrides)
2. `/run/sysctl.d/*.conf` (runtime configuration)
3. `/usr/local/lib/sysctl.d/*.conf` (locally installed defaults)
4. `/usr/lib/sysctl.d/*.conf` (vendor defaults)
5. `/lib/sysctl.d/*.conf` (vendor compatibility directory)
6. `/etc/sysctl.conf` (legacy configuration, applied last)

Files are sorted lexically within each directory; prefixes such as `50-` and
`99-` control ordering. If the same basename appears in multiple directories,
only the file from the highest-priority directory is loaded. This module's
directory-scoped facts and `prune` operation inspect only the directory
requested, defaulting to `/etc/sysctl.d`.

On the supported Ubuntu and RedHat families, `sysctl` comes from
`procps`/`procps-ng` and `sysctl --system` applies that precedence itself. The
module still accepts a `busybox` override on `file`, `reload` or `prune` for
unusual hosts outside the supported set, rendering the same order as a shell
loop over the directories above, lowest precedence first, then
`/etc/sysctl.conf`.

## Writes and privileges

Whole-file and keyed edits use spool-and-install: content is transferred without
privilege to a deterministic path under `/tmp`, then an elevated shell installs
it and removes the spool. Flag mutating requests `sudo=True` — both supported
families (Ubuntu and RedHat) escalate with `sudo`. The transfer itself remains
unprivileged.

`settings` and `keep` are tuples rather than lists or dictionaries because
operation arguments must be hashable. A changed write or edit is followed by a
scoped `sysctl -p <file>` reload by default. Removal uses the whole-system
reload, since a deleted file cannot be reloaded to unset its assignments and
live kernel parameters cannot be reset by deleting persistence. That reload is
strict: a `sysctl --system` that fails on an unreadable drop-in exits non-zero
and raises.

No per-fact or per-operation example scripts remain for the module: every fact
and operation is exercised by the live scenarios in
`tests/fixtures/live/sysctl_d/`. Those cover sorted and spaced
`SysctlDropInFiles` listings (the default `/etc/sysctl.d` and custom
directories), absent, empty and parsed `SysctlDropInConfig` files including
elevated re-reads, the `SysctlEffective` read, whole-file `file` writes with
custom modes and removals, keyed `setting` updates and removals with and
without apply, scoped and whole-system `reload` (the procps backend probe plus
explicit `busybox=True` and `busybox=False`), and allowlist `prune` with and
without apply. The whole-system reload paths are stateless and strict: they may
reapply unrelated host configuration and fail on a broken drop-in.

## Facts

::: reemote.modules.sysctl_d.sysctl_d
    options:
      show_root_heading: false
      members:
        - SysctlDropInConfig
        - SysctlDropInFiles
        - SysctlEffective
        - file
        - prune
        - reload
        - setting
