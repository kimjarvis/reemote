# Module examples: ruff

Scripts under `examples/modules/ruff/` — one per fact or operation of the
[`ruff`](../../modules/ruff.md) module. See the
[Examples overview](../../examples.md) for the shared "connects for real"
warning and error-reporting contract.

The examples read the project-root `inventory.json`, validate it, and use the
public `Host`, `gather_fact`, `op`, and `run` APIs. **Host prerequisite:** the
demo hosts ship no Ruff in apt, dnf or apk, so eight of the nine scripts await
`provision_ruff` from the sibling `provision_ruff.py` before their own logic — it
installs uv on every family the way the [`uv` examples](uv.md) do (the `astral-uv`
snap on Ubuntu and RedHat, the `uv` apk on Alpine), then installs Ruff through
`uv tool install`, so the version and path facts and the lint, format and fix
operations run against a real binary instead of exiting 127. The scripts carry no
family guard, because uv and Ruff install on all three families. Only
`ruff_config.py` skips provisioning — it writes a TOML file through
`files.install` and invokes neither tool. After installing Ruff the helper also
seeds two demo trees under the login home, because Ruff's *default* rules already
include the isort `I` group -- an unsorted import is a plain `ruff check` finding
just as much as a `ruff fix` one, so the read-only gate and the fixer cannot share
a path. `$HOME/src/reemote_demo.py` is clean under the default rules yet left in a
quote and call style the formatter normalises, so `ruff check` over `src` passes
while `ruff format` over `src` has a real rewrite to converge on. The separate
`$HOME/src_demo/fixable.py` carries the fixable `F401`/`I001` findings that
`ruff fix` and `ruff_check_issues` address, so those two demonstrate a real fix and
a populated diagnostics array without ever entering the check path. Adjust the
example paths for the application being managed.

## Reading the Ruff version

`RuffVersion` runs a guarded `ruff --version` and returns the version token, or
`None` when the executable is unavailable. The script gathers it across the
inventory and prints each answer as JSON.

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
normal finding exit status. The script gathers diagnostics for `src_demo` and prints
the structured result, including rule codes, locations, messages, and fix
metadata.

::: ruff_check_issues
    options:
      members: []

## Reading formatting differences

`RuffFormatDiff` runs `ruff format --check --diff`. An empty string means the
selected files already match Ruff's formatter; otherwise the fact returns the
unified diff.

::: ruff_format_diff
    options:
      members: []

## Installing or removing Ruff

`ruff.installed` reconciles presence and an optional exact version. The script
pins Ruff through `uv tool install --force`, repeats the request to demonstrate
idempotence, then removes it and repeats the removal.

::: ruff_installed
    options:
      members: []

## Managing Ruff TOML configuration

`ruff.config` serializes hashable tuple-of-pairs configuration and delegates the
write to `files.install`. The example writes a small `ruff.toml`, repeats the
request as a no-op, and removes the file again.

::: ruff_config
    options:
      members: []

## Applying automatic lint fixes

`ruff.fix` first gathers diagnostics and runs `ruff check --fix` only when a
safe fix is applicable. The example enables `F401` and `I001` over the seeded
`src_demo` tree, applies fixes, then repeats the request so the second pass is a
no-op after the first apply.

::: ruff_fix
    options:
      members: []

## Formatting source files

`ruff.format` gathers the formatting diff and writes only when files differ.
The example formats `src`, then repeats the request to demonstrate convergence.

::: ruff_format
    options:
      members: []

## Enforcing a lint gate

`ruff.check` is read-only: clean diagnostics yield no commands, while a
remaining diagnostic raises `OperationError` during preparation. The example
re-seeds and checks the clean `src` tree, so the read-only gate passes.

::: ruff_check
    options:
      members: []
