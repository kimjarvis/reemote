# go module

The `go` module manages Go binaries installed with `go install` — reading
installed tools, the active toolchain version and target, `go env`, side-by-side
SDKs, module metadata and embedded build info, and reconciling package installs
and removals. It does not install the Go toolchain itself; compose a package
manager or a download for the SDK.

::: reemote.modules.go.go
    options:
      show_root_heading: false
      members:
        - GoBinaryBuildInfo
        - GoBuildInfo
        - GoEnv
        - GoInstalledSDKs
        - GoLatestVersion
        - GoModInfo
        - GoModuleInfo
        - GoPackageInfo
        - GoPackages
        - GoVersion
        - GoVersionInfo
        - build
        - cache_clean
        - env
        - packages




<!---

`reemote.modules.go.go` holds the go facts and the `go.packages` operation.
`GoPackages` reports the Go
binaries installed via `go install` as `GoPackageInfo` entries — the binary's
main-package import `path` plus one module `version` — parsed from the
`go version -m` rows the fact prints for every regular executable in the go
bin directory (`GOBIN`, else the first `GOPATH` entry's `bin`). The command
follows the baseline with one deliberate correction: the listing
resolves the bin directory in the shell, short-circuits to nothing when that
directory is absent, and `2>/dev/null` hides `go version` failures on binaries
it cannot read. `parse` keeps each binary's `path` row paired with the version
of the `mod` row that follows it; `dep` and `build` rows, the per-binary
`<file>: go1.x` header lines and blank lines contribute nothing, and a
`(devel)` version — `go build` output, not an install — is skipped so only
versioned installs are reported. When the `mod` row names a module different
from the command package's `path`, the entry also carries `module_path`; this
provenance lets registry-aware operations query the owning module rather than
a `cmd/...` subpackage. A per-binary header closes the current path, so a `mod`
row never attaches to the previous binary's `path`.

Two deliberate deviations beyond the parser. The baseline returns a
`dict[str, set[str]]` keyed by import path; reemote reports sorted, unique
`GoPackageInfo` entries — the deterministic, JSON-printable answer shape every
package-list fact here uses (the `GemPackages` precedent) — with one entry per
path/version pair, since two binaries in the go bin directory can carry the
same module built at different versions. And the baseline's
`requires_command = "go"` gate is dropped, but unlike the bare-command facts
(where a missing tool exits 127 as `CommandNotFoundError`) nothing is heard
about: the command is self-guarding end to end, so on a host without go the
substitutions and `find -exec` failures stay hidden, the exit is 0 or 1 rather
than 127, and fact gathering reads the unparsable silence as `[]` — exactly
the answer the baseline's `default = dict` gate produced. A host with the
tooling but no `go install` binaries answers `[]` the same honest way.

`GoVersion` asks a different question — the active toolchain itself: its
version and default target platform, so an operation can check a minimum
version or a target architecture before building from source. One guarded
shell runs `go version && go env GOOS GOARCH` and the answer is a
`GoVersionInfo` entry: the `version` with its `go` prefix stripped, the full
header line kept `raw`, plus the `goos`/`goarch` pair. Because positional
`go env KEY...` prints bare values, the parser reads the three lines
positionally rather than as `KEY=` rows. The design proposed a
`requires_command = "go"` gate reporting absence as `{}`; reemote drops the
gate the way `GoPackages` does — the command leads with
`command -v go || exit 0`, so a host without go reads empty output and never
exits 127 — and a single-valued fact answers `None` when absent (the `Which`
precedent), so callers branch on the answer directly. A `devel` toolchain
header still answers, with an empty `version` and the raw line intact.

`GoLatestVersion` answers the registry side of an upgrade check: given a
module path, it runs checked `go list -m -json '<module>@latest'` and returns the
JSON `Version`, or `None` when the answer carries none. Unlike the local,
self-guarding facts, registry failures raise `CommandError`: silently treating a
network or proxy failure as "already current" would be unsafe.

`GoEnv` reads the effective `go env` configuration as a `KEY -> value`
mapping — hosts override `GOPATH`, `GOBIN`, `GOMODCACHE` or `GOPROXY` in
profiles, and reading `go env` avoids hardcoding the defaults. The shell is
always the full `go env` listing (also the cache-key-stable choice); a
filtered read names its `keys` and narrows the parsed mapping in `process`,
keeping the requested order and dropping unset variables. That is a fix to
the design's filtered form, which ran `go env <KEY>...` — a command that
prints bare values with no `KEY=` prefix, unparseable back into a mapping.
`go env` single-quotes every value; the parser strips one matched outer
quote pair and otherwise splits on the first `=` only, so a `GOPROXY`
comma or a `GOFLAGS` space survives whole. Absence — a host without go — is
the natural empty `{}`.

`GoInstalledSDKs` lists the side-by-side SDK binaries under a set of search
directories (the design's `/usr/local` and `/opt` by default) as version ->
path, for hosts that keep several toolchains installed. A POSIX loop probes
every executable `bin/go` under a `go*`-prefixed or any other subdirectory
and prints `<path>TAB<version line>`; no toolchain gate is needed because
the loop never invokes `go` itself, only the SDKs it finds. One path
matching both glob shapes lands twice and collapses in the mapping, two SDKs
reporting the same version share the key (the later scan wins, the design's
rule), and a `devel` build — no `go`-prefixed version field — contributes
nothing. The design's own loop was mis-quoted and cannot parse; this is the
equivalent working shell, each search directory `shlex`-quoted.

`GoModuleInfo` reports a module directory's `go.mod` metadata — the
`module` path, the `go` directive, and its `require` mapping — so an
operation can decide `go mod download`/`go mod verify` or a rebuild without
parsing the file by hand. Instead of the design's awk excerpt (which could
not reproduce block-form `require ( ... )` or the `// indirect` markers
faithfully, and which it inconsistently paired with `go env -json` —
environment, not module metadata), the guarded command asks go itself for
the authoritative machine view: `cd '<path>' && go mod edit -json`, which
performs no network access. Only direct requirements are mapped, the
design's stated intent; every failure mode (missing go, missing directory,
no or unparsable `go.mod`) hides its stderr and reaches the same empty
output, which reads `None` — the single-valued rule, where the design
proposed `{}`.

`GoBinaryBuildInfo` inspects a compiled binary on disk through
`go version -m <path>`, answering which compiler built it (`go_version`, the
`go` prefix kept verbatim here) from which module (`module_path` and
`module_version`, the `GoPackageInfo` vocabulary rather than the design's
one joined `mod` string) and with which settings — so a check no longer
relies on mtimes or checksums. `build` rows arrive in two printed forms
(verified against real go output): `-flag=value` inside one column, and the
long `vcs.*` fields as a separate tab column; both map into the same
`settings` dictionary, a flag name's leading `-` stripped. Unlike the
`GoPackages` install listing a `(devel)` version is kept here — a
`go build` artifact still reports its provenance, which is exactly the
question this fact answers — and `dep` rows contribute nothing. A missing
toolchain, missing file or non-Go binary all read `None`.

`go.packages` is the operation counterpart of the baseline's `go.packages`. It
installs, upgrades or removes `go install` binaries given as bare import paths
or `<pkg>=<version>` pins. Its idempotence reads `GoPackages` once: a pinned
request is present when an installed version satisfies the pin — verbatim for a
literal pin (the `ensure_packages` rule `apt.packages` follows), or by `fnmatch`
for a wildcard pin like `github.com/foo/bar=v0.9.*` (issue #81, mirroring the
`apt.packages` fix for #41, the `dnf.packages` one for #80 and the
`pip.packages`/`apk.packages` ones for #81), while an unpinned one — and one
pinned to the special `latest` — is present when the path is installed at any
version. Unlike apk, a wildcard pin needs no token translation: it rides through
in the quoted `<pkg>@v0.9.*` token and go resolves the glob itself, so fixing
the gate alone converges. The pin spelling is reemote's one
user-facing format, `<pkg>=<version>`, translated for the shell by
`_go_package_spec` into go's own `<pkg>@<version>` token (npm's `=`-to-`@`
precedent); the baseline's `@` input spelling is therefore not accepted, and
an unpinned request renders `@latest` exactly as the baseline emits it.

`latest=True` is registry-aware and idempotent. For each installed unpinned
request (including an explicit `=latest`), the operation queries `GoLatestVersion`
using the entry's `module_path`, falling back to `path` for a root package. It
emits an upgrade only when the latest registry version is absent from that
path's installed versions. A missing registry answer raises `OperationError`
rather than reporting a false no-op or reinstalling blindly. A pinned request
never becomes an upgrade candidate. Install and upgrade directions are yielded
as separate `GoInstallCommand`s, installs first — go has no update verb. Both
emit one package per command: a multi-argument versioned `go install` requires
all arguments to belong to the same module even when every token is `@latest`,
and import paths alone do not prove module identity.

Removal is name-based, the baseline verbatim and deliberately unlike the
version-aware removal of `apt`/`gem`/`cargo`: a compiled binary carries no
per-version state, so `rm -f` cannot select or spare a version — a pin, literal
or wildcard, on removal requests the path, not the version (issue #81's
`fnmatch` gate is presence-only here). The `GoRemoveCommand` resolves the bin directory in the
shell (`GOBIN`, else the first `GOPATH` entry's `bin`, the fact's own guard) and removes
`"$BINDIR"/<binary>` for each requested path, where the binary name drops a
trailing Semantic-Import-Versioning `/vN` segment (`github.com/foo/bar/v2`
installs `bar`). Two distinct import paths can share a binary name — mirroring
how `go install` itself clobbers one with the other — so removals dedup
requested paths but not resolved names.

Both commands act on the connecting user's go tree, so the operation runs
unprivileged: flagging `sudo=True` would install into root's `GOPATH`, a tree
the unprivileged fact read never sees. The `GoInstallCommand`/`GoRemoveCommand`
descriptors render every package token `shlex`-quoted. All three baseline options map — `packages`,
`present` and `latest` — with the single-package-as-string shorthand and the
`packages=None` no-op kept; `go` has no further baseline options to drop.

`go.env` persists or removes `go env` configuration through `go env -w` /
`go env -u`. Its one option, `settings`, is a tuple of `(key, value)` pairs —
the mapping spelled as pairs because `op()` rejects an unhashable dict, the
`sysctl` exemplar — and a `None` value means "unset this key". Idempotence is
per key against the `GoEnv` fact: an unset fires only for a key the host
currently holds a non-empty value for, a set only for a key whose value
drifts, so an already-converged request yields no command; the unset batch
precedes the set batch so a rename reads cleanly. `go env -w`/`-u` edit the
*connecting user's* go env file, so the request stays unprivileged — flagging
`sudo` would edit root's file instead. The design carried no option beyond the
mapping, so there is nothing to drop.

`go.cache_clean` empties the build and/or module cache with `go clean`. The
design gated it on a `GoCacheStats` fact and a `min_total_mb` threshold; that
fact does not exist in reemote and no caller asked for the threshold, so —
by the developer's decision — the operation is instead stateless, always
cleaning when a cache is selected exactly like `dnf.clean`/`dnf.makecache`,
leaving any size gate to the deploy. `clear_build_cache` (default on) and
`clear_mod_cache` (default off) fold into a single `GoCleanCommand`; selecting
neither is a no-op. Like `go.env` it acts on the connecting user's caches, so
the request stays unprivileged.

`go.build` compiles a package into a binary with `go build`, idempotent
against the `GoBinaryBuildInfo` fact. Two deliberate deviations from the
design. It takes **no `env` parameter**: build-time `GOOS`/`GOARCH`/
`CGO_ENABLED` come through reemote's `op(env=...)` meta-parameter, and the
`GoBuildCommand` wraps its whole step — `mkdir -p` of the output's parent,
`cd` into the source directory, then `go build` — in one `sh -c` compound so
that the driver's `env K=V` prefix reaches `go build` and not just the leading
`mkdir`. And idempotence compares only the embedded compiler `go_version`
against the current toolchain, **not** the design's `GOOS`/`GOARCH` settings:
`go version -m` records the target platform only if the build injected it, so
that branch could never fire, and a caller switching target platforms passes
`force`. A missing binary, a toolchain mismatch or `force` each rebuild; an
up-to-date one — or one present while the toolchain reports no version (a
`devel` go) — is left alone. `tags` join into one comma-separated `-tags`
argument (a tuple, for the same hashability reason as the env mapping) and
`ldflags` is one `-ldflags` argument; every path and value is `shlex`-quoted.
`go build` writes `output_path` as the connecting user, so the request stays
unprivileged unless that path is root-owned.

--->
