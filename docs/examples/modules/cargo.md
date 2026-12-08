# Module examples: cargo

Scripts under `examples/modules/cargo/` — one per fact or operation of the
[`cargo`](../../modules/cargo.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_cargo.py`) is not rendered here — it is
the shared prerequisite step the scripts below await, not a per-fact or
per-operation demonstration: no family ships a usable `cargo` until it is asked
for — Ubuntu from 24.04 the `rustup` deb (its own `cargo` deb declares
`Conflicts: rustup`, and the `rustup` package owns `/usr/bin/cargo` as a proxy
into a downloaded toolchain, so the helper then disables rustup's self-update
and ensures `rustup default stable`), older Ubuntu releases — the issue #121
sweep measured no `rustup` deb in jammy's archive at all — the plain `cargo`
deb instead, which lands `/usr/bin/cargo` and its `rustc` directly and needs
neither `rustup` step, and Enterprise Linux and Alpine the plain `cargo` RPM/apk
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

## Reading the latest published crate version

The registry fact: [`CargoAvailableVersion`][reemote.modules.cargo.cargo.CargoAvailableVersion]
runs `cargo search <package> --limit 100` and returns the version from the exact
crate-name row, or `None` when no matching crate is published. Exact-name
matching matters because cargo search is fuzzy: a similarly named result is not
the requested crate and must never become an upgrade target. Registry command
failures raise `CommandError` instead of looking like an absent crate. The
script gathers `ripgrep`'s available version across every host with `gather_fact`
and prints each answer as JSON. It awaits `provision_cargo.py` first because the command is
bare and needs a real cargo binary, then leaves `cargo_home` unset so each host
queries the registry configured in its own cargo home.

::: cargo_cargo_available_version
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
demands `@latest`). Both install requests additionally pass `locked=True`
(`cargo install --locked`), unrelated to the pin/unpin demonstration but needed
to build across the whole demo fleet: the pre-noble Ubuntu route in
`provision_cargo.py` installs the plain `cargo` deb, whose jammy backport ships
a 1.75 `rustc`, so an unpinned `cargo install cargo-arch` would resolve the
newest crate against crates.io's current dependency graph, where `textwrap`
0.16.4 wants `rustc` ≥ 1.88 and the compile dies with
`error: some crates failed to install`; `--locked` still installs that same
newest `cargo-arch` but builds it against the version set frozen in the crate's
committed `Cargo.lock`, keeping `cargo-arch` unpinned and its newest-version
rule on display. Removal carries no such flag, since `cargo uninstall` never
rebuilds. Removal is version-aware: a bare name removes the crate at
any version, a pin fires for an installed version it satisfies — literal
verbatim, wildcard by `fnmatch` (issue #81) — and each token keeps its pin in
`cargo uninstall` — `xsv=0.13.0` uninstalls as
`xsv@0.13.0`, cargo selecting the version through its package-ID spec.
No request is elevated: both commands work on the connecting user's cargo
tree, and `sudo` would install into root's `~/.cargo`, a tree the
unprivileged fact read never sees. For a shared installation, `root="/usr/local"`
passes `--root /usr/local` to the fact read and both commands, putting binaries in
`/usr/local/bin`; the selected root must be writable by the connecting user. This
example leaves `root` unset so its install/remove cycle stays self-restoring.
`latest=True` is fact-gated and idempotent for registry installs: an installed
unpinned request reads [`CargoAvailableVersion`][reemote.modules.cargo.cargo.CargoAvailableVersion]
and upgrades only when that published version is not already installed. A
current crate produces no command and no change; literal and wildcard pins are
never upgrade candidates, and a missing registry answer raises `OperationError`.
Git installs remain unconditional because their installed source revision is not
available as a fact. The pytest suite exercises the upgrade and two-pass
convergence paths rather than this self-restoring install/remove script.
`provision_cargo.py` installs the family's own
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
