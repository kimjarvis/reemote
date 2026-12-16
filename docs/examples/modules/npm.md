
Scripts under `examples/modules/npm/` — one per fact and one per operation of the
[`npm`](../../modules/npm.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_npm.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not a per-fact demonstration. It
is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) provisions Node.js
and npm, and `--present False` (also `-p=False`) uninstalls them and returns the
hosts to their previous state. The scripts below assume npm is already present
on their hosts and do not provision it themselves; they only import utility
functions such as `inventory_parser()` from the helper and undo their own
changes. The helper is responsible only for installing and uninstalling
supporting software, not for undoing the example scripts' artifacts.

When provisioning, `SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")` keeps the helper
to the two families the examples run on: no Alpine host is ever contacted. On
Ubuntu the module's runtime and client are separate debs for Ubuntu's own build
(Ubuntu's `nodejs` deb ships the runtime only, while the NodeSource `nodejs` deb
owns `/usr/bin/npm` and conflicts with Ubuntu's `npm` deb), so the helper
installs the `nodejs` deb with `apt.packages`, probes `command -v npm`
unprivileged, and follows up with the separate `npm` deb only on hosts whose
build lacks the client — all `sudo`-elevated and idempotent on the
installed-packages fact. On the RedHat hosts it installs the AppStream
`nodejs`/`npm` RPM pair in one `dnf.packages` request (`sudo`-elevated and
idempotent), because there the client is its own RPM. Neither family needs a
repository configured, because the examples need *an* npm and each host's
existing sources resolve one. The module deliberately drops the baseline's
`requires_command` gating, so a bare `npm` fact read on a host without npm exits
127 and raises `CommandNotFoundError` instead of answering an empty fact.

When deprovisioning (`--present False`), the helper needs no mirror of the
Ubuntu probe: it removes the union `nodejs` and `npm` on Ubuntu with
`apt.packages(present=False, purge=True)` and the `nodejs`/`npm` RPM pair on the
RedHat hosts with `dnf.packages(present=False)`, `sudo`-elevated and fact-gated
so a name the host never had is a no-op.

## Reading the installed global packages

The fact on its own: `NpmPackages` runs `npm ls -g --depth=0 --json` and walks
the top-level `dependencies` map of the answer into sorted
[`NpmPackageInfo`][reemote.modules.npm.npm.NpmPackageInfo] entries — a `name`
plus the `version` npm reports. Depth 0 is the contract, because that is the
tree `npm install`/`npm uninstall` mutate; the JSON reader is what keeps a
scoped name (`@scope/name`), a prerelease (`1.1.0-beta.4`) and a dist-tag
(`latest`) that the baseline's box-drawing tree regex cannot express, and the
leading `npm warn` line a live npm prints ahead of the document is discarded.
The script reads the inventory file named by `--inventory` (for example
`--inventory inventory.json`, validated up front with `validate_inventory`),
assumes npm is already provisioned (run `provision_npm.py --inventory
inventory.json --present True` first) and gathers the fact with `gather_fact` —
the read-only driver fan-out, no two-phase plan involved — printing each host's
entry list as JSON.

The script gathers the fact four times to exercise every scope and command
option: the default global tree (no scope arguments, so each host reports its
own default — `/usr/lib/node_modules` on Ubuntu, whose deb sets the prefix to
`/usr`, and `/usr/local/lib/node_modules` on Enterprise Linux); an absent
project directory (`directory=/tmp/reemote-npm-example-absent-project`, whose
`! test -d` guard answers `[]`); an absent relocated prefix
(`prefix=/tmp/reemote-npm-example-absent-prefix`); and an explicit
`executable="npm"` plus `registry="https://registry.npmjs.org"` pair. A freshly
provisioned host has no global packages, so the default tree answers `[]` until
something is installed globally (`npm_packages.py` installs its own temporary
global packages and removes them again during its run). The
gather is guarded to the `"Ubuntu"` and `"RedHat"` families by filtering the
host list — `gather_fact` has no `when` parameter of its own — so the Alpine
demo hosts are named in a `== Skipped (when guard is_ubuntu_or_redhat): ... ==`
line and never connected. The example is read-only and has no undo pass.

::: npm_npm_packages
    options:
      members: []

## Reading pending npm updates

`NpmOutdated` runs `npm outdated --json` (or `npm outdated -g --json`) and
reports each installed package that has an update as a
[`NpmOutdatedInfo`][reemote.modules.npm.npm.NpmOutdatedInfo] entry. `current` is
the installed version, `wanted` is the newest version allowed by the manifest's
range, and `latest` is the newest published version. This is the fact
`npm.packages(latest=True)` reads before scheduling `npm update`; only an entry
whose `wanted` differs from `current` is updated, so a converged package produces
no command and no change. The script uses the same guarded `gather_fact`
fan-out and `--inventory` handling as the installed-package listing, assumes npm
is already provisioned, and gathers the fact four times for the same read-only
scope and option coverage: the default global tree, an absent project directory,
an absent relocated prefix, and an explicit `executable`/`registry` pair. It
prints each host's pending entries as JSON and needs no undo pass.

::: npm_outdated
    options:
      members: []

## Installing, upgrading and removing npm packages in every scope

The package operation: `npm.packages` installs (or with `present=False`
removes) Node.js packages by bare name or `<pkg>=<version>` pin, reading the
[`NpmPackages`][reemote.modules.npm.npm.NpmPackages] fact — a pinned request is
present when an installed version satisfies it, verbatim for a literal pin or by
`fnmatch` for a wildcard pin like `minimist=1.2.*` (issue #81), and an unpinned
one when the name is installed at any version, so re-running is a no-op. With
`latest=True`, only installed, unpinned names whose `wanted` version differs from
`current` in [`NpmOutdated`][reemote.modules.npm.npm.NpmOutdated] are updated.
The script assumes npm is already provisioned (run `provision_npm.py
--inventory inventory.json --present True` first) and exercises the operation's
scopes and options:

- **Global install, remove and convergence** — installs one pinned package
  (`minimist=1.2.8`) beside one unpinned one (`ms`), repeats the request as a
  guaranteed no-op, then removes both and repeats the removal no-op. The pin
  rides through to the install shell as `minimist@1.2.8`, while removal keeps
  the pin as the gate alone and hands npm the bare names — `npm uninstall`
  ignores a versioned argument, answering `up to date` and leaving the package
  installed. Every global request carries `sudo=True`, because a global install
  writes into npm's root-owned prefix; the fact read is unprivileged.
- **Upgrade with `latest=True`** — installs the older `minimist=1.2.0`, then
  requests the unpinned `minimist` with `latest=True` and `ignore_scripts=True`
  and repeats it. Prepare sees minimist absent and plans an install, while apply
  sees the installed package and builds `NpmUpdateCommand` when the fresh
  `NpmOutdated` read reports a newer `wanted` version; the repeat no-ops once
  converged, then removal cleans it up.
- **Manifest and lockfile** — stages `/tmp/reemote-npm-example-project/package.json`
  (declaring `left-pad` and `ms`) with `files.install` during a bootstrap deploy,
  applies it through the stateless `package_json=` direction
  (`NpmPackageJsonCommand` with `ignore_scripts=True`, which writes the lockfile
  and `node_modules`), and rebuilds the project from that lockfile with
  `ci=True, global_=False, directory=...` and `ignore_scripts=True`
  (`NpmCiCommand`).
- **Project scope** — installs `is-number=7.0.0` inside the unprivileged
  `/tmp/reemote-npm-example-project` tree with `global_=False`,
  `directory=...`, `production=True` and `ignore_scripts=True`, repeats the
  no-op, removes it with `present=False` and repeats the removal no-op.
- **Relocated prefix** — creates `/tmp/reemote-npm-example-prefix` with
  `files.directory`, installs `left-pad=1.3.0` into it with `prefix=`,
  `unsafe_perm=True`, `executable="npm"` and
  `registry="https://registry.npmjs.org"` (unprivileged), repeats the no-op,
  removes it with the same scope and options, and repeats the removal no-op.
  This exercises `NPM_CONFIG_PREFIX`, `NPM_CONFIG_UNSAFE_PERM`, `executable` and
  `--registry` on both the fact reads and the commands.

The bootstrap deploy creates the project and prefix directories and stages the
manifest before the main run; a cleanup deploy in a `finally` removes any
leftover global `minimist`/`ms` packages and both directories again, so the
example is self-restoring even when the main deploy fails partway and the
shared host is left as found. `--check` is read-only: it probes the setup with
a dry `bootstrap` plan, reports the hosts where the setup is absent instead of
creating it, and otherwise prints the main dry plan and stops — it never
bootstraps, applies or cleans. Every request carries `when=is_ubuntu_or_redhat`,
so on the Alpine hosts the driver skips each request without materializing it
and plan and log render `[skipped: when guard is_ubuntu_or_redhat]`.

::: npm_packages
    options:
      members: []
