# Module examples: go

Scripts under `examples/modules/go/` — one per fact or operation of the
[`go`](../../modules/go.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_go.py`) is not rendered here — it is the
shared prerequisite step the scripts below await, not a per-fact or
per-operation demonstration: no demo family ships a `go` toolchain until its own
package is asked for — `golang-go` through `apt.packages` on Ubuntu, `golang`
through `dnf.packages` on RedHat, `go` through `apk.packages` on Alpine, each
with that family's escalator (`sudo` on the first two, passwordless `doas` on
Alpine, which has no `sudo` at all) — and the module deliberately drops the
baseline's `requires_command` gating, so — because the fact commands are
self-guarding — a host without go reads as an empty `[]` or `{}` — or `None` for
the single-valued facts — rather than failing or erroring. `GoInstalledSDKs`
needs no guard at all: its scan loop never invokes `go` itself, only the SDK
binaries it finds.

## Reading the installed go binaries

The fact on its own: `GoPackages` resolves the go bin directory (`GOBIN`, else
the first `GOPATH` entry's `bin`) in the shell, runs `go version -m` over every regular executable
in it, and pairs each binary's `path` row with its `mod` row's version into
sorted [`GoPackageInfo`][reemote.modules.go.go.GoPackageInfo] entries — an
import `path` plus one installed `version`, one entry per path/version pair
because two binaries can carry the same module built at different versions. A
command package whose owning module differs also carries `module_path`, which
registry-aware upgrades use for the lookup. The
reader keeps the `dep` and `build` rows and the per-binary `<file>: go1.x`
headers out of the answer and skips a `(devel)` version (a `go build` artifact,
not an install), exactly like the baseline. The script gathers the fact across
the whole inventory with `gather_fact` — the read-only driver fan-out, no
two-phase plan involved — and prints each host's entry list as JSON. The fact
takes no arguments, so each host reports its own go bin directory; a host with
the tooling but no `go install` binaries — and a host without the tooling at
all, where the command's own guards swallow the missing `go` — both answer
`[]`. Like the other examples it reads the shared project-root `inventory.json`
(validated up front with `validate_inventory`), and the gather is unguarded:
every entry is materialized into a `Host` and reaches the one `gather_fact`
fan-out — the fact command is the same sweep on all three families, so no
`== Skipped (when guard ...): ... ==` line is printed and no host is left
unconnected. It awaits `provision_go.py` first, so the fact command runs against
a real `go` on every demo host.

::: go_go_packages
    options:
      members: []

## Reading the toolchain version

`GoVersion` answers the toolchain question a build or install precondition
needs: the active `go` version with its `go` prefix stripped, the full header
line kept `raw`, and the default `goos`/`goarch` target — one
[`GoVersionInfo`][reemote.modules.go.go.GoVersionInfo] entry gathered by a
single guarded shell (`go version && go env GOOS GOARCH`, positional `go env`
printing bare values the parser reads by line). Absence is `None`, not an
empty dict: a host without go — or a toolchain too old to print the expected
three lines — has no answer at all, and the script prints the `None` alongside
the versioned hosts. Like the other fact scripts it reads the shared
project-root `inventory.json`, gathers on every inventory entry with no `when`
predicate filtering the host list, awaits `provision_go.py` first, and prints
each answer as JSON.

::: go_go_version
    options:
      members: []

## Reading a module's latest registry version

`GoLatestVersion` queries one module with checked
`go list -m -json '<module>@latest'` and reads the response's `Version`. The
script gathers `golang.org/x/tools` across every inventory host and prints each
answer as JSON; `None` means a successful response carried no version, while a
registry or transport failure raises `CommandError` rather than a misleading
absence. Pass the owning module path, not a command package such as
`golang.org/x/tools/cmd/stringer`. The shared provisioning helper runs first so
every host has a real `go`.

::: go_go_latest_version
    options:
      members: []

## Reading the go environment

`GoEnv` returns the effective `go env` configuration as a `KEY -> value`
mapping — where modules, caches and binaries actually live on a host that
overrides `GOPATH`, `GOBIN`, `GOMODCACHE` or `GOPROXY` in a profile. The
shell is always the full `go env` listing; the script's filtered read names
its keys and `process` narrows the parsed mapping, keeping the requested
order and dropping unset variables (the design's filtered `go env <KEY>...`
form prints bare, unparseable values — the docs page records the fix). A
host without go answers `{}`. Same shared flow as the other fact scripts:
`inventory.json`, an unguarded gather over every entry, `provision_go.py`
awaited first, JSON output per host.

::: go_go_env
    options:
      members: []

## Listing side-by-side go SDKs

`GoInstalledSDKs` maps each installed SDK version to its binary path by
scanning search directories (the defaults, `/usr/local` and `/opt`, are the
tarball-install locations) for executable `bin/go` files and printing each
one's version line. The script passes its own directory list so the
parameterized command builder renders on every demo host; a version shared by
two SDKs keeps the later scan, and a host with none of the directories
answers `{}` — the loop never calls `go` itself, so this fact works even
without a toolchain on `PATH`. The list adds `/usr/lib` to the two defaults so
the SDK each family's provisioning package ships appears too — `/usr/lib/go` on
Ubuntu (where the deb keeps `/usr/lib/go-1.22` beside it) and Alpine,
`/usr/lib/golang` on Enterprise Linux — which is what the demo hosts answer once
provisioned. One path matching both glob shapes lands twice and collapses in the
mapping. Same shared fact-script flow — an unguarded gather over every inventory
entry.

::: go_go_installed_sdks
    options:
      members: []

## Reading a module directory's go.mod

`GoModuleInfo` reports a project tree's `go.mod` metadata — the module path,
the `go` directive, and the mapping of direct requirements (indirect ones
deliberately dropped) — by asking go itself through the guarded
`cd '<path>' && go mod edit -json`, the authoritative machine view that
handles block-form `require ( ... )` without any network access. The script
gathers it for a checkout path on each host; a directory without a parsable
`go.mod` — or no `go` at all — reads `None`. Same shared flow — an unguarded
gather over every inventory entry — and the checkout path is a
module-level constant so both gather passes key the fact cache identically.

::: go_go_module_info
    options:
      members: []

## Reading a binary's embedded build info

`GoBinaryBuildInfo` inspects a compiled Go binary on disk with
`go version -m <path>` and answers which compiler built it (`go_version`,
`go` prefix kept), from which module (`module_path`/`module_version`) and
with which `settings` — so a deployment can verify the provenance of a
service binary without mtimes or checksums. Unlike the install listing of
`GoPackages`, a `(devel)` module version is kept: a `go build` artifact
still reports where it came from, which is exactly the question this fact
answers. The script reads `/usr/bin/go` on every host — the entry point each
family's provisioning package owns, a symlink into that family's toolchain
directory which `go version -m` follows, so the compiler's own build info comes
back; a missing file or non-Go binary reads `None`. One host-shaped caveat the
widening lays bare: the Enterprise Linux header reads
`go1.27.3 (Red Hat 1.27.3-1.el9)` and the parser takes the header's *last* field,
so on the RedHat hosts `go_version` comes back empty while the `settings` rows
still answer. Same shared fact-script flow, unguarded over the whole inventory.

::: go_go_binary_build_info
    options:
      members: []

## Installing and removing go binaries

The package operation: `go.packages` installs (or with `present=False` removes)
`go install` binaries by bare import path or `<pkg>=<version>` pin, reading the
[`GoPackages`][reemote.modules.go.go.GoPackages] fact (the `go version -m`
listing of the go bin directory) — a pinned request is present when an installed
version satisfies it — verbatim for a literal pin, or by `fnmatch` for a wildcard
pin like `staticcheck=v0.6.*` (issue #81) — and an unpinned one (or one pinned to
the special `latest`) when the path is installed at any version, so re-running is
a no-op.
The script installs one pinned tool (`honnef.co/go/tools/cmd/staticcheck=<pin>`)
and one unpinned one
(`mvdan.cc/gofumpt`, pinned on the lanes whose compiler cannot resolve `@latest`)
in a single request, then removes both again in one — a
self-restoring cycle that
leaves the host's go bin directory as it found it — yielding each request twice
so the second of each pair is a guaranteed no-op in the apply phase through the
fresh per-step fact cache. The pin is reemote's one user-facing spelling,
shared with apt, dnf, apk and npm; it rides through to the install shell
translated into go's own grammar as `staticcheck@<pin>`, while the unpinned
request renders `@latest` exactly as the baseline emits it. Which version of each
is asked for is read off the host's own toolchain, because no single release
builds everywhere: the families ship Go 1.18 on Ubuntu 22.04, 1.22 on Ubuntu 24.04,
1.26 on Ubuntu 26.04, 1.27 on Enterprise Linux and 1.27 and 1.24 on the two Alpine
lanes, and a release
only compiles against a toolchain at least as new as its own `go` directive. So
`main` awaits `tool_pins` — one control-side `gather_fact` of the
`GoVersion` fact after provisioning — and hands the deploy a host-to-tokens mapping
built from the `go` directive each release declares: `v0.6.1` from Go 1.23 up
(the newest release, and the one that imports `go/version` plus a
`golang.org/x/tools` that imports `slices`), `v0.5.1` from 1.22, `v0.4.7` from
1.19 and `v0.3.3` from 1.17, with the oldest line kept as the floor for anything
older. Against jammy's 1.18 GOROOT the newest release dies after the downloads
with `package go/version is not in GOROOT`, while a table entry picked for a
newer toolchain in turn carries a vendored `golang.org/x/tools` that fails to
compile there. The mapping is resolved outside the generator, which keeps the
deploy branch-free and
the prepare and apply sequences identical. gofumpt is decided by the same read for
a different reason: whether `@latest` can be followed at all. Go 1.21 and newer
treat it as a toolchain question and download a compiler new enough for the module —
on Ubuntu 24.04 the install prints
`requires go >= 1.26.0; switching to go1.26.12` —
but the Enterprise Linux and Alpine packages set `GOTOOLCHAIN=local`, which forbids
the switch, so Alpine 3.22's Go 1.24 refuses the current release with
`requires go >= 1.26.0 (running go 1.24.13; GOTOOLCHAIN=local)`, while Go 1.18
cannot parse the three-component directive the current releases use, so the lookup
itself fails with `go.mod:3: invalid go version '1.26.0': must match
format 1.23`. The bare module is therefore kept only from Go 1.26 up, where
`@latest` needs neither a switch nor a compiler the host lacks; below it it is
replaced by the newest gofumpt release the toolchain satisfies (`v0.9.2` for
Alpine 3.22, `v0.7.0` for Ubuntu 24.04, `v0.4.0` for jammy, the last release
declaring `go 1.18`), and those hosts carry two pinned tokens instead of one of
each. Avoiding the switch is deliberate: a downloaded toolchain lands in the user's
module cache, past the example's own removal step. One mixed request is fine because the operation emits each
pending package as its own `go install` command: go accepts several arguments
only when they name packages of the *same module* at the *same version*, so a
batch mixing `staticcheck@v0.6.1` with `gofumpt@latest` dies before either binary
is built. The same-module rule also rejects an all-`@latest` batch spanning
multiple modules. Removal is name-based — a compiled binary carries no
per-version state, so `rm -f` cannot
select or spare a version (issue #81's `fnmatch` gate is presence-only, so even
a wildcard pin requests the path): the command resolves the bin directory (`GOBIN`,
else the first `GOPATH` entry's `bin`) in the shell and drops `"$BINDIR"/<binary>`, the binary name
stripping a trailing Semantic-Import-Versioning `/vN` segment. No request is
elevated: both commands work on the connecting user's go tree, and `sudo` would
install into root's `GOPATH`, a tree the unprivileged fact read never sees.
`latest=True` is registry-aware and idempotent: an installed unpinned request
is upgraded only when `GoLatestVersion` reports a module version absent from the
installed versions. The lookup uses the binary's embedded `module_path` when it
is a command package. A registry answer with no version raises `OperationError`.
Each pending install and upgrade runs in its own command because go rejects
multi-module argument lists even when every token is `@latest`. The pytest suite
exercises both multi-module two-pass convergence and the current no-op.
`provision_go.py` installs the family's own package — `golang-go` through
`apt.packages`, `golang` through `dnf.packages`, `go` through `apk.packages` —
before the deploy runs, so the example works even on a host where go was never
installed. Like the other examples the script reads the shared project-root
`inventory.json` (validated up front with `validate_inventory`) and carries no
`when` guard — the same four requests run on both Alpine hosts, both RedHat
hosts and all three Ubuntu hosts, since `go install` writes the connecting user's
own go tree the
same way on every distribution — only the version arguments differ per
host, from that mapping — so plan and log hold one line per host per
request
rather than a `[skipped: when guard ...]` one.

::: go_packages
    options:
      members: []

## Persisting go env settings

`go.env` writes and clears persistent `go env` configuration through
`go env -w`/`go env -u`. The script requests a small mapping as a tuple of
`(key, value)` pairs — a `None` value unsets that key — and re-runs the same
request twice: idempotence is per key against the `GoEnv` fact, so the second
pass of each pair is a guaranteed no-op through the fresh per-step fact cache
(an unset fires only for a key the host holds a non-empty value for, a set
only for a value that drifts). The unset batch precedes the set batch, so a
rename (clear one key, set another) reads cleanly. No request is elevated:
`go env -w`/`-u` edit the *connecting user's* go env file, and `sudo` would
touch root's instead. Like the other examples it reads the shared
project-root `inventory.json` (validated with `validate_inventory`) and carries
no `when` guard: the same requests run on the Alpine, both RedHat and the Ubuntu
host — each family's provisioning step puts `go` on `PATH` first — so plan and
log hold one line per host per request rather than a
`[skipped: when guard ...]` one.

::: go_env
    options:
      members: []

## Cleaning the go build/module cache

`go.cache_clean` empties the build and/or module cache with `go clean`. The
operation is stateless — the design's `GoCacheStats`/`min_total_mb` gate does
not exist in reemote, so, as decided for the migration, it always cleans when
a cache is selected, exactly like `dnf.clean`, leaving any size gate to the
deploy. The script clears the build cache (`clear_build_cache`, on by default)
then the module cache (`clear_mod_cache`) as two separate requests so the log
shows `go clean -cache` and `go clean -modcache`; because it is stateless both
report changed on every run. The clean empties the connecting user's
`$GOCACHE`/`$GOMODCACHE`, so it runs unprivileged. Same shared flow as the other
examples — no `when` guard, so every host is cleaned — awaiting
`provision_go.py`, because the `go clean` shells are not self-guarding.

::: go_cache_clean
    options:
      members: []

## Building a go binary

`go.build` compiles a package into a binary with `go build`, idempotent
against the `GoBinaryBuildInfo` fact: the script builds a small `main`
package into an output path, then repeats the request so the second pass is a
no-op once the binary's embedded compiler version matches the current
toolchain. Two deviations from the design shape the script. It takes no `env`
parameter — build-time `GOOS`/`GOARCH`/`CGO_ENABLED` come through `op(env=...)`
(the driver prefixes the whole `sh -c`-wrapped build, so the environment
reaches `go build` and not just the leading `mkdir`) — and a caller switching
target platforms forces a rebuild with `force=True` rather than a settings
comparison, because `go version -m` does not record the target platform unless
the build injected it. `tags` ride as a tuple joined into one comma-separated
`-tags` argument and `ldflags` as one `-ldflags` argument; every path is
quoted. The build writes the output as the connecting user, so it stays
unprivileged. Same shared flow — no `when` guard, so the staging requests and
the build run on every inventory host — awaiting `provision_go.py` to put each
family's own toolchain on the host first.

::: go_build
    options:
      members: []
