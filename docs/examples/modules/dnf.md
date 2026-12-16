# Module examples: dnf

Scripts under `examples/modules/dnf/` — one per fact or operation of the
[`dnf`](../../modules/dnf.md) module. See the [Examples overview](../../examples.md)
for the shared "connects for real" warning and the error-reporting contract
every script follows.

The provisioning helper (`provision_dnf.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not a per-fact demonstration. It
is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): there is no supporting software to install or
remove, because `dnf` and `rpm` are part of the RedHat baseline, so both
`--present True` (also `-p=True`) and `--present False` (also `-p=False`) are
explicit no-ops and the helper contacts no host. The scripts below assume
`dnf` is already present on their hosts and do not provision it themselves;
they only import utility functions such as `inventory_parser()` from the
helper, and each example script undoes the host changes it makes (except
`dnf_update.py`, whose whole-system upgrade is irreversible).

The read-only fact-gathering examples cover all thirteen `dnf` facts:
`DnfPackages` (`dnf_installed_packages.py`), `DnfUpgradable`
(`dnf_dnf_upgradable.py`), `DnfRepoFile` (`dnf_repo_file.py`), `RpmPackage`
(`rpm_package.py`), `DnfRepositories` (`dnf_repositories.py`), `DnfRepoList`
(`dnf_repo_list.py`), `DnfEnabledModules` (`dnf_enabled_modules.py`),
`DnfDisabledModules` (`dnf_disabled_modules.py`), `DnfInstalledModules`
(`dnf_installed_modules.py`), `DnfGroups` (`dnf_groups.py`),
`DnfAvailableGroups` (`dnf_available_groups.py`), `RpmGpgKeys`
(`rpm_gpg_keys.py`) and `RpmProvides` (`rpm_provides.py`). They live alongside
the operation examples in `examples/modules/dnf/` and are not rendered here —
each reads a single fact, and the facts themselves are documented on the
[`dnf` module page](../../modules/dnf.md).

Every script reads the inventory file named by `--inventory` (for example
`--inventory inventory.json`, validated up front with `validate_inventory`) and
guards on the `"RedHat"` family with a stable module-level `is_redhat`
predicate (`host.family == "RedHat"`), the same convention as the
[`composition` demonstrations](../demonstrations/composition.md). The
operation examples carry `when=is_redhat` on every request: the driver skips
a rejected request without materializing it, so on the Alpine and Ubuntu
hosts neither the `dnf` commands nor the facts behind them run, and plan and
log render `[skipped: when guard is_redhat]` in the request's lockstep slot.
The read-only fact examples guard differently by necessity — `gather_fact`
takes no `when` parameter, so their predicate filters the host list before
the fan-out and the run prints a `== Skipped (when guard is_redhat): ... ==`
line. The shared inventory holds RedHat-family hosts (`alma10`, `centos9`)
alongside hosts in other families, so the skip is visible on every run.

The operation examples support `--check` (`-c`), which stops after the dry
plan: the prepare phase still gathers facts over SSH (read-only) and prints the
plan, but no mutating command and no cleanup runs.

## The base example

The starting point for everything below: a flat deploy generator installing
httpd, upgrading it if a pending update exists, converging on a wildcard pin,
and removing the welcome configuration the package drops before removing httpd
again — run end to end over SSH in both phases. `dnf.packages` reads the
[`DnfPackages`][reemote.modules.dnf.dnf.DnfPackages] fact for the installed
versions, so a `<pkg>=<version>` pin counts as present when an installed
version satisfies it — verbatim for a literal pin, or by `fnmatch` for a
wildcard pin such as `nodejs=16.*` (Ansible's `nodejs-16*` glob spelling,
issue #80 mirroring the [`apt.packages`][reemote.modules.apt.apt.packages]
fix for #41; never a name-only match) —
`present=True` installs only what is missing or mismatched, `latest=True`
additionally upgrades installed unpinned names through
[`DnfUpgradable`][reemote.modules.dnf.dnf.DnfUpgradable] and honors `exclude`,
and `present=False` removes only what is installed. `allow_downgrade=True`
renders `dnf downgrade --allowerasing` for a pinned package whose name is
already installed at a *different* version, since `dnf install` alone refuses
to cross from a newer installed version to an older requested one and has no
equivalent flag (unlike apt's `--allow-downgrades`); without it, a mismatch is
treated exactly like a missing name and left for dnf's own default behavior to
`reject` (the example leaves it unset, since the wildcard pin matches the
installed httpd 2.x).
The names-only `DnfPackages` index is widened by a virtual-provides fallback
(issue #76): a requested name that is not itself an installed package still
counts as present when an installed package *provides* it — resolved with
`rpm -q --whatprovides` through
[`RpmProvides`][reemote.modules.dnf.dnf.RpmProvides], and only for the names the
index misses — so EPEL9's `clamav-update` (carried by `clamav-freshclam`)
converges instead of being reinstalled on every run, and `present=False` removes
the provider.

The example exercises the operation's option set: the first request selects
`repos=("baseos", "appstream")` with `update_cache=True` (yielding a scoped
`dnf -y makecache` ahead of the transaction — Ansible's `update_cache: true`),
`nobest=True`, `allowerasing=True`, `exclude=("nano",)` and
`extra_install_args="--setopt=install_weak_deps=False"`, so both install and
repo-scoping flags are exercised at once. Its repeat carries the same arguments
without `update_cache` and is a pure no-op once httpd is installed. A
`latest=True` request upgrades httpd only if `DnfUpgradable` reports a pending
update, and a wildcard pin `httpd=2.*` with `clean=True` exercises the unscoped
`dnf clean all` ahead of a satisfied presence check. After removing the welcome
configuration, the removal keeps the bare spellings
`disable_repos=("appstream",)` and `enable_repos=("baseos",)` plus
`extra_uninstall_args="-q"`, and its repeat is a no-op; a cleanup pass in a
`finally` removes httpd as a safety net. `update=True` (a full system upgrade
before the transaction) is not exercised here — its `dnf update -y` command is
the same one `dnf_update.py` below exercises through `dnf.update`.

::: dnf_packages
    options:
      members: []

## Updating all packages

The whole-system update: `dnf.update` runs `dnf update -y` over every installed
package. Like the baseline's `dnf.update` it is **non-idempotent** — it reads no fact
(there is no cheap way to know whether any package has a pending upgrade), so it
always reports a change and always runs; dnf itself is a no-op when the system is
already up to date. Updating the whole system needs root, so the request is
flagged `sudo=True` and the driver elevates the command. Because there is no
state to compare, both the dry-run plan and the apply log report the same single
change and render `$ sudo dnf update -y`. The update is irreversible — it
upgrades pre-existing packages and cannot restore their prior versions — so the
script has no cleanup pass and does not undo the change.

::: dnf_update
    options:
      members: []

## Adding a repository file with content idempotence

The repository-file operation: `dnf.repo` builds an
`/etc/yum.repos.d/<name>.repo` file from its arguments (`baseurl`,
`description`, `gpgkey`, …) and writes it only when the content differs from
what the [`DnfRepoFile`][reemote.modules.dnf.dnf.DnfRepoFile] fact reads back
— so re-running is a no-op. Where the baseline's `dnf.repo` can also *download* a
remote `.repo` file, reemote's `dnf.repo` *constructs* the file from its
arguments, so a URL `src` raises `ValueError` (use `files.download_url` to place a
vendor `.repo` straight from a URL).
The script writes the Docker CE repository twice — the second is a
guaranteed no-op in the apply phase, because the first write is visible to it
through the fresh per-step fact cache (in the prepare phase, where nothing is
sent, both plan as changes). It also writes a second repository,
`ReemoteExample`, with every optional field set (`enabled=False`,
`gpgcheck=False`, `repo_gpgcheck=True`, `includepkgs="reemote-*"`,
`module_hotfixes=True`, `priority=10`, `skip_if_unavailable=True`, `proxy`,
`proxy_username` and `proxy_password`) twice and removes it twice
(`present=False`, the second a no-op), so both directions and the full option
set are exercised. A cleanup pass in a `finally` removes the Docker CE and
`ReemoteExample` files so the shared hosts are restored. The write rides under
`sudo` (`/etc/yum.repos.d` is root-owned) as a two-command pair: an
unprivileged scp transfer spools the generated text to `/tmp`, then one
elevated `sh -c` creates the directory, copies the file, chmods it `0644` —
or `0600` with a `proxy_password`, so the password is not world-readable — and
removes the spool — the `apt.sources_file` pattern. Beyond the baseline's
option set, `dnf.repo` also accepts the ansible-datadog role's
`yum_repository` fields — `includepkgs`, `repo_gpgcheck`, `proxy`,
`proxy_username` and `proxy_password` — plus the packagecloud pair
`module_hotfixes`/`priority` and `skip_if_unavailable` (issue #107), each
omitted from the constructed file when unset (so a plain request stays
byte-compatible with the older parity content).

::: dnf_repo
    options:
      members: []

## Refreshing one repository's metadata

The cache refresh: `dnf.makecache` downloads repository metadata (`dnf -y
makecache`) and, with `repos` set, scopes the fetch to just the named ids —
`dnf -y makecache '--disablerepo=*' --enablerepo=DockerCE`, the ansible-datadog
role's `makecache --disablerepo="*" --enablerepo=datadog` step. It never
upgrades a package (unlike `dnf.packages(update=True)`, which is a full `dnf
update -y`) and never touches another repo's cache. The operation is
**non-idempotent** like `dnf.update`: it reads no fact and always runs — dnf
itself is cheap on a warm cache. The role gates the refresh on the repo task's
`changed` flag; reemote cannot gate on a same-deploy write determinism-safely,
so the example places the unconditional refresh right after the `dnf.repo`
request that ensures the Docker CE file (with the same arguments as the repo
example above, so the shared hosts converge on one content), and then yields a
second, unscoped refresh over every enabled repository. A cleanup pass in a
`finally` removes the Docker CE repository file again. Both requests ride under
`sudo` and carry the `is_redhat` guard.

::: dnf_makecache
    options:
      members: []

## Dropping one repository's cached metadata

The cache clean: `dnf.clean(what="metadata", repos=("DockerCE",))` renders
`dnf clean metadata '--disablerepo=*' --enablerepo=DockerCE` — the
ansible-datadog role's `clean metadata` step, needed when a repo's *content*
moved (the role's case is an agent major-version downgrade), where dnf's own
metadata expiry keeps serving the stale cache. `dnf.packages(clean=True)`
cannot express a scoped clean: it is an unscoped `dnf clean all` over every
repo's metadata *and* cached packages. `what` accepts dnf's own cache kinds
(`all`, `metadata`, `packages`, `dbcache`, `expire-cache`; anything else raises
`ValueError`). The script ensures the Docker CE repository, then yields one
scoped clean per kind (`metadata`, `expire-cache`, `packages` and `dbcache`)
and finishes with an unscoped clean using the defaults (`what="all"`, every
repo), exercising every accepted `what` value and both scoping forms. Like
`dnf.makecache` the operation is stateless and unconditional; dnf re-fetches
the metadata on next use, or immediately via the `dnf.makecache` example
above. A cleanup pass in a `finally` removes the Docker CE repository file.

::: dnf_clean
    options:
      members: []

## Installing a `.rpm` file with version idempotence

The package-file operation: `dnf.rpm` installs or removes a `.rpm` that already
exists on the *target host*. It reads the
[`RpmPackage`][reemote.modules.dnf.dnf.RpmPackage] fact twice — once for the
file's `name`/`version`, once for the installed package of that name — and
counts the package as present only when the installed version matches the
file's, so `present=True` installs with `rpm -i` only when it does not and is
otherwise a no-op, while `present=False` removes it with `dnf remove -y <name>`.
Where the baseline's `dnf.rpm` can also *download* a remote `.rpm` mid-deploy,
reemote's `dnf.rpm` installs a binary `.rpm` that must already be on the host,
so a URL `src` raises `ValueError` (stage a URL with `files.download_url`, which
fetches control-side and installs a binary body intact since #23). The
example therefore stages the file itself first: a demo-side `curl` one-liner (a
raw `StringCommand`, the same pattern as `apt_deb.py`'s `download_deb`)
downloads `sl` — the small steam-locomotive `ls` joke, whose only library
dependency `ncurses-libs` is part of the RedHat base — onto the host before
`dnf.rpm` reads it. What it downloads is keyed by the host's Enterprise Linux
major, not hardcoded: EPEL publishes a distinct build per major
(`sl-5.02-1.el9.x86_64.rpm` under `epel/9`, `sl-5.02-1.el10_1.x86_64.rpm` under
`epel/10`, measured December 2026), so `main` reads `server.LinuxDistribution`
once control-side, writes the major into the entry (which `Host.from_inventory`
folds into `host.extra`), and `sl_stage` picks the `(path, url, version)` triple
from it —
`host.family` cannot carry the decision, since it reads `"RedHat"` on both majors,
and a `when=` predicate only ever sees static inventory data. Nor would a stale
constant fail loudly: the EL9 build's `GLIBC_2.34`/`libncurses.so.6` requires are
satisfied on EL10 as well, so `rpm -i --test` accepts the cross-major payload
(verified on the Alma 10.3 host) and the example would quietly demonstrate an
install of the wrong build. The install rides under `sudo` (installing a package
needs root), and the script yields the same install request twice — the second is a
guaranteed no-op in the apply phase, because the first install is visible to it
through the fresh per-step fact cache (in the prepare phase, where nothing is
sent, both plan as changes). A cleanup request then `rm -f`s the staged `.rpm`
and a final `present=False` request removes `sl` again, and a cleanup pass in a
`finally` repeats both removals as an idempotent safety net, so the example is
**self-restoring**: it leaves the shared RedHat hosts as it found them and every
run starts from the same not-installed state.

Every `dnf.rpm` request carries `package="sl"` — the optional *identity hint*
(issue #55, the same one `apt.deb` gained) that keeps the request converging
after the artifact itself is gone. Presence otherwise comes from the file alone,
so an `.rpm` cleaned out of `/tmp` left `dnf.rpm` unable to name the package:
`present=True` planned an `rpm -i` on a path that is not there and
`present=False` silently no-opped — the two rows Ansible's `yum: name=<url>`
converges, because its presence test reads the package database. With the hint
the file's silence is answered by `RpmPackage` on the name instead
(`version`, rpm's `VERSION-RELEASE`, is compared verbatim, and the script sets
it per major — `5.02-1.el9` on EL9, `5.02-1.el10_1` on EL10), and the file
stays authoritative whenever it answers, so the hints are fallbacks and never
overrides. That is what makes the self-restoring removal work here even after the
cleanup step: without the hint the final request would leave `sl` installed.
With neither the file nor a hint the operation is a documented no-op whose
reason names the missing artifact rather than a failing install, so on a host
that has never run this script the first *plan* reads "staged file absent,
cannot install" while the apply phase, where the `curl` step has already run,
does the install.

Unlike `dnf.key`'s import below, this example applies cleanly even on the
SELinux `staff_t`-confined RedHat hosts: `dnf.rpm`'s install is a *plain*
`sudo rpm -i <src>` (no `sh -c` wrapper), and a direct `sudo rpm` exec
transitions to the privileged rpm domain that may write the rpm database;
the removal is `sudo dnf remove -y sl`, which works the same way.

::: dnf_rpm
    options:
      members: []

## Importing a GPG key from a stream

The key operation: `dnf.key` manages the target host's rpm keyring in both
directions. The import direction (`present=True`, the default) is
**idempotent when `keyid` names the key** (the `gpg.import_key` precedent,
Ansible `rpm_key state=present` parity): it reads the
[`RpmGpgKeys`][reemote.modules.dnf.dnf.RpmGpgKeys] fact and skips the import
when a matching `gpg-pubkey` entry is already present — the example passes
`keyid="621E9F35"`, the short id of the Docker key it imports (the last 8
hex digits of the key's fingerprint). Without `keyid` the direction stays
stateless: the stream's key id is unknown control-side, so it always reports
a change (rpm itself deduplicates an already-imported key). Where
the baseline's `src` is a *filename or URL* the target host reads directly
(`rpm --import <src>`), reemote has no controller-side file locations, so the
source is a *stream only* — the example uses a module-level `io.BytesIO`,
defined once so both phases pass the identical object (request equality
compares it by identity), and a `str` `src` raises `ValueError`. The stream
embeds the **real** Docker Release (CE rpm) signing key (the armored body of
`https://download.docker.com/linux/centos/gpg`), so `rpm --import` accepts it
rather than rejecting placeholder bytes. When it does import, the one
request yields *two* commands at different privilege levels: a transfer that
spools the stream to a `/tmp` path over scp as the login user (transfers are
never elevated), then an elevated `rpm --import` of that spool file — wrapped
in `sh -c` so the import *and* its cleanup `rm` both run as root — hence the
request is flagged `sudo=True`.

The import request is yielded twice: the first imports the key, and the second
carries the same arguments and is a guaranteed no-op in the apply phase, because
the fresh per-step fact cache now sees the imported `gpg-pubkey` entry. A third
request shows the removal direction (`present=False`) — a reemote extension
beyond the baseline's import-only operation, mirroring Ansible's `rpm_key
state=absent` (the step the ansible-datadog role uses to drop the legacy
`4172A230` signing key). An imported key lives in the rpm database as a
`gpg-pubkey-<keyid>-<release>` pseudo-package, so removal names a `keyid`
(8 hex digits, or the 16-digit long form matched by its last 8;
case-insensitive), never a stream — passing `src` with `present=False`
raises `ValueError`. Removal **is idempotent**: it compares the requested id
against the [`RpmGpgKeys`][reemote.modules.dnf.dnf.RpmGpgKeys] fact and
yields an elevated `rpm -e gpg-pubkey-…` only for keys actually present, so a
host without the legacy key plans a no-op (the demo hosts have no such key, and
removing a key that *was* present would be irreversible). A cleanup pass in a
`finally` removes the imported Docker key `621E9F35`, so the shared hosts are
restored even if the deploy fails partway. The erase is a *plain* `sudo rpm
-e` (a single command, no `sh -c` wrapper), so — like `dnf.rpm` above and
unlike the wrapped import — it applies cleanly even on the confined hosts.

**Confinement caveat (RedHat hosts, import direction).** The dry-run plan and
the pytest suite always pass, but the live apply is blocked on a RedHat host
whose sudo is confined to SELinux `staff_t`. The scp spool lands as the login
user's `0600` file, and the elevated `sh -c 'rpm --import …'` wrapper runs in
`staff_t` without `CAP_DAC_OVERRIDE`, so it cannot even read that spool — rpm
reports `import read failed`. (The `sh -c` wrapper is also why a *direct*
`sudo rpm --import`, which transitions to the privileged rpm domain, would
succeed where the wrapped form cannot take the rpmdb transaction lock.) This
is the same `staff_t` confinement the `selinux`, `sysctl` and `systemd`
examples document; the import is correct as written and runs for real once
the host's sudo is unconfined (or SELinux is permissive). Contrast `dnf.rpm`
above and the removal request here, whose plain `sudo rpm` commands are not
wrapped in `sh -c` and so apply cleanly even here.

::: dnf_key
    options:
      members: []

## Enabling a module stream with idempotence

The application-stream operation: `dnf.module` enables a module stream
(`dnf module enable -y <module>:<stream>`) or, with `enabled=False`, disables a
module outright (`dnf module disable -y <module>`). Enabling compares against the
[`DnfEnabledModules`][reemote.modules.dnf.dnf.DnfEnabledModules] fact — a
list of name-and-stream entries — so it is a no-op when the module is already
enabled on exactly the requested stream, and re-enables onto the new stream when
it currently sits on a different one; disabling compares against
[`DnfDisabledModules`][reemote.modules.dnf.dnf.DnfDisabledModules]. `stream` is
required when `enabled=True` (a missing one raises `ValueError`, mirroring
the baseline's `OperationValueError`). Enabling or disabling writes dnf's module
state, so the request is flagged `sudo=True`. A control-side probe reads each
RedHat host's `postgresql` streams first (AlmaLinux 10 has no modular metadata),
and the requests carry `when=has_postgresql_stream`, so an EL10 host is skipped
cleanly. The script yields the same enable request twice, then the disable
request twice — the repeats are guaranteed no-ops in the apply phase, because
each first request is visible to the next through the fresh per-step fact cache
(in the prepare phase, where nothing is sent, both plan as changes). `dnf.module`
has no reset direction, so a cleanup pass in a `finally` runs a demo-side
`dnf -y module reset postgresql` to restore the unconfigured default (skipped
under `--check`). The baseline's stream-switching caveat is inherited unchanged:
`dnf module enable` refuses to switch streams while packages from the active
stream are installed, so remove them (or `dnf module reset`) first.

::: dnf_module
    options:
      members: []

## Installing a package group with idempotence

The package-group operation: `dnf.group` installs a group (`dnf group install
-y --setopt=group_package_types=mandatory 'Development Tools'`) or, with
`present=False`, removes one through whichever of dnf 4's two verbs
`remove_packages` picks — `dnf group remove -y '<name>'` by default, which also
erases the members no other installed group needs and that the user never
installed explicitly, or `dnf group mark remove -y '<name>'` when
`remove_packages=False` wants the record gone and every package left installed
(dnf 4 has no `--remove-packages` flag; issue #85). A group is not a package, so
this is the piece `dnf.packages` cannot express: the geerlingguy.ruby role's
`vars/RedHat.yml` lists `"Development Tools"` among plain package names and its
single `ansible.builtin.yum` task is exactly this install — the compiler set
every native-extension gem needs. Install compares against the
[`DnfGroups`][reemote.modules.dnf.dnf.DnfGroups] fact (`dnf group list
--installed`), so a converged host yields no command at all; the name must be
the one that listing prints, since dnf also accepts a group *id*
(`development-tools`) but the installed listing reports only names. `groups`
widens which members are pulled in (`mandatory`, `default`, `optional`, `all` —
one value or a tuple joined into dnf's comma-separated `group_package_types`;
anything else raises `ValueError`), and the group name is shell-quoted whole
because EL group names contain spaces. Installing or removing writes the rpm
database, so the request is flagged `sudo=True`. The script yields the same
install request twice — the second is a guaranteed no-op in the apply phase,
because the first install is visible to it through the fresh per-step fact
cache (in the prepare phase, where nothing is sent, both plan as changes) — and
requests the default mandatory members using the tuple spelling
`groups=("mandatory",)` explicitly, exercising the tuple form of the validated
`groups` parameter (dnf renders it as `--setopt=group_package_types=mandatory`).
A cleanup pass in a `finally` removes
the group again (`present=False`, default `remove_packages=True`), so the shared
hosts are restored; the record-only `remove_packages=False` direction renders
`dnf group mark remove` and is documented but not used, since it intentionally
leaves the packages behind.

::: dnf_group
    options:
      members: []
