# Module examples: pam-u2f

Scripts under `examples/modules/pam_u2f/` cover the four facts and four
operations of the [`pam_u2f`](../../modules/pam_u2f.md) module. They parse and
validate the inventory file named by `--inventory` (e.g. `inventory.json`),
connect for real, and assume the supporting software is already provisioned:
run the standalone `provision_pam_u2f.py` before the examples. Review the
inventory and dry-run plan before applying; the offline pytest suite never
connects to these hosts.

The provisioning helper (`provision_pam_u2f.py`) is not rendered here — it is
the standalone prerequisite and teardown program the scripts below assume, not
a per-fact or per-operation demonstration. It takes a required `--inventory`
(`-i`) path to an existing file (help `"inventory file"`, no default) and a
required boolean `--present` (`-p`): `--present True` installs the supporting
software and `--present False` removes it again. The examples assume pam-u2f
and `pamu2fcfg` are present, only import utility functions from this helper
(`inventory_parser`, `privilege_kwargs`, `epel_release_installed` and
`SUPPORTED_FAMILIES`), and never call its provisioning action.

The supporting software is Yubico's `pam-u2f` project: the PAM module
`pam_u2f.so` and the registration utility `pamu2fcfg`. The helper dispatches per
family from the inventory's `family` key across the two supported families in
`SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")`:

- **Ubuntu** — install from Ubuntu's repositories with
  `apt update` and `apt install libpam-u2f pamu2fcfg`. Optionally add Yubico's
  PPA first to get newer releases: `apt install software-properties-common`,
  `add-apt-repository ppa:yubico/stable`, `apt update`, then
  `apt install libpam-u2f pamu2fcfg`. Verify with `pamu2fcfg --version` (a
  version number, not `command not found`). The helper's `apt.packages` request
  installs both packages from the default repositories, refreshing the index
  only when the `AptPackages` preflight found the pair absent; it does not add
  the PPA.
- **RedHat** — packages come from **EPEL**. Enable it for the host's major
  version (replace `<MAJOR>` with `9` or `10`):
  `dnf install https://dl.fedoraproject.org/pub/epel/epel-release-latest-<MAJOR>.noarch.rpm`,
  `dnf makecache`, then `dnf install pam-u2f pamu2fcfg`. Verify with
  `rpm -q pam-u2f pamu2fcfg`. The helper's `dnf.packages` requests install
  `epel-release`, drop a marker file under `/var/lib` only when the
  `DnfPackages` preflight found no installed package whose name starts with
  `epel-release` (AlmaLinux 10 altarch preinstalls
  `epel-release-almalinux-altarch`), then install `pam-u2f` and
  `pamu2fcfg`. The library's `install_pam_u2f` dnf branch installs
  `epel-release` and `pam-u2f` only; the helper installs both packages so the
  examples and manual enrollment work. On teardown, `epel-release` is removed
  only when the marker preflight finds the record this helper wrote, so
  pre-existing EPEL is preserved.

Registration with `pamu2fcfg` is manual: run it on a machine with the
authenticator attached, touch the key when prompted, and store the result in
`~/.config/Yubico/u2f_keys` or a shared path such as `/etc/u2f_mappings` when
the home directory is encrypted at login. Never pass private keys; the mapping
file holds public authentication material only. Keep an independent root shell
or console session open when changing authentication, test the rule in a second
session, and remember that remote SSH does not automatically forward a local
authenticator. On RHEL systems using `authselect` for shared profiles such as
`system-auth`, direct edits can be overwritten when `authselect` runs, so test
carefully.

`Alpine` is deliberately absent from `SUPPORTED_FAMILIES` and has no entry in
the helper's provisioning table: this example suite and standalone provisioner
support only `Ubuntu` and `RedHat`. The library's `install_pam_u2f` operation
still retains its `apk` branch, so the module reference continues to document
apt-get, dnf and apk; the examples here only exercise Ubuntu and RedHat. The
helper never provisions or contacts an Alpine host. The operation examples
carry `when` guards: `when=is_supported` for install, configure and
sync_mappings, and `when=can_protect` (family guard plus service-file and
module probes) for enable_service. The fact scripts — `gather_fact` takes no
`when` parameter — filter their host list with `is_supported`, so an Alpine
host is named on a `== Skipped (when guard is_supported): ... ==` line and
never connected. The operation examples' requests render
`[skipped: when guard is_supported]` (or `[skipped: when guard can_protect]`
for `enable_service`) in the plan. Escalation is resolved per family through
`privilege_kwargs(host.family)` (`sudo` on both supported families).

The operation examples run a dry plan and then apply it; `--check` stops after
the plan and makes no host changes. Each example undoes its own runtime changes
in a cleanup pass driven from a `finally`, using read-only snapshots captured
before planning: install removes the packages only on hosts where
`pam_u2f.so` was absent before the demo and, on RedHat, removes `epel-release`
too only when the pre-demo `DnfPackages` read found no installed package
whose name starts with `epel-release` (AlmaLinux 10 altarch preinstalls
`epel-release-almalinux-altarch`); configure writes
the default configuration and a non-default demonstration file, then restores
or removes both; sync_mappings writes the default authfile with multi-key
mappings, a non-default `0440` authfile, and a cleared authfile from the empty
mapping tuple, then restores or removes all three; enable_service probes
`FileExists` and `PamU2fInstalled`, gates its request with `when=can_protect`,
appends a rule carrying `nouserok`, and restores or removes `/etc/pam.d/sudo`
through the same guard. File content is never printed in the snapshot summary.

Review the plan before running: configure, sync_mappings and enable_service
mutate protected files, and a bad PAM stack can lock out `sudo` or login.

## Inventory

The four read-only fact scripts gather `PamU2fInstalled`, `PamU2fConfig` (the
default path and an absent non-default path), `PamU2fMappings` (the default
authfile and an absent non-default authfile) and `PamServiceU2fRule` (the
default `sudo` stack and a non-default absent service with `pam_dir`), printing
results in inventory order as JSON.

::: pam_u2f_installed
    options:
      members: []

::: pam_u2f_config
    options:
      members: []

::: pam_u2f_mappings
    options:
      members: []

::: pam_u2f_service_rule
    options:
      members: []

## Installing pam-u2f

[`pam_u2f.install_pam_u2f`][reemote.modules.pam_u2f.pam_u2f.install_pam_u2f]
selects the target's apt-get, dnf or apk package manager and is idempotent on
the installed-module fact; on this example suite's Ubuntu and RedHat hosts it
uses apt-get or dnf. The example snapshots the pre-demo module and RedHat
package state, runs its dry plan and apply, and restores the pre-demo state in
the cleanup pass.
Run it with `--inventory inventory.json` (add `--check` to stop after the
plan).

::: pam_u2f_install
    options:
      members: []

## Managing the global configuration

[`pam_u2f.configure_pam_u2f`][reemote.modules.pam_u2f.pam_u2f.configure_pam_u2f]
renders the complete configuration from hashable pairs and reconciles
`root:root`/`0644` metadata without rewriting matching text. The example writes
the default path and a non-default path with a different settings set; its
cleanup pass restores or removes both files.

::: pam_u2f_configure
    options:
      members: []

## Installing enrolled credentials

Enroll with `pamu2fcfg` manually and replace the placeholder credentials before
running
[`pam_u2f.sync_u2f_mappings`][reemote.modules.pam_u2f.pam_u2f.sync_u2f_mappings].
The operation replaces the complete central authfile and keeps credential
contents out of plans and logs. The example exercises a default-mode authfile
with multiple users and keys, a non-default authfile with mode `0440`, and an
authfile cleared with the empty mapping tuple; its cleanup pass restores or
removes all three.

::: pam_u2f_sync_mappings
    options:
      members: []

## Protecting a PAM service

[`pam_u2f.enable_pam_u2f_service`][reemote.modules.pam_u2f.pam_u2f.enable_pam_u2f_service]
appends a validated rule only when no active pam-u2f auth rule exists and never
rewrites existing controls or options. Two pieces of host state have to be
there first, so the script probes both with read-only gathers before the deploy
and gates the request on the snapshots with `when=can_protect`: the service
file must exist (the operation refuses to invent a PAM stack and reports a
missing one as `OperationError` naming the host), and `pam_u2f.so` must be
installed, because PAM treats a module it cannot load as a failure and an
`auth required` line naming an absent module denies sudo to everyone. A host
that fails either check — including every unsupported Alpine host — plans
`[skipped: when guard can_protect]` instead of aborting the fan-out or locking
a host out. The appended rule carries `nouserok` for the same reason: without
it, a user with no entry in the authfile fails the required line. The cleanup
pass restores or removes `/etc/pam.d/sudo` under the same guard.

::: pam_u2f_enable_service
    options:
      members: []
