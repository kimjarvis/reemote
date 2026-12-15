# Module examples: gem

Scripts under `examples/modules/gem/` — one per fact and one per operation of
the [`gem`](../../modules/gem.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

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
from the helper and undo their own changes — the fact scripts are read-only and
the operation script removes the gems and store it creates.

## Reading the installed gems

The fact on its own: `GemPackages` runs `gem list --local` and parses the
`name (versions)` rows into sorted
[`GemPackageInfo`][reemote.modules.gem.gem.GemPackageInfo] entries — a `name`
plus one installed `version`, one entry per name/version pair because gem keeps
every installed version side by side. The reader is what keeps a multi-version
row (`json (2.6.3, 2.6.1)`), a platform tag (`nokogiri (1.16.5 x86_64-linux)`)
and a default-gem annotation (`stringio (default: 3.0.1)`) that the baseline's
single-numeric-version regex silently drops, keeping the annotation as the
entry's `default` flag; the `*** LOCAL GEMS ***` header and blank lines
contribute nothing. The script gathers the fact across every host with
`gather_fact` — the read-only driver fan-out, no two-phase plan involved — and
prints each host's entry list as JSON. It reads the inventory file named by
`--inventory` (for example `--inventory inventory.json`), validated up front
with `validate_inventory`, assumes RubyGems is already provisioned (run
`provision_gem.py --inventory inventory.json --present True` first), and
materializes **every** inventory host: the gather is unguarded because the fact
command is the same `gem list --local` on all three families, so no
`== Skipped (when guard ...): ... ==` line is printed and no host is left
unconnected. It gathers the default system store and then the same fact with
`user_install=True`, which pins `GEM_HOME`/`GEM_PATH` to the invoking user's
tree the way a `--user-install` command writes (resolved through
`gem env user_gemhome`, or for RubyGems before 3.3 through the `USER
INSTALLATION DIRECTORY` line of plain `gem env`), and prints both lists per
host. The fact's `gem_home`/`gem_path`/`gem_bin` arguments are not passed here;
they are the same arguments `gem.packages` passes when it reads the fact. The
example is read-only and supports no `--check` switch.

::: gem_gem_packages
    options:
      members: []

## Reading the published gem versions

`GemRemoteVersions` runs `gem list --remote --all --exact <name> --norc` and
returns [`GemPackageInfo`][reemote.modules.gem.gem.GemPackageInfo] entries in
RubyGems' newest-first order. Duplicate name/version pairs are removed without
sorting, platform tags are stripped, and an exact-name query cannot be confused
with a similarly named gem. A successful empty repository answer is `[]`; a
failed command raises `CommandError` instead of looking like no published
versions. This is the fact [`gem.packages`][reemote.modules.gem.gem.packages]
reads for every unpinned `latest=True` candidate.

The script gathers `rainbow` across every provisioned host with `gather_fact`
and prints each answer as JSON. It assumes RubyGems is already provisioned,
reads the inventory file named by `--inventory` (validated up front with
`validate_inventory`) and carries no `when` guard. The first gather uses the
default RubyGems source and excludes prereleases; the second passes an explicit
`repository="https://rubygems.org"`, `pre_release=True` and `norc=False`, so
`--source`, `--prerelease` and the omission of `--norc` are all exercised.
Repository and prerelease variants share one catalog in the offline simulation,
while this real-host script queries each host's configured source
independently. `gem_home`, `gem_path` and `gem_bin` can be passed to the fact
when a host needs another store or gem executable. The example is read-only and
supports no `--check` switch.

::: gem_gem_remote_versions
    options:
      members: []

## Resolving the user installation directory

`GemUserInstallDir` resolves the directory a `--user-install` command writes
the invoking user's gems to. The fact runs `gem env user_gemhome` and, on a
RubyGems before 3.3 that does not know that verb, falls back to the `USER
INSTALLATION DIRECTORY` line of plain `gem env`; it returns the resolved path
or `None` and never substitutes `GEM_HOME`. The installed-package fact uses the
same resolution for its user-scope read, and `gem.packages` consults this fact
when `override_platform_install_dir=True` resolves its explicit `--install-dir`.

The script assumes RubyGems is already provisioned, reads the inventory file
named by `--inventory` (validated up front with `validate_inventory`), gathers
`GemUserInstallDir` across every inventory host with `gather_fact` and prints
each host's resolved directory (or `null`) as JSON. The gather carries no family
guard: the same version-tolerant shell runs on all three families. Pass
`gem_bin` to the fact to name a non-default `gem` executable (an rbenv/rvm
shim); the script uses the default. The example is read-only and supports no
`--check` switch.

::: gem_gem_user_install_dir
    options:
      members: []

## Resolving the gem store

`GemHome` resolves the store `gem install` and `gem uninstall` write to. gem's
own default options win over everything else: the `--install-dir` value on the
`"gem" => "..."` line of `gem env`'s GEM CONFIGURATION section is read first,
and `gem env home` — the fallback, and the whole answer where the host
configures no such option — is used only when that line names none. It returns
the resolved directory or `None`. The distinction matters on Enterprise Linux,
where the rubygems package bakes `--install-dir=/usr/local/share/gems` in for
the root identity while `gem env home` there answers the RPM's own
`/usr/share/gems` (issue #132), and the line is baked per identity rather than
per host. The fact therefore takes the request's `sudo`/`su`/`doas` flags and
asks the identity whose gems are being managed, exactly as the crontab reads
do, self-wrapping its compound shell so the escalation covers the substitutions
whole. This fact's consumer is the removal store gate of `gem.packages`.

The script assumes RubyGems is already provisioned, reads the inventory file
named by `--inventory` (validated up front with `validate_inventory`) and
gathers `GemHome` twice: once unprivileged on every host for the invoking
user's store, and once as root — `sudo=True` on the Ubuntu and RedHat hosts and
`doas=True` on the Alpine host, which has no `sudo` — printing both answers per
host as JSON (a host of another family is left unqueried for the elevated read
and prints a plain-text not-queried line instead).
The example is read-only and supports no `--check` switch.

::: gem_gem_home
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

The script assumes RubyGems is already provisioned, reads the inventory file
named by `--inventory` (validated up front with `validate_inventory`), carries
no `when` guard — the same requests run on the Alpine, both RedHat and the
Ubuntu host, each elevated by its own tool — and supports `--check` to run the
dry prepare phase and stop before any mutating command is sent. It exercises
the operation across every scope and control:

* **System store, pinned and unpinned** — installs `rainbow=3.1.1` beside
  unpinned `paint` twice, then removes them twice. The pin rides through to the
  install shell translated into gem's own grammar as `rainbow:3.1.1`, while
  removal renders `--version 3.1.1` for the pin (gem's uninstall has no
  `name:version` token) and the bare-name `-a` for `paint` — both
  non-interactive with `-x` and `-I`. Every system request is elevated, because
  a system-wide install writes into gem's root-owned `GEM_HOME`; the escalator
  comes from the host's static `family`, `sudo` on Ubuntu and RedHat and `doas`
  on the Alpine host, which ships no `sudo` at all. The fact read is
  unprivileged either way.
* **Wildcard convergence** — a `rainbow=3.1.*` request follows the install; the
  prepare phase sees the gem absent and plans an install, while apply
  re-evaluates against the fresh listing after the first request landed 3.1.1
  and reports no change, showing the `fnmatch` presence gate without feeding a
  glob requirement to gem's CLI.
* **`latest=True`** — an unpinned `rainbow` installs the newest exact remote
  version and its repeat is a no-op; then `rainbow=3.1.0` is installed
  deliberately and a further `latest=True` request upgrades it by installing the
  exact newest version. The bare-name removal clears every installed version.
* **Install controls** — `paint=2.3.0` is installed with `repository`,
  `include_dependencies=False`, `force=True`, `norc=False`, `pre_release=True`,
  `include_doc=True`, `env_shebang=True` and `build_flags` set, so every
  non-source installation flag is rendered in the real command; the repeat is a
  no-op.
* **User scope** — `rainbow=3.1.1` is installed into the invoking user's gem
  directory with `user_install=True` (unprivileged, no escalation), repeated as
  a no-op and removed with the same scope. A second pair installs and removes
  `paint=2.3.0` with `override_platform_install_dir=True`, which resolves
  [`GemUserInstallDir`][reemote.modules.gem.gem.GemUserInstallDir], passes it as
  an explicit `--install-dir` and defaults the bindir to `<dir>/bin`. An
  explicit `gem_home`/`gem_path` cannot be combined with `user_install` or the
  override; the operation refuses the ambiguous combination with a `ValueError`.
* **Relocated store** — `rainbow=3.1.1` is installed into
  `/tmp/reemote-gem-example-store` with `gem_home`, `gem_path` and an explicit
  `bindir` under that tree, repeated as a no-op and then removed again. The
  removal names only `gem_home`: RubyGems 3.2 on CentOS Stream 9 builds a
  `Gem::RDoc` unconditionally in `gem uninstall`, so a `GEM_PATH` pinned solely
  to the relocated store hides the distro's `rdoc` gem and aborts the uninstall
  with `uninitialized constant Gem::RDoc`; leaving the default lookup path keeps
  the same relocated `GEM_HOME` target.

`gem_source` is not exercised live: it requires a local `.gem` artifact and is
deliberately stateless, so every present request reports a change. The pytest
suite covers it, as it does the removal store gate that skips `default:` gems
and gems outside the writable home. A cleanup deploy in a `finally` removes any
residual system or user copies of `rainbow` and `paint` and deletes the
relocated store directory, so even a failed run leaves the shared hosts clean; a
cleanup failure never masks the deploy's own error, but exits non-zero when the
deploy succeeded. `--check` stops after the dry plan and never runs that cleanup
or creates the store.

::: gem_packages
    options:
      members: []
