# Module examples: pnpm

Scripts under `examples/modules/pnpm/` — one per fact or operation of the
[`pnpm`](../../modules/pnpm.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and error-reporting contract.

The shared `provision_pnpm.py` helper is not rendered here. It is the
standalone, non-rendered prerequisite and teardown program for every example in
this directory, with a required `--inventory`/`-i` option (help "inventory
file", no default) and a required boolean `--present`/`-p` (`True` provisions,
`False` uninstalls and returns the hosts to their previous state). It installs
pnpm through the official standalone installer across all three families —
Ubuntu, RedHat and Alpine — with no Node.js or npm prerequisite:

```bash
curl -fsSL https://get.pnpm.io/ | sh -
```

Provisioning first ensures each family's `libatomic` shared-library prerequisite
through its own package manager: `libatomic1` with `apt.packages` and `sudo` on
Ubuntu, `libatomic` with `dnf.packages` and `sudo` on RedHat, and `libatomic`
with `apk.packages` and passwordless `doas` on Alpine. It then stages the
installer at `/tmp/reemote-pnpm-install.sh` with `files.download`, runs it
unprivileged with `PNPM_NO_MODIFY_PATH=1` only when
`~/.local/share/pnpm/bin/pnpm` is missing (the installer ships a self-contained
binary, `bin/{pn,pnpm,pnpx,pnx}` shims and a content-addressable store under
`~/.local/share/pnpm`), points pnpm's `global-bin-dir` at `~/.local/bin` (so
`--global add` does not refuse with `ERR_PNPM_GLOBAL_BIN_DIR_NOT_IN_PATH`), and
links the client into `/usr/local/bin/pnpm` with `sudo` on Ubuntu and RedHat or
passwordless `doas -n` on Alpine. `--present False` deletes the `global-bin-dir`
setting while the binary can still answer, removes `~/.local/share/pnpm` and
pnpm's caches and the staged installer, unlinks `/usr/local/bin/pnpm` only when
`readlink` shows this user's client, and removes the RedHat `libatomic` RPM
(Ubuntu's `libatomic1` and Alpine's `libatomic` are pre-existing base-image
packages and stay untouched). Every step is guarded or idempotent.

The examples read the inventory file named by `--inventory` (for example
`inventory.json`, validated up front with `validate_inventory`), assume pnpm is
already present, only import utility functions from the helper (such as
`inventory_parser` and `pnpm_global_path`), and undo their own changes. They
carry no family guard or host skipping, so the deploy, gather and cleanup run on
all three supported families. Every dry-then-apply example takes `--check`
(`action="store_true"`, help `"Check, dry run"`): it probes the disposable
project with a dry bootstrap, reports absent hosts, otherwise prints the
read-only plan, and makes no host changes. Fact-only scripts stay read-only or
clean up their disposable project in a `finally` cleanup deploy.

## Reading globally installed packages

`PnpmPackages` runs `pnpm --global list --depth=0 --json` and reports sorted
[`PnpmPackageInfo`][reemote.modules.pnpm.pnpm.PnpmPackageInfo] entries. The reader
keeps dependencies, devDependencies and optionalDependencies, excludes pnpm's
unsavedDependencies group, de-duplicates name/version pairs, and preserves
non-semver values such as `link:../local`. The example uses `gather_fact` to fan
the read-only fact out across every host and prints each answer as JSON. Pass a
project `directory` to inspect that tree instead of the global one; the
project-scoped `pnpm_packages_op.py` example exercises that form through the
operation.

::: pnpm_packages
    options:
      members: []

## Checking whether installed modules match the lockfile

`PnpmModulesUpToDate` compares the project's `pnpm-lock.yaml` with
`node_modules/.pnpm/lock.yaml`. It answers true only when those files are
byte-identical; missing files or a different lockfile answer false. The example
stages two disposable user-owned projects under `/tmp`: one whose current and
installed lockfile copies match and one whose installed copy differs, so every
host reports both true and false, then removes both trees in a `finally`
cleanup deploy. This fact needs only POSIX `cmp`, not a pnpm executable, though
the example follows the directory's provisioned-client convention.

::: pnpm_modules_up_to_date
    options:
      members: []

## Reading outdated project packages

[`PnpmOutdated`][reemote.modules.pnpm.pnpm.PnpmOutdated] runs
`pnpm outdated --format json` in one project and reports each package's `current`,
`wanted` and `latest` versions, dependency group, and deprecation status. pnpm's
exit 1 means updates exist, not that the fact failed. Deprecation-only rows remain
visible even when their current and latest versions match. The example stages a
disposable user-owned project under `/tmp` whose manifest pins an outdated
dependency (pnpm answers from the manifest, so no lockfile or `node_modules` is
needed yet), reads it unprivileged and removes the project again in a `finally`
cleanup deploy; pass `sudo=True` (or `su`/`doas`) for a root-owned project.

::: pnpm_outdated
    options:
      members: []

## Reading the pnpm client version

`PnpmVersion` runs `pnpm --version` and returns the stripped output string. The
read-only example gathers and prints each host's active client version as JSON
and makes no host changes. A host without pnpm raises `CommandNotFoundError`
rather than returning an empty version.

::: pnpm_version
    options:
      members: []

## Installing, updating and removing packages

[`pnpm.packages`][reemote.modules.pnpm.pnpm.packages] installs missing names and
versions, updates unpinned packages and removes them again in a self-restoring
cycle. In the global scope the example installs reemote's `is-number=6.0.0` pin,
translated to pnpm's `is-number@6.0.0`, and the unpinned `ms`, repeats the
install, updates the unpinned package with `latest=True`, then removes both and
repeats the removal. In the project scope it stages
`/tmp/reemote-pnpm-example-packages` and installs `left-pad=1.3.0` with
`directory=...` and `dev=True`, repeats the install, and removes it twice,
exercising the directory-scoped `PnpmPackages` fact, the `--save-dev` install
command and the project remove command. No request is elevated: pnpm refuses a
global write through sudo (`ERR_PNPM_SUDO_NOT_SUPPORTED`) and keeps its global
tree in the invoking user's home directory, while the project lives in the
connecting user's `/tmp`. Every request carries its `PATH` from
`pnpm_global_path`. The example supports `--check` to probe the disposable
project read-only and stop after the plan, and cleans it up in a `finally`
deploy.

::: pnpm_packages_op
    options:
      members: []

## Installing project dependencies

[`pnpm.install`][reemote.modules.pnpm.pnpm.install] compares the project's current
and installed lockfiles, then runs `pnpm install` only when they differ. The
example stages `/tmp/reemote-pnpm-example-install` with a manifest pinning
`is-number`, passes `frozen_lockfile=False`, `ignore_scripts=True` and
`package_import_method="hardlink"`, and repeats the operation to demonstrate
apply-phase idempotence. It supports `--check` to probe staging read-only and
stop after the plan, and removes the disposable project tree in a `finally`
cleanup deploy.

::: pnpm_install
    options:
      members: []

## Updating all project dependencies

[`pnpm.update`][reemote.modules.pnpm.pnpm.update] runs
`sh -c 'cd <directory> && pnpm update --latest'` when `PnpmOutdated` contains a real
version change. Empty and deprecation-only results are no-ops. This operation can
cross major versions and rewrites both `package.json` ranges and `pnpm-lock.yaml`,
so it works on a disposable project staged by the example at
`/tmp/reemote-pnpm-example-update` with an outdated `is-number` pin. The example
repeats the update to demonstrate apply-phase idempotence, supports `--check` to
probe staging read-only and stop after the plan, and removes the disposable
project tree in a `finally` cleanup deploy.

::: pnpm_update
    options:
      members: []

## Running a package script

[`pnpm.run`][reemote.modules.pnpm.pnpm.run] always runs the selected package.json
script. The example stages `/tmp/reemote-pnpm-example-run` with `build` and
`lint` scripts and exercises the option shapes: a tuple of arguments with
`if_present=True`, a single string of arguments with `if_present=False`, and an
absent script with `if_present=True` that pnpm skips quietly. It supports
`--check` to probe staging read-only and stop after the plan, and removes the
disposable project tree in a `finally` cleanup deploy. This operation is
intentionally non-idempotent.

::: pnpm_run
    options:
      members: []
