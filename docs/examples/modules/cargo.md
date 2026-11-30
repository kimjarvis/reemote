# Module examples: cargo

Scripts under `examples/modules/cargo/` — one per fact or operation of the
[`cargo`](../../modules/cargo.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_cargo.py`) is not rendered here — it is
the shared prerequisite step the scripts below await, not a per-fact or
per-operation demonstration: no family ships a usable `cargo` until it is asked
for — Ubuntu the `rustup` deb (its own `cargo` deb declares `Conflicts: rustup`,
and the `rustup` package owns `/usr/bin/cargo` as a proxy into a downloaded
toolchain, so the helper then disables rustup's self-update and ensures
`rustup default stable`), Enterprise Linux and Alpine the plain `cargo` RPM/apk
that pulls the compiler with it — and each family's list also carries the C
compiler `cargo install` links through (`gcc`, plus `musl-dev` on Alpine). The
module deliberately drops the baseline's `requires_command` gating, so — because
the fact command is bare — a host without cargo exits 127 and the gather raises
`CommandNotFoundError` rather than answering an empty list. Installing the
toolchain first is what makes the read, and the operation behind it, a meaningful
one.

## Reading the installed crates

The fact on its own: `CargoPackages` runs `cargo install --list` and keeps
its `<crate> v<version>` header rows as sorted, de-duplicated
[`CargoPackageInfo`][reemote.modules.cargo.cargo.CargoPackageInfo] entries —
a crate `name` plus one installed `version`, one entry per name/version pair
because the listing prints one header row per installed version. The reader
keeps the `- <path>` binary lines under each header, blank lines and stray
noise out of the answer and strips the `v` prefix from the version, exactly
like the baseline — while (unlike the baseline) keeping underscore crate
names and whole pre-release version tokens. The script gathers the fact
across every host with `gather_fact` — the read-only driver fan-out,
no two-phase plan involved — and prints each host's entry list as JSON. The
fact takes no arguments, so each host reports its own global install tree; a
host with cargo but nothing installed answers `[]`. Like the other examples
it reads the shared project-root `inventory.json` (validated up front with
`validate_inventory`) and no `when` predicate filters the host list — the fact
command is the same `cargo install --list` on all three families — so the Alpine
host, both RedHat hosts and the Ubuntu one are each connected and printed. It
awaits `provision_cargo.py` first, so the fact command runs against a real
`cargo` on every host.

::: cargo_cargo_packages
    options:
      members: []

## Installing and removing crates

The package operation: `cargo.packages` installs (or with `present=False`
removes) `cargo install` crates by bare crate name or `<pkg>=<version>` pin,
reading the
[`CargoPackages`][reemote.modules.cargo.cargo.CargoPackages] fact (the
`cargo install --list` header rows) — a pinned request is present when an
installed version satisfies it — verbatim for a literal pin, or by `fnmatch` for
a wildcard pin like `ripgrep=14.1.*` (issue #81) — and an unpinned one (or one
pinned to the special `latest`) when the crate is installed at any version, so
re-running is a no-op. The script installs one pinned crate (`xsv=0.13.0`) beside one
unpinned one (`cargo-arch`), then removes both again — a self-restoring cycle that
leaves the host's `~/.cargo` tree as it found it — yielding each request twice
so the second of each pair is a guaranteed no-op in the apply phase through the
fresh per-step fact cache. Both are pure Rust with no build script that needs a
native library, which is what lets the same pair compile on all three families:
the heavier CLI crates die on the musl host, where `ripgrep`'s allocator and
`cargo-edit`'s TLS bindings want C libraries the base image does not carry. The
pin is reemote's one user-facing spelling,
shared with apt, dnf, apk, npm and go; it rides through to the install shell
translated into cargo's own grammar as `xsv@0.13.0`, while the unpinned
request renders as the bare crate name — cargo resolves the newest version and
crates.io has no `latest` version to name (deliberately unlike go, whose shell
demands `@latest`). Removal is version-aware: a bare name removes the crate at
any version, a pin fires for an installed version it satisfies — literal
verbatim, wildcard by `fnmatch` (issue #81) — and each token keeps its pin in
`cargo uninstall` — `xsv=0.13.0` uninstalls as
`xsv@0.13.0`, cargo selecting the version through its package-ID spec.
No request is elevated: both commands work on the connecting user's cargo
tree, and `sudo` would install into root's `~/.cargo`, a tree the
unprivileged fact read never sees. `latest=True` keeps the baseline's
documented non-idempotence — an installed unpinned request re-issues
`cargo install <crate>` and reports changed every run — which the pytest suite
exercises rather than this script. `provision_cargo.py` installs the family's own
cargo package with `apt`/`dnf`/`apk.packages` before the deploy runs, so the
example works even on a host where cargo was never installed. Like the other
examples the script reads
the shared project-root `inventory.json` (validated up front with
`validate_inventory`) and carries no `when` guard — the deploy runs on every host
the inventory holds, the Alpine, both RedHat and the Ubuntu one, because
`cargo install` writes the connecting user's `~/.cargo` tree the same way on
every distribution.

::: cargo_packages
    options:
      members: []

## Reading the cargo configuration

The config fact: [`CargoConfig`][reemote.modules.cargo.cargo.CargoConfig]
reads the configuration cargo itself consults — one shell resolves
`$CARGO_HOME` (falling back to `$HOME/.cargo`, or the caller's explicit
`cargo_home`) and prints `config.toml` inside it, or the legacy `config` name
when no `config.toml` exists, each file behind an `[ -f ]` test rather than
the error-swallowing `cat ... 2>/dev/null || true` shape. The printed
document is parsed control-side with the stdlib `tomllib`, so the answer is
the mapping of registries, build settings and target paths the host has
configured — and because the chain never invokes the `cargo` binary, this is
the one example on the page that needs no `provision_cargo` await: no host
can answer 127 here, and a host whose cargo home holds no config file (the
usual state on a machine where cargo was never configured) honestly reads
`{}` — the same total-parser answer unparseable content gets, meaning "no
readable configuration to compare against", never a crash mid-gather. The
script follows the same inventory → `gather_fact` → JSON-print flow
as its siblings, leaving `cargo_home` at its default so each host answers for
its own cargo home.

::: cargo_cargo_config
    options:
      members: []

## Cleaning the cargo caches

The cache operation: `cargo.cache_clean` empties cargo's caches or one project's
build directory. It is deliberately **stateless** — the design note wanted to gate
the clean on a `CargoCacheSize` fact that does not exist here, so, exactly like
`go.cache_clean` (and `dnf.clean`), it always fires when a direction is selected
and leaves any size or schedule gate to the deploy. A `path` requests
`cargo clean --manifest-path <path>/Cargo.toml`; with no `path` the selected
`$CARGO_HOME` cache subdirectories are removed — cargo offers no cache-purge
command, so the guarded `rm -rf` of `$CARGO_HOME/registry` and/or `$CARGO_HOME/git`
(each behind an `[ -d ]` test, so the compound exits 0 even on a never-populated
cache and never touches the config file or the `bin/` tree) is the operation's
shape. The script cleans *both* caches, then the *registry* alone
(`clean_git=False`), then selects *neither* — the one honest no-op, which plan and
log both report as `[no change: no caches or project selected]`. No request is
elevated: both trees belong to the connecting user, and a `sudo` clean would empty
root's instead. The `path` project-clean form is exercised by the pytest suite
rather than here. `provision_cargo.py` installs the family's cargo package first
so the caches have something real to hold, and no request carries a `when`
guard: the guarded `rm -rf` chain answers 0 on a host with no cargo home at all,
so the same three requests run on every family's machine.

::: cargo_cache_clean
    options:
      members: []
