# Module examples: dnf

Scripts under `examples/modules/dnf/` — focused examples for the
[`dnf`](../../modules/dnf.md) module covering the behaviours the live fixtures
do not already demonstrate. See the [Examples overview](../../examples.md) for
the shared "connects for real" warning and the error-reporting contract every
script follows.

All thirteen `dnf` facts (`DnfPackages`, `DnfUpgradable`, `DnfRepoFile`,
`RpmPackage`, `DnfRepositories`, `DnfRepoList`, `DnfEnabledModules`,
`DnfDisabledModules`, `DnfInstalledModules`, `DnfGroups`, `DnfAvailableGroups`,
`RpmGpgKeys` and `RpmProvides`), together with the operation forms of
`dnf.packages`, `dnf.repo`, `dnf.makecache`, `dnf.clean`, `dnf.key`,
`dnf.module`, `dnf.group` and plain `dnf.rpm` installs/removals, are exercised
by the live fixtures under `tests/fixtures/live/dnf/`. The two operation
examples rendered below cover only the forms those fixtures do not reach:
`dnf_update.py` (the irreversible whole-system upgrade) and `dnf_rpm.py` (a
host-side staged `.rpm` installed and removed through the `package`/`version`
identity-hint fallback).

The provisioning helper (`provision_dnf.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not an example. It is run
separately from the examples with a required inventory file (`--inventory`,
`-i`, help "inventory file", no default) and a boolean desired state
(`--present`, `-p`): there is no supporting software to install or remove,
because `dnf` and `rpm` are part of the RedHat baseline, so both `--present
True` (also `-p=True`) and `--present False` (also `-p=False`) are explicit
no-ops and the helper contacts no host. The scripts below assume `dnf` is
already present on their hosts and do not provision it themselves; they only
import utility functions such as `inventory_parser()` from the helper, and
`dnf_rpm.py` undoes the host changes it makes (`dnf_update.py`'s whole-system
upgrade is irreversible and has no cleanup pass).

Every script reads the inventory file named by `--inventory` (for example
`--inventory inventory.json`, validated up front with `validate_inventory`) and
guards on the `"RedHat"` family with a stable module-level `is_redhat`
predicate (`host.family == "RedHat"`), the same convention as the
[`composition` demonstrations](../core/composition.md). The operation examples
carry `when=is_redhat` on every request: the driver skips a rejected request
without materializing it, so on the Alpine and Ubuntu hosts neither the `dnf`
commands nor the facts behind them run, and plan and log render
`[skipped: when guard is_redhat]` in the request's lockstep slot. The shared
inventory holds RedHat-family hosts (`alma10`, `centos9`) alongside hosts in
other families, so the skip is visible on every run.

The operation examples support `--check` (`-c`), which stops after the dry
plan: the prepare phase still gathers facts over SSH (read-only) and prints the
plan, but no mutating command and no cleanup runs.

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

Unlike `dnf.key`'s wrapped `sh -c` import, this example applies cleanly even on
the SELinux `staff_t`-confined RedHat hosts: `dnf.rpm`'s install is a *plain*
`sudo rpm -i <src>` (no `sh -c` wrapper), and a direct `sudo rpm` exec
transitions to the privileged rpm domain that may write the rpm database;
the removal is `sudo dnf remove -y sl`, which works the same way.

::: dnf_rpm
    options:
      members: []
