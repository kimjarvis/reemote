# gem examples

Scripts under `examples/modules/gem/` demonstrate the `gem` module behaviours
the live fixtures under `tests/fixtures/live/gem/` do not cover. The facts
`GemHome` (plain and elevated), `GemPackages` (plain, store-scoped and
`user_install=True`) and `GemUserInstallDir` (default and explicit `gem_bin`)
are fully exercised live and have no example scripts; `GemRemoteVersions` keeps
only the `norc=False` query and `gem.packages` only the request forms its live
scenarios do not assert. See the [Examples overview](../../examples.md) for the
shared "connects for real" warning and the error-reporting contract every
script follows.

The provisioning helper (`provision_gem.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not a per-fact demonstration: no
demo family ships a usable `gem` until it is installed, and the module
deliberately drops the baseline's `requires_command` gating, so a bare `gem`
fact read on such a host fails with `CommandNotFoundError` instead of answering
an empty fact. It is run separately from the examples with a required inventory
file (`--inventory`, `-i`, help "inventory file", no default) and a boolean
desired state (`--present`, `-p`): `--present True` (also `-p=True`) installs
the family's own RubyGems package — `ruby-rubygems` through `apt.packages` on
Ubuntu, `rubygems` through `dnf.packages` on RedHat, and `ruby` through
`apk.packages` on Alpine (Alpine folds RubyGems into the interpreter package) —
each with that family's escalator, `sudo` on the first two and passwordless
`doas` on Alpine, which has no `sudo`; `--present False` (also `-p=False`)
purges, removes or deletes that same package and returns the hosts to their
previous state. Each direction is grouped by `family` and fact-gated on the
package manager's installed-packages fact, so a host that already has the
package (or never had it on teardown) plans no change. The examples below
assume RubyGems is already present on their hosts and do not provision it
themselves; they only import utility functions such as `inventory_parser()`
from the helper and undo their own changes — the fact script is read-only and
the operation script removes the gems and store it creates.

## Reading the published gem versions

`GemRemoteVersions` runs `gem list --remote --all --exact <name> --norc` and
returns [`GemPackageInfo`][reemote.modules.gem.gem.GemPackageInfo] entries in
RubyGems' newest-first order. Duplicate name/version pairs are removed without
sorting, platform tags are stripped, and an exact-name query cannot be confused
with a similarly named gem. A successful empty repository answer is `[]`; a
failed command raises `CommandError` instead of looking like no published
versions. This is the fact [`gem.packages`][reemote.modules.gem.gem.packages]
reads for every unpinned `latest=True` candidate.

The live fixtures under `tests/fixtures/live/gem/GemRemoteVersions/` cover the
default query, the `pre_release=True` and explicit-`repository` queries, the
empty answer for an unknown name and a store-scoped query, all with the default
`norc=True`. The example therefore keeps only the query form the live scenarios
do not cover: `gather_fact` for `rainbow` across every provisioned host with
`repository="https://rubygems.org"`, `pre_release=True` and `norc=False`, so
`--source` and `--prerelease` are rendered and `--norc` is omitted to honour
the host's `.gemrc`. It prints each host's answer as JSON, assumes RubyGems is
already provisioned, reads the inventory file named by `--inventory`
(validated up front with `validate_inventory`), carries no `when` guard, and is
read-only with no `--check` switch. Repository and prerelease variants share
one catalog in the offline simulation, while this real-host script queries each
host's configured source independently. `gem_home`, `gem_path` and `gem_bin`
can be passed to the fact when a host needs another store or gem executable.

::: gem_gem_remote_versions
    options:
      members: []

## Installing and removing gems

The package operation: `gem.packages` installs (or with `present=False` removes)
RubyGems packages by bare name or `<pkg>=<version>` pin, reading the
[`GemPackages`][reemote.modules.gem.gem.GemPackages] fact (`gem list --local`) —
a pinned request is present when one of its installed versions satisfies it —
verbatim for a literal pin, or by `fnmatch` for a wildcard pin like
`rainbow=3.1.*` (issue #81) — and an unpinned one when the name is installed at
any version, so re-running is a no-op. With `latest=True`, an unpinned request
instead reads [`GemRemoteVersions`][reemote.modules.gem.gem.GemRemoteVersions]
and targets the newest exact remote version: missing gems install it directly,
outdated gems follow in a separate exact-pinned install batch, and an
already-newest gem reports no change even when older versions remain installed.
Pinned and wildcard-pinned requests stay out of the upgrade set, and an empty
remote answer raises `OperationError` naming the gem.

The live fixtures under `tests/fixtures/live/gem/packages/` cover the ordinary
forms: single pinned and bare-string installs, multi-version and multi-package
requests, repeated requests (idempotence), `latest=True` (missing install,
upgrade, already-newest no-op, version-pin skip and option forwarding), the
`gem_source` local artifact install, the no-op and store-gate branches, the
isolated store options and every scoped removal shape. The script assumes
RubyGems is already provisioned, reads the inventory file named by
`--inventory` (validated up front with `validate_inventory`), carries no
`when` guard — the same requests run on the Alpine, both RedHat and the Ubuntu
host, each elevated by its own tool — and supports `--check` to run the dry
prepare phase and stop before any mutating command is sent. It exercises only
the remaining forms:

* **System store with the family escalator** — the live scenarios isolate every
  write into a `${RUN_DIR}` store, so the example keeps the elevated
  system-store cycle: it installs the mixed pinned/unpinned tuple
  `rainbow=3.1.1` and `paint`, converges through a wildcard pin, and removes
  both. The pin rides through to the install shell translated into gem's own
  grammar as `rainbow:3.1.1`, while removal renders `--version 3.1.1` for the
  pin (gem's uninstall has no `name:version` token) and the bare-name `-a` for
  `paint` — both non-interactive with `-x` and `-I`. Every system request is
  elevated, because a system-wide install writes into gem's root-owned
  `GEM_HOME`; the escalator comes from the host's static `family`, `sudo` on
  Ubuntu and RedHat and `doas` on the Alpine host, which ships no `sudo` at
  all. The fact read is unprivileged either way.
* **Wildcard convergence** — a `rainbow=3.1.*` request follows the install; the
  prepare phase sees the gem absent and plans an install, while apply
  re-evaluates against the fresh listing after the first request landed 3.1.1
  and reports no change, showing the `fnmatch` presence gate without feeding a
  glob requirement to gem's CLI.
* **Install controls** — `paint=2.3.0` is installed with `repository`,
  `include_dependencies=False`, `force=True`, `norc=False`, `pre_release=True`,
  `include_doc=True`, `env_shebang=True` and `build_flags` set, so every
  non-source installation flag is rendered in the real command; `include_doc`
  (`--document`) and `build_flags` have no live scenario.
* **User scope** — `rainbow=3.1.1` is installed into the invoking user's gem
  directory with `user_install=True` (unprivileged, no escalation) and removed
  with the same scope. A second pair installs and removes `paint=2.3.0` with
  `override_platform_install_dir=True`, which resolves
  [`GemUserInstallDir`][reemote.modules.gem.gem.GemUserInstallDir], passes it as
  an explicit `--install-dir` and defaults the bindir to `<dir>/bin`. An
  explicit `gem_home`/`gem_path` cannot be combined with `user_install` or the
  override; the operation refuses the ambiguous combination with a `ValueError`.
* **Relocated store** — `rainbow=3.1.1` is installed into
  `/tmp/reemote-gem-example-store` with `gem_home`, `gem_path` and an explicit
  `bindir` under that tree, then removed again. The removal names only
  `gem_home`: RubyGems 3.2 on CentOS Stream 9 builds a `Gem::RDoc`
  unconditionally in `gem uninstall`, so a `GEM_PATH` pinned solely to the
  relocated store hides the distro's `rdoc` gem and aborts the uninstall with
  `uninitialized constant Gem::RDoc`; leaving the default lookup path keeps the
  same relocated `GEM_HOME` target.

A cleanup deploy in a `finally` removes any residual system or user copies of
`rainbow` and `paint` and deletes the relocated store directory, so even a
failed run leaves the shared hosts clean; a cleanup failure never masks the
deploy's own error, but exits non-zero when the deploy succeeded. `--check`
stops after the dry plan and never runs that cleanup or creates the store.

::: gem_packages
    options:
      members: []
