# Module examples: ruff

Scripts under `examples/modules/ruff/` — one per fact and one per operation of
the [`ruff`](../../modules/ruff.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and the error-reporting contract every script follows.

The provisioning helper (`provision_ruff.py`) is not rendered here — it is the
standalone prerequisite and teardown program, not a per-fact demonstration. It
is run separately from the examples with a required inventory file
(`--inventory`, `-i`, help "inventory file", no default) and a boolean desired
state (`--present`, `-p`): `--present True` (also `-p=True`) provisions Ruff,
and `--present False` (also `-p=False`) uninstalls it and returns the hosts to
their previous state. The scripts below assume Ruff is already present on their
hosts and do not provision it themselves; they only import utility functions
such as `inventory_parser()` from the helper, read the inventory file named by
`--inventory` (for example `inventory.json`, validated up front with
`validate_inventory`), and undo their own changes.

When provisioning, the helper makes `uv` available on every supported family —
the `astral-uv` snap on Ubuntu and RedHat, where Enterprise Linux first installs
EPEL's `snapd` RPM, enables its units and drops a guarded `uv` wrapper on
`/usr/sbin` plus a `/snap` symlink, and the `uv` apk from `community` on Alpine
— and then installs a pinned Ruff through
`ruff.installed(version="0.17.2", installer="uv")`, so the version and path
facts and the lint, format and fix operations run against a real binary instead
of exiting 127. Because `uv tool install` puts `ruff` in the connecting user's
`~/.local/bin`, which is off the non-login SSH PATH on the Ubuntu and Alpine
demo hosts, a guarded final step symlinks
`~/.local/share/uv/tools/ruff/bin/ruff` into `/usr/local/bin/ruff` only where
`command -v ruff` fails (with `sudo` on Ubuntu/RedHat and passwordless
`doas -n` on Alpine). Every step is idempotent, and an inventory entry of an
unrelated family is left alone.

When deprovisioning (`--present False`), the helper removes Ruff while `uv` and
the PATH symlink still resolve, then removes the guarded symlink and the uv
user-data trees, then reverses each family's uv carrier: Ubuntu keeps its
image-owned `snapd` and removes the `astral-uv` snap; Alpine deletes the `uv`
apk; RedHat removes the snap, stops and disables the snapd units, removes
`snapd` and `epel-release`, and deletes the `/usr/sbin/uv` wrapper and `/snap`
symlink. The helper is responsible only for the supporting software, not for
undoing every change made by the examples: each example stages its own
disposable `/tmp` project or configuration and removes it again in a `finally`
cleanup deploy, and `ruff_installed.py` restores the pinned Ruff in its cleanup.

Recommended installation per OS family (the official channels, for reference;
the helper pins one version across the fleet through uv):

* **Ubuntu** — Astral's standalone installer
  (`curl -LsSf https://astral.sh/ruff/install.sh | sh`) or `uv` / `pipx` /
  `pip`; Ubuntu publishes no official apt repository for Ruff, and snap or a
  third-party apt repository are alternatives.
* **RedHat** (RHEL / AlmaLinux / Rocky / CentOS Stream) — Astral's standalone
  installer or `uv` / `pipx` / `pip`; there is no official dnf/yum Ruff package,
  and snap is an alternative where snapd is enabled.
* **Alpine** — `apk add ruff` from the `community` repository (musl target), or
  the standalone installer / `uv` / `pipx` / `pip` for the latest upstream
  release.

Adjust the staged example paths and rule choices for the application being
managed.

## Reading the Ruff version

`RuffVersion` runs a guarded `ruff --version` and returns the version token, or
`None` when the executable is unavailable. The script gathers it across the
inventory and prints each answer as JSON. It is read-only, so it needs no
cleanup.

::: ruff_version
    options:
      members: []

## Locating the Ruff executable

`RuffPath` uses the shell's `command -v` lookup and returns the first executable
path, or `None`. This distinguishes system, virtualenv, `uv tool`, and `pipx`
placements without assuming an installer layout.

::: ruff_path
    options:
      members: []

## Reading lint diagnostics

`RuffCheckIssues` runs `ruff check --output-format json` and accepts Ruff's
normal finding exit status. The script stages a disposable `/tmp` project
holding an unused `sys` import (`F401`) and an unused local assignment (`F841`)
and gathers the fact four times to exercise every argument: the default rules
over a relative path resolved through `cwd`; `select=("F401",)`;
`ignore=("F401",)`, which leaves the `F841` finding; and a `config` file selecting
only `F401`. The staged config is named `issues.toml` rather than `ruff.toml` so
Ruff does not auto-discover it and change the default gather. It prints the
structured diagnostics, including rule codes, locations, messages, and fix
metadata, and removes the staged project in `finally`.

::: ruff_check_issues
    options:
      members: []

## Reading formatting differences

`RuffFormatDiff` runs `ruff format --check --diff`. An empty string means the
selected files already match Ruff's formatter; otherwise the fact returns the
unified diff. The script stages a single-quoted module under `/tmp` and gathers
the fact twice: with default settings (a non-empty unified diff that rewrites
the quotes) and with a `config` file setting `quote-style = "single"` (already
formatted). Both use a relative path resolved through `cwd`.

::: ruff_format_diff
    options:
      members: []

## Installing or removing Ruff

`ruff.installed` reconciles presence, an optional exact version, and an optional
`bin_dir` placement assertion. The example installs pinned Ruff through `uv`,
repeats the request to demonstrate idempotence, re-asserts a deliberately wrong
`bin_dir` to exercise the placement mismatch that forces one reinstall, removes
Ruff, repeats the removal, and restores the pinned tool. `--check` stops after
the read-only dry plan and makes no host changes; a cleanup deploy in `finally`
restores the provisioned Ruff if the main cycle stopped early.

::: ruff_installed
    options:
      members: []

## Managing Ruff TOML configuration

`ruff.config` serializes hashable tuple-of-pairs configuration and delegates the
write to `files.install`, with a `files.file` metadata pass when the content is
unchanged. The example writes a `/tmp` configuration covering scalars, nested
`lint` and `format` tables, arrays, and per-file ignores, repeats the request as
a no-op, tightens the mode from `0644` to `0600` to exercise metadata-only
convergence, repeats that no-op, then removes the file and repeats the removal.
`--check` stops after the read-only dry plan; a cleanup deploy in `finally`
removes the file again if the main cycle stopped early. It needs neither `uv`
nor `ruff`.

::: ruff_config
    options:
      members: []

## Applying automatic lint fixes

`ruff.fix` first gathers diagnostics and runs `ruff check --fix` only when a
safe (or, with `unsafe_fixes=True`, unsafe) fix is applicable. The script stages
a disposable `/tmp` project with a safe `F401`/`I001` module and an unsafe
`F841` module plus a config selecting `F841`; the deploy exercises `paths`,
`select`, `ignore`, `config`, `cwd` and `unsafe_fixes` — applying only `F401`
(ignoring `I001`), gating the unsafe fix with `unsafe_fixes=False` (a no-op),
applying it with `unsafe_fixes=True`, and repeating each to show convergence.
`--check` probes the staged project read-only and stops after the dry plan; a
cleanup deploy in `finally` removes the staged tree. The project is bootstrapped
from scratch on each run, so a later run starts from the same staged sources.

::: ruff_fix
    options:
      members: []

## Formatting source files

`ruff.format` gathers the formatting diff and writes only when files differ.
The script stages a disposable `/tmp` project with an already-formatted module,
an unformatted module and a single-quote config. The deploy exercises `paths`,
`config`, `cwd` and `check_only`: the formatted module passes a `check_only=True`
gate, the unformatted module is formatted, and the repeat is a no-op. A separate
read-only gate deploy then re-checks `check_only=True` on the newly formatted
module during apply, since a single deploy prepares every operation against
pre-apply state. `--check` probes the staged project read-only and stops after
the dry plan; a cleanup deploy in `finally` removes the staged tree.

::: ruff_format
    options:
      members: []

## Enforcing a lint gate

`ruff.check` is read-only: clean diagnostics yield no commands, while a
remaining diagnostic raises `OperationError` during preparation. The script
stages a disposable `/tmp` project with a lint-clean module, a long-line module
and a config selecting `E501`, then runs four passing gates covering `paths`,
`cwd`, `select`, `ignore` and `config`: the clean module under default rules; the
long-line module restricted by `select=("F401",)`; the same module with
`ignore=("E501",)` overriding the config's `E501` selection; and the clean
module under the config. `--check` probes the staged project read-only and stops
after the dry plan; a cleanup deploy in `finally` removes the staged tree.

::: ruff_check
    options:
      members: []
