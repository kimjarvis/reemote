# Module examples: apk

Scripts under `examples/modules/apk/` — focused examples for the
[`apk`](../../modules/apk.md) module covering the behaviours the live fixtures
do not already demonstrate. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The read-only fact-gathering examples (`apk_apk_upgradable.py` reading
`ApkUpgradable` with default flags and with all three flags set, and
`apk_apk_package.py` reading `ApkPackage` for a package whose dependency and
provides lists are populated, both over `gather_fact`) are not rendered here —
they read a single fact, and the facts themselves are documented on the
[`apk` module page](../../modules/apk.md). The other apk facts and the
operation forms not shown below are exercised by the live fixtures under
`tests/fixtures/live/apk/`.

The standalone `provision_apk.py` helper keeps `SUPPORTED_FAMILIES = ("Alpine",)`:
its `--present True` and `--present False` runs are explicit no-ops because
`apk` ships with Alpine, and the examples and read-only scripts only import
its `inventory_parser` utility (never a provisioning action). Every script
takes a required `-i/--inventory` file path (e.g. `inventory.json`), validated
up front with `validate_inventory`; every dry-then-apply example also supports
`-c/--check`, which prints the plan and stops without touching any host. The
examples assume `apk` is present, skip every host outside the `"Alpine"`
family through `when=is_alpine`, and target every Alpine host in the
inventory.

## Installing packages

The package operation: `apk.packages` installs (or with `present=False`
removes) packages by name, reading the
[`ApkInstalledPackages`][reemote.modules.apk.apk.ApkInstalledPackages] fact
(a list of `ApkPackageVersion` entries, grouped by `name` and compared on the
entries' `version`s) for version-pin idempotence — a `<pkg>=<version>` pin
counts as present when an installed version satisfies it, verbatim for a
literal pin (the baseline's `ensure_packages` version match) or by `fnmatch`
for a wildcard pin such as `curl=8*` (issue #81, mirroring the
[`apt.packages`][reemote.modules.apt.apt.packages] fix for #41 and the
[`dnf.packages`][reemote.modules.dnf.dnf.packages] one for #80; never a
name-only match), so re-running is a no-op. apk's CLI has no glob syntax, so a
wildcard pin is emitted in apk's own prefix grammar — `curl=8*` reaches the
host as `apk add 'curl~8'` — while the request keeps the internal
`<pkg>=<version>` spelling. A wildcard whose prefix ends in punctuation (such
as `curl=8.*` rendering `curl~8.`) is rejected by apk-tools 3 as an invalid
world dependency, so the example uses the prefix-shaped `=8*` spelling.
`latest=True` additionally upgrades each requested installed, *unpinned* name
with `apk upgrade <names>` (the baseline's legacy blind upgrade of the
requested names; a wildcard pin is still a pin, so it stays out of that set).
apk never prompts, so the
commands carry no `-y` flag, unlike the apt and dnf package examples. Where
the baseline's `apk.packages` also takes
`update`/`upgrade` options that prefix a whole-system `apk update` /
`apk upgrade`, reemote drops both from this operation: use the standalone
[`apk.update`](../../modules/apk.md) and [`apk.upgrade`](../../modules/apk.md)
operations below instead. Two apk-native install
modifiers ride on the add/upgrade verbs: `no_cache` adds `--no-cache` (bypass
the package cache entirely) and `no_scripts` adds `--no-scripts` (skip
post-install triggers and scriptlets); both flow into the `latest` upgrade
path too, are ignored by the removal direction, and are a deliberate apk-only
asymmetry (apt's `no_recommends`/`allow_downgrades` and dnf's `nobest` are the
closest cousins, but neither tool exposes a cache-bypass or script-skip flag).

The script covers the request forms live fixtures do not already demonstrate:
a tuple naming two packages (`htop` and `tree`) installed in one request, a
wildcard pin on `curl` with `no_cache=True` and `no_scripts=True` together
(yielded only when `curl` was absent from the pre-run snapshot, so an
already-installed `curl` is never upgraded), and the removal direction with
`present=False` for the packages the example installed itself. A pre-run
`ApkInstalledPackages` snapshot tells the script which packages it installed
itself, so the deploy and a `finally` cleanup remove only those — anything
already installed stays in place — leaving the deploy self-restoring and the
cleanup a safety net for a partial deploy. Installing
writes to the root-owned apk database, so the requests are flagged `doas=True`
and the driver elevates the commands — `doas` rather than `sudo` because the
Alpine host ships no `sudo` (a `sudo apk add` would fail with exit 127 before
reaching `apk`), and `doas` is passwordless, so the host needs a
`permit nopass` rule in `/etc/doas.conf`.

The inventory is read from the file named by `--inventory` (e.g.
`inventory.json`), validated up front with `validate_inventory`, and every
request carries `when=is_alpine` — the request-level counterpart of the `when`
guard the
[`composed_when_guard`](../core/composition.md) demonstration shows
for the RedHat family. The predicate reads only static inventory data
(`host.family`) and is a stable module-level function, so both phases reach the
same decision; the driver skips a rejected request without materializing it,
so on a non-Alpine host neither the `apk` commands nor the
`ApkInstalledPackages` fact behind them run, and plan and log render
`[skipped: when guard is_alpine]` in the request's lockstep slot. That skip
is visible on every run: the shared `inventory.json` holds Alpine hosts
alongside hosts in other families, so the run installs and removes on the
Alpine hosts and skips every other one. The read-only fact examples guard
differently by necessity: `gather_fact` takes no
`when` parameter, so their predicate filters the host list before the
fan-out. `--check` stops after the dry plan without touching any host.

::: apk_packages
    options:
      members: []

## Refreshing repository indexes

The refresh operation: `apk.update` runs `apk update` to download repository
indexes, optionally with `--no-cache` to bypass `/var/cache/apk` entirely. It is
stateless like the default mode of `apt.update`: every invocation reports a
change and yields the command, so a repeated request is *not* a no-op. Sequence
it before `apk.packages` or `apk.upgrade` when an install needs newly published
repository metadata; it is not an implicit prefix of either operation.

The script yields the same default refresh request twice, demonstrating that
stateless behavior rather than convergence — a repeat the single-pass live
fixtures do not cover. All requests carry `doas=True` and `when=is_alpine`, so
only the inventory's Alpine hosts refresh their root-owned package cache. The
example makes no lasting host change, the standalone provision helper is an
explicit no-op (`apk` ships with Alpine), and `--check` stops after the plan.

::: apk_update
    options:
      members: []

## Upgrading the whole system

The upgrade operation: `apk.upgrade` upgrades every installed package, but
first reads the public
[`ApkUpgradable`][reemote.modules.apk.apk.ApkUpgradable] fact, which runs a
read-only `apk upgrade --simulate` using the same `available`, `no_cache` and
`no_scripts` flags as the real command. Action rows in the simulation mean the
real upgrade is needed; a successful `OK:` footer with no action rows makes the
request a no-op. If the simulation has no `OK:` footer, the fact returns `None`
and the operation runs the real command anyway so apk's genuine error is
reported.

`available=True` matches `community.general.apk`: apk may replace, downgrade or
remove packages whose installed versions are no longer available. Without it,
the default upgrade keeps apk's normal version-selection rules. The script
yields the same default request twice: in the prepare phase both plan as
changes, while the apply phase upgrades on the first and reports the second as
a no-op once the fresh per-step simulation sees a converged system. A third
request sets `available=True`, `no_cache=True` and `no_scripts=True` together
so the flagged simulation and reconciliation path is exercised. Upgrading the
whole system is genuinely irreversible and has no cleanup pass; the standalone
`provision_apk.py --inventory inventory.json --present True` prerequisite is
an explicit no-op (`apk` ships with Alpine), and `--check` stops after the dry
plan. The requests carry `doas=True` and `when=is_alpine`; only the real
upgrade is elevated, not the read-only simulation.

::: apk_upgrade
    options:
      members: []

## Managing a virtual package group

The virtual-package operation: `apk.virtual` creates (or with `present=False`
removes) an apk *virtual package* group — a reemote original with no baseline
counterpart. Alpine's `apk add -t <tag> <packages>` records a temporary virtual
package `<tag>` depending on `<packages>` in `/etc/apk/world`, so a build step
can pull in a toolchain and later tear the whole group down with a single
`apk del <tag>`. The operation reads the
[`ApkExplicitPackages`][reemote.modules.apk.apk.ApkExplicitPackages] fact for
world-name idempotence — the group is present exactly when `<tag>` appears
as an entry name in the world — so re-running is a no-op. The script wraps a
compile in the classic Alpine pattern: create a `.build-deps` multi-member
group and a second single-member `.single-dep` group whose member is passed as
a bare string, then remove both — the `packages` forms live fixtures do not
already demonstrate, and the teardown exercises `present=False` on existing
groups rather than only the absent no-op. A pre-run `ApkExplicitPackages`
snapshot records which managed tags the host already carried; a pre-existing
tag is left untouched in both directions, because the fact reports world names
only and not a virtual group's member list, so its membership could not be
restored. A `finally` cleanup removes the tags this run created again as a
safety net if the deploy fails partway, leaving the example self-restoring. The
group's members are the lightweight `tcc` + `musl-dev` + `make` toolchain —
`tcc` (the Tiny C Compiler, ~25 KiB) is a real C compiler used here in place
of `gcc`, whose ~159 MiB installed size does not fit the small demo Alpine
host's disk (the earlier `gcc` member failed with "No space left on device");
the create-then-tear-down mechanics are identical for any member set. Creating
and removing both write the root-owned apk database and world file, so the
requests are flagged `doas=True` and the driver elevates the commands — `doas`
rather than `sudo` because the Alpine host ships no `sudo` (a `sudo apk add
-t` would fail with exit 127 before reaching `apk`) and `doas` is
passwordless, so the host needs a `permit nopass` rule in `/etc/doas.conf`.

Like the other apk examples, this script reads the inventory file named by
`--inventory` (validated up front with `validate_inventory`) and every request
carries `when=is_alpine`, so on a non-Alpine host neither the `apk add
-t`/`apk del` commands nor the `ApkExplicitPackages` fact behind them run —
the driver skips each request without materializing it and plan and log render
`[skipped: when guard is_alpine]`. Since the shared inventory holds Alpine
hosts alongside hosts in other families, each run creates and removes the
groups on the Alpine hosts and skips every other one. The standalone
provision helper is an explicit no-op (`apk` ships with Alpine), and
`--check` stops after the dry plan without applying or cleaning up.

::: apk_virtual
    options:
      members: []

## Holding packages back from upgrades

The hold operation: `apk.hold` pins packages back from upgrades — the apk
counterpart of [`apt.mark`](../../modules/apt.md), and a reemote original
(the baseline ships no apk hold). apk has no `apt-mark` verb; it holds a package
by writing a version *constraint* into `/etc/apk/world`, so `present=True`
re-adds it with `apk add <pkg>=<version>` and `present=False` re-adds the
bare `apk add <pkg>`, rewriting the world line without a bound so the
package stays installed and only the pin goes. The operation reads the
[`ApkHeldPackages`][reemote.modules.apk.apk.ApkHeldPackages] fact
(a list of `ApkPackageVersion` entries, looked up by `name` and compared on
the entry's `version` — the world constraint verbatim) for
version-aware idempotence — a name is held exactly
when its world constraint matches the wanted pin, so re-running is a no-op
and re-pinning to a *different* version is detected. With `version` omitted,
each name is pinned to its currently installed version (`ApkInstalledPackages`'
newest); pass `version` to pin to an explicit constraint (`1.2.3-r0`,
`~1.2`, `<2.0`) or to pin a package that is not yet installed — the constraint
must be satisfiable by the repository, so the demo pins `openssl` (absent on
the host) with `>=3.0`, which the repo's 3.5.x satisfies, rather than an
`~3.3` pin that would fail with "unable to select packages". The script
covers the forms live fixtures do not already demonstrate: a tuple holding two
core packages at their installed versions, a bare-string `openssl` pin with an
explicit constraint, and a multi-package release of all three holds. A
pair of pre-run facts (`ApkInstalledPackages` and `ApkHeldPackages`) records
what was installed and which holds already existed: the deploy and a `finally`
cleanup remove `openssl` only when the example installed it itself and restore
any prior hold the release-all dropped, so the example is self-restoring and
the cleanup is a safety net for a partial deploy. Holding and releasing both
write the root-owned apk database and world file, so the requests are flagged
`doas=True` and the driver elevates the commands — `doas` rather than `sudo`
because the Alpine host ships no `sudo` (a `sudo apk add` would fail with exit
127 before reaching `apk`) and `doas` is passwordless, so the host needs a
`permit nopass` rule in `/etc/doas.conf`.

Like the other apk examples, this script reads the inventory file named by
`--inventory` (validated up front with `validate_inventory`) and every request
carries `when=is_alpine`, so on a non-Alpine host neither the `apk add` pin
commands nor the `ApkHeldPackages` and `ApkInstalledPackages` facts behind
them run — the driver skips each request without materializing it and plan
and log render `[skipped: when guard is_alpine]`. Each run therefore pins and
releases on the inventory's Alpine hosts and skips the hosts in the other
families. The standalone provision helper is an explicit no-op (`apk` ships
with Alpine), and `--check` stops after the dry plan without applying or
cleaning up.

::: apk_hold
    options:
      members: []
