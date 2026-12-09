# Module examples: sysctl_d

Scripts under `examples/modules/sysctl_d/` — one per fact or operation of the
[`sysctl_d`](../../modules/sysctl_d.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and error-reporting contract.

The three read-only fact examples gather `SysctlDropInFiles`,
`SysctlDropInConfig` and `SysctlEffective` through `gather_fact` and print the
results. Each gather runs unguarded on every inventory host — the facts only read
`sysctl -a` or a drop-in file, present on every family. The four operation examples
validate the project-root `inventory.json`, print a dry-run plan, then apply a
branch-free deploy on **every** host: the whole-system reload that follows a removal
used to be the only reason to exclude Alpine, because BusyBox's `sysctl` applet has no
`--system`, and the module now probes which `sysctl` the host has and walks the same
precedence with `sysctl -p` where it is missing. Every mutating request therefore
carries the host family's escalator (`sudo=not doas, doas=doas`) rather than a `when`
guard — writing root-owned `/etc` and reloading kernel settings needs root, while the
spool transfer itself stays unprivileged, and the sudo-less Alpine demo host rides the
driver's passwordless `doas -n`.

The write and reload examples change root-owned configuration and live kernel
settings. The prune example deliberately targets a dedicated
`/etc/sysctl.d/reemote-example` subdirectory rather than the system drop-in
directory, but it still deletes every `*.conf` child outside its allowlist.
Review plans carefully and use throwaway hosts. `deprovision_sysctl_d.py` is the
directory's teardown twin: it removes the managed drop-in and the example directory,
then replays each host's own configuration. The offline example harness
exercises these scripts with `SimulatedHost`; the scripts themselves never open
network connections during pytest.

## Listing drop-in files

[`SysctlDropInFiles`][reemote.modules.sysctl_d.sysctl_d.SysctlDropInFiles] returns
sorted absolute paths for direct `*.conf` children of the requested directory.
The listing is the inventory used by allowlist pruning.

::: sysctl_d_drop_in_files
    options:
      members: []

## Parsing a drop-in file

[`SysctlDropInConfig`][reemote.modules.sysctl_d.sysctl_d.SysctlDropInConfig] reads
one file into string-valued assignments. Whole-line comments are ignored, inline
comment characters remain part of the value, and the last duplicate key wins. A
missing file produces an empty dictionary.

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
parsed assignments differ or the file is missing. The example yields the same
request twice to demonstrate lockstep convergence: prepare plans both as changes,
while apply performs the first write and reports the second as already up to
date.

::: sysctl_d_file
    options:
      members: []

## Managing one assignment

[`sysctl_d.setting`][reemote.modules.sysctl_d.sysctl_d.setting] preserves
unrelated assignments and comments, replaces the first active occurrence of a
key, drops later duplicates and appends a missing key. With `present=False`, it
removes the assignment instead. The example performs the same set twice to show
idempotence.

::: sysctl_d_setting
    options:
      members: []

## Reloading configuration

[`sysctl_d.reload`][reemote.modules.sysctl_d.sysctl_d.reload] is stateless. The
scoped form runs `sysctl -p <file>`; the default system form runs
`sysctl --system` on a `procps` host, and the same precedence as a `sysctl -p` walk
where `sysctl` is the BusyBox applet. The example uses the scoped form to avoid
reapplying unrelated host configuration during routine convergence.

::: sysctl_d_reload
    options:
      members: []

## Pruning unmanaged drop-ins

[`sysctl_d.prune`][reemote.modules.sysctl_d.sysctl_d.prune] removes direct
`*.conf` children not named in the absolute-path allowlist. A removal is followed
by the whole-system reload unless `apply=False`. The example keeps one file in a
dedicated directory and does not prune `/etc/sysctl.d` itself.

::: sysctl_d_prune
    options:
      members: []
