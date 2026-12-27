# Module examples: apt

Scripts under `examples/modules/apt/` demonstrate only the apt operation
forms not already covered by the live fixtures under
`tests/fixtures/live/apt/` — every apt fact and the remaining operation paths
already have live scenarios there. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

Every example reads its inventory from the required `--inventory` / `-i`
path — an existing regular file, parsed with `json.loads` and validated up
front with `validate_inventory`, so a malformed file fails before any host is
materialized. The examples that run a dry plan and then an apply run also
accept `--check` (`-c`) to stop after the plan without touching any host.
Requests carry `when=is_ubuntu` — a stable module-level predicate reading
only the static `host.family` inventory data, so both deploy phases reach
the same skip decision. The driver skips a rejected request without
materializing it: neither its commands nor the facts behind them run on a
non-Ubuntu host, and plan and log render `[skipped: when guard is_ubuntu]`.
The inventory file holds hosts in the `Ubuntu` family alongside hosts in
other families, so each run targets the Ubuntu hosts and visibly skips every
other one.

The supporting software the module drives but does not install
(`software-properties-common`, which owns `apt-add-repository` for `apt.ppa`)
is owned by the standalone, non-rendered `provision_apt.py`. It takes a
required `--inventory` / `-i` path (help `inventory file`, no default) and a
required boolean `--present` / `-p` (`True` provisions, `False` uninstalls
and restores), scoped to `SUPPORTED_FAMILIES = ("Ubuntu",)`. The examples
assume that software is present — run
`uv run python examples/modules/apt/provision_apt.py --inventory inventory.json --present True`
first and `--present False` afterwards — and only import utility functions
such as `inventory_parser()` from the helper. The fact scripts and the
reversible operation forms (keyring, repository and sources-file writes,
package install/removal, hold changes, repairs) are exercised by the live
fixtures under `tests/fixtures/live/apt/`, so the scripts kept here are the
state-changing or irreversible runs that make no restoring pass:
`apt_update.py` (refreshes the package lists), `apt_upgrade.py`,
`apt_dist_upgrade.py` and `apt_clean.py`; `apt_build_dep.py` removes its
temporary `deb-src` source file but leaves the build dependencies it
installed.

## Refreshing the package lists

The standalone form of `apt.packages`' `update=True` prefix:
`apt.update` mirrors the baseline's `apt.update`, refreshing the package lists
with the bare `apt-get update` — no non-interactive wrapper, since
`update` asks no questions. By default it is **non-idempotent**: it reads no
fact and always reports a change. The live fixtures cover that default
refresh, so the script yields only the live-uncovered form: a request with
`cache_valid_time=300`. `cache_valid_time` (Ansible's `apt` module option of
the same name) gates that yield on the
[`AptUpdateStamp`][reemote.modules.apt.apt.AptUpdateStamp] fact — the mtime of
`/var/lib/apt/periodic/update-success-stamp`, which `apt-get update` itself
touches on success — so a stamp at most `cache_valid_time` seconds old
(compared against the controller's UTC clock) returns with reason `apt update
skipped, cache is fresh` and no change is reported, making the operation
idempotent within that window; when the stamp is stale (or missing) it
refreshes the lists; `0` (the default) keeps the always-update behaviour, and
a missing or unreadable stamp counts as stale. The baseline's `cache_time`
keyword is still absorbed by `**kwargs` with no effect — the first-class
spelling is `cache_valid_time`, matching Ansible. The refresh rides under
`sudo` (writing the root-owned `/var/lib/apt` state needs root).

::: apt_update
    options:
      members: []

## Upgrading all packages

The standalone form of `apt.packages`' `upgrade=True` prefix:
`apt.upgrade` mirrors the baseline's `apt.upgrade`, gated by the
`SimulateOperationWillChange`
fact — an `upgrade --dry-run` whose `N upgraded, N newly installed, N to
remove and N not upgraded.` summary line decides whether the real upgrade
would do anything. All-zero counts are a no-op; a failed simulation (no
summary line, `None`) runs the real command anyway, the baseline's fallback.
Unlike `dist-upgrade`, a plain `upgrade` never installs new dependencies
or removes conflicting packages. Where the baseline's operation also takes an
`auto_remove` parameter, reemote drops it in favour of the standalone
`apt.auto_remove` operation — the same split `apt.dist_upgrade` made — so this
operation never passes `--autoremove`. The upgrade rides under `sudo`
(upgrading needs root; the dry-run itself does not), and the script yields
the same request twice — the second is a no-op in the apply phase once the
first upgrade left nothing more to do, because the fresh per-step fact
cache re-simulates against the upgraded state (in the prepare phase, where
nothing is sent, both plan as changes). Yielding `apt.update` then
`apt.upgrade` in one deploy composes the classic refresh-then-patch flow.

::: apt_upgrade
    options:
      members: []

## Upgrading all packages with dist-upgrade

The whole-machine upgrade: `apt.dist_upgrade` mirrors the baseline's
`apt.dist_upgrade`, gated by the
`SimulateOperationWillChange`
fact — a `dist-upgrade --dry-run` whose `N upgraded, N newly installed,
N to remove and N not upgraded.` summary line decides whether the real
upgrade would do anything. All-zero counts are a no-op; a failed simulation
(no summary line, `None`) runs the real command anyway, the baseline's fallback.
Unlike a plain `upgrade`, the `dist-upgrade` may also install new
dependencies and remove conflicting packages — the simulation counts those
too. Where the baseline's operation also takes an `auto_remove` parameter,
reemote splits that into the standalone `apt.auto_remove` operation, so this
operation never passes `--autoremove`. The upgrade rides under `sudo`
(upgrading needs root; the dry-run itself does not), and the script yields
the same request twice — the second is a no-op in the apply phase once the
first upgrade left nothing more to do, because the fresh per-step fact
cache re-simulates against the upgraded state (in the prepare phase, where
nothing is sent, both plan as changes).

::: apt_dist_upgrade
    options:
      members: []

## Cleaning cached package files

Ansible's `clean: yes` maps to the standalone `apt.clean` operation; its
`autoclean: yes` sibling and the other cache/repair operations
(`apt.autoclean`, `apt.auto_remove`, `apt.fix_broken`) are covered by the live
fixtures under `tests/fixtures/live/apt/`. `apt.clean` runs `apt-get clean`,
removing every retrieved package file from apt's archives, including
`partial`; it does not uninstall packages.

`apt.clean` remains **stateless**, matching Ansible's standalone clean step: it
always reports a change when requested. The command needs root and runs under
`sudo`. Yield it before a package request to reproduce Ansible's pre-install
cleanup ordering, or use it as an independent cleanup step.

::: apt_clean
    options:
      members: []

## Installing a source package's build dependencies

The build-dependency operation: `apt.build_dep` maps Ansible's
`state: build-dep` onto reemote's standalone-operation model. It reads the
`SimulateOperationWillChange` fact for `apt-get build-dep <package> --dry-run`
and runs the real command only when apt proposes changes, so a converged host
is a no-op; a simulation that yields no package counts (`None`) runs the real
command anyway, the baseline's fallback. When `update_cache=True` requires a
refresh, the real build-dependency command follows it without simulating
against the stale pre-refresh indexes; `cache_valid_time` can skip the refresh
while apt's update stamp is fresh, in which case the normal dry-run gate
applies. The install rides under `sudo`, and the script yields the same request
twice — the second is a no-op in the apply phase once the build dependencies
are present.

Build-dependency resolution reads source-package metadata, so the target needs
source repositories (`deb-src`) enabled and the operation does not rewrite apt
sources — without one `apt-get build-dep` fails with
`E: You must put some 'deb-src' URIs in your sources.list`, and the simulation
above has no counts to read. The example therefore installs its own
prerequisite: an `apt.sources_file` request writes
`/etc/apt/sources.list.d/ubuntu-src.sources` declaring `types=("deb-src",)` for
the archive suite and component `hello` is built from — the source type only,
because the release's own `ubuntu.sources` already configures the binary index —
with `signed_by` the archive keyring path the host already trusts (a path, so
nothing is fetched or installed) and `update_cache=True`, so the appended
`apt-get update` fetches the source indexes before the build-dependency step
reads them. That request is yielded twice as well, and is idempotent on the
[`AptSources`][reemote.modules.apt.apt.AptSources] comparison
`apt.sources_file` gates on: the apply phase writes on the first and plans
nothing on the second, refresh included, since an `AptUpdateCommand` follows
only a real change. In the prepare phase nothing has been written yet, so there
both build-dependency lines plan as
`changed: build-dependency simulation failed, will run anyway` — the fallback —
while the apply phase, after the source index has been fetched, reports real
package counts on a host that lacks them. A fifth request then removes the file
again (and refreshes, so the source indexes go with it), so the example is
*self-restoring*: the shared-host sweep keeps the apt sources it started with,
and `apt.build_dep` deliberately leaves the build dependencies it installed.

::: apt_build_dep
    options:
      members: []
