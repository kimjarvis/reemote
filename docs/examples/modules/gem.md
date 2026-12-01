# Module examples: gem

Scripts under `examples/modules/gem/` — one per fact or operation of the
[`gem`](../../modules/gem.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_gem.py`) is not rendered here — it is the
shared prerequisite step the scripts below await, not a per-fact or
per-operation demonstration: no demo family ships `ruby`/`gem` until it is
installed, and the module deliberately drops the baseline's
`requires_command` gating, so a bare `gem` fact read on such a host fails with
`CommandNotFoundError` instead of answering an empty fact. The helper therefore
installs the family's own package — `ruby-rubygems` through `apt.packages` on
Ubuntu, `rubygems` through `dnf.packages` on RedHat, `ruby` through
`apk.packages` on Alpine (Alpine folds RubyGems into the interpreter package)
— each with that family's escalator, `sudo` on the first two and passwordless
`doas` on Alpine, which has no `sudo`.

## Reading the installed gems

The fact on its own: `GemPackages` runs `gem list --local` and parses the
`name (versions)` rows into sorted
[`GemPackageInfo`][reemote.modules.gem.gem.GemPackageInfo] entries — a `name`
plus one installed `version`, one entry per name/version pair because gem keeps
every installed version side by side. The reader is what keeps a multi-version
row (`json (2.6.3, 2.6.1)`), a platform tag (`nokogiri (1.16.5 x86_64-linux)`)
and a default-gem annotation (`stringio (default: 3.0.1)`) that the baseline's
single-numeric-version regex silently drops; the `*** LOCAL GEMS ***` header and
blank lines contribute nothing. The script gathers the fact across the guarded
hosts with `gather_fact` — the read-only driver fan-out, no two-phase plan
involved — and prints each host's entry list as JSON. It passes none of the
fact's optional scope arguments, `user_install`/`gem_home`/`gem_path`/`gem_bin`,
so each host reports its own system store; run `gem_packages.py` next to see a
store that actually holds gems. Like the other examples it reads the shared
project-root `inventory.json` (validated up front with `validate_inventory`), and
the gather is unguarded: every entry is materialized into a `Host` and reaches
the one `gather_fact` fan-out — the fact command is the same `gem list --local`
on all three families, so no `== Skipped (when guard ...): ... ==` line is
printed and no host is left unconnected.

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
and prints each answer as JSON. It uses the default RubyGems source and excludes
prereleases; `repository`, `pre_release`, `norc`, `gem_home`, `gem_path` and
`gem_bin` can be passed to the fact when a host needs another source or gem
executable. Repository and prerelease variants share one catalog in the
offline simulation, while this real-host script queries each host's configured
source independently.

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
remote answer raises `OperationError` naming the gem. The demo leaves `latest`
at its default and installs one pinned gem (`rainbow=3.1.1`)
beside one unpinned one (`paint`), then removes both again — a self-restoring
cycle that leaves the host's system store as it found it — yielding each request
twice so the second of each pair is a guaranteed no-op in the apply phase
through the fresh per-step fact cache. The pin is reemote's one user-facing
spelling, shared with apt, dnf, apk and npm; it rides through to the install
shell translated into gem's own grammar as `rainbow:3.1.1`, while removal
renders `--version 3.1.1` for the pin (gem's uninstall has no `name:version`
token) and the bare-name `-a` for `paint` — both non-interactive with `-x` and
`-I`. Every request is elevated, because a system-wide install writes into gem's
root-owned `GEM_HOME` (`/var/lib/gems/3.2.0` on Ubuntu, `/usr/share/gems` on
Enterprise Linux, `/usr/lib/ruby/gems/3.4.0` on Alpine); the escalator comes
from the host's static `family`, `sudo` on Ubuntu and RedHat and `doas` on the
Alpine host, which ships no `sudo` at all. The fact read is unprivileged either
way. The scope
parameters are left alone here: `user_install` targets the login user's own gem
directory (no escalation needed), and `gem_home`/`gem_path`/`bindir`/`gem_bin`
relocate the store or name a non-default executable — `user_install` and an
explicit `gem_home`/`gem_path` are mutually exclusive, so the operation refuses
the ambiguous combination with a `ValueError`. The same page documents the
source and native-build controls (`repository`, `gem_source`, `build_flags`,
`include_dependencies`, `force`, `norc`, `pre_release`, `include_doc` and
`env_shebang`) and Fedora's `override_platform_install_dir`, which resolves the
user directory through [`GemUserInstallDir`][reemote.modules.gem.gem.GemUserInstallDir]
and passes it as `--install-dir` with `<dir>/bin` as the default bindir. A local
`gem_source` install is intentionally always-changed because the installed fact
has no artifact provenance. `provision_gem.py` installs the
family's own RubyGems package before the deploy runs, so the example works even
on a host where gem was never installed. Like the other examples the
script reads the shared project-root `inventory.json` (validated up front with
`validate_inventory`) and carries no `when` guard — the same four requests run on
the Alpine, both RedHat and the Ubuntu host, each elevated by its own tool, so
plan and log hold one line per host per request rather than a
`[skipped: when guard ...]` one.

::: gem_packages
    options:
      members: []
