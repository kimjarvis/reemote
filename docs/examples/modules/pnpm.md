# Module examples: pnpm

Scripts under `examples/modules/pnpm/` — one per fact or operation of the
[`pnpm`](../../modules/pnpm.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and error-reporting contract.

The shared `provision_pnpm.py` helper is not rendered here. It installs Node.js
and npm with the npm example's provisioner, then installs pnpm globally through
`npm.packages`. Both steps are idempotent and elevated. The examples filter the
inventory to the Ubuntu and RedHat families before gathering; Alpine is skipped
because the npm prerequisite has no Alpine provisioner.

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
byte-identical; missing files or a different lockfile answer false. Set the
example's `PROJECT_DIRECTORY` to an existing pnpm project on the target hosts.
The default path is a placeholder, so the example reports false until it is
changed. This fact needs only POSIX `cmp`, not a pnpm executable.

::: pnpm_modules_up_to_date
    options:
      members: []

## Reading outdated project packages

[`PnpmOutdated`][reemote.modules.pnpm.pnpm.PnpmOutdated] runs
`pnpm outdated --format json` in one project and reports each package's `current`,
`wanted` and `latest` versions, dependency group, and deprecation status. pnpm's
exit 1 means updates exist, not that the fact failed. Deprecation-only rows remain
visible even when their current and latest versions match. Set `PROJECT_DIRECTORY`
to the project to inspect; the example reads as root and can omit `sudo=True` for a
user-owned project.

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
request converging against fresh fact state. Global writes are elevated.

::: pnpm_packages_op
    options:
      members: []

## Installing project dependencies

[`pnpm.install`][reemote.modules.pnpm.pnpm.install] compares the project's current
and installed lockfiles, then runs `pnpm install` only when they differ. Set
`PROJECT_DIRECTORY` to a disposable pnpm project on the target hosts. The example
passes all three install options and repeats the operation to demonstrate
apply-phase idempotence.

::: pnpm_install
    options:
      members: []

## Updating all project dependencies

[`pnpm.update`][reemote.modules.pnpm.pnpm.update] runs
`sh -c 'cd <directory> && pnpm update --latest'` when `PnpmOutdated` contains a real
version change. Empty and deprecation-only results are no-ops. This operation can
cross major versions and rewrites both `package.json` ranges and `pnpm-lock.yaml`,
so use a disposable project. The example repeats the update to demonstrate that
the second apply step converges against fresh fact state.

::: pnpm_update
    options:
      members: []

## Running a package script

[`pnpm.run`][reemote.modules.pnpm.pnpm.run] always runs the selected package.json
script. The example forwards two arguments and uses `if_present=True`; set
`PROJECT_DIRECTORY` and `SCRIPT` to match the target project. This operation is
intentionally non-idempotent.

::: pnpm_run
    options:
      members: []
