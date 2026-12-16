# sysctl_d module

The `sysctl_d` module manages Linux `sysctl.d` drop-in configuration and exposes
read-only facts for comparing persisted settings with the live kernel. It is a
separate namespace from [`sysctl`](sysctl.md): use `sysctl` for its combined
runtime-and-persistence `setting` operation, and `sysctl_d` when the drop-in
files themselves are the resource being managed. The module and its examples
are supported on the `"Ubuntu"` and `"RedHat"` host OS families only; Alpine is
outside the supported set.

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

The examples connect to real hosts on Ubuntu and RedHat and can change both
root-owned configuration and live kernel state. They read the inventory file
named by `--inventory` (e.g. `inventory.json`), guard on `is_supported` to skip
other families such as Alpine, assume `sysctl` is already present (the
standalone `provision_sysctl_d.py --inventory inventory.json --present True` is
an explicit no-op), support `--check` to stop after the dry plan on the
operation examples, and restore their own host changes in a cleanup pass. Across
the set they exercise every fact and operation plus the main variants: a
non-default `SysctlDropInFiles` directory, an absent config path, a non-default
file `mode`, `setting(present=False)` and `apply=False`, scoped and whole-system
`reload` (including the procps backend probe and an explicit `busybox=False`),
`file(present=False)` removal, and `prune(apply=True)` with a converged repeat.
The whole-system reload cases are stateless and strict: they may reapply
unrelated host configuration and fail on a broken drop-in outside the example.
Review the plan and use throwaway hosts first. See the
[`sysctl_d` examples](../examples/modules/sysctl_d.md) for the complete set.

## Facts

::: reemote.modules.sysctl_d.sysctl_d
    options:
      show_root_heading: false
      members:
        - SysctlDropInFiles
        - SysctlDropInConfig
        - SysctlEffective

## Operations

`file` compares parsed assignments, so reordering lines or changing comments
alone does not cause a rewrite. It does not independently reconcile an existing
file's mode unless a content write is required. `setting` instead preserves
unrelated lines and comments while replacing the first active assignment,
collapsing duplicates, or removing the key.

`reload` is intentionally stateless and always yields a command. `prune` only
considers direct `*.conf` children and expects absolute paths in `keep`; it is
destructive and should normally target a dedicated example directory during
testing.

::: reemote.modules.sysctl_d.sysctl_d
    options:
      show_root_heading: false
      members:
        - file
        - setting
        - reload
        - prune
