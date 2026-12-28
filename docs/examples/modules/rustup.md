# Module examples: rustup

Scripts under `examples/modules/rustup/` — one per fact and operation of the
[`rustup`](../../modules/rustup.md) module (the cargo facts and operations live
in the [`cargo` module reference](../../modules/cargo.md)). See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_rustup.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not a per-fact demonstration. It
is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) provisions the
rustup toolchain manager, and `--present False` (also `-p=False`) uninstalls it
and returns the hosts to their pre-provision state. The scripts below assume
rustup is already present on their hosts and do not provision it themselves; they
only import utility functions such as `inventory_parser()` from the helper. Each
deploy example also removes the example mutation it adds — the nightly
toolchain, the ARM target or `rust-src` — and leaves a minimal `stable` default
baseline; every dry-then-apply script supports `--check` (`-c`) to stop after
the read-only plan, while the fact gathers are read-only and have no `--check`
switch.

Provisioning puts the toolchain manager in place on every supported family — no
family ships `rustup` until it is asked for. Ubuntu from 24.04 gets the `rustup`
deb through `apt.packages` (the issue #121 sweep measured no `rustup` deb in
jammy's archive); older Ubuntu releases, like Enterprise Linux (which ships no
rustup RPM in any repository, EPEL included), download upstream's own static
installer to `/usr/local/bin/rustup` with an elevated `Shell` step, preferring
`curl` and falling back to `wget` (the Jammy demo host has `wget` but no `curl`);
and Alpine gets the `rustup` apk through `apk.packages` (with passwordless `doas`,
because the Alpine host has no `sudo`) whose only binary is `rustup-init`, so the
helper symlinks `/usr/bin/rustup-init` into `/usr/local/bin/rustup` (rustup
dispatches on its invoked name). Ubuntu and RedHat then run the unprivileged
`rustup set auto-self-update disable`, because rustup's post-install self-update
refuses with `error: rustup is not installed at '~/.cargo'` where the distro
cargo package owns the user's cargo home and takes a toolchain install down with
it. The module deliberately drops the design's `requires_command` gating, so —
because the fact commands are bare — a host without rustup exits 127 and the
gather raises `CommandNotFoundError` rather than answering an empty collection.
Note what the install does and does not do: it puts the *installer* in place, not
a toolchain, so on a freshly provisioned host every fact here honestly answers
empty (`{}`, `None`, `[]`) until `rustup default stable` or an operation
downloads one.

The recommended installation method differs by family. On **Ubuntu**, rustup's
official installer (with `build-essential` and `curl` prerequisites; the
`rustup` deb on 24.04+) is recommended for development because it provides
current toolchains and version switching. On **Red Hat**, rustup works and is
reasonable for multi-toolchain development, but the distribution `rust-toolset`
via `dnf`/`yum` is often preferred where enterprise lifecycle alignment matters;
installing the C toolchain (`gcc`, `gcc-c++`, `make`) and `curl` prerequisites
applies either way. On **Alpine**, rustup is available from the `community`
repository (`apk add build-base curl rustup`) and needs an explicit
`rustup toolchain install stable` plus `rustup default stable` afterwards, but it
is **not generally recommended** as the default because Alpine uses `musl` libc
and `rust-lang.org` does not guarantee full tier-1 parity across all `musl`
targets; this example's provisioning helper still installs and exercises it
because the module's facts and operations are expected to work there.

Deprovisioning (`--present False`) reverses only that installation: Ubuntu
purges the `rustup` deb and guards removal of any downloaded binary, Alpine
deletes the `rustup` apk and the symlink, Enterprise Linux removes the downloaded
binary, and every family deletes the connecting user's `~/.rustup` tree (the
self-update setting and any toolchains) with a guarded unprivileged action. The
binary and tree removals are fact- or existence-guarded, so a host that never
took a route plans no change, and unknown families are never contacted. The
helper is responsible only for the supporting software, not for undoing every
change made by the examples.

## Listing the installed toolchains

The collection fact: `RustupToolchains` runs `rustup toolchain list` and
detaches rustup's trailing status marker from each row — the toolchain name is
what precedes the parenthesized part, and the entry is the default when the
marker's flags (`(default)`, `(active)` or `(active, default)`) mention
`default` — reporting a sorted
[`RustupToolchainInfo`][reemote.modules.rustup.rustup.RustupToolchainInfo]
mapping keyed by toolchain name, with the release channel derived from the
whole leading name field (`stable`, `beta`, `nightly`, else `custom`). The
fact's only argument, `rustup_home`, rides along as a `RUSTUP_HOME=<quoted> `
env prefix and is left at its default here, so each host answers for its own
install tree. Like the other examples it reads the inventory file named by
`--inventory` (for example `--inventory inventory.json`, validated up front with
`validate_inventory`) and gathers on every entry it holds — no `when` predicate
filters the host list, because the fact command is the same
`rustup toolchain list` on all three families — so the Alpine hosts, both
RedHat hosts and the Ubuntu hosts are each connected and printed. It assumes
rustup is already provisioned (run
`uv run python examples/modules/rustup/provision_rustup.py --inventory inventory.json --present True`
first) so the bare command runs against a real `rustup`, and it changes nothing
on the hosts.

::: rustup_rustup_toolchains
    options:
      members: []

## Reading the default toolchain

The convenience short fact: [`RustupDefaultToolchain`][reemote.modules.rustup.rustup.RustupDefaultToolchain]
spares a caller the scan of `RustupToolchains` for the entry whose `default`
flag is set and answers the name directly — a `str | None`, `None` when no
toolchain carries the marker (an `(active)`-only marker is *not* a default).
It composes rather than re-reads: `process` delegates to
[`RustupToolchains`][reemote.modules.rustup.rustup.RustupToolchains] and
projects the marked entry, so the gather issues exactly one
`rustup toolchain list` shell and the two facts can never disagree about what
the default is. Its optional `rustup_home` argument forwards to the delegated
listing. The script follows the same inventory → `gather_fact` → JSON-print flow
as its sibling — reading the inventory named by `--inventory`, assuming rustup
is already provisioned, and changing nothing — and because the answer is
single-valued, the absent case prints visibly as `null` rather than an empty
line.

::: rustup_rustup_default_toolchain
    options:
      members: []

## Listing the installed targets

[`RustupTargets`][reemote.modules.rustup.rustup.RustupTargets] runs
`rustup target list --installed` and keeps every non-blank row, de-duplicated
and sorted — the deterministic list shape the module's facts share. Without a
`toolchain` argument the listing covers the *active* toolchain, exactly what
plain `rustup` reports; with one, the fact places rustup's own `+<toolchain>`
selector where rustup parses it — as a top-level argument, *before* the
subcommand (`rustup +stable target list --installed`), the whole selector
`shlex`-quoted. This gather asks about the active toolchain and leaves the
optional `rustup_home` at its default. A toolchain that is not *installed* is
not an error: rustup exits 1, the unchecked fact read tolerates that as empty
output, and the answer is the honest `[]` — while a host without `rustup` at
all raises `CommandNotFoundError` from the bare command, which is why the script
assumes `provision_rustup.py --inventory inventory.json --present True` was run
first. The script reads the inventory named by `--inventory` and is read-only.

::: rustup_rustup_targets
    options:
      members: []

## Listing the installed components

[`RustupComponents`][reemote.modules.rustup.rustup.RustupComponents] is the
target fact's mirror for `rustup component list --installed` — rows like
`rustfmt-x86_64-unknown-linux-gnu` and `clippy-...` kept verbatim, sorted and
de-duplicated, since the target triple is part of a component's identity.
This is also the example that shows argument forwarding: it gathers with
`gather_fact(hosts, RustupComponents, "stable")`, and `gather_fact` forwards
the positional argument to every host's `process` — the `FactCache.get` rule —
so the shell asks per-toolchain about `stable` specifically. The same empty
tolerance applies: on a freshly provisioned host — installer present, no
toolchain downloaded — `stable` is not installed, rustup exits 1, and the
honest answer is `[]`. It reads the inventory named by `--inventory`, assumes
rustup is already provisioned (only importing `inventory_parser()` from the
helper), and is read-only.

::: rustup_rustup_components
    options:
      members: []

## Managing toolchains

The toolchain operation: [`rustup.toolchains`](../../modules/rustup.md) installs,
updates or removes rustup toolchains and selects the default, reading the
[`RustupToolchains`](../../modules/rustup.md) fact (`rustup toolchain list`) for
its idempotence — `present=True` installs only the requested names the listing
lacks, in one batch carrying the optional `profile`/`components`/`targets` flags,
and marks `default` only when it differs from the current one; `present=False`
uninstalls only the requested names it finds installed. The script assumes
rustup is already provisioned and runs unguarded on every inventory host. It
yields four branch-free requests: install `stable` with the `minimal` profile
and select it as the default; install `nightly` with the `minimal` profile plus
the optional `components` and `targets` flags (`rust-src` and
`aarch64-unknown-linux-musl`); re-run the identical nightly request (the honest
no-op the apply phase reports through the fresh per-step fact cache); then
remove `nightly` again — the non-default half of the pair, so `rustup`'s own
"cannot uninstall the default toolchain" guard does not fire. Unlike the package
examples this one deliberately leaves `stable` installed: a default toolchain
*is* the meaningful end state of the operation, and the shared-host sweep is
left with a usable Rust install rather than a mutation that breaks a later
example. A cleanup deploy in a `finally` removes any leftover `nightly` if the
main run fails partway, and `--check` exposes the plan without applying.
No request is elevated — `rustup` writes the connecting user's `~/.rustup` tree
the facts read. An unknown `profile` and a `default` given with `present=False`
raise `ValueError` up front, exercised by the pytest suite. The script reads the
inventory named by `--inventory` (validated up front with `validate_inventory`).

::: rustup_toolchains
    options:
      members: []

## Managing cross-compilation targets

The target operation: [`rustup.targets`](../../modules/rustup.md) adds or removes
cross-compilation target triples of one toolchain, gated on the
[`RustupTargets`](../../modules/rustup.md) fact read for exactly the toolchain the
commands mutate — `present=True` adds only the requested triples the fact lacks
(`rustup target add`, one batch), `present=False` removes only the ones it reports
installed (`rustup target remove`). The `+<toolchain>` selector rides where rustup
parses it — as a top-level argument *before* the subcommand (`rustup +stable
target add ...`), the grammar the fact itself follows; omitting `toolchain`
addresses the active toolchain instead. The script assumes rustup is already
provisioned and runs unguarded on every inventory host. It opens with a
`rustup.toolchains` request that ensures a minimal `stable` toolchain exists and
is the default (a target verb needs an installed toolchain to extend, and a
freshly provisioned rustup has none), then adds `aarch64-unknown-linux-musl` to
`stable` with the explicit selector, re-runs the add as a no-op, and removes the
target again with `toolchain` omitted so it acts on the active (`stable`)
default toolchain — exercising both spellings of the operation. That leaves the
toolchain's target list self-restoring. The triple is deliberately the *ARM* musl
one: on the Alpine host `x86_64-unknown-linux-musl` is the toolchain's own host
target, whose removal would leave a rustc with no target at all, while the ARM
triple is foreign everywhere and so round-trips identically on all three
families. A cleanup deploy in a `finally` removes any leftover target if the main
run fails partway, and `--check` stops after the read-only plan. No request is
elevated; the script reads the inventory named by `--inventory`.

::: rustup_targets
    options:
      members: []

## Managing toolchain components

The component operation: [`rustup.components`](../../modules/rustup.md) is the exact
sibling of `rustup.targets` for `rustup component add`/`remove`, gated on the
[`RustupComponents`](../../modules/rustup.md) fact — component names carry their
target suffix verbatim (`rustfmt-x86_64-unknown-linux-gnu` on the gnu families,
`clippy-x86_64-unknown-linux-musl` on Alpine), so the fact reports what rustup
prints and the comparison is name-for-name. That is why this script asks for
`rust-src`: it is the one component rustup's manifest declares
target-independent, so it is listed under its bare name on every family and both
halves of the gate — the add and the removal — actually fire. Requesting the lint
components bare would re-add them on every run and never remove them, and no
single qualified spelling exists across the families. The setup request installs
minimal `stable` and selects it as the default, then the script adds `rust-src`
with the explicit `+stable` selector, re-runs the add as a no-op, and removes it
again (`present=False`) with `toolchain` omitted so it acts on the active
(`stable`) default toolchain — leaving the component list where the setup step
left it. A cleanup deploy in a `finally` removes any leftover component if the
main run fails partway, and `--check` stops after the read-only plan. Same
`+<toolchain>` top-level placement, same unprivileged request, rustup assumed
provisioned, inventory read from `--inventory`.

::: rustup_components
    options:
      members: []
