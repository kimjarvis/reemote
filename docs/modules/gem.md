# gem module

The `gem` module manages RubyGems packages — reading installed gems and their
remote versions, and reconciling installs, upgrades and removals system-wide or
into the invoking user's gem directory. It does not install the Ruby interpreter
or RubyGems themselves; compose package-manager operations for the runtime.

::: reemote.modules.gem.gem
    options:
      show_root_heading: false
      members:
        - GemHome
        - GemPackageInfo
        - GemPackages
        - GemRemoteVersions
        - GemUserInstallDir
        - packages


<!---

`reemote.modules.gem.gem` holds four facts and the `gem.packages` operation.
`GemPackages` reports the installed RubyGems packages as `GemPackageInfo`
entries: the gem name exactly as `gem list` spells it plus one installed
`version`. It parses the `name (versions)` rows of `gem list --local`, keeping
one entry per name/version pair because gem keeps installed versions side by
side. Multi-version rows and platform tags are retained, and a `default:`
annotation survives as the entry's `default` flag — provenance the removal
store gate below reads (issue #120). Names are compared verbatim because
RubyGems names are case-sensitive. The result is sorted and de-duplicated; a
pair printed both annotated and plainly (reinstalled over) loses the flag.
A missing `gem` executable is an error, not an empty installed-package list.

`GemRemoteVersions` answers the other half of an upgrade decision: the published
versions of one exact gem name. It runs
`gem list --remote --all --exact <name>`, optionally with `--source <repository>`
and `--prerelease`, and returns `GemPackageInfo` entries in RubyGems'
newest-first order. It de-duplicates `(name, version)` pairs without sorting,
because RubyGems already orders the answer. A successful query with no versions
returns `[]`; transport and command failures raise `CommandError` rather than
looking like an empty repository. `repository`, `pre_release`, `norc`,
`gem_home`, `gem_path` and `gem_bin` have the same meaning as on the operation.
The simulated host's remote catalog is shared by repository and prerelease
variants and preserves seeded newest-first order.

`GemUserInstallDir` resolves the invoking user's gem directory. It asks
`gem env user_gemhome` first and, for RubyGems versions before 3.3 that do not
know that verb, falls back to the `USER INSTALLATION DIRECTORY` line of plain
`gem env`. It returns the resolved path or `None`, and never substitutes
`GEM_HOME`. The installed-package fact uses the same resolution for its
user-scope read. The operation uses this fact only for Fedora's explicit
installation-directory override below.

`GemHome` resolves the store `gem install` and `gem uninstall` write to. gem's
own default options win over everything else, so the `--install-dir` value on
the `"gem" => "..."` line of `gem env`'s GEM CONFIGURATION section is read
first, and `gem env home` -- the fallback, and the whole answer where the host
configures no such option -- is used only when that line names none. It returns
the resolved directory or `None`.

The distinction matters on Enterprise Linux, where the rubygems package bakes
`--install-dir=/usr/local/share/gems` in for the root identity while `gem env
home` there answers the RPM's own `/usr/share/gems` (issue #132). The line is
baked per identity rather than per host -- root gets `--install-dir=`, an
unprivileged user `--user-install`, with no `gemrc` involved and `--norc` not
silencing it -- so the fact takes the request's `sudo`/`su`/`doas` flags and
asks the identity whose gems are being managed, exactly as the crontab reads do
(issue #86). An elevated read self-wraps its compound in `sh -c` so the
escalation covers the substitutions whole.

`gem.packages` installs, upgrades or removes gems given as bare names or
`<pkg>=<version>` pins. Reemote's `=` pin is translated to gem's
`<pkg>:<version>` install token; removal instead uses `gem uninstall --version`,
because gem has no `name:version` uninstall token. A literal pin is present when
that exact version is installed. A wildcard pin such as `rake=13.*` uses
case-sensitive `fnmatch` against every installed version, and gem resolves the
quoted requirement itself. A pinned request is never a `latest` upgrade
candidate.

## Newest-exact `latest` behavior

For every unpinned request with `latest=True`, the operation reads
`GemRemoteVersions`, including when the gem is missing. The first remote entry
is the upgrade target:

- A missing gem installs directly at that exact version.
- An installed gem without that exact version joins the upgrade batch.
- A host that already has the newest version reports no change, even when older
  versions are also installed.
- An empty remote answer raises `OperationError` naming the gem; the operation
  does not blindly reinstall or claim convergence.

Missing installs are yielded first, followed by outdated upgrades, each in
request order. Both use `GemInstallCommand` with exact `name:version` tokens,
not `gem update`. `GemUpdateCommand` remains exported for compatibility with
callers that construct it directly, but `gem.packages` no longer emits it.
`dry=True` gathers the facts and builds the plan without sending either batch.

## Sources and installation controls

`repository` selects a gem source with `--source <quoted>` on installation and
remote lookup. `pre_release=True` renders `--pre` on installation and
`--prerelease` on lookup. `gem_source` instead installs one local `.gem`
artifact. It requires exactly one bare gem name and cannot be combined with a
repository, a version pin, multiple names or `latest=True`.

A local-source install is deliberately stateless and non-idempotent: the
installed-package fact has no artifact/source provenance, so every present
request yields an install and reports a change. No version is inferred from the
artifact filename, and no remote lookup is performed. With `present=False`,
`gem_source` is ignored and removal follows the normal installed-package gate.

The remaining installation controls are:

- `include_dependencies=False`: add `--ignore-dependencies`.
- `force=True`: add `--force` to installation or removal.
- `norc=True` (default): ignore `.gemrc` with `--norc` on mutations and remote
  queries; set it to false to use the host configuration.
- `include_doc=False` (default): add `--no-document`; true adds `--document`.
- `env_shebang=True`: add `--env-shebang`.
- `build_flags`: trusted raw native-build arguments appended after `--`, matching
  the `pip.packages(extra_args=...)` convention. This value is not escaped or
  tokenized by reemote.

Repository, source, bindir and environment values are shell-quoted. Build flags
are intentionally the caller's trusted raw-argument escape hatch.

## Scope and Fedora's installation-directory override

`user_install=True` targets the invoking user's gem directory with
`--user-install`. Otherwise commands explicitly render `--no-user-install`, so
gem's writable-home heuristic cannot silently redirect the mutation. The same
scope keys the `GemPackages` read and every command: system, user, or a tree
relocated with `gem_home`/`gem_path`. `gem_bin` names an alternate executable.
`bindir` renders `--bindir <dir>`.

`override_platform_install_dir=True` covers Fedora's platform-specific gem
directory behavior. It requires `user_install=True` and cannot be combined with
`gem_home` or `gem_path`. The operation resolves `GemUserInstallDir`, passes that
path as `--install-dir <dir>` instead of `--user-install`, and defaults the
installation bindir to `<dir>/bin` (an explicit `bindir` wins). Removal uses the
same explicit directory. The user-scope installed fact is unchanged.

All scope/source validation is static and raises `ValueError` before any fact is
read or command yielded:

- `gem_source` with `repository`, a pin, multiple names, no names or `latest=True`.
- `override_platform_install_dir` with `user_install=False`, `gem_home` or
  `gem_path`.
- The existing mutually exclusive `user_install` and `gem_home`/`gem_path`.

Installing into the system store writes root-owned state, so those requests
should be flagged `sudo=True`. User-directory requests normally need no
escalation. Removal remains non-interactive: bare names carry `-a` for all
versions, pinned removals carry `--version`, and both carry `-x` and `-I`.

Removals are additionally *store-gated* (issue #120): a gem that the
uninstaller cannot reach is skipped with a reason instead of queued to fail.
`default:`-annotated gems are never queued, and in the plain system scope the
queue is built against a second `GemPackages` read pinned to `GemHome` in both
`GEM_HOME` and `GEM_PATH`, so a gem visible only through the `GEM_PATH` — an
RPM-provided bundler on Enterprise Linux, listed as installed yet answering
`Gem::InstallError` when removed — is left to its package manager. The pin has
to name the tree the uninstaller really mutates, which is why `GemHome` reads
gem's configured `--install-dir` before `gem env home` and asks the identity
the request escalates to (issue #132): gated on the wrong tree the queue would
carry the RPM gem and drop the gems gem installed. An
explicitly relocated `gem_home`/`gem_path` or `user_install` scope already
names the mutated tree and needs no second read; where no store resolves, the
plain listing is the queue, as before. Skipped names appear in the reason as
`not removable by gem (default or outside the writable store): <names>`.

-->
