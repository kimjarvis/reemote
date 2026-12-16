# Module examples: sysctl_d

Scripts under `examples/modules/sysctl_d/` demonstrate the three facts and four
operations of the
[`sysctl_d`](../../modules/sysctl_d.md) module. They connect to real hosts.
**Host prerequisite:** `sysctl` ships in the baseline `procps`/`procps-ng`
package on Ubuntu and RedHat, so there is no supporting software to install or
uninstall. The standalone, non-rendered `provision_sysctl_d.py` program is still
the directory's provisioning boundary: it requires `--inventory`/`-i` (a path to
an existing inventory file, help `"inventory file"`, with no default) and
`--present`/`-p` (`True` provisions, `False` uninstalls and restores the host),
and both directions are explicit no-ops that contact no host. Run it before the
examples:

    uv run python examples/modules/sysctl_d/provision_sysctl_d.py --inventory inventory.json --present True

`--present False` reports the same no-op teardown: removing `procps` would take
the host's core process tools with it. The example scripts assume `sysctl` is
already present, do not call the provisioning action, and only import utility
functions (`inventory_parser`, `SUPPORTED_FAMILIES`) from the helper. Every
script reads the inventory file named by `--inventory` (e.g. `inventory.json`)
and validates it up front with `validate_inventory`, and guards on
`is_supported` against `SUPPORTED_FAMILIES`, admitting only the Ubuntu and
RedHat families; hosts in other families (including Alpine, which is outside the
module's supported families) are skipped and never connected. The offline pytest
suite imports the scripts and builds their requests but never opens those
connections.

The three read-only fact examples (`sysctl_d_drop_in_files.py`,
`sysctl_d_drop_in_config.py`, `sysctl_d_effective.py`) keep the Ubuntu and
RedHat hosts from the inventory file, gather their facts through `gather_fact`,
print the skipped hosts on a visible line, and print the results as JSON. The
drop-in facts exercise non-default inputs as well: `sysctl_d_drop_in_files.py`
lists both the default `/etc/sysctl.d` and a non-default `/run/sysctl.d`
(`SysctlDropInFiles(path=...)`), while `sysctl_d_drop_in_config.py` reads the
conventional example file and an absent path that returns `{}`. They make no
host changes and have no `--check` switch.

The write and reload examples (`sysctl_d_file.py`, `sysctl_d_setting.py`,
`sysctl_d_reload.py`) change root-owned drop-ins and live kernel settings. The
prune example deliberately targets a dedicated `/etc/sysctl.d/reemote-example`
subdirectory rather than the system drop-in directory, but it still deletes
every `*.conf` child outside its allowlist. Each operation example prints a
dry-run plan followed by the real apply log (`--check` stops after the plan),
and is self-restoring: a cleanup deploy in `finally` restores captured state
even after a failed apply, so the shared host is left as found. The examples
also exercise the branches that change or reload more than the managed file:
`sysctl_d_file.py` passes a non-default `mode` and removes the drop-in with
`present=False, apply=True` (explicitly selecting procps with `busybox=False`),
`sysctl_d_setting.py` removes a key with `present=False` and stages a write with
`apply=False`, `sysctl_d_reload.py` runs both the scoped and the default
whole-system reload, and `sysctl_d_prune.py` prunes with the default `apply=True`
and repeats the prune to show convergence. The whole-system reload cases are
stateless and strict: they may reapply other host configuration and fail on a
broken drop-in outside the example. Review plans carefully and use throwaway
hosts.

## Listing drop-in files

[`SysctlDropInFiles`][reemote.modules.sysctl_d.sysctl_d.SysctlDropInFiles] returns
sorted absolute paths for direct `*.conf` children of the requested directory.
The listing is the inventory used by allowlist pruning. The fact script
materializes the hosts from the inventory file, filters them with
`is_supported`, gathers the fact once for the default `/etc/sysctl.d` and once
for the non-default `/run/sysctl.d` (exercising `path`), closes every connection
in a `finally` block, and never connects the skipped hosts.

::: sysctl_d_drop_in_files
    options:
      members: []

## Parsing a drop-in file

[`SysctlDropInConfig`][reemote.modules.sysctl_d.sysctl_d.SysctlDropInConfig] reads
one file into string-valued assignments. Whole-line comments are ignored, inline
comment characters remain part of the value, and the last duplicate key wins. A
missing file produces an empty dictionary; the example reads both the
conventional `50-network.conf` and an absent path so the `{}` result appears
alongside a parsed mapping.

::: sysctl_d_drop_in_config
    options:
      members: []

## Reading live kernel parameters

[`SysctlEffective`][reemote.modules.sysctl_d.sysctl_d.SysctlEffective] reads
`sysctl -a` and returns string-valued runtime settings. Combine it with the
persisted settings to detect configuration-versus-runtime drift; changing a
file alone does not prove that the live kernel matches it.

::: sysctl_d_effective
    options:
      members: []

## Managing a whole drop-in file

[`sysctl_d.file`][reemote.modules.sysctl_d.sysctl_d.file] renders the exact
settings tuple into deterministic whole-file content and writes only when the
parsed assignments differ or the file is missing. The example snapshots the
existing `50-network.conf` and the live values of its managed keys before
deploying, writes the drop-in with a non-default `mode="0640"` twice to
demonstrate lockstep convergence, then removes it twice with `present=False`.
The first write pair plans both as changes while apply writes once and reports
the second as already up to date; the first removal deletes the drop-in and
runs the whole-system reload with `busybox=False` (explicitly selecting the
procps `sysctl --system` rendering without probing), while the second removal
reports the file already absent. The whole-system reload is strict and
stateless: it can fail on a broken drop-in elsewhere and may reapply unrelated
host configuration. It prints a dry-run plan followed by the real apply log
(`--check` stops after the plan) and is self-restoring: a cleanup deploy in
`finally` restores a pre-existing drop-in byte for byte with its original mode
and owner, removes the example drop-in with `present=False, apply=False` when it
was absent before, and restores the captured live kernel values with
runtime-only `sysctl -w` writes, even after a failed apply.

::: sysctl_d_file
    options:
      members: []

## Managing one assignment

[`sysctl_d.setting`][reemote.modules.sysctl_d.sysctl_d.setting] preserves
unrelated assignments and comments, replaces the first active occurrence of a
key, drops later duplicates and appends a missing key. With `present=False`, it
removes the assignment instead. The example snapshots the existing
`50-network.conf`, its parsed assignments and live kernel values before
deploying, sets the key twice to show idempotence, removes it twice with
`present=False` (the first removal deletes the key, leaving an empty file when it
was the last assignment, and runs the scoped `sysctl -p <file>`; the second
reports it already absent), and finally stages the key again with `apply=False`,
writing the file without a reload. It prints a dry-run plan followed by the real
apply log (`--check` stops after the plan) and is self-restoring: a cleanup
deploy in `finally` restores the captured drop-in state (or removes the example
drop-in when it was absent) and restores the captured live kernel values,
including every pre-existing assignment the scoped reload may have re-applied,
even after a failed apply.

::: sysctl_d_setting
    options:
      members: []

## Reloading configuration

[`sysctl_d.reload`][reemote.modules.sysctl_d.sysctl_d.reload] is stateless. The
scoped form runs `sysctl -p <file>`; the default system form runs
`sysctl --system` on a `procps` host. The example stages its own drop-in with
`sysctl_d.file(..., apply=False)`, then exercises both forms: the scoped
`reload(file=PATH)` applies only that file, and the default `reload()` probes the
backend and runs `sysctl --system`, applying the host's own configuration in
precedence order. The whole-system form is strict and stateless: a broken
drop-in anywhere in the walk fails the run, and live settings outside the
example's managed keys may be reapplied (cleanup restores only its own drop-in
and the captured values of the staged keys). It prints a dry-run plan followed by
the real apply log (`--check` stops after the plan) and is self-restoring: a
cleanup deploy in `finally` restores a pre-existing drop-in or removes the
example drop-in, then restores the captured live kernel values, even after a
failed apply.

::: sysctl_d_reload
    options:
      members: []

## Pruning unmanaged drop-ins

[`sysctl_d.prune`][reemote.modules.sysctl_d.sysctl_d.prune] removes direct
`*.conf` children not named in the absolute-path allowlist. A removal is followed
by the whole-system reload unless `apply=False`. The example keeps one file in a
dedicated directory and does not prune `/etc/sysctl.d` itself; it bootstraps a
kept and a stale drop-in, prunes with the default `apply=True` so removing the
stale drop-in triggers the whole-system reload, then repeats the identical prune
to show convergence (the repeat finds no unmanaged files and yields nothing).
The example directory is outside the direct `*.conf` walk, but the whole-system
reload still applies the host's own configuration; it is strict and stateless,
so a broken drop-in elsewhere fails the run and unrelated live settings may be
reapplied. `--check` probes that setup read-only and reports when the drop-ins
are absent. A cleanup deploy in `finally` removes the example directory it
created even after a failed apply.

::: sysctl_d_prune
    options:
      members: []
