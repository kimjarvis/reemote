# Module examples: pnpm

Scripts under `examples/modules/pnpm/` — one per fact or operation of the
[`pnpm`](../../modules/pnpm.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and error-reporting contract.

The shared `provision_pnpm.py` helper is not rendered here. It installs Node.js
and npm with the npm example's provisioner, then installs pnpm globally through
`npm.packages`, and completes the three things those installs leave open: an `exec`
wrapper at `/usr/sbin/pnpm`, written only where sudo cannot already see npm's
global bin directory (Enterprise Linux puts it in `/usr/local/bin`, outside its
`secure_path` of `/sbin:/bin:/usr/sbin:/usr/bin`, so every elevated `pnpm` would
else exit 127), a `global-bin-dir` setting pointing at a `PATH` directory the
login user can write to, since `pnpm --global add` otherwise refuses to run
(`ERR_PNPM_GLOBAL_BIN_DIR_NOT_IN_PATH`), and the `/opt/demo-pnpm-app` project the
project-scoped examples act on — its directory and a `package.json` pinning one
outdated dependency and declaring a `build` script. The install and the staging are
idempotent and elevated; the two bring-ups are actions that change nothing on a
converged host, and the second one runs unprivileged because its setting belongs to
the login user. The examples filter the inventory to the Ubuntu and RedHat families
before gathering; Alpine is skipped because the npm prerequisite has no Alpine
provisioner. The provisioner also gates Ubuntu 22.04 out by release major — that
release's archive Node cannot parse pnpm's installer — and each example prints a
`== Skipped (host): reason ==` line for it before planning or gathering.

`deprovision_pnpm.py` is the directory's boundary teardown, walking the same five
steps back in the opposite order. The global uninstall rides `npm.packages`, which
shells `npm ls -g --depth=0 --json`, so the teardown opens that step with a
`Which("npm")` read and drops every host answering `None` from the two steps that
need the client: a host whose provisioning never installed npm — 22.04 is gated
out of it, and a failed bring-up leaves the others short too — then converges as a
no-op instead of aborting at exit 127 with the staged project and the PATH wrapper
still on the host. The config, project and wrapper steps need no npm and run on
every eligible host, each guarded on its own subject existing.

## Reading globally installed packages

`PnpmPackages` runs `pnpm --global list --depth=0 --json` and reports sorted
[`PnpmPackageInfo`][reemote.modules.pnpm.pnpm.PnpmPackageInfo] entries. The reader
keeps dependencies, devDependencies and optionalDependencies, excludes pnpm's
unsavedDependencies group, de-duplicates name/version pairs, and preserves
non-semver values such as `link:../local`. The example uses `gather_fact` to fan
the read-only fact out across the eligible hosts and prints each answer as JSON.
Pass a project `directory` to inspect that tree instead of the global one.

::: pnpm_packages
    options:
      members: []

## Checking whether installed modules match the lockfile

`PnpmModulesUpToDate` compares the project's `pnpm-lock.yaml` with
`node_modules/.pnpm/lock.yaml`. It answers true only when those files are
byte-identical; missing files or a different lockfile answer false. The helper
stages the project at the example's `PROJECT_DIRECTORY`, so a freshly provisioned
host answers false and the answer turns true once the install example has written
the installed lockfile copy. This fact needs only POSIX `cmp`, not a pnpm
executable.

::: pnpm_modules_up_to_date
    options:
      members: []

## Reading outdated project packages

[`PnpmOutdated`][reemote.modules.pnpm.pnpm.PnpmOutdated] runs
`pnpm outdated --format json` in one project and reports each package's `current`,
`wanted` and `latest` versions, dependency group, and deprecation status. pnpm's
exit 1 means updates exist, not that the fact failed. Deprecation-only rows remain
visible even when their current and latest versions match. The helper installs the
manifest whose pending update this reports, so `PROJECT_DIRECTORY` always names a
project; the example reads as root and can omit `sudo=True` for a user-owned
project.

::: pnpm_outdated
    options:
      members: []

## Reading the pnpm client version

`PnpmVersion` runs `pnpm --version` and returns the stripped output string. The
example provisions pnpm first, then prints each eligible host's active client
version as JSON. A host without pnpm raises `CommandNotFoundError` rather than
returning an empty version.

::: pnpm_version
    options:
      members: []

## Installing and removing global packages

[`pnpm.packages`][reemote.modules.pnpm.pnpm.packages] installs missing names and
versions, then removes them again in a self-restoring cycle. The example uses
reemote's `typescript=5.4.5` pin, translated to pnpm's `typescript@5.4.5`, plus
an unpinned package. Each request repeats so the apply log shows the second
request converging against fresh fact state. No request is elevated: pnpm refuses
a global write through sudo (`ERR_PNPM_SUDO_NOT_SUPPORTED`) and keeps its global
tree in the invoking user's home directory.

::: pnpm_packages_op
    options:
      members: []

## Installing project dependencies

[`pnpm.install`][reemote.modules.pnpm.pnpm.install] compares the project's current
and installed lockfiles, then runs `pnpm install` only when they differ. The
helper creates `PROJECT_DIRECTORY` and its manifest, so there is a project to work
on and the lockfile is what this install writes; it stays a disposable demo
project. The example passes all three install options and repeats the operation to
demonstrate apply-phase idempotence.

::: pnpm_install
    options:
      members: []

## Updating all project dependencies

[`pnpm.update`][reemote.modules.pnpm.pnpm.update] runs
`sh -c 'cd <directory> && pnpm update --latest'` when `PnpmOutdated` contains a real
version change. Empty and deprecation-only results are no-ops. This operation can
cross major versions and rewrites both `package.json` ranges and `pnpm-lock.yaml`,
so it works on the disposable staged project — the next provisioning pass puts
the pinned manifest back. The example repeats the update to demonstrate that the
second apply step converges against fresh fact state.

::: pnpm_update
    options:
      members: []

## Running a package script

[`pnpm.run`][reemote.modules.pnpm.pnpm.run] always runs the selected package.json
script. The example forwards two arguments and uses `if_present=True`; the staged
project at `PROJECT_DIRECTORY` declares the `build` script named by `SCRIPT`. This
operation is intentionally non-idempotent.

::: pnpm_run
    options:
      members: []
