# snap module

The `snap` module manages Snap Store packages — reading an installed snap's
identity and version, the list of installed snaps, and a snap's (or the virtual
`system` namespace's) configuration — and reconciles installs, removals, channel
switches and config options. It does not install `snapd` or manage its service;
compose package-manager and [`systemd`](systemd.md) operations for those tasks.

::: reemote.modules.snap.snap
    options:
      show_root_heading: false
      members:
        - SnapOptions
        - SnapOptionsSetCommand
        - SnapPackage
        - SnapPackageInfo
        - SnapPackages
        - options
        - package



<!---

`reemote.modules.snap.snap` holds the snap facts and the `snap.package` and
`snap.options` operations. `SnapPackage` reads one installed snap package's
identity (its
name, publisher, store id, tracked channel and installed version) from the
labelled field rows of `snap info <package>`, and `SnapPackages` lists the
bare `snap list` names of every installed snap — both mirroring the baseline's
`snap` facts and wrapping their commands in `2>/dev/null || true` so a host
without `snap` reads as absent rather than raising
`CommandNotFoundError` (the baseline's `requires_command` gating is deliberately
dropped). `SnapPackage`'s entry is typed as the exported `SnapPackageInfo`
TypedDict, which renames the baseline's hyphenated `snap-id` key onto the valid
`snap_id` identifier — the same label-to-key normalization `ApkPackageInfo`
makes of apk's headers. An absent package reads as `None` (the
`apt.DebPackage`/`dnf.RpmPackage` None-on-absent convention) rather than
the baseline's `default = dict` empty `{}`; on RedHat the EPEL `snapd` client
is RPM-managed rather than a snap, so `SnapPackage('snapd')` reads as `None`.

`snap.package` is the operation counterpart of the baseline's `snap.package`: it
installs, removes, or re-channels the named snaps. Its idempotence reads
`SnapPackage` once per requested name — `None` means not installed (install,
or nothing under `present=False`), while an installed snap tracked on a
different `channel` yields a channel switch (snap has no separate `switch`
verb, so `snap refresh --channel=` moves it). Requests install, then remove,
then refresh, in the baseline's order, each rendered through the
`SnapInstallCommand`/`SnapRemoveCommand`/`SnapRefreshCommand` descriptors.
`classic` adds snap's `--classic` confinement flag to installs only; the
`channel` defaults to `latest/stable`. Installing, removing and refreshing
all write system state, so the request is flagged `sudo=True`; the
per-package fact read is unprivileged. Unlike the baseline's two-fact design,
existence is derived from `SnapPackage`'s None-on-absent answer rather than
a separate `snap list` membership check, so one read serves both questions
for the handful of names a request names.

`SnapOptions` reads `snap get -d <package>` and returns a flat `dict[str, str]`.
Nested JSON objects become dotted keys (`proxy.http`), and scalar values use
their `str` representation (`true` reads as `"True"`). Array values become
compact JSON strings with sorted object keys, so `[1, 2]` reads as `"[1,2]"`
and can be compared directly with an `options` assignment. No configuration, an
absent snap, or a host without the client reads as `{}` (including
`SnapOptions('snapd')` on RedHat, where the client is an RPM rather than a
snap). Its default argument
is `package="system"`, snapd's virtual namespace for global settings such as
`proxy.http` and `proxy.https`. A login-user read denied with `access denied (try
with sudo)` is re-read through `run_shell_privileged_auto`, so the fact uses the
host's selected escalation tool and sees existing configuration instead of
reporting an empty namespace. Other non-zero exits raise `CommandError`; only a
missing client or a known absent/empty namespace reads as `{}`.

`snap.options` reconciles those values through `SnapOptions` and emits one
`SnapOptionsSetCommand` (`snap set -s <package> key=value ...`) per namespace with
missing or changed assignments. `options` accepts `key=value`, applied to every
requested package, and `snap:key=value`, applied only to that snap. Duplicate
keys use the last requested value. Malformed assignments and prefixes naming a
snap outside `packages` raise `ValueError`; empty requests are no-ops. An empty
value is snapd's own unset form: `proxy.http=` clears the option, and the fact
reads the key back as `""` (snapd keeps the name), so the request converges. Use
`packages=("system",)` for snapd configuration — and reverse such a write in the
same example (its cleanup restores the snapshotted pre-run values) because
`system` changes how every later store transaction on the host reaches the
store rather than how one snap behaves.
Ordinary snaps must already be
installed; configuration writes require elevation. Fact reads try the login
user first and retry snapd's access-denied response with the host-selected
escalation tool, using `-d` to force JSON document output. The `-s` flag forces
string storage, so values such as `true`, `false`, and `null` round-trip without
changing type. Array-valued assignments are canonicalized to compact JSON with
sorted object keys before comparison, matching the fact's array representation.

The examples under `examples/modules/snap/` assume the client is already
present and run under a standalone `provision_snap.py` with a required
`--inventory` and a boolean `--present`: on the RedHat hosts a `DnfPackages`
preflight detects which of `epel-release` and `snapd` are missing (`epel-release`
matches an installed package name starting with that prefix, covering
AlmaLinux 10's `epel-release-almalinux-altarch`). For each missing package
`--present True` writes its marker file through `files.install`
(`/var/lib/reemote-snap-epel`, `/var/lib/reemote-snap-snapd`) immediately before
installing it with `dnf.packages`, so a failed marker write prevents the
install while an interrupted install stays owned for teardown. After the deploy
it runs one elevated `Shell` action enabling `snapd.service`/`snapd.socket` and
creating the `/snap` symlink — the two things that RPM leaves to the operator —
only on hosts where the helper installed `snapd`; a host that already carried
`snapd` keeps its existing unit state and symlink. `--present False` preflights
the marker files with `File`; only marked hosts get the units stopped and
disabled, `snapd` or `epel-release` removed with its marker, and `/snap`
unlinked when it is a symlink. A host that already carried `snapd` keeps its
existing package, unit state and symlink, and a host that already carried
`epel-release` keeps that package.
Ubuntu is the primary/default home of snap and ships snapd in its base image (a
minimal image takes `sudo apt update && sudo apt install snapd`), so the helper
has no Ubuntu entry and deprovisioning never purges base-image software. Hosts
in the `"Alpine"` family are not supported at all (snapd needs systemd and
glibc while Alpine uses OpenRC and musl), are skipped by each request's
`is_ubuntu_or_redhat` guard and are never contacted by the helper. The examples
only import utility functions from the helper and undo their own changes — they
remove the example snaps and any base snaps the example pulled (using a pre-run
`SnapPackages` snapshot; a pre-existing `hello-world` or `micro` is not
preserved) and restore the option values they changed from a pre-run
`SnapOptions` snapshot.

--->
