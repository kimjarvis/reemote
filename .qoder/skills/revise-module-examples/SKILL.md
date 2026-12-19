---
name: revise-module-examples
description: Revise one directory of module examples under examples/modules/<module>/ to the uv standard. Add a required -i/--inventory file path to every example script that reads inventory.json, add a -c/--check dry-run switch to every script that runs a dry plan then an apply run, merge the provisioning and deprovisioning scripts into one standalone provision_<module>.py with -i/--inventory and a required boolean -p/--present (True provisions, False unprovisions supporting software), stop examples calling provisioning scripts, and make each example undo its own host changes. Use when asked to add --inventory or --check to module examples, introduce/rework/merge a provisioning script or retire a deprovisioning script, remove provisioning calls from examples, or make module examples self-restoring. Covers the example scripts, the standalone provisioner, docs/examples/modules/<module>.md, docs/modules/<module>.md, docs/examples.md and the gate set. examples/modules/uv is the canonical completed basis.
---

# Revising a module example directory

Given a directory of module examples (for example `examples/modules/uv`), audit
every script and apply three changes:

1. **Inventory parameter** -- every example that reads the shared inventory takes
   a required `-i` / `--inventory` path.
2. **Check parameter** -- every example that runs a dry plan and then an apply
   run takes a `-c` / `--check` switch that stops after the plan.
3. **Provisioning consolidation** -- the provisioning and deprovisioning scripts
   become one standalone `provision_<module>.py` with `-i`/`--inventory` and
   `-p`/`--present`; example scripts stop calling it and undo their own changes.

`examples/modules/uv` in the current working tree is the completed basis. Read
these before editing and match their shapes exactly (parameter names, help
strings, error handling, docstrings, docs prose):

- `examples/modules/uv/provision_uv.py` -- `inventory_parser()`, `_existing_file`,
  `_boolean`, the `--present True|False` CLI, and the merged provision/deprovision
  docstring.
- `examples/modules/uv/uv_pythons_op.py` -- the plain `--inventory` + `--check`
  pattern (`if args.check: return` after the dry plan).
- `examples/modules/uv/uv_packages_op.py` -- `--check` with a pre-run bootstrap
  (probe with a dry plan, never create or clean the venv in check mode).
- `examples/modules/uv/uv_packages_venv.py` -- self-undoing cleanup in a
  `finally` and a script converted off an inline inventory.
- `docs/examples/modules/uv.md` and `docs/modules/uv.md` -- rendered and
  hand-written documentation shape.

## Scope and non-negotiable rules

- This skill targets `examples/modules/<module>/` and its documentation. Do not
  apply the article convention (`--apply`, `parse_apply_flag`) here: scripts
  under `examples/articles/` are a different surface and keep their own rules.
- Leave behavior unchanged when the new flags are not supplied: `--inventory`
  substitutes the hard-coded file path, and `--check` defaults to `False` so the
  dry-then-apply behavior is exactly what it was before.
- `--check` must make **no host changes**. The dry run still gathers facts over
  SSH; it must never execute a mutating bootstrap, cleanup, or second run.
- The provisioning script owns only **supporting software** (tools, runtimes,
  packages and daemons the module drives but does not install). It is not
  responsible for undoing changes made by example scripts. Each example script
  undoes its own artifacts: delete a transferred/created file, uninstall a
  package it installed, stop/disable a service it started, restore an edit.
- Delete the retired deprovisioning script with the file-delete tool (never a
  shell `rm`) and remove every reference to it in scripts, docs and tests.
- Never use `ruff format`; the gate is `ruff check`.

## Workflow

Copy this checklist and track progress:

```
Revise-module-examples Progress:
- [ ] Step 1: Audit the directory, scripts, docs and tests
- [ ] Step 2: Rework the provisioning script (merge deprovision, add CLI + inventory_parser)
- [ ] Step 3: Add -i/--inventory to every inventory-reading example
- [ ] Step 4: Add -c/--check to every dry-then-apply example
- [ ] Step 5: Remove provisioning calls and make each example self-restoring
- [ ] Step 6: Update docstrings and documentation
- [ ] Step 7: Run the gates and smoke checks
```

### Step 1: Audit the directory, scripts, docs and tests

List `examples/modules/<module>/` and classify every file:

- **Provisioning helper** -- the existing `provision_*.py` (occasionally a
  directory-specific name such as `provision_podman.py`,
  `provision_podman_runtime.py` or `install.py`). If none exists, one will be
  introduced in Step 2. Keep the helper basename directory-unique: never
  `provision.py` or `install.py` for a new file, because the offline example
  harness imports every example in one process and a reused basename resolves
  against the wrong directory. Read the provisioning script for a
  `SUPPORTED_FAMILIES` tuple (e.g. `SUPPORTED_FAMILIES = ("Ubuntu", "Alpine")`);
  record which of Reemote's three families it lists (see Step 6 for the
  matrix's Prohibited markers). If the constant is absent, all families are
  supported.
- **Deprovisioning helper** -- `deprovision_*.py`. It is retired; split its
  contents into supporting-software reversal (moves to `--present False`) and
  example-residue reversal (moves into the example scripts themselves).
- **Example scripts** -- one per fact/operation. Grep for:
  - `Path("inventory.json")` / `"inventory.json"` (library reads **and**
    docstrings/comments);
  - `await run(..., dry=True)` followed by a second `await run(...)` (these get
    `--check`);
  - `from provision_... import ...` and `await provision_...(...)` calls;
  - every host mutation that is not followed by an inverse.
- **Docs** -- `docs/examples/modules/<module>.md`, `docs/modules/<module>.md`,
  `docs/examples.md`, and each script docstring (rendered on the examples page).
  Grep them for `inventory.json`, `provision`, `deprovision`, `--inventory`,
  `--check` and `Run it with`.
- **Tests** -- grep `tests/` for the directory's script names and provisioning
  helper names.

Decide for each example whether it needs inventory only, inventory plus check,
or neither. Decide what is **supporting software** (external tools/packages/
services a bare demo host lacks and the module assumes) versus **example
residue** (artifacts the example's own operations create).

### Step 2: Rework the provisioning script

Merge provisioning and deprovisioning into one file -- the directory's existing
provisioning script, or a new `provision_<module>.py` when none is present (e.g.
a directory that only had `deprovision_<module>.py`, or one with neither).
Follow `examples/modules/uv/provision_uv.py`:

1. **Shared parsing helpers** -- put these in the provisioning script so examples
   can import utility functions without importing the provisioning action:

   ```python
   def _existing_file(value: str) -> Path:
       path = Path(value)
       if not path.is_file():
           raise argparse.ArgumentTypeError(f"not a file: {value}")
       return path


   def _boolean(value: str) -> bool:
       lowered = value.lower()
       if lowered == "true":
           return True
       if lowered == "false":
           return False
       raise argparse.ArgumentTypeError(f"expected True or False, got: {value}")


   def inventory_parser() -> argparse.ArgumentParser:
       """Build the parser shared by the examples for their inventory path."""
       parser = argparse.ArgumentParser()
       parser.add_argument(
           "-i",
           "--inventory",
           type=_existing_file,
           required=True,
           help="inventory file",
       )
       return parser
   ```

   `--inventory` is required, has no default, must name an existing regular
   file, and its help is exactly `"inventory file"`.

2. **Standalone CLI** -- `main(argv: list[str] | None = None)` builds the parser
   with `inventory_parser()`, then adds:

   ```python
   parser.add_argument(
       "-p",
       "--present",
       type=_boolean,
       required=True,
       help="whether <software> should be present (True) or absent (False)",
   )
   ```

   `--present True` (also accepted as `-p True`, `-p=True`, `--present=True`)
   provisions the supporting software; `--present False` (and `-p False`,
   `-p=False`) uninstalls it and returns the hosts to their previous state.
   `--present` is required so a bare invocation exits 2.

   `main` loads the inventory path with `json.loads(...read_text(...))` and
   `validate_inventory(...)`, prints `== Inventory loaded from {inventory_path} ==`
   and the host list, filters to the supported hosts/families, prints a clean
   nothing-to-do line if none match, calls the provision or deprovision helper,
   and catches the typed errors with `ERROR: ...` on stderr and `SystemExit(1)`
   (no traceback). The module remains importable and runnable; its docstring
   shows the `uv run python examples/modules/<module>/provision_<module>.py
   --inventory inventory.json --present True` / `--present False` invocations.

3. **Two halves, one responsibility split**:
   - Provision (`--present True`) installs only the supporting software on the
     supported families, idempotently; deprovision (`--present False`) reverses
     only that installation, idempotently and leaving unrelated/preexisting
     host state alone.
   - Move every *example-residue* cleanup out of the old deprovision script and
     into the example scripts (Step 5). Do not leave example undo inside
     `provision_<module>.py`.
   - If the audit finds no supporting software to install/uninstall, still
     create the provisioning script with `inventory_parser()` and the CLI; its
     provision/deprovision paths are explicit no-ops with a clear message
     rather than invented package operations.

4. **Update the provisioning docstring** -- describe both directions, the
   standalone flags, the fact that examples assume presence and only import
   utility functions such as `inventory_parser()`, and the software's scope.
   It is not rendered on the examples docs page.

### Step 3: Add `-i` / `--inventory` to every inventory-reading example

For every example script that accesses the inventory file:

```python
# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_<module>`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_<module> import inventory_parser
```

Use the provisioning script's actual module name if its basename is
module-specific (e.g. `provision_podman` or `provision_podman_runtime`).

Then in `main`:

```python
async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))
```

- Change `main()` to accept `argv` and parse inside `main`, never at module
  level (the offline harness imports every example, and `main` is called with
  argument lists in tests).
- Replace the hard-coded `Path("inventory.json").read_text(...)` with
  `inventory_path.read_text(...)`, and replace the fixed load message with the
  f-string naming `inventory_path`. Keep the existing `OSError`,
  `json.JSONDecodeError` and `InventoryError` handling unchanged.
- The parser returns a fresh parser each call, so a script can add `--check`
  (Step 4) without affecting other scripts.
- Keep the helper import exactly as above: the offline harness re-imports each
  example with only its own directory on `sys.path`, so it must resolve from
  the script alone. Never import from a sibling module directory.
- Example scripts may import utility functions (such as `inventory_parser`) from
  the provisioning script; they must not import or call its provisioning action
  (Step 5).
- If a script carries an inline inventory (a container demo, for example) and
  its bootstrap is being retired, convert it to the inventory file and
  `--inventory` as `uv_packages_venv.py` does; do not half-convert.

### Step 4: Add `-c` / `--check` to every dry-then-apply example

This applies **only** to example scripts that call `run` twice: first with
`dry=True` and then a real run. Do not add it to the provisioning script, to
fact-only scripts, to scripts with a single `run`, or to `run_waves`-only
scripts with no dry pass (e.g. `uv_packages_venv.py` deliberately has no
`--check`).

Pattern (from `uv_pythons_op.py`):

```python
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    ...
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
```

- The help string is exactly `"Check, dry run"`; `action="store_true"` gives a
  default of `False`.
- With `--check`, the dry run executes (facts are read over SSH and the plan is
  printed) and the following real run is skipped, so no changes are made.
  Without `--check`, behavior is unchanged.
- **Audit every other `run`/`run_waves` call in the script for --check safety.**
  A mutating bootstrap before the dry run or a cleanup in a `finally` after it
  must not run in check mode:
  - If the script bootstraps state before its dry pass (e.g. creates a venv),
    under `--check` probe with `dry=True`, report missing state and return;
    never create, remove, or run cleanup. See `uv_packages_op.py`.
  - A `return` inside a `try` still executes its `finally`; place the
    `if args.check: return` before entering any `try/finally` whose cleanup
    mutates hosts, or guard the cleanup with `if not args.check`.
- Mention the flag in the docstring prose (e.g. "Run the prepare phase to get a
  plan ... (`--check` stops after the plan).").

### Step 5: Remove provisioning calls and make each example self-restoring

- Remove every `await provision_<module>(inventory)` call, its
  `"Provisioning ..."` print block, and any import of the provisioning action.
  Example scripts assume the supporting software is already present; they may
  still import utility functions (`inventory_parser`) from the provisioning
  script.
- Update each docstring that said the example "awaits `provision_<module>`" /
  "provisions first" to say it assumes the supporting software is already
  provisioned: run `provision_<module>.py --inventory inventory.json --present
  True` first. State that the example does not provision it.
- Make each example undo its own actions. For every host change the example
  makes, add the inverse so a run leaves the host restored:
  - a transferred, created, downloaded or edited file -> remove it or restore
    its prior content (`present=False` / restoring transform);
  - a package the example installs -> uninstall it (`present=False`);
  - a service the example starts or enables -> stop and disable it
    (`running=False`, `enabled=False`);
  - a directory, venv, repository entry, key or config fragment it adds ->
    remove it.
  The demo's own subject often already installs then removes; check every
  branch. Anything previously undone only by `deprovision_<module>.py` now
  belongs in the example that created it.
- Prefer a cleanup deploy run after the main deploy, typically in a `finally`
  (see `uv_packages_venv.py`, `uv_packages_op.py`, `uv_venv.py`): a cleanup
  failure must not mask the main failure, and a cleanup failure after a
  successful run exits non-zero. Skip the cleanup in check mode when nothing was
  applied. If an action is genuinely irreversible (for example upgrading
  pre-existing tools), say so in the docstring instead of faking a restore.
- The supporting software installed by `provision_<module>.py` is not a demo
  artifact: examples never uninstall it.

### Step 6: Update docstrings and documentation

- **Every example module docstring**:
  - Add `--inventory inventory.json` to its `Run it with::` invocation, for
    example `uv run python examples/modules/<module>/<script>.py --inventory
    inventory.json` (the run-command gate forbids a bare `python examples/...`).
  - Replace cwd/hard-coded `inventory.json` wording with "the inventory file
    named by `--inventory` (e.g. `inventory.json`)".
  - Replace provisioning-call wording with the standalone `provision_<module>.py
    --inventory inventory.json --present True` prerequisite and the self-undo
    behavior; mention `--check` where the script supports it.
- **`docs/examples/modules/<module>.md`**: describe `provision_<module>.py` as
  the standalone, non-rendered prerequisite/teardown program with required
  `--inventory`/`-i` (help "inventory file", no default) and `--present`/`-p`
  (`True` provisions, `False` uninstalls and restores); state that the examples
  assume the software is present, only import utility functions, and undo their
  own changes. Remove all descriptions of `deprovision_<module>.py`. Add
  `--inventory inventory.json` wherever example invocations or inventory
  reading are described (for example `--inventory inventory.json`, validated up
  front with `validate_inventory`). Update `::: <script>` intros to match the
  docstrings (the docstring is what renders).
- **`docs/modules/<module>.md`** and **`docs/examples.md`**: update every example
  reference that mentions `inventory.json`, provisioning/deprovisioning helpers,
  run commands or the directory's guard/bootstrap story; add `--inventory
  inventory.json` to example commands and correct stale deprovision references.
- **`docs/matrix.md`**: do not hand-edit outcome cells; its rows (including
  retired deprovision scripts) are refreshed by the sweep and
  `update-test-matrix` workflow after live runs. For the `🚫` (U+1F6AB,
  Prohibited) markers, read the module directory's provisioning script for
  `SUPPORTED_FAMILIES` -- a tuple of family names such as
  `SUPPORTED_FAMILIES = ("Ubuntu", "Alpine")`. If the constant is not found,
  assume all host families are supported and add no Prohibited markers.
  Reemote supports exactly three families: `"Alpine"`, `"Ubuntu"` and
  `"RedHat"`. Set `🚫` in every matrix column of each family that is **not**
  listed in `SUPPORTED_FAMILIES` and leave the listed families' outcome cells
  untouched (only supported-family outcomes are `✅`/`❌`/`🕒`/`⚠️`/blank).
  The matrix columns group by family: `Alpine` -> `Alpine 3.22`, `Alpine 3.25`;
  `Ubuntu` -> `Ubuntu 22.04`, `Ubuntu 24.04`, `Ubuntu 26.04`; `RedHat` ->
  `CentOS 9`, `Alma 10.3` (both RedHat-family columns). For example, with
  `SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")`, set `🚫` in the `Alpine 3.22`
  and `Alpine 3.25` columns.

### Step 7: Gates and smoke checks

Run the repository gates independently (capture each exit code; never join with
`&&`):

```bash
.venv/bin/ruff check src tests examples
.venv/bin/python -m pytest -q
.venv/bin/zensical build --strict
```

Zensical has no `--site-dir` flag; to keep the output private when concurrent
builds may share `site/`, copy `zensical.toml` to a temporary config in the
repo root with `site_dir = ".cache/<module>-site"` and pass `-f <temp-config>`.

Also verify the specific contracts:

- `tests/test_examples.py` passes: it imports every example offline, drains
  request factories, enforces hashable `op(...)` arguments, checks that helper
  imports resolve from the script's own directory alone, and requires every
  documented run command to go through `uv`.
- `.venv/bin/python examples/modules/<module>/<script>.py --help` and
  `.../provision_<module>.py --help` exit 0 without connecting; a missing
  `--inventory` file exits 2.
- Grep the directory and docs for leftovers: no `Path("inventory.json")`, no
  `await provision_<module>(`, no `deprovision_<module>` references, no
  `Run it with` missing `--inventory`, and no example script missing a
  self-undo pass.
- Confirm the `docs/matrix.md` Prohibited markers match the provisioning
  script's `SUPPORTED_FAMILIES` (absent constant = all three families
  supported, so no new `🚫` markers): every column of a family not in the
  tuple carries `🚫`, and no column of a listed family does.

## Notes and pitfalls

- Exact help text matters: `inventory file` for `-i/--inventory`, `Check, dry
  run` for `-c/--check`. Use the descriptions above for `-p/--present`.
- `--present` is a boolean argument that takes `True`/`False` (parsed
  case-insensitively); it is `required=True`, so `provision_<module>.py` must
  always be run with both `--inventory` and `--present`.
- `--check` is `store_true`; do not implement it as a value-taking boolean.
- A script with an inline inventory or a `run_waves`-only flow is not a
  dry-then-apply script; keep its shape unless the audit shows it must be
  converted (as `uv_packages_venv.py` was). Never force `--check` onto a script
  whose dry wave would fail against state no earlier step created.
- Keep the example's error contract intact: argparse handles missing/non-file
  inventory and bad `--present` text; the `try` block still converts
  `OSError`/`JSONDecodeError`/`InventoryError` and the library's typed errors to
  an `ERROR:` line and exit 1.
- Do not render the provisioning helper as a `::: provision_<module>` section;
  the docs page says it is not rendered here.
- When editing long docstrings and docs, anchor on short unique phrases and
  re-read the region afterwards; a missed docstring sentence breaks the
  `zensical build --strict` gate and the byte-pinned prose tests.
