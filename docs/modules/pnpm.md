# pnpm module

The `pnpm` module manages pnpm packages — reading installed top-level packages,
lockfile-versus-`node_modules` drift, pending registry updates and the client
version, globally or in a project, and reconciling package adds/updates/removals
and project installs. It does not install the Node.js runtime or pnpm itself;
compose a package manager (or tooling such as a version manager) for the runtime.

::: reemote.modules.pnpm.pnpm
    options:
      show_root_heading: false
      members:
        - PnpmPackageInfo
        - PnpmPackages
        - PnpmOutdatedInfo
        - PnpmOutdated
        - PnpmModulesUpToDate
        - PnpmVersion

## Operations

::: reemote.modules.pnpm.pnpm
    options:
      show_root_heading: false
      members:
        - packages
        - install
        - update
        - run


<!---

`reemote.modules.pnpm.pnpm` holds the pnpm facts and operations.
`PnpmPackages` reports the
installed packages as sorted, de-duplicated `PnpmPackageInfo` entries — a package
`name` and the `version` pnpm prints. It mirrors pyinfra's `pnpm.PnpmPackages`
commands: `pnpm --global list --depth=0 --json` for the global tree, or
`! test -d <directory> || (cd <directory> && pnpm list --depth=0 --json)` for one
project. The subshell guard makes a missing project directory answer an empty
list rather than fail. Running inside the directory, rather than using pnpm's
`--dir`, lets corepack resolve the project's `packageManager` pin.

The parser reads pnpm's JSON project array and keeps the three declared dependency
groups: `dependencies`, `devDependencies` and `optionalDependencies`. The fourth
group, `unsavedDependencies`, is deliberately excluded: those packages are in
`node_modules` but absent from the manifest, while `pnpm add`/`pnpm remove`
operate on declared dependencies. Duplicate name/version pairs collapse, several
versions of one name remain separate entries, and the answer is sorted by name
and version. Linked local packages keep pnpm's `link:<path>` value. Warning lines
around the JSON and malformed project/dependency records are ignored.

Two deliberate deviations from pyinfra. Its `dict[str, set[str]]` answer becomes
the deterministic, JSON-printable `PnpmPackageInfo` list every reemote package
fact uses. And its `requires_command` gate is dropped: a missing pnpm exits 127
and raises `CommandNotFoundError` instead of looking like an empty installation.
Both `PnpmPackages` and `PnpmModulesUpToDate` accept `sudo`, `su` and `doas`
flags. The package and install operations forward their request's privilege
flags, so an elevated write is gated by a read of the same identity's package
tree. This matters for root-owned projects and for the different global trees
of the login user and root. Elevated compound probes run through `sh -c` so
the escalation tool covers the whole command, and credential failures raise
`PrivilegeError` rather than looking like an empty or stale installation.

`PnpmModulesUpToDate` compares `<directory>/pnpm-lock.yaml` with
`<directory>/node_modules/.pnpm/lock.yaml`, the copy pnpm records when it installs
the project. Byte equality answers true; a missing file, missing project or any
difference answers false. The compound command always prints `up_to_date` or
`not_up_to_date`, needs only POSIX `cmp`, and never invokes pnpm. A true answer
means the installed packages came from the current lockfile; it does not prove
that `package.json` agrees with that lockfile.

`PnpmVersion` runs `pnpm --version`, joins the output lines and strips surrounding
whitespace, preserving pyinfra's empty-string answer for no output. Its
`requires_command` gate is dropped for the same reason as `PnpmPackages`: a host
without pnpm is an environment error, not an empty version string.

`PnpmOutdated` runs `pnpm outdated --format json` inside one project and returns
sorted `PnpmOutdatedInfo` entries. Each entry reports `current`, `wanted` (the
newest version satisfying the manifest range), `latest` (the newest version under
the latest dist-tag), the manifest `dependency_type`, and `is_deprecated`. pnpm
exits 1 when outdated packages exist, so the command normalizes only that status
to success; unexpected failures, including exit 127 for a missing pnpm, still
surface. Reporter warnings around the JSON and malformed rows are ignored.
Deprecation-only rows are retained even when `current == latest`. The fact accepts
`sudo`, `su` and `doas`, and elevated compound reads run through `sh -c`, matching
the identity and transport rules of the other pnpm facts.

`pnpm.packages` installs, removes or updates bare package names and
`<pkg>=<version>` pins globally or in one project. The pin is reemote's shared
spelling and is translated to pnpm's native `<pkg>@<version>` command token;
pyinfra's `@` spelling is not the documented pin syntax and is not used for
idempotence comparisons. `=latest` becomes an
unpinned name. Only exact versions are compared, so ranges such as `=^18.2.0`
and dist-tags such as `=next` reapply on every run. A missing pinned version is
installed, while an installed unpinned name is already present. Removal is
version-aware: a pin must match an installed version, but pnpm receives only the
bare name because its `remove` command rejects a versioned token. `dev=True`
requires a project directory and adds `--save-dev`; pnpm has no global dev
dependencies.

`latest=True` upgrades installed, versionless requests with
`pnpm update --latest`. The package fact has no registry metadata, so this path
reports a change on every run and pinned packages are never upgrade candidates.
A missing versionless package is installed rather than updated. Package commands
run as `pnpm --global ...` or `sh -c 'cd <directory> && pnpm ...'`, preserving
pyinfra's command order and ensuring corepack sees the project's
`packageManager` pin. The project shell wrapper is a deliberate rendering
deviation: sudo/doas execute their argument directly, so wrapping keeps both
the directory change and pnpm inside the elevated shell. Global writes stay
unprivileged — pnpm refuses an elevated `--global` install
(`ERR_PNPM_SUDO_NOT_SUPPORTED`) because its global tree lives in the invoking
user's home directory — while project writes follow directory ownership.

`pnpm.install` reads `PnpmModulesUpToDate` and yields
`sh -c 'cd <directory> && pnpm install'` only when the installed and current
lockfiles differ. `frozen_lockfile=True` adds `--frozen-lockfile`, false adds
`--no-frozen-lockfile`, and None leaves pnpm's CI-dependent default unchanged.
`ignore_scripts` and `package_import_method` map to their corresponding pnpm
flags. As in pyinfra, a `package.json` edit not yet reflected in
`pnpm-lock.yaml` is missed; deploy both files together.

`pnpm.run` is stateless and always yields
`sh -c 'cd <directory> && pnpm run <script>'`.
String or sequence `args` follow the script name, while `if_present=True` places
`--if-present` before it so pnpm consumes that flag. Use a source-delivery
predicate when the script should run only after application code changes.

`pnpm.update` reads `PnpmOutdated` and yields
`sh -c 'cd <directory> && pnpm update --latest'` only when at least one entry has
`current != latest`. Empty and deprecation-only results are no-ops. The update is
project-wide, can cross major versions, and rewrites both the manifest ranges and
lockfile; use it on a reviewed or disposable project. Privilege flags are forwarded
to the fact, so elevated updates are gated by the elevated identity's registry
view. A second apply step reads fresh fact state and converges to no change.

-->
