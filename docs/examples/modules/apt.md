# Module examples: apt

Scripts under `examples/modules/apt/` — one per fact or operation of the
[`apt`](../../modules/apt.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The read-only fact-gathering examples (`apt_apt_autoclean_pending.py` reading
`AptAutocleanPending`, `apt_apt_autoremovable.py` reading `AptAutoremovable`,
`apt_apt_broken_dependencies.py` reading `AptBrokenDependencies`,
`apt_apt_broken_packages.py` reading `AptBrokenPackages`,
`apt_apt_held_packages.py` reading `AptHeldPackages`,
`apt_apt_keys.py` reading `AptKeys`,
`apt_apt_packages.py` reading `AptPackages`, `apt_apt_policy.py` reading
`AptPolicy` for `nginx`, `apt_apt_sources.py` reading `AptSources`,
`apt_apt_sources_file.py` reading `AptSourcesFile` for
`/etc/apt/sources.list`, `apt_apt_update_stamp.py` reading `AptUpdateStamp`,
`apt_apt_upgradable.py` reading `AptUpgradable`, `apt_deb_package.py`
reading `DebPackage` for the installed `bash` package and
`apt_simulate_operation_will_change.py` reading
`SimulateOperationWillChange` for `dist-upgrade`,
all over `gather_fact`, reading the inventory file named by `--inventory`
and filtering the host list with the `is_ubuntu` guard before the fan-out —
`gather_fact` has no `when` parameter, so a skipped host is never connected)
are not rendered here —
each reads a single fact, and the facts themselves are documented on the
[`apt` module page](../../modules/apt.md).

Every example reads its inventory from the required `--inventory` / `-i`
path — an existing regular file, parsed with `json.loads` and validated up
front with `validate_inventory`, so a malformed file fails before any host is
materialized. The examples that run a dry plan and then an apply run also
accept `--check` (`-c`) to stop after the plan without touching any host.
Requests carry `when=is_ubuntu` — a stable module-level predicate reading
only the static `host.family` inventory data, so both deploy phases reach
the same skip decision. The driver skips a rejected request without
materializing it: neither its commands nor the facts behind them run on a
non-Ubuntu host, and plan and log render `[skipped: when guard is_ubuntu]`.
The inventory file holds hosts in the `Ubuntu` family alongside hosts in
other families, so each run targets the Ubuntu hosts and visibly skips every
other one.

The supporting software the module drives but does not install
(`software-properties-common`, which owns `apt-add-repository` for `apt.ppa`)
is owned by the standalone, non-rendered `provision_apt.py`. It takes a
required `--inventory` / `-i` path (help `inventory file`, no default) and a
required boolean `--present` / `-p` (`True` provisions, `False` uninstalls
and restores), scoped to `SUPPORTED_FAMILIES = ("Ubuntu",)`. The examples
assume that software is present — run
`uv run python examples/modules/apt/provision_apt.py --inventory inventory.json --present True`
first and `--present False` afterwards — and only import utility functions
such as `inventory_parser()` from the helper. The reversible examples undo
their own host changes (a keyring or repository file they wrote, or a package
they installed) through their deploy or a cleanup run in a `finally`, and
`apt_packages.py`, `apt_mark.py` and `apt_deb.py` snapshot the pre-run state
so they never remove a package or release a hold that was already present.
The exceptions are the state-changing or irreversible runs that make no
restoring pass: `apt_update.py` (refreshes the package lists),
`apt_upgrade.py`, `apt_dist_upgrade.py`, `apt_auto_remove.py`, `apt_clean.py`,
`apt_autoclean.py` and `apt_fix_broken.py`; `apt_build_dep.py` removes its
temporary `deb-src` source file but leaves the build dependencies it installed.

## Installing a `.deb` file with version idempotence

The package-file operation: `apt.deb` installs or removes a `.deb` that already
exists on the *target host*. It reads the
[`DebPackage`][reemote.modules.apt.apt.DebPackage] fact for the file's
`name`/`version` and the [`AptPackages`][reemote.modules.apt.apt.AptPackages]
fact for the installed versions of that name, and counts the package as present
only when the installed version matches the file's — so `present=True` installs
only when it does not and is otherwise a no-op, while `present=False` removes it
with `apt-get remove <name>`. The install runs the baseline's three-pass sequence (a
tolerant `dpkg -i`, an `apt-get install -f` to resolve dependencies, then a final
`dpkg -i` that fails fast if they are still missing). Where the baseline's `apt.deb`
can also *download* a remote `.deb` mid-deploy, reemote's `apt.deb` installs a
binary `.deb` that must already be on the host, so a URL `src` raises
`ValueError` (stage a URL with `files.download_url`, which fetches control-side and
installs a binary body intact since #23). The example therefore stages the
file itself first: a demo-side `curl` one-liner (a raw `StringCommand`, the same
pattern as `server_op_sysctl.py`'s `sysctl_set`) downloads the small,
self-contained `bat` `.deb` (~2.4 MB, no library dependencies — chosen to fit the
shared Ubuntu host's modest disk) to `/tmp`, unprivileged, before the install
reads it. The install rides under `sudo` (installing a package needs root), and
the script yields the same install request twice — the second is a guaranteed
no-op in the apply phase, because the first install is visible to it through the
fresh per-step fact cache (in the prepare phase, where nothing is sent, both plan
as changes). After the apply run, a cleanup deploy in a `finally` removes any
staged `.deb` and uninstalls `bat` again (`apt.deb` with `present=False` and
the same `package` hint) — but only when a pre-run `AptPackages` snapshot
shows `bat` was not installed before the run, so a host that already carried
`bat` keeps it (possibly upgraded to the staged version); the cleanup is
skipped under `--check`.

Every install request also carries `package="bat"` — the optional *identity
hint* (issue #55) that keeps the request converging after the artifact itself is
gone. Presence otherwise comes from the file alone, so a `.deb` cleaned out of
`/tmp` (tmpreaper, an image-slimming step, a hand) left `apt.deb` unable to name
the package: `present=True` planned a `dpkg -i` on a path that is not there and
`present=False` silently no-opped — the two rows Ansible's `apt: deb=<url>`
converges, because its presence test reads the package database. With the hint
the file's silence is answered by `AptPackages` instead (an optional `version`
pins it the `apt.packages` way, literally or as a glob like `0.24.*`), and the
file stays authoritative whenever it answers, so the hint is a fallback and
never an override. The script demonstrates the property directly: a fourth
request `rm -f`s the staged `.deb`, and the fifth — the same hinted install —
reports no change because `bat` is installed. With neither the file nor a hint
the operation is a documented no-op whose reason names the missing artifact
rather than a failing install, so on a host that has never run this script the
first *plan* reads "staged file absent, cannot install" while the apply phase,
where the `curl` step has already run, does the install.

Both install requests also carry `update_cache=True` (issue #54) — Ansible's
pairing of a `deb=` task with an index refresh, which matters because the
`.deb` a deploy installs is so often a repository-configuration package whose
purpose is to make new indexes available. The flag appends one `AptUpdateCommand`
(*apt-get update*) *after* the three
install passes and only on a real change, so the log shows `sudo apt-get update`
as the fourth command of the first request while the converged second request
queues neither the install nor the refresh. The alternative — a standalone
`apt.update` request after the install — is stateless, reports a change on every
run and re-fires anything keyed on `changed_hosts`, which is why the flag lives
on the request that made the index stale.

::: apt_deb
    options:
      members: []

## Installing packages by name

The package operation: `apt.packages` mirrors the baseline's `apt.packages`,
installing, upgrading or removing packages by name. It reads the
[`AptPackages`][reemote.modules.apt.apt.AptPackages] fact for the installed
versions, so a `<pkg>=<version>` pin counts as present only when an installed
version satisfies it — verbatim for a literal pin (the baseline's
`ensure_packages` version match), by `fnmatch` for a wildcard pin like
`nodejs=16.*` (Ansible's `apt` spelling, issue #41) —
`present=True` installs only what is missing, `latest=True` additionally
upgrades installed unpinned names that have a pending upgrade (the
[`AptUpgradable`][reemote.modules.apt.apt.AptUpgradable] fact gates it, so
a converged host is a no-op — Ansible's `state=latest` semantics), and
`present=False` removes only what is installed, `purge=True` switching
`remove` to `purge`. `update=True` runs a stateless `apt-get update` first;
`upgrade=True` runs `apt-get upgrade`, gated by the
`SimulateOperationWillChange`
fact exactly like `apt.dist_upgrade`. `default_release` would add apt's
`-t <release>` to the install — and, unlike a raw `extra_install_args`, to
the `latest` upgrade too — so unpinned names resolve from a target release
(the example leaves it unset, since the demo host's own release is already
apt's default). `cache_valid_time` (Ansible's `apt` module option of the
same name) gates the `update=True` prefix on the
[`AptUpdateStamp`][reemote.modules.apt.apt.AptUpdateStamp] fact — the mtime
of `/var/lib/apt/periodic/update-success-stamp`, which `apt-get update`
itself touches on success — so a stamp at most `cache_valid_time` seconds
old (compared against the controller's UTC clock) skips the update with
reason `apt update skipped, cache is fresh`; `0` (the default) keeps the
always-update behaviour, and a missing or unreadable stamp counts as
stale. The example leaves it unset, since a demo install wants the fresh
package lists. The baseline's `cache_time` keyword is still absorbed by
`**kwargs` with no effect — the first-class spelling is `cache_valid_time`,
matching Ansible; `force` (`--force-yes`) is dropped as
deprecated, the same decision as `apt.deb`. The install rides under `sudo`
(managing packages needs root), and the script yields the same request
twice — the second is a guaranteed no-op in the apply phase, because the
first install is visible to it through the fresh per-step fact cache (in
the prepare phase, where nothing is sent, both plan as changes). It then
yields the removal direction (`present=False`) twice as well for the
packages that were absent from a pre-run `AptPackages` snapshot: the first
removes them and the second is a no-op against the fresh fact cache, leaving
pre-existing packages in place; a cleanup run in a `finally` repeats that
removal as a safety net if the deploy fails partway.

::: apt_packages
    options:
      members: []

## Refreshing the package lists

The standalone form of `apt.packages`' `update=True` prefix:
`apt.update` mirrors the baseline's `apt.update`, refreshing the package lists
with the bare `apt-get update` — no non-interactive wrapper, since
`update` asks no questions. By default it is **non-idempotent**: it reads no
fact and always reports a change. `cache_valid_time` (Ansible's `apt` module
option of the same name) gates that yield on the
[`AptUpdateStamp`][reemote.modules.apt.apt.AptUpdateStamp] fact — the mtime of
`/var/lib/apt/periodic/update-success-stamp`, which `apt-get update` itself
touches on success — so a stamp at most `cache_valid_time` seconds old
(compared against the controller's UTC clock) returns with reason `apt update
skipped, cache is fresh` and no change is reported, making the operation
idempotent within that window; `0` (the default) keeps the always-update
behaviour, and a missing or unreadable stamp counts as stale. The script
therefore yields the always-update request first, then a second request with
`cache_valid_time=300`: in the apply phase the first update touches
`/var/lib/apt/periodic/update-success-stamp` and the second sees a fresh
stamp and skips with no change, while in the prepare phase both requests
compare against the pre-deployment stamp. The baseline's `cache_time`
keyword is still absorbed by `**kwargs` with no effect — the first-class
spelling is `cache_valid_time`, matching Ansible. The refresh rides under
`sudo` (writing the root-owned `/var/lib/apt` state needs root).

::: apt_update
    options:
      members: []

## Upgrading all packages

The standalone form of `apt.packages`' `upgrade=True` prefix:
`apt.upgrade` mirrors the baseline's `apt.upgrade`, gated by the
`SimulateOperationWillChange`
fact — an `upgrade --dry-run` whose `N upgraded, N newly installed, N to
remove and N not upgraded.` summary line decides whether the real upgrade
would do anything. All-zero counts are a no-op; a failed simulation (no
summary line, `None`) runs the real command anyway, the baseline's fallback.
Unlike `dist-upgrade`, a plain `upgrade` never installs new dependencies
or removes conflicting packages. Where the baseline's operation also takes an
`auto_remove` parameter, reemote drops it in favour of the standalone
`apt.auto_remove` below — the same split `apt.dist_upgrade` made — so this
operation never passes `--autoremove`. The upgrade rides under `sudo`
(upgrading needs root; the dry-run itself does not), and the script yields
the same request twice — the second is a no-op in the apply phase once the
first upgrade left nothing more to do, because the fresh per-step fact
cache re-simulates against the upgraded state (in the prepare phase, where
nothing is sent, both plan as changes). Yielding `apt.update` then
`apt.upgrade` in one deploy composes the classic refresh-then-patch flow.

::: apt_upgrade
    options:
      members: []

## Upgrading all packages with dist-upgrade

The whole-machine upgrade: `apt.dist_upgrade` mirrors the baseline's
`apt.dist_upgrade`, gated by the
`SimulateOperationWillChange`
fact — a `dist-upgrade --dry-run` whose `N upgraded, N newly installed,
N to remove and N not upgraded.` summary line decides whether the real
upgrade would do anything. All-zero counts are a no-op; a failed simulation
(no summary line, `None`) runs the real command anyway, the baseline's fallback.
Unlike a plain `upgrade`, the `dist-upgrade` may also install new
dependencies and remove conflicting packages — the simulation counts those
too. Where the baseline's operation also takes an `auto_remove` parameter,
reemote splits that into the standalone `apt.auto_remove` below, so this
operation never passes `--autoremove`. The upgrade rides under `sudo`
(upgrading needs root; the dry-run itself does not), and the script yields
the same request twice — the second is a no-op in the apply phase once the
first upgrade left nothing more to do, because the fresh per-step fact
cache re-simulates against the upgraded state (in the prepare phase, where
nothing is sent, both plan as changes).

::: apt_dist_upgrade
    options:
      members: []

## Removing orphaned dependencies standalone

The cleanup half of the split: `apt.auto_remove` is a reemote original —
the baseline only offers autoremove as the `auto_remove` parameter of
`apt.dist_upgrade`/`apt.upgrade`, never as a standalone operation, so
orphaned dependencies cannot be cleaned up without also performing an
upgrade. It reads the
[`AptAutoremovable`][reemote.modules.apt.apt.AptAutoremovable] fact, whose
`apt-get --just-print autoremove` simulation names exactly the
no-longer-needed packages: a non-empty list runs the real
`apt-get autoremove`, an empty list is a no-op. The removal rides under
`sudo`, and the script yields the same request twice — the second is a
no-op in the apply phase once the first cleanup left nothing autoremovable.
Composing `apt.dist_upgrade` then `apt.auto_remove` in one deploy gives the
upgrade-then-cleanup flow the baseline expresses with a single `auto_remove=True`
flag, each half an explicit, separately plannable step.

::: apt_auto_remove
    options:
      members: []

## Cleaning cached package files

Ansible's `clean: yes` and `autoclean: yes` map to two standalone operations.
`apt.clean` runs `apt-get clean`, removing every retrieved package file from
apt's archives, including `partial`. `apt.autoclean` reads
[`AptAutocleanPending`][reemote.modules.apt.apt.AptAutocleanPending], which
simulates the cleanup and detects the `Del` rows Ansible uses for changed
reporting. It runs `apt-get autoclean` only when obsolete cached package files
exist, keeping files still available from a configured repository. Neither
uninstalls packages; `apt.auto_remove` above is the separate orphan-dependency
cleanup.

`apt.clean` remains **stateless**, matching Ansible's standalone clean step: it
always reports a change when requested. `apt.autoclean` is **idempotent**, also
matching Ansible: its script yields the request twice, so the apply phase runs
the first cleanup and the second is a no-op through the fresh per-step fact
cache. Each command needs root and runs under `sudo`. Yield either operation
before a package request to reproduce Ansible's pre-install cleanup ordering,
or use it as an independent cleanup step.

::: apt_clean
    options:
      members: []

::: apt_autoclean
    options:
      members: []

## Repairing broken packages and dependencies

The repair operation: `apt.fix_broken` reads
[`AptBrokenPackages`][reemote.modules.apt.apt.AptBrokenPackages] for incomplete
dpkg states and [`AptBrokenDependencies`][reemote.modules.apt.apt.AptBrokenDependencies]
for an unsatisfied apt dependency graph. Either problem triggers the same
non-interactive `apt-get install -f`; a healthy host yields nothing. Both facts
are read-only, and the dependency check is a simulation that needs no root.
The repair itself writes the root-owned dpkg database, so the requests ride under
`sudo`. The script yields the same request twice: in the prepare phase both plan
a repair, while in the apply phase the first repairs the host and the second is
a no-op through the fresh per-step fact cache. Run `apt.update` beforehand when
repository indexes may be stale and apt needs them to find replacement packages.

::: apt_fix_broken
    options:
      members: []

## Installing a source package's build dependencies

The build-dependency operation: `apt.build_dep` maps Ansible's
`state: build-dep` onto reemote's standalone-operation model. It reads the
`SimulateOperationWillChange` fact for `apt-get build-dep <package> --dry-run`
and runs the real command only when apt proposes changes, so a converged host
is a no-op; a simulation that yields no package counts (`None`) runs the real
command anyway, the baseline's fallback. When `update_cache=True` requires a
refresh, the real build-dependency command follows it without simulating
against the stale pre-refresh indexes; `cache_valid_time` can skip the refresh
while apt's update stamp is fresh, in which case the normal dry-run gate
applies. The install rides under `sudo`, and the script yields the same request
twice — the second is a no-op in the apply phase once the build dependencies
are present.

Build-dependency resolution reads source-package metadata, so the target needs
source repositories (`deb-src`) enabled and the operation does not rewrite apt
sources — without one `apt-get build-dep` fails with
`E: You must put some 'deb-src' URIs in your sources.list`, and the simulation
above has no counts to read. The example therefore installs its own
prerequisite: an `apt.sources_file` request writes
`/etc/apt/sources.list.d/ubuntu-src.sources` declaring `types=("deb-src",)` for
the archive suite and component `hello` is built from — the source type only,
because the release's own `ubuntu.sources` already configures the binary index —
with `signed_by` the archive keyring path the host already trusts (a path, so
nothing is fetched or installed) and `update_cache=True`, so the appended
`apt-get update` fetches the source indexes before the build-dependency step
reads them. That request is yielded twice as well, and is idempotent on the
[`AptSources`][reemote.modules.apt.apt.AptSources] comparison
`apt.sources_file` gates on: the apply phase writes on the first and plans
nothing on the second, refresh included, since an `AptUpdateCommand` follows
only a real change. In the prepare phase nothing has been written yet, so there
both build-dependency lines plan as
`changed: build-dependency simulation failed, will run anyway` — the fallback —
while the apply phase, after the source index has been fetched, reports real
package counts on a host that lacks them. A fifth request then removes the file
again (and refreshes, so the source indexes go with it), so the example is
*self-restoring*: the shared-host sweep keeps the apt sources it started with,
and `apt.build_dep` deliberately leaves the build dependencies it installed.

::: apt_build_dep
    options:
      members: []

## Installing a GPG keyring from a stream

The key-management operation: `apt.key` installs a GPG key as a keyring file
under `/etc/apt/keyrings/`, the modern replacement for the deprecated
`apt-key add` — a sources entry then trusts the key only for its own
repository via `signed-by=`. `src` is the key content as a seekable IO-like
stream on the control machine (fetch a URL there and pass its bytes; a
filename/URL `str` raises `ValueError`), and `dest` names the keyring file. One request yields two commands at
different privilege levels: an `AptKeyUploadCommand` transfer that spools
the stream into a dest-derived `/tmp` directory over scp as the login user, then an
`AptKeyInstallCommand` running one elevated `sh -c` that creates the
keyrings directory, dearmors ASCII-armored content with `gpg --dearmor`
(binary content is copied verbatim), chmods the keyring `0644` and removes
the spool directory — so the log shows a plain `scp` line followed by
`sudo sh -c`. Unlike the baseline's existence-checked `apt.key`, idempotence
here comes from `keyid` (issue #53, the `dnf.key` shape since #25): with it,
the operation first reads
[`AptKeys`][reemote.modules.apt.apt.AptKeys], and a key APT already trusts is
a no-op that yields nothing at all — not even the `apt-get update` an
`update_cache=True` would append; without it the install stays stateless and
always reports a change. The script therefore yields the same `keyid`-gated
request twice — in the apply phase the first install is visible to the second
through the fresh per-step fact cache, so the repeat plans nothing (in the
prepare phase, where nothing is sent, both plan as changes). The stream is
compared by identity across the prepare
and apply phases, so the script defines it once at module level — building
a fresh stream inside the deploy would raise `DeterminismError`. The embedded
stream is the real Docker Release (CE deb) signing key (the armored body of
`https://download.docker.com/linux/ubuntu/gpg`), so the elevated `gpg --dearmor`
produces a valid keyring rather than failing on placeholder bytes; swap in your
own vendor key's armor (and its `keyid`) to trust a different repository. A
cleanup deploy in a `finally` removes
`/etc/apt/keyrings/reemote-demo.gpg` again with `files.file`
(`present=False`), so the shared hosts are left as found even when the deploy
fails partway.

::: apt_key
    options:
      members: []

## Holding packages back from upgrades

The hold-state operation: `apt.mark` is a reemote original — the baseline ships
no operation managing package hold states, so pinning a critical package at
its current version (without uninstalling anything) had no first-class
form. A held package is skipped by `apt upgrade`/`apt.dist_upgrade` until
released. It reads the
[`AptHeldPackages`][reemote.modules.apt.apt.AptHeldPackages] fact
(`apt-mark showhold`), so `held=True` runs `apt-mark hold` for only the
requested names not already held and `held=False` runs `apt-mark unhold`
for only the names currently held — a request whose names are all in the
wanted state is a no-op. The hold rides under `sudo` (marking writes to the
root-owned dpkg database), and the script yields the same request twice —
the second is a guaranteed no-op in the apply phase, because the first
hold is visible to it through the fresh per-step fact cache (in the prepare
phase, where nothing is sent, both plan as changes). A pre-run
`AptHeldPackages` snapshot tells the script which critical packages were
already held; a third request then releases only the holds this example added
(`held=False`) — yielded only when something was newly held — so a
pre-existing hold stays in place, while a lingering hold on `tree` would
otherwise break the later `apt_packages.py` install in the shared-host sweep.
Composing `apt.mark`
then `apt.upgrade` in one deploy gives the hold-then-patch flow:
everything except the held packages upgrades.

::: apt_mark
    options:
      members: []

## Adding an Ubuntu PPA repository

The repository operation: `apt.ppa` mirrors the baseline's `apt.ppa`, adding (or
with `present=False` removing) an Ubuntu PPA via `apt-add-repository`. `src`
is the full `ppa:user/repo` name — here the deadsnakes Python PPA, chosen because
it publishes a `Release` for every supported Ubuntu codename (`jammy`, `noble`,
`resolute`) — and the operation runs `apt-add-repository -y <src>` (`--remove`
for `present=False`), which requires `software-properties-common` on the
target host. `apt.ppa` runs that binary and never installs it — it raises
`CommandNotFoundError` where Ansible's `apt_repository` would have reached for
the package implicitly — so the standalone `provision_apt.py
--inventory inventory.json --present True` helper installs
`software-properties-common`, the same dependency the
[`glusterfs`](../../roles/glusterfs.md) role carries as its D4 (issue #123
measured the binary absent on the Ubuntu 26.04 host, where the add otherwise
dies as `sudo: 'apt-add-repository': command not found`). The example assumes
that supporting software is already provisioned and does not install or
uninstall it itself; `provision_apt.py --present False` removes it again after
the sweep. The operation is
**idempotent** on
[`AptSources`][reemote.modules.apt.apt.AptSources]: it resolves `ppa:user/repo`
to its Launchpad archive and reports a change only when the entry is actually
added or removed — a deviation from the baseline, which reads no fact and always
re-runs the command, and what unblocks the `register` + `when: ... is changed`
pattern an Ansible `apt_repository` migration relies on. The add rides under
`sudo` (writing the apt sources needs root), and the script yields the add twice
— the second a guaranteed no-op in the apply phase, since the first add is
visible to it through the fresh per-step fact cache (both plan as changes in the
prepare phase, where nothing is sent) — then a `present=False` remove, so the
example is *self-restoring*: it leaves the host's sources as found. The
supporting package is owned by `provision_apt.py` and stays installed until
that helper runs with `--present False`; it is the distribution's own tooling,
not this example's payload. Targeting a
PPA that publishes a `Release` for every supported codename is what keeps the
shared-host example sweep safe — the baseline's Bitcoin PPA ships no `noble`
Release, so an add stranded mid-run made every later `apt-get update` exit 100 on
a repository with no Release (issue #123); a deadsnakes entry is always fetchable,
so even an interrupted add cannot poison a later apt transaction, and the
add-then-remove cycle still restores the sources.

::: apt_ppa
    options:
      members: []

## Adding an apt repository line

The source-line operation: `apt.repo` mirrors the baseline's `apt.repo`, adding
(or with `present=False` removing) one apt source line. `src` is the full
source string — here the Canonical partner repository for Ubuntu noble —
and `filename` scopes it to its own
`/etc/apt/sources.list.d/canonical-partner.list` instead of the main
`/etc/apt/sources.list`. It parses `src` and compares against the
[`AptSources`][reemote.modules.apt.apt.AptSources] fact, so a repository
already configured in any sources file is a no-op. Where the baseline delegates
the edit to `files.line` and so patches the file in place with `echo >>`
and `sed -i`, reemote *rewrites* the managed file through the
spool-and-install family `apt.key` belongs to: the file's current text is
read with the
[`AptSourcesFile`][reemote.modules.apt.apt.AptSourcesFile] content fact, a
pure transform adds or deletes the line, the result is spooled to a `/tmp`
path named after the managed file by an unprivileged scp upload (a transfer
never elevates), and an elevated `sh -c` installs it over the protected
file with mode `0644` and removes the spool. Because the transform works on
the real content, the file's other lines and comments survive verbatim and
a line the file already carries is never written twice — and the baseline's
timestamped sed backup, non-deterministic between the two phases, goes with
the in-place edit. The request rides under `sudo` (writing the apt sources
needs root), and the script yields the same request twice — the second is a
guaranteed no-op in the apply phase, because the first install is visible to
it through the fresh per-step fact cache (in the prepare phase, where
nothing is sent, both plan as changes). A third request then removes the line
again (`present=False`), so the example is *self-restoring*: the Canonical
partner archive is unreachable from the demo Ubuntu host, so leaving it
configured would stall every later `apt-get update` on connection timeouts —
the add-then-remove cycle keeps the shared-host sweep clean and fast.

::: apt_repo
    options:
      members: []

## Managing a deb822 sources file

The modern-format sibling of `apt.repo`: `apt.sources_file` mirrors
the baseline's `apt.sources_file`, writing (or with `present=False` removing) a
complete deb822 `.sources` file under `/etc/apt/sources.list.d/` — here the
Docker repository for Ubuntu noble (the target host's suite) as `docker.sources`.
The repository is described structurally (`types`, `uris`, `suites`,
`components`, `architectures`,
`signed_by`) rather than as a source line, and each list option expands into
one entry per combination. `signed_by` is the Docker key *URL* (issue #17,
Ansible's `deb822_repository` parity): the operation fetches the
ASCII-armored key control-side — the target never needs `curl`/`wget` —
and installs it as `/etc/apt/keyrings/docker.asc` through the same
spool-and-install pair, then points `Signed-By` at that keyring. The write
direction compares every desired entry
against the [`AptSources`][reemote.modules.apt.apt.AptSources] fact and the
installed key's content against the fetched key, so a file whose
repositories are all already configured with a matching key is a no-op.
Where the baseline
delegates the write to `files.put`, reemote keeps the namespaces separate:
the generated deb822 text is spooled to `/tmp` by an unprivileged scp upload
(a transfer never elevates), then an elevated `sh -c` installs it into
`/etc/apt/sources.list.d/` with mode `0644` and removes the spool directory — the
same privilege split as `apt.key`. Removal is idempotent too: the
[`AptSourcesFile`][reemote.modules.apt.apt.AptSourcesFile] fact gates the
`rm -f`, so an already-absent file is a no-op — and with the URL passed
again, the managed keyring files are removed alongside it. The script yields the same
write request twice: the prepare phase plans both as changes, while the apply
phase writes on the first and reports the second as a no-op through the
fresh per-step fact cache. A third request then removes the file and the
keyring again (`present=False`), so the example is *self-restoring*: a
lingering `docker.sources` would leave a third-party repository configured
for the later `apt_update.py` step, so the write-then-remove cycle keeps
the shared-host sweep clean.

::: apt_sources_file
    options:
      members: []
