# npm module

The `npm` module manages npm packages — reading installed top-level packages and
pending updates globally or in one project, and reconciling installs, updates and
removals with version pins. It does not install the Node.js runtime or npm
themselves; compose a package manager (or tooling such as a version manager) for
the runtime.

::: reemote.modules.npm.npm
    options:
      show_root_heading: false
      members:
        - NpmOutdated
        - NpmOutdatedInfo
        - NpmPackageInfo
        - NpmPackages
        - packages




<!---

`reemote.modules.npm.npm` holds the npm facts and the `npm.packages`
operation. `NpmPackages` reports the installed npm packages as
`NpmPackageInfo` entries — the package name exactly as npm spells it, scoped
names included, plus the `version` npm reports — parsed from the JSON
dependency tree of `npm ls -g --depth=0 --json`, or of
`! test -d <directory> || (cd <directory> && npm ls --depth=0 --json)` when a
project `directory` is named. It mirrors the baseline's `npm.NpmPackages`
fact but replaces its reader: the baseline scrapes the box-drawing tree
`npm list -g --depth=0` prints with
`^[└├]\─\─\s([a-zA-Z0-9\-]+)@([0-9\.]+)$`, a regex that cannot express a
scoped name (no `@` or `/` in its character class), a version outside its
`[0-9.]+` class (a prerelease such as `1.1.0-beta.4`, or the `latest` dist-tag
a global install can record), or a locale-dependent tree character. reemote
asks npm for `--json` and walks the top-level `dependencies` map instead —
the same probe the issue's own workaround used — so the parse keeps every
version shape npm prints, discards any warning line printed ahead of the
document, ignores an entry flagged `missing` (a declared dependency that is
not installed, which npm reports with only `required`) or without a string
version, and reads unparsable output as the empty list the baseline's
`default = dict` projects. Only depth 0 is reported because that is the tree
`npm install`/`npm uninstall` mutate: a transitive dependency is npm's own
business and must never make a request look already satisfied.

Two deliberate deviations beyond the parser. The baseline's `directory`
variant still ran `npm list -g` *inside* the directory, so the fact reported
the global tree while the local install mutated the project tree — the two
never described the same store; reemote drops that stray `-g`, the rule the
pip fact already follows. And the baseline's `requires_command` silently
answers an empty dict on a host without npm: reemote runs the command bare, so
a missing npm exits 127 and surfaces as `CommandNotFoundError` — an
environment without npm is an error the deployer hears about rather than a
mysteriously empty fact. The `! test -d ... ||` guard is kept, so a project
directory that does not exist yet answers `[]` instead of a non-zero exit,
which is the "nothing installed here yet" answer the operation needs in order
to install into it. npm also exits 1 when a tree has unmet dependencies;
`Host.run_shell` is called with `check=False`, so that status is ignored and
the valid JSON on stdout is still parsed. The answer is the sorted, unique
entry list every package-list fact here uses (the `ApkInstalledPackages`
precedent) rather than the baseline's dict, and — unlike pip's PEP 503
folding — npm names are compared verbatim, because they are case-sensitive on
the registry.

`NpmOutdated` reports pending updates from `npm outdated --json` (or
`npm outdated -g --json`), returning sorted `NpmOutdatedInfo` entries with
`name`, `current`, `wanted` and `latest`. npm exits nonzero when updates exist;
as with `npm ls`, the valid JSON on stdout is parsed despite that status. The
reader tolerates warning lines around the document and ignores incomplete or
malformed entries.

`npm.packages` is the operation counterpart of the baseline's `npm.packages`,
extended to the surface the Ansible `npm` module needs. It installs, upgrades
or removes packages given as bare names or `<pkg>=<version>` pins, globally or
inside one project directory, and can apply a `package.json` manifest. Its
idempotence reads `NpmPackages` once, so a pinned package is present when an
installed version satisfies the pin — verbatim for a literal pin (the
`ensure_packages` rule `apt.packages` and `pip.packages` follow), or by `fnmatch`
for a wildcard pin like `react=18.2.*` (issue #81, mirroring the `apt.packages`
fix for #41, the `dnf.packages` one for #80 and the `pip.packages`/`apk.packages`
ones for #81) — and an unpinned one when the name is installed at any version.
Only the shell-glob characters `*`, `?` and `[` mark a wildcard; npm's own semver
ranges (`^1.2.0`, `~1.2`, `>=17`) are still not interpreted — reemote carries no
semver dependency — and such a token degrades to whatever the `=` parser reads
out of it. As with the other language managers no token translation is needed:
the `<pkg>@18.2.*` query rides shell-quoted and npm resolves the glob itself.
`latest=True` reads `NpmOutdated` and updates only installed, unpinned packages
whose `wanted` version differs from `current`. A newer `latest` outside the
manifest's range is not an available update. An already-current package is a
no-op, and the reason names the current-to-wanted version jumps; a pinned request
is never an upgrade candidate. Removal keeps the
baseline's version-aware gate — a pinned request is uninstalled when an
installed version satisfies it, verbatim for a literal pin or by `fnmatch` for a
wildcard one (issue #81, the same comparison the presence gate makes), so
`packages=("git=1.1",)` against git 1.0 is a no-op — but the token npm is given
is the bare *name*, and one per package: npm's `uninstall` ignores a
`<pkg>@<version>` argument (it answers `up to date` and leaves the package
installed, verified live on npm 8.19.4 and 10.8.2), so the pin decides the
request and never reaches the command, and a name spelled twice contributes one
token because npm drops the whole package either way.

The pin spelling is reemote's one user-facing format, `<pkg>=<version>`, shared
with apt/dnf/apk and translated for the install and update shells by
`_npm_package_spec` into npm's own `<pkg>@<version>` (the `dnf` `pkg-version`
translation precedent); the baseline's `@` input spelling is therefore not
accepted, and a scoped `@scope/name=1.2.3` request correctly becomes
`@scope/name@1.2.3` because the split is at the *last* `=`. The removal
direction splits the same pin with `_split_version` and keeps only the name.

Scope is one mutually-exclusive choice between `global_` and `directory`,
validated up front with `ValueError` because both are static request arguments
that cannot make the two phases disagree: a global install goes into npm's
prefix, not a project directory, and `global_=False` names the directory whose
manifest is managed. That flag is spelled with a trailing underscore because
`global` is a Python keyword. `prefix` and `unsafe_perm` render as the
`NPM_CONFIG_PREFIX` and `NPM_CONFIG_UNSAFE_PERM` command-environment
assignments Ansible's task sets — the two variables npm itself reads — sitting
directly before `npm` (after the `cd` in the project form, since an assignment
only covers the command it precedes), and the prefix also relocates the tree
the fact reads: so a package installed under the default prefix is never
mistaken for one installed under a relocated one. Ansible's third variable,
`NODE_PATH`, is deliberately out of scope: it steers Node's *runtime* module
resolution, not what `npm install` records as installed, so it changes neither
the fact's answer nor any command's effect; npm's `--userconfig` and `--cache`
knobs are dropped for the same reason. `executable` selects an alternative npm
binary (for example one installed by nvm), and `registry` passes `--registry`
to both fact reads and mutations. `ignore_scripts` adds `--ignore-scripts` and
`production` adds `--production` to install, update, manifest and ci commands.

`package_json` is the companion direction, Ansible's `npm: path=` form: npm
reads the manifest itself, so the command names no packages and no fact gates
it — it is stateless, yielded on every run and *before* any package command,
mirroring pip's `requirements` position. Resolving a manifest's semver ranges
is npm's own solver, which reemote does not reimplement, so convergence is
expressed by the scoped request that follows it in the deploy rather than by
the manifest command itself. Asking to *remove* a manifest raises
`ValueError`, because npm installs a `package.json` and has no
uninstall-from-manifest form — the combination is refused rather than silently
dropped.

`ci=True` rebuilds a project from `package-lock.json` with `npm ci`. It requires
`global_=False` and `directory`, and cannot be combined with `packages`,
`package_json`, `latest` or `present=False`. It always reports a change because
npm ci replaces `node_modules`; `executable`, `registry`, `ignore_scripts` and
`production` apply to it just as they do to install and update.

The five commands render through the `NpmInstallCommand`/
`NpmUpdateCommand`/`NpmRemoveCommand`/`NpmPackageJsonCommand`/
`NpmCiCommand` descriptors in
the baseline's own verb order (`npm install -g <packages>`, `npm update -g`,
`npm uninstall -g`, and the `cd <directory> && npm <verb> <packages>` project
form), with the directory, the prefix and every package token
`shlex`-quoted — the baseline's own quoting fixture, a directory of
`/app dir; rm -rf /`, renders as `cd '/app dir; rm -rf /' && npm install
react` and never runs the injected command. Installing into a root-owned global
prefix writes system state, so those requests are flagged `sudo=True` (a
project directory owned by the login user is not); the fact read is always
unprivileged. The baseline options map -- `packages`, `present`, `latest`
and `directory` -- with `latest` now gated by `NpmOutdated`, and the baseline's
implicit "no directory means global" default becomes the explicit
`global_=True` the issue asks for; `prefix`, `unsafe_perm`, `package_json`,
`executable`, `registry`, `ignore_scripts`, `production` and `ci` complete the
Ansible-module surface.

--->
