# Triage-fixture reference: harness rules, recipes, and findings log

Read this before rewriting fixture cases. Everything below is verified against
`reemote-testing` at tag `v0.1.1` (`0085dbe`) and `reemote` branch `fixture-harness`.

## 1. Exact `reemote_testing` behavior (v0.1.1)

### Fact tests (`reemote_testing/facts.py`)

- Import target is `(target_name or fact_path)` split with `.rsplit(".", 1)` on
  `reemote.modules.<module>`; `fact_path` is used only for `safe_name` prefixes.
  `tests_folder` is passed straight to `TestGenerator` — decoupled from the path.
- `arg` parsing (`_split_args`): missing/`null` or list → positional args; a
  `dict` → keyword args (`pos=[], kw=arg`); scalar → `[arg]`.
  - Note: for callable `command` attributes, `_make_command` receives
    `test_data.get("arg", [])` directly (NOT the normalized `kw`): a `dict` calls
    `command(**arg)`, a list calls `command(*arg)`, anything else calls
    `command(arg)`. A fact with `arg: null` and a callable `command()` with no
    defaults will raise `TypeError` unless `arg` is set or omitted safely — probe it.
- `_process_call_signature` strips only a leading parameter literally named
  `host` and `bind_partial(*pos, **kw)` validates arguments (raises on bad kwargs).
- Command check: `computed_command` comes from callable `fact_cls.command` or
  string `fact_cls.COMMAND`. If present, fixture `"command"` (if given) must equal
  `computed_command` with **exact string equality** (no `.strip()`).
  `FixtureHost` seeds `shell_results[primary_command]` from `output` (list joined
  by `"\n"`, str as-is, `None` -> `""`), `exit_status` (default 0) and `stderr`.
  After `process`, if `host.ran_shells` is non-empty, `host.ran_shells[0]` must
  equal `primary_command` — facts running a second shell first will fail here.
  A fact with no `command`/`COMMAND` and no `"command"` in the fixture skips the
  shell check and warns (`No command set for test`); set `"command"` whenever
  `process` runs `host.run_shell` so `shell_results` is seeded and strict
  `UnseededShellError` is avoided.
- Optional `"shell_results": {"<shell>": {"stdout": ..., "exit_status": ..., "stderr": ...}}`
  seeds extra shells for multi-shell facts (`stdout` may be list or str).
- Raw-content facts (marker line + file body, e.g. `ApkRepositoriesFile`):
  `output` list items are joined with `"\n"` and no trailing newline. Use a YAML
  block string (`output: |` with trailing newline) for multi-line file text so
  `startswith(f"{MARKER}\n")` and body round-trip match reality (`output: |
  #reemote-apkrepositories` alone gives `fact: ""` for an empty existing file).
- Comparison: `json.dumps(util._to_jsonable(data), default=util.json_default)`
  then `json.loads` against `test_data["fact"]` (after `yaml.safe_load`).
  - TypedDicts and plain dicts stay dicts; dataclass instances become dicts;
    `datetime`/`date` serialize via `.isoformat()` (top-level `fact` expectations
    are NOT run through `parse_value`, so write plain ISO strings for datetimes).
    Non-string dict keys go through `_jsonable_key` (tuples become JSON strings).
    Lists are order-sensitive — sort order must match the fact's real return
    order (often sorted by name).
- All cases run inside `freeze_time("2025-01-01")`.

### Operation tests (`reemote_testing/operations.py`)

- Imports `(target_name or operation_path)` on `reemote.modules`, requires
  `inspect.isasyncgenfunction(op_func)` (an action or coroutine function fails
  with `TypeError`, e.g. `server.script`).
- `kwargs` handling order per key:
  1. `_sudo`, `_su`, `_doas` → set ctx flags (`sudo`, `su`, `doas`); `_env` → env.
  2. `key in allowed_dropped` → silently dropped **before** signature check.
     This is the ONLY way to pass kwargs in fixture `kwargs` that are not named
     formal parameters of `op_func` — even if `op_func` has `**kwargs`, `named_params`
     excludes `VAR_KEYWORD` and raises `TypeError("Unknown fixture kwarg ...")`.
  3. Otherwise `key` must be in `named_params` (non-`ctx`, non-`*args`/`**kwargs`
     params) or `TypeError` is raised. So an operation with `**kwargs` still
     rejects unknown fixture kwargs unless listed in `allowed_dropped_kwargs`.
- `args` + `op_kwargs` go through `coerce_operation_arguments`:
  `call_sig.bind_partial(*args, **kwargs)` (raises on multiple values / bad arg
  counts), then `_coerce_value` coerces annotated enums, dataclasses and
  containers. Positional `"args": ["curl"]` binds `packages="curl"` — reemote's
  `str | list[str]` normalization handles bare strings, so bare-string positional
  args often work unchanged; converting to `kwargs: {packages: ...}` or
  `args: [["curl"]]` is equally valid.
- `parse_value` converts fixture strings starting with `"io:"` → `StringIO`,
  `"bytesio:"` → `BytesIO`, `"path:"` → `Path`, `"datetime:..."` → `datetime`,
  and `["set:", ...]` → `set` — applied to `kwargs`, `args` and `facts` stubs
  (streams for file ops use `src: "io:<content>"`). NOT applied inside `local_files`.
- `ctx` is a real `reemote.core.OpContext` with `planning=False`, `sudo/su/doas`
  from `_sudo`/`_su`/`_doas` keys (default False — note pyinfra fixtures often set
  `_sudo: true`, which sets `ctx.sudo` but does NOT itself add `sudo ` to output
  strings unless `elevated` is true!). `ctx.reason` defaults to `""`.
  `OpContext` has no `env` attribute — `_env` is only passed into
  `parse_commands(env=env)`. `time` (manifest or per-case) freezes time around
  `_run_case`; default is unfrozen wall time.
- Fact stubs (`FixtureFactCache.get`):
  - `kwargs_str = fact_kwargs_str(fact_cls, args, kwargs)` binds `fact_cls.process`
    (stripping first param if named `host`) and `apply_defaults()`, then formats
    `", ".join(f"{k}={v}" ...)` sorted by param name. Booleans render Python-style
    `True`/`False`, strings render **unquoted** (`path=/a` not `path='/a'`).
    Zero-param facts (or all-empty signatures) give `kwargs_str == ""`.
  - Lookup order:
    1. composite string `"<ns>.<FactClass> <kwargs_str>"` (if `kwargs_str` non-empty);
    2. composite tuple key (not expressible in JSON/YAML — ignore);
    3. `facts["<ns>.<FactClass>"]` (`raw`), then:
       - if `raw` is a dict and `kwargs_str` is a key in `raw` → `raw[kwargs_str]`
         (nested `kwargs_str` mapping — great for multi-arg facts);
       - else if `not args and not kwargs` → `raw` (bare value; for no-arg calls
         always prefer this plain list/dict/scalar value);
       - else if `_is_arg_keyed_mapping` (`raw` non-empty dict and ALL its keys are
         strings containing `=` whose prefix before `=` is a `process` param name)
         → `KeyError("Missing test fact: ...")` (strict miss!);
       - else → `raw` as fallback for ALL argument combinations.
  - Practical rule: seed exact composite keys (`"<ns>.<Fact> k=v, ..."`) or nested
    `kwargs_str` keys whenever a fact is called with arguments more than once in a
    single case, and never leave partial param-name keys in a bare dict that
    would trigger `_is_arg_keyed_mapping` accidentally. Missing fact key raises
    `KeyError("Missing test fact: ...")` (loud — never pre-seed unrelated facts
    "just in case" because you want strictness to catch unreviewed reads).
- `exception`: `{"name": "ValueError" (or "names": [...]), "message": "exact str(e)"}`
  matches raised exception class `__name__` and exact `str(e)` then returns.
  **Scope limit**: the `try/except` in `operations.py` wraps ONLY collecting the
  async generator (`[cmd async for cmd in op_func(...)]`), NOT
  `util.parse_commands(...)` below it. An exception raised lazily inside a
  descriptor's `.shell()` (e.g. `ApkInstallCommand.shell()` calling
  `_apk_package_spec` on a non-prefix glob pin) escapes `exception:` and fails
  the test — only use `exception:` for raises inside the operation body itself.
- `parse_commands` and `elevated`:
  - `str` descriptors → `.strip()`ed string.
  - `elevated=True` (manifest default or per-case `"elevated"` override; note
    per-case key overrides manifest) AND descriptor has `.shell()` AND is not
    `TransferCommand`/`WaitCommand` → runs `reemote.drivers.command_shell` with
    `sudo/su/doas` from `ctx` and `env` from `_env`.
  - Otherwise walks MRO in `COMMAND_NORMALIZERS` (currently `StringCommand` and
    `files.PutCommand` registered), then `TransferCommand` → `_normalize_transfer`
    (`{"command_type": "<Class>", ...fields}`), `WaitCommand` →
    `{"wait": "<Class>"}`, then any object with `.shell()` → `command.shell()`,
    else `TypeError`.
- Final assertions: `commands == test_data["commands"]` (exact list, order and
  strings; no length-agnostic matching). If `commands` is empty, asserts
  `not ctx.changed`. `reason` handling: if `"reason" in test_data`, asserts
  `ctx.reason == test_data["reason"]` literally; else legacy `noop_description`;
  else if `not commands` and `require_reason` asserts `ctx.reason` truthy.
  `idempotent` and `disable_idempotent_warning_reason` are ignored — remove them.
- `local_files`: passed to `patch_files(local_files, module=op_module)` (patches
  module globals `open`/`os.path`/`Path` methods plus global `os.path.*`, not
  arbitrary imports). Expected shape is NESTED `files`/`links`/`dirs` keys
  (joined under `prefix="/"`), values raw strings with no `parse_value`:
  `{"files": {"etc/a.conf": "body"}, "links": {"etc/link": "etc/a.conf"}, "dirs": {"etc/sub": {"files": {"b": "x"}}}}`.
  Only use `local_files` for ops that read local controller files through those
  patched names; for `files.put` use `src: "io:<content>"` with `PutCommand`
  normalizer output `["upload", "<content>", "<dest>"]`.

## 2. Reusable rewrite recipes

1. **Renamed fact with different return shape (`alias`)**:
   Set `status: "alias"`, `target: "<ns>.<RealFact>"`, keep `fact_path` leaf
   `<ns>/<OldName>/` untouched. Compute expected `fact` by running
   `<RealFact>.parse(output)` (or full `process` with seeded `FixtureHost`) on the
   fixture `output`, and cross-check pair coverage against the upstream expected
   `fact` so you know the new parser didn't silently drop real rows.
2. **pyinfra dict-of-versions package stub → reemote list of entries**:
   `{"curl": ["1.2"]}` → `[{"name": "curl", "version": "1.2"}]` (match exact
   TypedDict keys documented on the target fact class, e.g. `ApkPackageVersion`
   uses singular `"version"` string per entry while `AptPackages` uses
   `"versions"` list per entry — check each module's TypedDict!).
3. **pyinfra kwargs `update`/`upgrade`/`force` dropped by reemote**:
   Confirm intent in reemote comments/docstring. Either delete the kwarg from
   fixture data (when irrelevant to the branch under test) or list it in manifest
   `allowed_dropped_kwargs` and assert the documented result of its absence.
4. **Upstream `args: ["pkg"]` vs `packages=[...]`**:
   `bind_partial` allows positional `args` only up to parameter count; extra
   positional args fail `bind_partial` with `TypeError` (multiple/too many values).
   Put list-valued packages in `kwargs.packages` or `args: [[...]]` when pyinfra
   had a var-positional `*packages` signature that reemote turned into one param.
5. **Whole-system upgrade / package cache flags**:
   Reemote often gates `upgrade` ops on an `ApkUpgradable`-style simulation fact.
   Stub the fact (not shell strings) with canonical `kwargs_str` and assert the
   three branches: non-empty plan (runs), `[]` (no-op `commands: []` + `reason`),
   and `None` (unparseable plan fail-open, when supported).
6. **Native reemote-only facts/operations (no upstream leaf dir)**:
   Create `tests/fixtures/modules/<module>/<attr>/` (`<attr>` = public class or op
   name; no `__init__.py`, no fact/op exact-name clash in one module) and add
   `"<module>.<attr>": {"status": "enabled", "family": ..., "note": ...}` to the
   matching top-level `facts`/`operations` section of `manifest.json`. Loaders
   import `reemote.modules.<module>.<attr>` directly and require two-way set
   equality between manifest keys and on-disk leaf dirs — nothing restricts keys
   to upstream's 396. Always add real cases; never leave a new dir empty.
7. **Spool-and-install write ops (`TransferCommand` + shell install command)**:
   With `elevated` false (default), `TransferCommand` subclasses normalize via
   `_normalize_transfer` to `{"command_type": "<Class>", "content": "<full text>\n", "dest": "<spool>"}`
   (all dataclass fields) and the install descriptor to its `.shell()` string
   (e.g. `sh -c 'mkdir -p ... && cp ...'`). Stub BOTH the parsed-list fact
   (`apk.ApkRepositories`) and the raw-text fact with positional `path` arg
   (`apk.ApkRepositoriesFile path=/etc/apk/repositories` composite key, value
   `null` for missing file). Use `TransferCommand` cases to verify newline
   separator insertion, comment preservation and exact `reason` strings.

## 3. Batch findings log

### Baseline smoke slice (Phase 2, pre-existing before Phase 4)

- `server.Locales` (enabled fact, `tests/fixtures/modules/server/Locales/default.json`):
  `command: "locale -a"` (trailing space removed), `fact` expects UTF-8-normalized
  list (`en_US.utf8` → `en_US.UTF-8`).
- `files.file` (4 `.yaml` cases) and `files.put` (2 `.yaml` cases using `io:`
  streams and `PutCommand` normalization). Keep byte-identical; use as style
  references for `reason` strings and nested `facts` stubs.

### `apk` batch (Phase 4 batch 1, branch `fixture-harness`)

Status change: global manifest went from `enabled=3, alias=0, disabled=393`
(`pending-triage=182`) to `enabled=5, alias=1, disabled=390` (`pending-triage=180`).
Explicit loaders went from `7 passed, 393 skipped` to `19 passed, 390 skipped`
(12 `apk` case methods across 3 leaf dirs). No `reemote-testing` change needed.

Manifest entries:

| Key | New status | Target / metadata | Verified findings |
| --- | --- | --- | --- |
| `facts: apk.ApkPackages` | `alias` | `target: apk.ApkInstalledPackages`, `family: Alpine` | Phase 3 had disabled it as "no fact class ApkPackages" — missing-attribute disabled entries can still be clean aliases. `COMMAND = "apk list --installed"` unchanged. Return shape is `list[{"name", "version"}]` (one dict per name+version pair, deduped, sorted by name then version) NOT `{name: [versions]}`. Ran `ApkInstalledPackages.parse` on both upstream `output` lists (6 and 142 pairs): 0 pair difference vs upstream `fact`. Dropped `requires_command` in rewritten YAML because reemote has no command-existence gate on `apk`. |
| `operations: apk.packages` | `enabled` | `family: Alpine`, `allowed_dropped_kwargs: ["update", "upgrade"]` | Reads ONLY `ctx.facts.get(ApkInstalledPackages)` (zero args → `kwargs_str == ""` → bare list stub under key `apk.ApkInstalledPackages`). Emits `ApkInstallCommand` (`apk add ...`), `ApkUpgradeCommand` (`apk upgrade ...`), `ApkRemoveCommand` (`apk del ...`) — all plain `.shell()` descriptors handled by the generic fallback in `parse_commands` (no `sudo` prefix when `elevated=False`). `latest=True` on an absent package emits `apk add <pkg>` (same command as upstream); `latest=True` on an installed unpinned package emits `apk upgrade <pkg>` (upstream corpus had no case for this branch). pyinfra `update`/`upgrade` kwargs are deliberately dropped by reemote (whole-system update/upgrade moved to separate `apk.update` / `apk.upgrade` ops, and `apk.update` initially had no leaf dir; it later received a native fixture leaf — see expansion below). Because harness `named_params` rejects non-formal kwargs even when `op_func` has `**kwargs`, `update`/`upgrade` MUST be in `allowed_dropped_kwargs` to appear in fixture `kwargs`. `reason` strings are exact: `"1 package(s) to install"`, `"1 package(s) to remove"`, `"1 package(s) to upgrade"`, `"all packages present"`, `"no packages to remove"`. |
| `operations: apk.upgrade` | `enabled` | `family: Alpine` | Reemote gates whole-system upgrade on `await ctx.facts.get(ApkUpgradable, available, no_cache, no_scripts)` — positional args. Canonical `kwargs_str` for defaults is `"available=False, no_cache=False, no_scripts=False"`, and for `available=True` is `"available=True, no_cache=False, no_scripts=False"` (note Python-capitalized booleans and sorted param names, NOT declaration order — declaration order is `available, no_cache, no_scripts` which happens to be alphabetical here, but don't rely on that generally). Stubs seeded via composite key `"apk.ApkUpgradable available=True, ..."`. Three branches: non-empty `list[ApkPackageUpgrade]` → `apk upgrade [--available]` with reason `"apk upgrade will change packages"`; `[]` → `commands: []` with reason `"apk upgrade skipped, no changes would be performed"`; `null` (`None`, untrusted plan) → still runs `apk upgrade` with reason `"apk upgrade simulation failed, will run anyway"`. |

Batch gotchas observed:

- `shlex.quote` does NOT treat `~` as safe: `ApkInstallCommand` renders a wildcard
  pin `"nodejs=20*"` as `apk add 'nodejs~20'` (single quotes around `nodejs~20`),
  which is valid POSIX shell and reaches `apk` as `nodejs~20`. Never hand-guess
  `shlex.quote` output in pre-check assertions — print or run it first. (A wrong
  `assert shlex.quote(...) == "nodejs~20"` aborted a probe script before writes.)
- Existing unit tests under `tests/modules/apk/test_apk.py` confirm expected
  command rendering and behavior — grep them early when checking bucket 4
  suspicions. No reemote library defects were found in `apk`.
- `-k AptPackages` on `test_facts.py` selects `apt.AptPackages` (case-sensitive),
  NOT `apk.ApkPackages`; use `-k "ApkPackages"` or `-k "apk and ApkPackages"`.

### `apk` coverage expansion beyond pyinfra (Phase 4 follow-up)

pyinfra only ships `apk` facts for `ApkPackages` and ops `packages`/`upgrade`,
whereas reemote exports 8 fact classes and 7 operations. Added 12 **native leaf
dirs** (7 facts, 5 ops), all `"status": "enabled"`, `family: "Alpine"`, plus extra
cases in the 3 existing leaves. All `apk` public facts and operations now have
enabled fixture coverage (8 fact leaves incl. `ApkPackages` alias + 7 op leaves =
15 leaf dirs). All new cases are `.yaml` (55 new files, 67 `apk` cases total).

- Global manifest totals: `enabled=5 -> 17` (facts `1 -> 8`, ops `4 -> 9`),
  `alias=1` unchanged, `disabled=390` unchanged (`pending-triage=180` unchanged);
  total manifest keys grew `396 -> 408` (12 native keys). Explicit loaders:
  `74 passed, 390 skipped` (67 `apk` + 7 baseline smoke).
- Native fact leaves added (case counts): `ApkAutoremovablePackages` (3 — `apk add
  --purge --simulate 2>/dev/null` `Purging` rows, dedup/malformed-row skip, empty),
  `ApkExplicitPackages` (2 — world constraint/tag/conflict rules, missing file
  `[]`), `ApkHeldPackages` (2 — version-bound subset in file order with last bound
  per name at first position, tag-only excluded), `ApkPackage` (3 — full `apk info
  -a` info with untracked `Contains`/`is required by` excluded, absent → `null`,
  partial defaults; `arg` dict `{package: ...}` and list `[...]` both verified),
  `ApkRepositories` (2 — file-order `{url, tag}` preserving comments skipped and
  malformed lines skipped, missing file `[]`), `ApkRepositoriesFile` (3 — marker
  strip with trailing newline preserved via `output: |`, marker-only empty file
  → `""`, no marker → `null`), `ApkUpgradable` (4 — all 8 actions with
  `arg: {available: true, no_cache: true, no_scripts: true}` command `apk upgrade
  --available --no-cache --no-scripts --simulate`, `OK:`-only → `[]`, missing
  `OK:` footer → `null`, unknown counter action → `null`).
- Native op leaves added (case counts): `autoremove` (2 — `apk add --purge` and
  names reason vs `[]` no-op), `hold` (8 — newest installed version pin, `~`
  operator constraint quoted by `shlex` as `'openssh~9.7'`, already-held no-op
  without reading `ApkInstalledPackages` (left unseeded on purpose to prove it),
  unpinnable no-op reason, compound `; ` reason, release via `apk add <bare>`,
  release-unheld no-op, empty packages early return before any fact read with
  `facts: {}`), `repository` (7 — `TransferCommand` dict + `sh -c` install string,
  missing-file create, no-trailing-newline append, existing repo no-op with
  `ApkRepositoriesFile` left unseeded, contains-match content-level no-op where
  `# ... <url>` line suppresses append, remove preserving other lines, invalid
  `@testing` `exception: ValueError` raised directly in op body), `update` (2 —
  stateless `apk update` and `apk update --no-cache`, `reason: "apk update"`),
  `virtual` (6 — create, exists no-op, empty members no-op, bare-string member
  normalization, `apk del <tag>` remove dropping member list, absent remove).
- Extra cases added to existing leaves: `ApkPackages` (2 — empty output, multi-dash
  `+` punctuation and duplicate rows), `packages` (8 — `no_cache`+`no_scripts`,
  combined `apk add` + `apk upgrade` with joined reason `1 package(s) to install;
  1 package(s) to upgrade`, literal pin mismatch install, absent remove no-op,
  no-packages no-op, wildcard install `apk add 'nodejs~16'`, wildcard remove `apk
  del 'nodejs~16'`, and per-case `elevated: true` with `kwargs: {_doas: true}`
  rendering `doas -n apk add curl` via `command_shell`), `upgrade` (1 — all three
  flags `apk upgrade --available --no-cache --no-scripts` with matching composite
  `kwargs_str` key `available=True, no_cache=True, no_scripts=True`).
- Gotchas verified in this expansion:
  - `exception:` cannot catch lazy `.shell()` `ValueError` from `_apk_package_spec`
    (raised inside `parse_commands` outside harness `try`); non-prefix glob
    (`nodejs=16*.1`) stays covered by `tests/modules/apk/test_apk.py` unit test.
  - `apk.hold` `present=False` intentionally renders `apk add <name>` (bare name
    rewrites the world line to drop its bound), NOT `apk del`.
  - `tests/test_fact_call_arity.py` was moved to `tests/core/test_fact_call_arity.py`
    by concurrent uncommitted test-tree reorganization in the shared working
    tree (committed HEAD still has the old path; isolated worktrees at HEAD use
    `tests/test_fact_call_arity.py`).

### Deduplicating module pytests against fixtures

Worked example: `apk` at commit `3e7e9de8`.

When asked to prefer fixtures over pytests in `tests/modules/<ns>/test_<ns>.py`,
prune module pytests down to what the fixture harness cannot express, without
dropping behavioral coverage:

**Workflow**

1. **Inventory and classify** every top-level `test_*` / `async def test_*`
   function (and `@pytest.mark.parametrize` — one function with 3 rows counts
   as 3 collected tests). Cross-check expected facts/commands against all
   existing `.yaml` cases in the namespace first so a "converted" case is not
   just duplicating an existing fixture.
2. **Class A — already duplicated by existing fixtures:** delete the pytest
   directly. Pure `json.dumps`/`json_printable` assertions are also redundant
   because `make_fact_tests` runs `json.loads(json.dumps(_to_jsonable(data)))`
   before comparing `fact`.
3. **Class B — easily expressible as a fixture:** write a new `.yaml` case
   encoding the original test's scenario and hand-written expectations:
   - Fact: `arg` (list/scalar/dict for kwargs), `command` (exact string; harness
     asserts `command(...) == test_data["command"]` AND that `process` ran it
     first), `output` (list of lines joined with `\n` no trailing newline, or
     literal `|` string when trailing newline/marker matters), `fact`.
     Leave a fact unseeded in `facts` (op case) to prove an early-return branch
     never reads it — `FixtureFactCache` raises `KeyError` on unseeded reads.
   - Operation: `kwargs` (plus `args` for positional or `ValueError` message
     parity), `facts` keyed by exact lookup (`ApkInstalledPackages`, composite
     `fact_kwargs_str`), `commands`, `reason`, `commands: []` no-ops. Elevation:
     per-case `elevated: true` and `kwargs: {_sudo: true}` / `_su: true` /
     `_doas: true` (`command_shell` renders `sudo ...`, `su -c '...'`, `doas -n ...`).
     Upload descriptors (`TransferCommand` dataclasses like `ApkRepoUploadCommand`)
     normalize to `{"command_type": ..., ...all fields}` and are NOT shell-wrapped
     even under `elevated: true`. `args` strings with spaces are passed verbatim.
   - Exceptions raised in the op body during generator collection: `exception:
     {name: ValueError, message: <exact str(e)>}`. Lazy `.shell()` errors during
     `parse_commands` are outside `try` — keep those in pytest.
   - `allowed_dropped_kwargs` from manifest (e.g. `update`/`upgrade` on
     `packages`) are stripped by the loader before signature validation — a
     fixture CAN exercise them without `TypeError`, whereas arbitrary unknown
     `**kwargs` (`future_flag=True`) cannot.
4. **Class C — keep in pytest (narrow rather than delete if mixed):**
   `SimulatedHost` fact seams & copy semantics, `gather_fact` fan-out (seams or
   canned shells), `send_command` seam state mutators, pure private helpers
   (`_apk_package_spec`, `_pin_satisfied_by*`, `_add_repo_line`, etc.),
   structural descriptor contracts (`hasattr`/`not hasattr` absence of fields,
   public `__all__`/`reemote.<Name>` exports), unknown `**kwargs` absorption,
   lazy `.shell()` `ValueError`, and multi-step `run`/`run_prepare`+`run_apply`/
   `dry=True` integration (apply-then-reprepare convergence, cache refresh,
   `format_log` elevation rendering). If a pytest mixes flag propagation with
   `future_flag=True`, rewrite it to assert only kwargs absorption (for
   stateless/no-op-on-empty ops seed a yielding state — e.g. `apk.upgrade`
   with default `apk_upgradable=[]` yields `[]`, whereas `apk_upgradable=None`
   takes the failed-simulation fallback and yields `ApkSystemUpgradeCommand()`).
5. **Verify before deleting:** run each new case in memory via
   `await make_fact_tests("reemote.modules", key, dir, target_name=..., family="Alpine")("runTest")._run_case(stem, data)`
   (and `make_operation_tests(..., allowed_dropped_kwargs=...)` for ops) inside
   `asyncio.run` before writing any YAML; assert target stems don't collide.
   Then run explicit loaders `-k <ns>` green before pruning pytests.
6. **Prune `test_<ns>.py` safely:** slice kept nodes from original `lines` by
   AST `lineno`/`end_lineno` (extending over decorators and immediately attached
   `#` comments, excluding `# ---` banners) and join blocks with `"\n\n\n"` —
   this preserves internal blank lines of classes/functions/constants. Drop
   newly unused module constants and run `ruff check --fix` on the single test
   file (unused imports / I001 import grouping). Rewrite the module docstring
   to state what lives in fixtures vs remaining pytests.
7. **Gates & commit:** `test_<ns>.py` + explicit fixture loaders together,
   `check_namespace.py`, `tests/core/test_fact_call_arity.py` (if present in
   working tree; committed path `tests/test_fact_call_arity.py` in worktree),
   `ruff check .`, and isolated detached-worktree full pytest + `zensical build
   --strict`. Expected full-suite delta is exactly `-(removed collected tests
   + newly added pytests)`. Commit with explicit `--only` pathspec covering
   `tests/modules/<ns>/test_<ns>.py` and `tests/fixtures/modules/<ns>` (manifest
   unchanged if only adding cases to existing leaves).

Worked numbers for `apk` at `3e7e9de8`: 131 top-level functions removed (209 ->
78 kept functions; collected count 211 -> 80 including two kwargs tests: one
rewritten, one added); 66 new `.yaml` cases across 15 existing leaves (29 fact
+ 37 op); apk fixture cases 67 -> 133; full worktree pytest 14,995 -> 14,864.
### `uv` batch (2026-12-26, branch `fixture-harness`, base `54279bb3`)

Symbol mapping (all 21 upstream `uv` leaves + 5 new native fact leaves):

- **Native `enabled` facts (5 new leaves):** `uv.Packages`, `uv.Info`, `uv.Tools`,
  `uv.Pythons`, `uv.AvailablePythons` (`tests/fixtures/modules/uv/<ClassName>/`).
  No opposite-kind `<attr>` collision (`packages` lowercase vs `Packages`).
- **`alias` facts (9):**
  - `uv.UvPipPackages` -> `uv.Packages`
  - `uv.UvTools`, `uv.UvToolEntrypoints` -> `uv.Tools`
  - `uv.UvAvailablePythonsByImplementation`, `uv.UvAvailablePythonsByVersion` -> `uv.AvailablePythons`
  - `uv.UvInstalledPythonsByImplementation`, `uv.UvInstalledPythonsByVersion` -> `uv.Pythons`
  - `uv.UvToolShellConfigured` -> `uv.uv._ToolDirConfigured` (target path inside module
    submodule works: `make_fact_tests` imports `reemote.modules.uv.uv` and `getattr`s
    the private class)
  - `uv.UvShell` -> `server.Env` (cross-module alias; `arg: {name: SHELL}`).
- **`disabled` facts kept disabled with concrete non-`pending-triage` reasons (6):**
  `UvPythonDir`, `UvToolDir`, `UvToolBinDir`, `UvVersion`, `UvSemanticVersion`
  (consolidated into `uv.Info` record fields; native `uv.Info` cases assert the chain),
  `UvPythonVersion` (partial version resolution lives in `uv.pythons` dotted-prefix
  matching on `uv.Pythons`, and `uv.venv` reconciles existence only). Disabled leaf
  dirs keep clean `.yaml` documentation cases with `requires_command` stripped;
  `check_namespace.py` requires those stems on disk, loaders skip them.
- **`enabled` operations (6):** `uv.packages`, `uv.pythons`, `uv.tools`,
  `uv.tools_upgrade_all`, `uv.tools_update_shell`, `uv.venv` (all 6 upstream `uv.*`
  op `pending-triage` entries burned down; 0 `uv` `pending-triage` left).

Rewrite classes and canonical stub keys:

- `json` -> `.yaml` in same batch (delete old `.json` first; `yaml.safe_load` tolerates
  upstream trailing commas, `json.loads` does not). Strip `idempotent`,
  `disable_idempotent_warning_reason`, `requires_command`. Replace `noop_description`
  with explicit `reason`. All reemote uv command descriptors subclass `Command` with
  `.shell()` -> default `parse_commands` normalization, zero `reemote-testing` changes.
- Fact stub keys (`fact_kwargs_str` / composite lookup order):
  - `uv.Packages` (bare, `venv=None`) or `uv.Packages venv=/srv/app/.venv` for
    `venv="/srv/app/.venv"`; `fact_kwargs_str` binds `*args, **kwargs` against
    `process` params via `bind_partial`, so positional `arg` binds too (op-side
    `args` for packages go in `args: [[...]]`, op `venv` in `kwargs`).
  - `uv.Tools` (bare list), `uv.Info` (bare dict), `uv.Pythons` (bare list),
    `uv.AvailablePythons` (bare list).
  - `server.Env name=PATH`, `server.Env name=SHELL` for `tools_update_shell`.
  - `uv._ToolDirConfigured tool_bin_dir=<dir>` for `tools_update_shell` config probe.
  - `uv._VenvExists path=<path>` for `venv` (upstream `files.File`/`pip.PythonVersion`
    stubs dropped).
- Lazy-read proof: on early no-op branches (`tools_update_shell` bin dir unknown /
  already on PATH / non-configurable shell; `tools_update_shell` PATH hit; `pythons`
  removal/empty; `venv`/`packages` blank validation errors), deliberately LEAVE the
  downstream fact (`SHELL`, `_ToolDirConfigured`, `AvailablePythons`, `Packages`,
  `_VenvExists`) unseeded in `facts` — any accidental read raises `KeyError`.

Surprises / gotchas verified:

- **`_split_pin` name in `tools` reason vs command token:** `_split_pin` regex
  `^[A-Za-z0-9._+\-]+` takes leading bare name even from `"ruff;rm -rf /"` (name `ruff`)
  and `"sphinx >= 8.2"` (name `sphinx`), while the full token goes into
  `UvToolInstallCommand(tool=...)` and gets shell-quoted. Reason is `tool <name> ...`.
- **`reasons` joins EVERY requested item's status**, not only actionable ones:
  `python 3.11.14 already installed; python 3.13.9 to install; python 3.14.0 already
  installed`, `tool ruff to install; tool mypy already installed; tool sphinx to
  install`, `python 3.12.12 not installed`. Hand-derived reasons missed the no-op
  items on mixed lists until verified via harness `_run_case`.
- **`packages` `"all packages present"`** is appended even alongside a requirements
  reason when packages were requested and none need install/upgrade
  (`requirements file ... to install; all packages present`). Glob tokens in
  uninstall/install are shlex-quoted (`'six==1.16.*'`).
- **`pythons` commands carry NO `--managed-python`** (filter is fact-side only), one
  command per version in request order; `latest` resolves targets up front for ALL
  versions before yielding (atomic `ValueError("Python version '...' is not
  available from uv")`), CPython-only catalogue max via `packaging.version.Version`
  skipping `InvalidVersion`, dotted-component prefix match on installed versions.
- **`tools` glob pins:** pin satisfied iff installed `version` is non-None and
  `fnmatchcase` matches (`version=None` local tools only converge on bare names).
  `python`/`with_packages` plumb onto install/upgrade only (never uninstall) and
  deliberately do not reopen idempotence (`python_and_with_do_not_reopen_idempotence`).
- **`extra_args` list coercion trap:** `coerce_operation_arguments` does NOT convert
  a list `extra_args` on a `str | None` parameter, so `.shell()` join would crash.
  Convert upstream list `extra_args` to a space-joined string in fixture `kwargs`.
- **`venv` divergence from pyinfra:** existence-only reconcile — existing venv is
  NEVER recreated on `python`/`clear_existing` mismatch (`on_mismatch` unsupported).
  Both `ValueError`s (`allow_existing and clear_existing cannot both be set`,
  `must provide the path in which the venv is to be created`) fire BEFORE fact read
  and regardless of `present` (`present=False` covered too). Removal shell is
  `rm -rf <q path>`. Blank `packages` `venv` raises
  `ValueError("must provide the virtual environment to manage")` before fact read.
- **Elevation:** per-case `elevated: true` + `_sudo`/`_su`/`_doas`/`_env` kwargs
  (no manifest-level `elevated` needed). With `_env` set and sudo, shell is
  `sudo env K=V ...`; `su` wraps `su -c '...'` escaping nested single quotes as
  `'"'"'`; `doas` renders `doas -n ...`.
- **`AvailablePythons` sort order is by `key` lexicographically**, so
  `cpython-3.13.10-...` sorts BEFORE `cpython-3.13.9-...`.
- **`Pythons` managed paths:** relative row paths (and relative `uv python dir`)
  are anchored on the chained second line `pwd` before testing prefix under
  `python_dir`; identity is `(key, path)` so same key at two paths stays two entries.

Command execution in shared tree with foreign WIP: shared checkout had 380 foreign
unstaged deletions in other namespaces causing `_check_manifest_matches_disk` to
fail at import. Never restore/touch foreign WIP — run explicit loaders and full
pytest in detached worktrees with `env -C <wt> PYTHONPATH=<wt>/src` and assert
`reemote.__file__` is under `<wt>`. Remember `git add -f -- tests/fixtures/modules/uv/venv`
because unanchored `venv/` in `.gitignore` silently ignores that leaf dir.

Pytest deduplication numbers (`tests/modules/uv/test_uv.py`):

- 198 collected -> 55 collected (143 top-level functions removed by AST line spans,
  0 parametrized). Kept 55 Class C tests: SimulatedHost fact seams/copy semantics
  (10), `gather_fact` fan-out (5), `__all__` exports (1), `__dataclass_fields__`
  absence narrowed to fields only (1), private probe command/parse/seam (6),
  `_CONFIGURABLE_SHELLS`/`_shell_is_configurable` pure helpers (4),
  `test_uv_version_glob_pin_helpers` (1), unknown `**kwargs` absorption (1),
  `send_command` seam mutators incl. glob mutators (16), multi-step
  `run_prepare`/`run_apply`/`run`/dry-run convergence (11).
- Converted one gap found in audit before pruning: `packages` `latest=True` with a
  glob pin (`latest_skips_glob_pinned_package.yaml`), verified via `_run_case` and
  explicit loaders before deleting `test_uv_packages_latest_skips_a_glob_pinned_name`.
- Global manifest before -> after: `enabled` 17 -> 28 (facts 8 -> 13, ops 9 -> 15),
  `alias` 1 -> 10, `disabled` 390 -> 375 (`pending-triage` 180 -> 174: facts stayed
  97, ops 83 -> 77; `other-disabled` 210 -> 201). Total manifest keys 408 -> 413.
- Explicit fixture loaders (`test_facts.py` + `test_operations.py`): before
  182 passed / 390 skipped -> after 407 passed / 375 skipped. uv slice alone:
  225 passed, 6 skipped (6 disabled leaves).

Final gates at commit `7b37c66b` (detached worktree `.cache/wt-uv-gate`,
`PYTHONPATH=<wt>/src` with `reemote.__file__` verified inside `<wt>`): full fixture
loaders + `test_fact_call_arity.py` 431 passed / 375 skipped; `ruff check .` clean;
`zensical build --strict` exit 0; full `pytest -q` 14,883 -> 14,740 passed
(-143 exact net removed unit tests, zero failures). Message file deleted; not pushed.

### `apt` batch (2026-12-26, branch `apt`, base `948696c1`)

Symbol mapping (15 apt fact leaves + 16 apt op leaves, 31 leaf dirs):

- **Upstream fact leaves rewritten `.json` -> `.yaml` and enabled (5):**
  `AptHeldPackages`, `AptKeys`, `AptPackages`, `AptSources`,
  `SimulateOperationWillChange` (all 6 upstream apt facts had been `pending-triage`
  disabled). `AptPackageProvides` stays `disabled` with a concrete
  non-`pending-triage` reason (`reemote.modules.apt has no fact class
  AptPackageProvides`).
- **Native `enabled` fact leaves added (9):** `AptAutocleanPending`,
  `AptAutoremovable`, `AptBrokenDependencies`, `AptBrokenPackages`, `AptPolicy`,
  `AptSourcesFile`, `AptUpdateStamp`, `AptUpgradable`, `DebPackage`.
- **Upstream operation leaves rewritten `.json` -> `.yaml` and enabled (9):**
  `deb`, `dist_upgrade`, `key`, `packages`, `ppa`, `repo`, `sources_file`,
  `update`, `upgrade`. `apt.hold` stays `disabled` with a concrete
  non-`pending-triage` reason (`reemote.modules.apt has no operation hold`).
- **Native `enabled` operation leaves added (6):** `auto_remove`, `autoclean`,
  `build_dep`, `clean`, `fix_broken`, `mark`.
- **Aliases:** none added (global `alias` stayed 10). No `reemote-testing` change
  needed; all descriptors are `Command`/`TransferCommand` subclasses already
  handled by `parse_commands`/`_normalize_transfer`.

Rewrite classes and metadata:

- `.json` -> `.yaml` in the same batch (delete `.json` first); strip `idempotent`,
  `disable_idempotent_warning_reason`, `requires_command`; replace
  `noop_description` with explicit `reason`.
- `allowed_dropped_kwargs` in manifest: `apt.packages: ["force", "cache_time"]`,
  `apt.update: ["cache_time"]`, `apt.upgrade` / `apt.dist_upgrade: ["auto_remove"]`,
  `apt.key: ["keyserver", "present"]`. Fixture `kwargs` exercise them (e.g.
  `packages/drops_legacy_cache_time.yaml`, `update/drops_cache_time.yaml`,
  `key/upstream_keyserver_and_present_kwargs_ignored.yaml`).
- Spool-and-install ops (`apt.repo`, `apt.sources_file`, `apt.key`):
  `TransferCommand` fields normalize to `{command_type: <Class>, ...fields}`
  (content/src/dest) plus a `sh -c 'mkdir -p ... && cp ... && chmod 0644 ... &&
  rm -rf ...'` install string. `apt.key` accepts IO streams only (`src: |` with
  `io:...` content; `StringIO` normalizes as `{stream: StringIO, content: ...}`)
  and install branches on `grep -q 'BEGIN PGP PUBLIC KEY BLOCK'` for `gpg
  --dearmor`; URL/string src and empty `dest` raise `ValueError` inside the op
  body (covered with `exception:`).
- `apt.deb` rewritten to reemote contract: URL src and `version` without
  `package` raise `ValueError`; reads `apt.DebPackage` (nested arg-keyed stub
  `apt.DebPackage: {package=/tmp/something.deb: {name: ..., version: ...}}`) and
  `apt.AptPackages`; package/version identity hint lets an absent staged file
  converge on an installed package; `update_cache` / `wait_for_lock` covered.
- Fact stubs in op cases are bare keys (`apt.AptPackages`, `apt.AptSources`,
  `apt.AptSourcesFile`, `apt.AptUpdateStamp`, `apt.AptUpgradable`,
  `apt.SimulateOperationWillChange`, `apt.AptHeldPackages`, `apt.AptKeys`,
  `apt.AptAutocleanPending`, `apt.AptAutoremovable`, `apt.AptBrokenPackages`,
  `apt.AptBrokenDependencies`); only `apt.DebPackage` uses a nested arg-keyed
  map. Raw-content facts (`apt.AptSources`, `apt.AptKeys`, `apt.AptSourcesFile`)
  use `output: |` block scalars (marker lines: `#reemote-aptsource`,
  `#reemote-keys`, `#reemote-sourcesfile`; `AptSourcesFile` output includes
  `#reemote-sourcesfile\n` so an empty existing file parses as `""`).
- Fact `arg` forms: `DebPackage`/`AptPolicy`/`AptSourcesFile` take a scalar path
  or package name; `SimulateOperationWillChange` takes `upgrade` or
  `dist-upgrade`; `AptKeys` custom directories use `arg: [["/custom/keyring/path"]]`
  (outer list -> positional args, inner list -> directories parameter).
- Elevation: 12 per-case `elevated: true` + `kwargs: {_sudo: true}` fixtures
  (`auto_remove`, `autoclean`, `build_dep`, `clean`, `deb`, `fix_broken`, `mark`,
  `packages`, `ppa`, `repo`, `sources_file`, `update`) asserting `sudo ...`.

Surprises / gotchas verified:

- **Shared spool naming:** spool temp dirs are
  `/tmp/reemote-apt-<kind>-<sha1[:16]>/<leaf>` with a 16-hex digest
  (`repo` -> `.../repo-84060.../repo`, `sources-file` ->
  `.../sources-file-503033cac24a9515/sources`, `key` ->
  `.../key-04402fc1d956c1b3/key.gpg`). Content includes a trailing newline;
  `repo` content is the normalized source line (options stripped) and `global
  removal` unlinks emptied `.list` files (`unlinking emptied ...` reason suffix).
  Never hand-derive these digests; let the harness `_run_case` verify them.
- **Reasons join with `"; "`** and composite reasons append secondary actions:
  `apt update; 1 package(s) to install`, `apt update; upgrade will change packages
  (N upgraded, M newly installed, K to remove, J not upgraded)`, `1 package(s) to
  upgrade (vim -> 2:9.1-2, git -> 2.0)` (request order, joined `, `).
  `apt.fix_broken` reason lists broken package names joined `, ` then
  `; broken dependencies` when both problems exist; empty/no-op reasons are exact
  strings (`no packages requested`, `all packages held`, `no autoremovable
  packages`, `no obsolete cached apt packages`).
- **`SimulateOperationWillChange` first-summary-wins:** parses the first line
  matching the summary regex and ignores later summaries
  (`first_summary_wins.yaml`); returns a dict with `upgraded`,
  `newly_installed`, `removed`, `not_upgraded`; empty/no-summary -> `null`
  (fail-open: ops run and reason says `... simulation failed, will run anyway`;
  zero-count summary is a valid no-change plan). A non-empty plan runs the op;
  `not_upgraded_only.yaml` shows `not_upgraded` alone still counts as a change
  for upgrade/dist_upgrade.
- **`AptUpdateStamp`:** `stat` output is epoch seconds -> naive ISO `datetime`
  string (`1731523200` -> `2024-11-13T18:40:00`); blank/whitespace/noisy-second-
  line/non-integer/out-of-range -> `null`. Cache freshness uses frozen manifest/
  per-case `time` (`time: '2025-01-01T00:00:00'`): `cache_valid_time: 0` ignores
  stamp (no fact read — left unseeded); boundary exact-age is stale/fresh per
  implementation, verified in fixtures.
- **`AptKeys` key parsing/suffix gating:** `_clean_keyid`/`_matches_keyid` match
  keyid suffixes against `id` and `fingerprint` (long primary key, short keyid,
  subkey fpr); blank keyid bypasses the existence gate; a keyring with only a
  marker contributes no records; records before a `KEYRING:` marker are ignored;
  repeated ids last-wins; truncated `pub`/`fpr`/`uid` records dropped while
  armored `.asc` files parse too; retained helper pytests pin these rules.
- **`apt.ppa`** derives the Launchpad URL from `ppa:<owner>/<repo>` and matches
  `apt.AptSources` entries with the expected `sources.list.d` `.list` filename
  suffix; a matching URL under a non-matching filename/path does not suppress
  `apt-add-repository` (`non_ubuntu_path_ignored.yaml`). Unresolvable ppa strings
  still yield a change.
- **`apt.mark`** is hold/unhold on `apt.AptHeldPackages`; `held: false` renders
  `apt-mark unhold ...` only for requested names actually held; quotes via
  `shlex.quote`; `libc6:i386` name preserved.
- **No reemote library defects found** (bucket 4 empty); no harness bugs.

Pytest deduplication (`tests/modules/apt/test_apt.py`):

- 418 top-level test functions / 439 collected -> 190 functions / 192 collected
  (228 functions removed by AST line spans; 4 parametrized functions removed
  (keys 5, sources-edge 7, autoclean 4, broken-dependencies 5) and
  `test_apt_fix_broken` narrowed to 1 absorption case; net -247 collected tests).
  Lines 8479 -> 4603. Fixture-expressible gaps were converted to YAML before
  deletion (verified via `_run_case`/loaders first).
- Kept Class C pytests: `SimulatedHost` fact seams/copy semantics, `gather_fact`
  fan-out (incl. canned-shell and arg forwarding), descriptor `.shell()` and
  lazy exceptions, unknown `**kwargs` absorption (`autoclean`, `clean`,
  `build_dep`, `fix_broken` renamed to `*_absorbs_unknown_kwargs`),
  `_clean_keyid`/`_matches_keyid`/version-glob pin/repo-transform/spool-path
  helpers, public exports, `send_command` seam mutators, multi-step `run()` /
  `run_prepare`+`run_apply` convergence (packages latest, update cache skip,
  repo global removal second pass, deb staged-file cleanup, sources_file
  determinism), dry-run, and URL `signed_by` fetch (monkeypatched).
- Manifest before -> after: facts global `enabled` 13 -> 27, `alias` 10 -> 10,
  `disabled` 149 -> 144 (`pending-triage` 97 -> 92, `other-disabled` 52 -> 52);
  apt facts 6 disabled -> 14 enabled / 1 disabled. operations global `enabled`
  15 -> 30, `alias` 0, `disabled` 102 -> 93 (`pending-triage` 77 -> 68,
  `other-disabled` 25 -> 25); apt ops 10 disabled -> 15 enabled / 1 disabled.
  Total `enabled` 28 -> 57, `alias` 10, `disabled` 251 -> 237 (`pending-triage`
  174 -> 160, `other-disabled` 77 -> 77). Total manifest keys 289 -> 304
  (6 original apt fact + 10 original apt op keys + 15 native leaves).
- Cases: 31 apt leaf dirs, 333 `.yaml` cases (320 active + 13 in the 2 disabled
  leaves: `AptPackageProvides` 4, `hold` 9). Focused explicit loaders: 320
  passed / 2 skipped / 642 deselected; full explicit loaders: 727 passed / 237
  skipped. `check_namespace.py apt` OK; `tests/core/test_fact_call_arity.py` 24
  passed; `ruff check .` clean.

Final gates at commit `30d79dc4` (detached worktree `.cache/wt-apt-gate`,
`PYTHONPATH=<wt>/src` with `reemote.__file__` verified inside `<wt>`): fixture
loaders 727 passed / 237 skipped; `ruff check .` clean; `zensical build --strict`
exit 0. Full `pytest -q` in the worktree: plain invocation aborts at collection on
a **pre-existing, unrelated** issue — unanchored `venv/` in `.gitignore` swallowed
`tests/fixtures/live/uv/venv`, which exists only as an ignored untracked dir in
the shared tree (`manifest.operations.uv.venv: manifest entry has no leaf
directory ...`), so it is absent from committed HEAD and no apt path touches it.
Running both baseline `948696c1` and commit `30d79dc4` worktrees with
`--ignore=tests/core/test_live_adapters_offline.py`: baseline 14,729 passed /
same 3 pre-existing live-failure tests; commit 14,482 passed / same 3 pre-existing
failures (-247 exact net removed unit tests, zero apt failures). The ignored live
`uv/venv` dir was left untouched (foreign WIP outside apt ownership); worktrees
removed with `--force`, no `git worktree prune`. Message file deleted; not pushed.

### `cargo` batch (2026-12-26, branch `cargo`, base `b8dd244b`)

Symbol mapping (2 upstream leaves + 3 native leaves = 5 leaf dirs, all `enabled`;
0 `alias`, 0 `disabled`, 0 `pending-triage` left for `cargo`; no
`allowed_dropped_kwargs` or `reemote-testing` change needed):

- `facts: cargo.CargoPackages` -> `enabled` (upstream leaf rewritten `.json`->`.yaml`).
  Returns sorted, unique `list[{"name", "version"}]` (`CargoPackageInfo`), NOT
  pyinfra's `{name: [versions]}` dict. `command` is a classmethod
  `(cargo_home=None, root=None)` -> `CARGO_HOME=<q> cargo install --list
  --root <q>` (`--root` appended before prefix check, `CARGO_HOME=` env prefix
  outside). `arg` omitted/list/dict all work with `_primary_command`. Regex
  `^([A-Za-z0-9_-]+)\sv([0-9][0-9A-Za-z.+-]*)` keeps `_` names and prerelease/
  build metadata (`4.0.0-beta.2`, `0.7.7+20240101`) and drops `(url#rev)` suffix
  and indented `- <path>` binary lines. `requires_command` dropped (missing
  cargo exits 127 -> `CommandNotFoundError`, not silent default).
- `facts: cargo.CargoAvailableVersion` -> `enabled` (native leaf, 5 cases).
  `command(package, cargo_home=None)` = `cargo search <q pkg> --limit 100`
  (`CARGO_HOME=<q> ` prefix); `process` runs with `check=True` and parses exact
  `<crate> = "<ver>"` row (`<ns>.Fact` scalar `fact` string or `null`). Fact
  harness (`facts.py` in `reemote-testing` v0.4.0) has **no `exception:` support**
  at all — non-zero exit `CommandError` (`exit_status: 101`) cannot be fixture-
  tested and stays in `test_cargo.py` (`test_cargo_available_version_registry_failure_is_not_not_found`).
- `facts: cargo.CargoConfig` -> `enabled` (native leaf, 4 cases). Command is a
  `CFG=...; if [ -f "$CFG/config.toml" ]; then cat ...; elif ...` chain; use
  `output: |` block string for multi-line TOML (`process` `splitlines()` then
  `parse` re-joins with `\n`). Empty and malformed TOML -> `{}`.
- `operations: cargo.packages` -> `enabled` (52 cases). Pin syntax is reemote's
  `<pkg>=<version>` (NOT pyinfra's `git@1.1` — passing `git@1.1` literally treats
  the whole string as a crate name with no version). Commands translate pins to
  `<pkg>@<version>` via `_cargo_package_spec`; `=latest` renders bare `<pkg>`.
  `CargoPackages` op stub key: bare `"cargo.CargoPackages": [...]` (list value
  falls back for all kwargs) or composite-only
  `"cargo.CargoPackages cargo_home=/opt/cargo, root=/usr/local"` (omit bare key
  to strictly prove exact scope kwargs; wrong kwargs raise `KeyError`).
  `CargoAvailableVersion` returns a `str|None` scalar; op calls it with positional
  `package` and kwarg `cargo_home`, so canonical `kwargs_str` is
  `"cargo_home=None, package=ripgrep"` — seed composite keys
  `"cargo.CargoAvailableVersion cargo_home=None, package=ripgrep": "14.2.0"`
  (or `null` for the `OperationError` case) and leave `CargoAvailableVersion`
  unseeded on fresh-install / pinned-`latest` / non-`latest` branches to prove no
  registry lookup happens.
- `operations: cargo.cache_clean` -> `enabled` (native leaf, 9 cases). Stateless;
  default `CargoCacheRemoveCommand` shell is
  `CFG="${CARGO_HOME:-$HOME/.cargo}"; if [ -d "$CFG/registry" ]; then rm -rf "$CFG/registry"; fi; if [ -d "$CFG/git" ]; then rm -rf "$CFG/git"; fi`
  with reason `"clean registry and git cache"` (or `clean registry cache` /
  `clean git cache`). `path` reason uses the RAW `path` arg (`clean build
  artifacts of /srv/app/`) while `CargoCleanCommand.shell()` strips trailing `/`
  for `<path>/Cargo.toml`. `path` wins over cache flags. Avoid `elevated: true`
  on `CargoCacheRemoveCommand` (`command_shell` yields unwrapped `sudo CFG=...; if ...`);
  elevation case uses the single-command `path` direction (`sudo cargo clean ...`).

Flags, quoting, exceptions and reasons verified:

- `CargoInstallCommand.shell()` flag order: `--git <url>` + one of `--branch`/
  `--tag`/`--rev` -> `--root` -> `--force` -> `--locked` -> `--features a,b` ->
  `--all-features` -> `--no-default-features` -> quoted packages. Pin moves onto
  an installed crate (`_split_version(pkg)[0] in versions_by_name`) add `--force`
  to the whole install batch (divergence from pyinfra's unprompted command, which
  would fail on cargo's existing binary). Latest upgrades and all git installs
  always carry `--force`. Glob pins like `'ripgrep@14.1.*'` are single-quoted by
  `shlex.quote` (`*` is unsafe); literal short pin `ripgrep=14.1` does not match
  `14.1.0`.
- Reasons: `N package(s) to install`, `N package(s) to upgrade`,
  `N package(s) to remove`, joined `; ` on combined install+upgrade
  (`2 package(s) to install; 1 package(s) to upgrade`), plus `all packages
  present`, `no packages to remove`, `no packages requested` (empty/`None`
  packages never reads `CargoPackages` — seed `facts: {}`), `install <names>
  from git` (pins dropped to names, deduped in request order) / `install from
  git` (no names). Git is non-idempotent and never reads `CargoPackages`
  (`facts: {}` proves it); `present=False, git=...` uninstalls normally.
- `exception:` catches op-body raises during collection: `OperationError` with
  exact message `cargo: no published version found for package 'ripgrep'`
  (`name` uses `!r`), and `ValueError` for multiple ref flags
  (`cargo.packages takes only one of branch/tag/rev: branch, tag given -- cargo
  accepts a single ref selector per git install`) or ref without `git`
  (`cargo.packages takes branch/tag/rev only together with git: rev set without
  a git URL -- cargo's ref selectors choose a revision of a git source`). Ref
  validation runs before `present` branching (raises on `present=False` too).
- Elevation via per-case `elevated: true` + `_sudo`/`_su`/`_doas` works on
  install/remove (`sudo cargo install ripgrep`, `su -c 'cargo install ripgrep'`,
  `doas -n cargo install ripgrep`).

Pytest deduplication (`tests/modules/cargo/test_cargo.py`):

- 96 collected -> 32 collected (65 top-level functions removed by AST line spans,
  1 added `test_cargo_packages_seam_ignores_scope_arguments` to keep the
  SimulatedHost `cargo_home`/`root` scope-independence check; net -64 collected).
  Kept 32 Class C tests: SimulatedHost fact seams/copy/scope (7), `gather_fact`
  fan-out (3), fact `CommandError` exit 101 (1), pure helpers (4), bare-empty
  descriptor shells (2), unknown `**kwargs` absorption (1), op real-transport
  `FactCache` shell/`check` path (`test_cargo_packages_latest_scopes_fact_reads_and_upgrade`,
  1 — op fixtures stub facts via `FixtureFactCache` and never run op shells),
  `send_command` seam mutators (8), multi-step `run`/`run_prepare`+`run_apply`
  convergence (4), exports (1). `ruff format` run after AST slicing (reformats
  multi-line `assert` wraps from original file).
- Global manifest before -> after: `enabled` 57 -> 62 (facts 27 -> 30, ops 30 -> 32),
  `alias` 10 unchanged, `disabled` 237 -> 235 (`pending-triage` 160 -> 158; facts
  92 -> 91, ops 68 -> 67). Total manifest keys 304 -> 307 (+3 native leaves).
  Explicit fixture loaders: 727 passed / 237 skipped -> 807 passed / 235 skipped
  (cargo slice 80 passed, 0 skipped; 0 disabled cargo dirs).

- Certification on commit `95d48c99` (branch `cargo`, base `b8dd244b`) in
  detached worktree `.cache/wt-cargo-gate` with `PYTHONPATH=<wt>/src` and
  `env -C <wt>`: `reemote.__file__` verified inside worktree; explicit fixture
  loaders `807 passed, 235 skipped`; `test_cargo.py` (32) +
  `test_fact_call_arity.py` (24) green; `check_namespace.py cargo` OK (0 cargo
  `pending-triage`); `ruff check .` clean; `zensical build --strict` exit 0.
  Full `pytest -q` collection-aborts on a pre-existing manifest error
  (`manifest.operations.uv.venv: manifest entry has no leaf directory
  .../tests/fixtures/live/uv/venv`, caused by unanchored `venv/` in
  `.gitignore` hiding `tests/fixtures/live/uv/venv` from git — same on base
  `b8dd244b`). With `--ignore=tests/core/test_live_adapters_offline.py`:
  baseline `3 failed, 14482 passed`, commit `3 failed, 14418 passed` — the
  exact same 3 pre-existing `live/uv/venv` failures in
  `test_live_capture_offline.py` and `test_live_seeds_curated_offline.py`,
  and pass-count delta `-64` matches the exact net removed cargo unit tests.

### `files` batch (2026-12-26, branch `main`, base `18c6f774`)

- Scope: 31 upstream manifest entries (15 facts, 16 ops; 22 disabled `pending-triage`,
  7 other-disabled, 2 smoke `enabled` on `files.file`/`files.put`) -> 41 entries
  (`+6` native facts, `+4` native ops): facts `enabled` 18, `alias` 2 (`Flags` ->
  `files.FileFlags`, `Sha1File` -> `files.RemoteFileSha1`), `disabled` 1
  (`Block`); ops `enabled` 14 (incl. native `htpasswd`, `install`, `ini_option`,
  `download_url`), `alias` 1 (`rename` -> `files.move`), `disabled` 5 (`block`,
  `line`, `replace`, `template` — callable-based `files.edit`/`files.transform`
  edits are not YAML-serializable; `sync` — no rsync counterpart). Zero `files`
  `pending-triage` left. All 41 enabled/alias leaf dirs hold flat `.yaml` files only; the 6 disabled
  leaves retain their original upstream `.json` corpus (never run by the
  disabled loader, 1 skipped test per dir, and keeps the empty-of-enabled-cases
  dirs tracked in git — removing `.json` there emptied `Block` and `sync` and
  broke `manifest/fixtures mismatch: missing_on_disk` in the first isolated
  worktree run).
- Public-surface coverage: `files.__all__` has 20 fact classes (all covered:
  18 enabled fact leaves + 2 alias targets `FileFlags` and `RemoteFileSha1`) and
  16 public asyncgen operations (14 covered by enabled YAML leaves + `move`,
  also aliased by `rename`; the remaining 2, `edit` and `transform`, take a pure
  Python `Callable` arg and are left to `tests/core/test_files_edit.py` /
  `test_files_transform.py`, also cited in the disabled reasons for pyinfra
  `line`/`block`/`replace`/`template`).
- Cases: 404 YAML cases (`404 passed, 6 skipped` on `TestFact_files_*`/`TestOp_files_*`
  vs baseline `6 passed, 29 skipped`); 393 from generators plus 11 extra parse
  cases added for pytest dedup. Explicit fixture loaders overall: `807 passed,
  235 skipped` -> `1205 passed, 212 skipped`.
- Canonical `fact_kwargs_str` keys (composite `files.<Class> <kwargs_str>`):
  `files.File path=<p>`, `files.Directory path=<p>`, `files.Link path=<p>`,
  `files.FileContents path=<p>`, `files.RemoteFileSha1 path=<p>`, `files.Sha256File
  path=<p>`, `files.Sha1File` -> target `files.RemoteFileSha1`, `files.SameFile
  path=<p> target=<t>`, `files.FindInFile path=<p> pattern=<pat>`, `files.FileFlags
  path=<p>`, `server.Which command=curl` / `command=wget`, `server.Date` (bare key,
  empty `kwargs_str`). Positional op args bind to parameter names (`SameFile`
  positional `(path, target)` -> `path=..., target=...`).
- Fact harness notes:
  - `File`/`Directory`/`Link`/`Socket` share the guard + `stat -c ... || ls -ld`
    command with tilde expansion left unquoted (`~/...` -> `~/'...'`); `File`/
    `Directory`/`Link` return `None` (absent/unparseable) vs `False` (wrong type
    flag). `fact: null` cases must seed `shell_results` for the hidden-parent
    probe (`if [ -e ... ]; then [ -x ... ] || printf "#reemote-path-hidden\n"; ...`)
    or harness raises `KeyError` on unseeded shell; `False` cases do not probe.
  - Fact harness wraps `_run_case` in `freeze_time("2025-01-01")`, so `ls` `MMM DD
    HH:MM` rows resolve to year 2025 and datetime fields compare against ISO
    strings (`"2020-07-15T09:19:27"`). Pass `output: []` (or list of lines) or a
    string (kept verbatim, not re-split — check multi-line strings vs lists).
  - `FindInFile.parse` takes `(lines, path)` — `arg` dict `{"path": ..., "pattern": ...}`
    supplies `path` for both `command` and `process`. `interpolate_variables=True`
    uses double quotes; embedded `"` escapes as `\"` inside it.
  - `Md5File`/`Sha256File`/`Sha384File` share `cls.parse(stdout.splitlines())` on
    the real transport, so digit-count/non-hex/uppercase edge cases move cleanly
    into `command`+`output` YAML cases (`fact: null`).
- Op harness notes (`operations.py` v0.4.0):
  - `ctx.planning` is always `False` in `_run_case` -> `planning=True` soft-preview
    reasons of `move`/`copy`/`unarchive` stay in `tests/core/` (`test_files_move.py`,
    `test_files_copy.py`, `test_files_unarchive.py`), NOT fixture `reason`.
  - `coerce_operation_arguments` turns inner lists in tuple-of-pairs params into
    tuples before op body runs: `headers=[["only-one"]]` raises message with
    `('only-one',)` (tuple repr), not `['only-one']`.
  - `**kwargs` absorption is NOT fixture-testable (only formal named params pass
    signature check). `download` legacy kwargs (`url`/`checksum`/`validate`)
    `TypeError` therefore added as a unit test in
    `tests/core/test_files_download.py` (`test_download_rejects_pre_rename_control_side_kwargs`)
    and noted in `manifest.json`. Do NOT list formal kwargs in
    `allowed_dropped_kwargs` unless intended to be silently stripped.
  - `bytes_to_text` UTF-8-decodes first and only hex-encodes on `UnicodeDecodeError`:
    binary `put`/`install` content like `b"hello"` normalizes to `"hello"`, while
    `b"\x00\xff..."` normalizes to hex. Stream facts normalize to
    `{"stream": ..., "content": ...}`; `PutCommand` -> `["upload", text, dest]`;
    `GetCommand` -> `{"command_type": "GetCommand", "src": ..., "dest": {...}}`.
  - All `TransferCommand` subclasses (`PutCommand`, `GetCommand`,
    `InstallSpoolCommand`, `InstallBinarySpoolCommand`, `UnarchiveSpoolCommand`)
    are NEVER elevated by `parse_commands`, even with `elevated: true` and
    `kwargs: {_sudo: true}`. `InstallCommand`/`InstallValidateCommand` ARE shell
    commands and get `sudo`/`su`/`doas` prefixes.
  - Elevation order: `env K=V` innermost -> `su -c '...'` -> `sudo ...` -> `doas -n ...`.
    `InstallCommand` mode is `int(mode)` (octal-digit check first), so `"0644"` ->
    `chmod 644` (int 644, not `0o644`). Spool paths are deterministic sha1 prefixes
    (`/tmp/reemote-install-<sha1[:16]>/content`,
    `/tmp/reemote-download-<sha1(dest)[:16]>`).
  - `ini_option`/`htpasswd` read `FileContents(path)` BEFORE validating values ->
    seed `files.FileContents path=...` on `exception:` cases or a `KeyError`
    missing-fact raises instead of the expected `ValueError`. `htpasswd` default
    `apr_md5_crypt` hash is salted/random — only `apr_sha1` (`{SHA}...`) and
    `plain` are deterministic for expected-content assertions.
  - `download` `cache_time` compares `server.Date` (`datetime:...` aware string)
    against `File` `mtime` (`datetime:<iso>` naive UTC); `File` `mtime` must be
    `datetime:<iso>` string so `parse_value` yields a `datetime`. `Which("curl")`
    must be seeded (even `None` to fall through to `wget`/`auto`) whenever tool
    selection is reached.
  - `unarchive` archive extension matching is case-insensitive (`src.lower()`);
    `mode` check precedes format/checksum/dest checks. `move` overwrite reads
    `File(full_dest)` and yields `rm -rf full_dest` + `mv src dest` (verbatim
    `dest` even when `dest` was a directory); `copy` sha1-gates via
    `RemoteFileSha1` on both `src` and `full_dest`.

Pytest deduplication (`tests/modules/files/*.py`):

- 172 collected -> 55 collected (net `-117` in `tests/modules/files`, plus `+1` in
  `tests/core/test_files_download.py` for legacy `download` kwargs = net `-116`
  full suite). Kept 55 Class C tests (disjoint buckets): pure `SimulatedHost`
  seam checks (35: dict/False/None, per-store separation, caller-path/tilde
  keying, command-keyed vs path-keyed lookup, copy-on-read, symmetry, shell
  bypass), `gather_fact` fan-out tests (11), pure `_parse_size` accept/reject
  (6 collected incl. 5 param rows; fact harness has no `exception:`), and
  typed-sibling command identity (3: `Directory`/`Link`/`Socket` == `File.command`).
- `test_remote_file_sha1_keeps_its_own_probe_and_seam` narrowed to
  `test_remote_file_sha1_derives_from_the_remote_files_store` (probe shell half
  already covered by `Sha1File` alias YAML leaf). `test_files.py`,
  `test_files_find_in_file.py`, `test_files_find_in_files.py`,
  `test_files_find_info.py` `CannedShellHost` classes removed; AST line-span
  removal (include decorator line spans — `ast.get_source_segment` starts at
  `def` and drops `@pytest.mark.parametrize`!). Updated module docstrings to
  describe remaining pytest scope vs YAML fixture scope; `ruff format` on
  `tests/modules/files` only (revert `__init__.py` if untouched).
  Cross-directory check: `tests/core/test_files_flags.py` imported
  `CannedShellHost` from `tests.modules.files.test_files` — define it locally in
  `test_files_flags.py` before pruning (Grep all `tests.modules.<ns>` imports).
- Suspected bucket-4 reemote defects: none found (0 unexplained divergences).

Commit & certification (`d13e820dd246736613f49d5f665e2d377bf55ccd` on `main`, not pushed):

- Manifest global before -> after: enabled 62 -> 92, alias 10 -> 13, disabled
  235 -> 212 (pending-triage 158 -> 138: facts 91 -> 79, ops 67 -> 59).
- 41 enabled/alias leaf dirs hold 404 `.yaml` cases; 6 disabled leaf dirs keep
  their original 62 tracked upstream `.json` files and 0 `.yaml` files (an empty
  disabled dir vanishes from a clean checkout and trips `missing_on_disk`).
- Detached worktree `.cache/wt-files-gate` at `d13e820d` (`PYTHONPATH=<wt>/src`,
  `reemote.__file__` and `tests.__file__` verified inside worktree):
  `check_namespace.py files` OK; `files` fixture tests 410 collected ->
  `404 passed, 6 skipped`; explicit fixture loaders `1205 passed, 212 skipped`;
  `test_fact_call_arity.py` + `tests/modules/files` + `test_files_download.py` +
  `test_files_flags.py` `172 passed`; `ruff check .` clean; `zensical build
  --strict` `No issues found`.
- Plain `pytest -q` collection-aborts on `tests/core/test_live_adapters_offline.py`
  (`manifest.operations.uv.venv: manifest entry has no leaf directory` —
  `tests/fixtures/live/uv/venv` is hidden by unanchored `venv/` in `.gitignore`,
  identical on baseline `18c6f774`). With
 `--ignore=tests/core/test_live_adapters_offline.py`: `3 failed, 14302 passed`
  vs baseline `3 failed, 14418 passed` (exact `-116` delta, exact same 3
  pre-existing `live/uv/venv` failures in `test_live_capture_offline.py` and
  `test_live_seeds_curated_offline.py`).

### `server` batch (2026-12-27, branch `main`, base `637b5708`, commit `17ce18b3`)

- 72 manifest entries (facts 33 -> 49: 38 enabled/3 alias/8 disabled;
  operations 19 -> 23: 16 enabled/1 alias/6 disabled). Aliases:
  `server.Os` -> `server.Kernel`, `server.OsVersion` -> `server.KernelVersion`,
  `server.Sysctl` -> `sysctl.Sysctl`, `server.service` -> `systemd.service`.
  Disabled facts: `Command`, `Lastb`, `LoadAverage`, `Ports`, `RebootRequired`,
  `SecurityLimits`, `Selinux`, `TmpDir`; disabled operations: `packages`,
  `reboot`, `script`, `script_template`, `shell`, `sysctl` (keep their 37
  tracked upstream `.json` files so the dirs stay non-empty; one skipped
  loader test per disabled leaf). 556 `.yaml` cases across 58 enabled/alias
  leaves, including native leaves (`AuthorizedKeysFile`, `Env`,
  `HttpEndpoint`, `PythonVersion`, `SystemdServiceEnabled`,
  `SystemdServiceState`, `TcpEndpoint`, `User`, `fstab`, `etc_hosts`,
  `ssh_keypair`, `wait_url`, `wait_service`).
- Rewrite classes that appeared: baseline JSON -> YAML copies; invented
  reemote-native leaves for missing facts/ops; `family`-per-case only where
  needed (FreeBSD paths kept as YAML cases where still supported, disabled
  leaves for pyinfra-only FreeBSD facts); `elevated: true` + `_sudo` on
  every spool-install op; `allowed_dropped_kwargs` for dropped pyinfra
  kwargs (`hostname_file`, `public_keys`/`delete_keys` on `user`, etc.).
- Fact harness notes:
  - Callable `command` facts bind fixture `arg`; the harness runs the
    computed command and then asserts it in `host.ran_shells`, so a fixture
    `command` mismatch fails. This makes fact fixtures cover command/quoting
    tests, but only if the fixture declares the exact expected shell.
  - Fact harness has NO `exception:` support: fact-level parse `ValueError`s,
    unsafe-username/name validation and `CommandNotFoundError` propagation
    stay as pytests (17 kept).
  - `server._KeysPathStat` is a single composite fact keyed by
    `_(directory=<bool>, path=<path>)` -> `false` for wrong type or a
    `{user, group, mode}` dict for the real path; hidden traversal cases
    need the `#reemote-path-hidden` marker plus two-tier `TieredShellHost`
    pytests (fixtures cannot model the re-probe).
  - `SshKeyPair` command quoting for paths with spaces is a single plain
    YAML case with the exact `ssh-keygen -lf` shell; tilde usernames remain
    pytest-only validation.
- Operation harness notes:
  - Op-body `ValueError`/`OperationError` checks are fixture-expressible
    with `exception: {name, message}` and were converted for `etc_hosts`
    missing hostnames, all five `fstab` validation branches, `locale`
    missing/multiple definitions (including the already-in-state check),
    `timezone` missing `timedatectl`, `user` home-is-file, all
    `user_authorized_keys` wrong-type/unresolved-home branches,
    `ssh_keypair` passphrase/wrong-type/unresolved-home branches and the
    three `wait`/`wait_service` plan-time validation branches. Covered
    pytests with `pytest.raises` were then deleted.
  - BusyBox precedence needs explicit `busybox: false` YAML cases because
    `_BusyboxApplets: true` would otherwise select the applets:
    `group/add_busybox_false_overrides_probe.yaml`,
    `user/add_busybox_false_overrides_probe.yaml`; `create_home: true`
    omits `-H` and the follow-up mkdir/chown, so
    `user/add_busybox_create_home.yaml` pins the full applet sequence
    (`adduser -D ...`, `chpasswd`, `adduser USER GROUP` ...).
  - The `timezone` missing-`timedatectl` exception message embeds the host
    name (`... not found on fixture`), while the deleted pytest used
    `SimulatedHost(name="h")`.
  - `wait`/`wait_url`/`wait_service` yield `WaitForFactCommand`
    (`{"wait": "WaitForFactCommand"}`) so fixtures assert only the managed
    wait shape; polling/timeout/determinism tests stay in pytests.
- Pytest dedup (`tests/modules/server/test_server.py`):
  - 641 -> 373 top-level tests; 740 -> 373 collected (net `-367`; the
    removed parametrized baseline-table groups account for the extra
    collected delta).
  - Added 32 YAML cases before deleting pytests for parser/commander gaps:
    `PythonVersion` quotes-hostile interpreter, `Which` builtin/quoting,
    `GroupDetails` last-wins/short rows, `Locales` normalization/order/empty,
    `Last` parse edge cases, `LinuxDistribution` empty release,
    `LinuxGui` exact match, `HttpEndpoint` trailing newline, `TcpEndpoint`
    IPv6/noisy/chatter, `SshKeyPair` quoted spaces path, `Fstab`
    tab/comment/duplicate keys, `KernelModules` loading state, `Mounts`
    optional tags/blanks, `Processes` POSIX/BusyBox edge rows, `Port`
    netstat/ss malformed rows; plus `group/add_gid_string`, 28 `user` /
    `user_authorized_keys` no-op/edit/append/delete/directory/filename cases.
  - Kept Class C pytests: `SimulatedHost` seams/copy semantics and seam
    mutators (`send_command`), `gather_fact` fan-out, `TieredShellHost` /
    `UntraversableHomeHost` traversal probes, descriptor `.shell()` / render
    / hashability tests (including `AuthorizedKeysInstallCommand` post-cp
    chown ordering, owner quoting, `_KeysPathStat` gate, `Port._tool`),
    `_BusyboxApplets` probe/route, pure predicates (`is_*`, `EndpointReady`),
    private transform helpers, fact-level exceptions, unknown-kwargs
    absorption, and multi-step prepare/apply/dry-run/lockstep/wait polling.
  - The original broad classifier kept `busybox` and `pytest.raises` matches;
    both were narrowed/removed after checking YAML coverage so duplicate
    BusyBox dispatch and op-exception pytests were deleted. Module docstring
    rewritten; dead baseline fixture tables removed; `ruff check` clean.
- Suspected bucket-4 reemote defects: none found.
- Commit & certification (`17ce18b3` on `main`, not pushed):
  - Manifest global before -> after: enabled 92 -> 145, alias 13 -> 17,
    disabled 212 -> 175 (pending-triage 138 -> 104: facts 79 -> 58,
    operations 59 -> 46).
  - Detached worktree `.cache/wt-server-gate` at `17ce18b3`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree):
    explicit fixture loaders `1760 passed, 175 skipped` (`-k server`:
    `557 passed, 14 skipped`); `tests/modules/server/test_server.py`
    `373 passed`; `ruff check .` clean; `zensical build --strict`
    `No issues found`.
  - Full `pytest -q`: `2 failed, 13950 passed` (exact `-367` collected from
    `test_server.py`, 740 -> 373). Both failures are pre-existing on base
    `637b5708` (`tests/core/test_live_capture_offline.py::test_phase4_pin_and_exports`
    and `tests/core/test_live_seeds_curated_offline.py::test_curated_live_tree_covers_shared_modules_and_tiers`, reproduced
    in a base worktree; both still assert the old `reemote-testing v0.4.0`
    pin after the base pin bump to v0.5.0).

### `crontab` batch (2026-12-27, branch `main`, base `47f3cf28`, commit `0b0fe2da`)

- Manifest: baseline had one disabled pending-triage fact (`crontab.Crontab`)
  and one disabled pending-triage op (`crontab.crontab`). Enabled both and
  added five native leaves: `crontab.CrontabEntries`, `crontab.CronFile`,
  `crontab.CronFileEntries`, `crontab.CronFiles` facts and
  `crontab.cron_file` op; no aliases.
- 94 YAML cases across 7 enabled leaves: `Crontab` 7, `CrontabEntries` 12,
  `CronFile` 9, `CronFileEntries` 6, `CronFiles` 5, `crontab` 33,
  `cron_file` 22. Rewrote upstream JSON `Crontab`/`crontab` cases to YAML
  (upstream `Crontab` structured-output cases moved to native
  `CrontabEntries`); authored native cases for the cron-file family plus
  reemote privilege-flag/elevation and no-op branches.
- Rewrite classes that appeared: structured-to-raw split (pyinfra
  `crontab.Crontab` entries -> reemote raw `Crontab` text and native
  `CrontabEntries`); dropped-kwarg op rewrite (`crontab` drops pyinfra
  `user` and `interpolate_variables`, declared in `allowed_dropped_kwargs`);
  spool-and-install descriptors; native `cron_file` with relative path
  resolution under `/etc/cron.d`; `elevated: true` + `_sudo`/`_su`/`_doas`
  operation cases and `arg: {sudo/su/doas: true}` fact cases.
- Canonical command / harness notes:
  - `Crontab` command is raw `crontab -l 2>/dev/null || true`; elevated
    variants come from `Host._build_privileged_command` (`sudo crontab ...`,
    `su -c '...'`, `sudo su -c '...'`, `doas -n ...`). Output is raw text
    with any trailing newline preserved; empty/no-crontab output is `""`.
  - `CrontabEntries` reads through `Crontab` (no separate command), so its
    fixtures pin the same raw shell; dropped upstream `user` kwarg / user
    quotes-injection fact case intentionally omitted.
  - `CronFile` raw content fact: absent is `null`, empty existing file is
    `""`, presence marker without trailing newline reads absent; fixtures
    pin quoting for spaces/single quote paths and sudo read commands.
  - `CronFileEntries` delegates command to `CronFile` (same command
    pinning) and requires the user column.
  - `CronFiles` loops `/etc/cron.d/*` via one `sh -c` command emitting NUL
    records; fixtures pin the exact loop shell, unknown marker skip and
    elevation variants.
- Pytest dedup (`tests/modules/crontab/test_crontab.py`):
  - 72 -> 46 collected (net `-26`); added 5 YAML cases for fixture-expressible
    gaps before deleting pytests: `CrontabEntries/elevated_doas_read.yaml`,
    `CronFile/elevated_sudo_absent.yaml`,
    `CronFiles/elevated_sudo_empty_output.yaml`,
    `crontab/named_up_to_date_noop.yaml`,
    `cron_file/newline_user_rejected.yaml`.
  - Deleted duplicate fact command/parse/elevation tests and operation
    command/update/validation tests now covered by fixtures; narrowed mixed
    seam tests (`CrontabEntries` flag stores, `CronFile` remote-files seam,
    `CronFiles` projection, `cron_file` install/remove round trips).
  - Kept Class C pytests: private helpers (`_schedule_value`,
    `_desired_fields`, `_render`, `_parse_line`, `_fields_differ`,
    `_find_entry`, `_edit_crontab`, `_parse_cron_file_line`,
    `_render_cron_file`, `_cron_file_path`, `_find_cron_file_entry`,
    `_edit_cron_file`), `Crontab.parse` trailing-newline rejoin,
    `SimulatedHost` seams and `FactCache` caching, descriptor
    `.shell()`/quoting/hashability and `_spool_path`/`_cron_file_spool_path`
    contracts, `cron_file` ownership repair, unknown-`**kwargs` absorption,
    `send_command` seam mutators, end-to-end plan/apply/dry-run/lockstep and
    determinism, exports.
- Surprises:
  - `CrontabEntries` and `CronFileEntries` fixture `command` must match the
    underlying raw fact shell (no derived command of their own).
  - `cron_file` rejects any whitespace in `user` including newline;
    `newline_user_rejected.yaml` preserves that branch.
- Suspected bucket-4 reemote defects: none found.
- Commit & certification (`0b0fe2da` on `main`, not pushed):
  - Manifest global before -> after: enabled 145 -> 152, alias 17 -> 17,
    disabled 175 -> 173 (pending-triage 104 -> 102: facts 58 -> 57,
    operations 46 -> 45).
  - Detached worktree `.cache/wt-crontab-gate` at `0b0fe2da`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree):
    explicit fixture loaders `1854 passed, 173 skipped`; crontab module
    `46 passed`; `ruff check .` clean; `zensical build --strict`
    `No issues found`.
  - Full `pytest -q`: `13926 passed` (exact `-26` collected vs baseline
    `47f3cf28` `13952 tests collected`).

### `dnf` batch (2026-12-27, branch `main`, base `9f6923c7`, commit `f3515e3e`)

- Manifest: baseline had 8 pending-triage entries (`dnf.DnfDisabledModules`,
  `dnf.DnfEnabledModules`, `dnf.DnfRepositories` facts and `dnf.key`,
  `dnf.module`, `dnf.packages`, `dnf.repo`, `dnf.rpm` operations); enabled all
  eight and added 14 native leaves (facts `DnfAvailableGroups`, `DnfGroups`,
  `DnfInstalledModules`, `DnfPackages`, `DnfRepoFile`, `DnfRepoList`,
  `DnfUpgradable`, `RpmGpgKeys`, `RpmPackage`, `RpmProvides`; operations
  `clean`, `group`, `makecache`, `update`). 22 enabled leaves, no aliases;
  `dnf.module` keeps `allowed_dropped_kwargs: ["switch"]`.
- 260 YAML cases across the 22 enabled leaves (0 legacy JSON): facts
  `DnfAvailableGroups` 4, `DnfDisabledModules` 4, `DnfEnabledModules` 5,
  `DnfGroups` 4, `DnfInstalledModules` 4, `DnfPackages` 4, `DnfRepoFile` 6,
  `DnfRepoList` 5, `DnfRepositories` 6, `DnfUpgradable` 8, `RpmGpgKeys` 5,
  `RpmPackage` 5, `RpmProvides` 7; operations `clean` 8, `group` 13, `key` 19,
  `makecache` 4, `module` 14, `packages` 82, `repo` 27, `rpm` 22, `update` 4.
  Rewrote the 37 baseline JSON cases to YAML plus native coverage for every
  reemote fact/op branch (including 17 quoting/elevation gap cases added
  during pytest dedup).
- Rewrite classes that appeared: JSON->YAML; dropped pyinfra kwarg
  (`dnf.module switch`); spool-and-install descriptors for `dnf.repo`
  (`DnfRepoUploadCommand` + `DnfRepoInstallCommand` with `mkdir/cp/chmod/rm`
  in one `sh -c`, 0600 when `proxy_password`) and `dnf.key` (upload to
  sha1-derived `/tmp` dir + `rpm --import && rm -rf`); fact-key alignment
  (`DnfRepositories` keeps fixed fields and `options` sub-dict); raw-content
  `DnfRepoFile` marker; `elevated: true` + `_sudo`/`_su`/`_doas`/`_env`
  cases; `commands: []` no-op cases with explicit `reason`.
- Canonical fact keys and contracts:
  - `dnf.RpmProvides capabilities=('clamav-update', 'clamav-scanner-systemd')`
    sorts capability tuples; a pinned package request still queries the bare
    name (`capabilities=('kernel-devel',)` for `kernel-devel=4.18.0-240.el8`).
    `dnf.DnfRepoFile path=/etc/yum.repos.d/<src>.repo` carries raw content or
    `null`; `dnf.RpmPackage package=<name-or-path>`.
  - YAML quoting: fact keys with spaces/semicolons need double quotes;
    `commands` entries containing single-quoted shell tokens can stay plain
    YAML scalars.
  - `dnf.packages`: `latest` reads `DnfUpgradable` only when installed
    unpinned requests exist (pinned/glob-pinned names skip the read); reason
    order follows request order; excludes are globbed against names;
    `update_cache` yields `makecache` first and inherits repo scoping;
    `allow_downgrade` routes only pinned installed-name mismatches to
    `dnf downgrade -y --allowerasing`; `_split_version` splits on the last
    `=`; `DnfUpdateCommand` from `update=True` carries only `exclude`.
  - `shlex.quote` treats `=`, `+`, `%`, `@`, `,`, `:`, `.`, `/`, `-` as safe,
    so odd repo ids/exclude globs/package names must be written already quoted
    in fixtures (`'--enablerepo=odd repo'`, `'--exclude=python-*'`,
    `'nginx;touch /tmp/pwned'`). `--disablerepo=*` always renders quoted.
  - `dnf.repo` content line order is `[src]`, `name=`, `baseurl=`, `enabled=`,
    `gpgcheck=`, `gpgkey=`, `repo_gpgcheck=`, `includepkgs=`, `proxy=`,
    `proxy_username=`, `proxy_password=`, `module_hotfixes=`, `priority=`,
    `skip_if_unavailable=`; booleans render 1/0, `None` omits. Invalid
    `priority` (negative int/string, space, newline, word, non-ASCII digit)
    raises `priority must be a non-negative integer, got: {priority!r}` after
    the `DnfRepoFile` fact read — six per-value fixtures preserve all branches.
  - `dnf.rpm`: the `RpmPackage` file fact answers authoritatively over the
    `package=`/`version=` hint; staged-file absence falls back to the hint.
- Pytest dedup (`tests/modules/dnf/test_dnf.py`):
  - 387 -> 189 collected (net `-198`). Kept Class C pytests: `SimulatedHost`
    seams/copy semantics and seam mutators (`send_command`), `gather_fact`
    fan-out, `ScriptedShellHost` query counting, pure private helpers
    (`_rpmvercmp`, `_sort_rpm_versions`, glob-pin helpers,
    `_normalize_group_types`), descriptor structure/SCP/elevation checks,
    unknown-`**kwargs` absorption, multi-step `run`/prepare/apply/dry-run/
    determinism convergence and the general inventory/host/meta-parameter/
    fact-cache/files tests.
  - Added 17 YAML cases during dedup for quoting/elevation gaps the initial
    classification missed (13 `packages` odd repo/disable/enable/exclude/
    package-name quoting cases, `clean/clean_quotes_odd_repo_id`,
    `repo/remove_quotes_odd_path`, `key/remove_quotes_odd_keyid_release`,
    `group/mark_remove_elevated_sudo`); re-check pure descriptor pytests
    against fixtures before deleting them.
  - Narrowed `test_dnf_repo_proxy_password_installs_0600` to its
    `send_command` seam `file_stats["mode"] == 600` assertion (content and
    `chmod 0600` are covered by `repo/add_all_options.yaml`).
  - `CannedShellHost` removed as unused once canned parse tests moved to
    fixtures; `ScriptedShellHost`, `_module_entries`, `_group_entries` kept.
    Module docstring rewritten; `ruff check` clean.
- Suspected bucket-4 reemote defects: none found.
- Commit & certification (`f3515e3e` on `main`, not pushed):
  - Manifest global before -> after: enabled 152 -> 174, alias 17 -> 17,
    disabled 173 -> 165 (pending-triage 102 -> 94: facts 57 -> 54,
    operations 45 -> 40).
  - Detached worktree `.cache/wt-dnf-gate` at `f3515e3e`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree):
    explicit fixture loaders `2114 passed, 165 skipped` (`-k dnf`:
    `260 passed`); `tests/modules/dnf/test_dnf.py` `189 passed`;
    `tests/core/test_fact_call_arity.py` `24 passed`; `ruff check .` clean;
    `zensical build --strict` `No issues found`.
  - Full `pytest -q`: `13728 passed` in 166.68s (exit 0).

### `flatpak` batch (2026-12-27, branch `main`, base `51e560cc`)

- Manifest: baseline had 3 pending-triage entries (`flatpak.FlatpakPackage`,
  `flatpak.FlatpakPackages` facts and `flatpak.packages` operation); enabled
  all three and added 2 native leaves: fact `flatpak.FlatpakUpdates` and
  operation `flatpak.latest` (`flatpak.packages` keeps
  `allowed_dropped_kwargs: ["purge"]` for the dropped pyinfra
  `--delete-data` path). No aliases.
- 63 YAML cases across the 5 enabled leaves (0 legacy JSON): facts
  `FlatpakPackage` 7, `FlatpakPackages` 8, `FlatpakUpdates` 5; operations
  `packages` 33, `latest` 10. Rewrote the 8 baseline JSON cases (plus 3
  existing YAML cases) and added native coverage for absent/error outputs,
  header-only/blank/dedup parsing, runtime version default, scope flags,
  `method` scope migration, no-op/empty/remote/bare-string branches,
  `latest` install-then-update ordering, `purge` dropped kwarg, shell quoting
  and `_sudo`/`_su`/`_doas` elevation.
- Rewrite classes that appeared: JSON->YAML; dropped pyinfra kwargs
  (`flatpak.packages purge`); renamed parameter migration (`user: bool` ->
  `method: "system"|"user"`, rendered as explicit `--system`/`--user`);
  pyinfra `app` argument removed (always `--app`); fact-key alignment
  (`FlatpakPackages`/`FlatpakUpdates` keyed `method=system`/`method=user`;
  `FlatpakPackage` is not read by the op); absent `{}` -> `null`;
  `requires_command` dropped; `elevated: true` + `_sudo`/`_su`/`_doas` cases.
- Canonical fact keys and contracts:
  - `flatpak.FlatpakPackages` / `flatpak.FlatpakUpdates` stub keys are
    `method=system` / `method=user` (`fact_kwargs_str` sorted `k=v`).
  - Fact commands are guarded with `2>/dev/null || true`; an unavailable
    `flatpak` binary therefore reads as `None` (`FlatpakPackage`) or `[]`
    (`FlatpakPackages`/`FlatpakUpdates`).
  - `FlatpakPackage` parses only indented `ID:`/`Ref:`/`Version:` rows; a
    missing `Version:` defaults to `""`; version strings keep suffixes like
    `21.0-Omega`.
  - Invalid `method` raises `ValueError("flatpak method must be 'system' or
    'user'")` in the op body before any fact read, so it is
    fixture-expressible via `exception:` (fact harness has no `exception:`,
    so fact-scope rejection stays in pytest).
  - `flatpak.packages` reads `FlatpakPackages` only; `latest=True` reads
    `FlatpakUpdates` only when at least one requested ID is installed, yields
    installs first then updates, and is ignored when `present=False`.
    Reasons are `N package(s) to install|update|remove`,
    `all packages present`, `all packages present and up to date`,
    `no packages to remove`, `no packages requested` (empty/None request
    returns without a fact read); joined with `"; "` when both install and
    update are yielded.
  - `remote` is stripped/hollowed (`""` -> absent) and applies only to
    install commands (`--remote=...` rendered before shell-quoted names).
  - `flatpak.latest` is a dedicated delegate to `_packages(present=True,
    latest=True)` with no separate semantics.
- Pytest dedup (`tests/modules/flatpak/test_flatpak.py`):
  - 63 -> 29 collected (net `-34`: 33 removed functions including one
    parametrized `test_flatpak_facts_render_the_selected_scope` with 2 rows).
    Kept Class C pytests: `SimulatedHost` flatpak fact seams and copy
    semantics, `send_command` seam mutators, `gather_fact` fan-out,
    scoped-fact validation (`ValueError` during gather / unknown scope
    parametrized), unknown-`**kwargs` absorption, multi-step
    `run`/`run_prepare`+`run_apply`/dry-run convergence and the public
    operation-name structural check. `CannedShellHost` stays for gather
    checks; unused `KODI_OUTPUT`/imports removed; module docstring rewritten
    to describe remaining pytest scope vs YAML fixture scope.
- Suspected bucket-4 reemote defects: none found.
- Commit & certification (`0c78cf55` on `main`, not pushed):
  - Manifest global before -> after: enabled 174 -> 179, alias 17 -> 17,
    disabled 165 -> 162 (pending-triage 94 -> 91: facts 54 -> 52,
    operations 40 -> 39).
  - Pre-commit isolated worktree at `51e560cc` with copied flatpak
    fixtures/manifest/test: explicit fixture loaders `-k flatpak`
    `63 passed, 2276 deselected`; `tests/modules/flatpak/test_flatpak.py`
    29 passed; `tests/core/test_fact_call_arity.py` 24 passed;
    `ruff check` clean.
  - Detached worktree `.cache/wt-flatpak-gate` at `0c78cf55`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree):
    explicit fixture loaders `2177 passed, 162 skipped`; flatpak module
    `29 passed`; `tests/core/test_fact_call_arity.py` `24 passed`;
    `ruff check .` clean; `zensical build --strict` `No issues found`.
  - Full `pytest -q`: `13642 passed` in 162.16s vs baseline `51e560cc`
    `13676 tests collected` (exact net `-34` collected from removed pytests).

### `gem` batch (2026-12-27, branch `main`, base `0c78cf55`)

- Manifest: baseline had 2 pending-triage entries (`gem.GemPackages` fact and
  `gem.packages` operation); enabled both and added 3 native fact leaves:
  `gem.GemHome`, `gem.GemRemoteVersions`, `gem.GemUserInstallDir`. No aliases.
- 112 YAML cases across 5 enabled leaves (0 legacy JSON): facts `GemPackages`
  22, `GemRemoteVersions` 7, `GemUserInstallDir` 6, `GemHome` 6; operation
  `packages` 71. Rewrote the 3 baseline JSON cases and added native coverage
  for live gem listing shapes (multi-version rows, `default:`/trailing default
  annotations, platform tags, dotted names), scope overrides/quoting, remote
  version options/parsing, user-install dir and home-store chains, pin and
  glob-pin install/removal, latest upgrade/install/remote-forwarding, removal
  store gate (plain/user/pinned scopes), install controls (bindir/env/norc/
  force), local `gem_source` stateless install, `override_platform_install_dir`
  install/remove/unresolved-dir, op-body validation errors and
  sudo/su/doas elevation.
- Rewrite classes that appeared: JSON->YAML; fact return shape migrated from
  pyinfra's `{name: [versions]}` dict to reemote's `list[GemPackageInfo]`;
  `requires_command` dropped; commands updated to reemote's deterministic
  flags (`gem install|update|uninstall --norc --no-user-install --no-document`
  and `-a`/`--version`/`-x`/`-I`); baseline `add_packages`/`remove_packages`
  now seed the exact fact kwargs keys and the removal store-gate facts;
  `present=False` removals add `GemHome` and home-pinned `GemPackages` rows.
- Canonical fact keys and contracts:
  - `gem.GemPackages` stub keys are
    `gem_bin=<bin>, gem_home=<dir|None>, gem_path=<dir|None>, user_install=<bool>`
    (sorted `fact_kwargs_str`); user scope pins `GEM_HOME`/`GEM_PATH` via
    `gem env user_gemhome` with the `gem env` USER INSTALLATION DIRECTORY
    label fallback; explicit `gem_home`/`gem_path` render quoted env
    assignments; parse returns sorted/deduped `{name, version[, default]}`.
  - `gem.GemRemoteVersions` key is
    `gem_bin=gem, gem_home=None, gem_path=None, name=<pkg>, norc=<bool>,
    pre_release=<bool>, repository=<url|None>`; options render `--norc`,
    `--source`, `--prerelease`; parse preserves newest-first exact-name rows
    with dedup and platform stripping.
  - `gem.GemUserInstallDir` key is `gem_bin=gem`.
  - `gem.GemHome` key is `doas=False, gem_bin=gem, su=False, sudo=False`
    (`sudo=True`/`su=True`/`doas=True` variants for elevated reads). The
    elevated read self-wraps the chain as `sudo sh -c '<quoted chain>'`; the
    fixture declares `arg: {sudo: true}` plus that exact `command` because
    `GemHome.command()` takes no kwargs.
  - `gem.packages` reads `GemPackages(gem_bin, gem_home, gem_path,
    user_install)`, `GemHome(sudo=<request escalation>)`,
    `GemPackages(gem_home=home, gem_path=home, ...)` for the plain-scope
    store gate, `GemUserInstallDir` for `override_platform_install_dir`, and
    `GemRemoteVersions(...)` for unpinned `latest`. Plain-scope removal
    (`user_install=False, gem_home=None, gem_path=None`) always reads
    `GemHome` (even with an empty listing) and re-reads the home-pinned store
    when it resolves; user/`gem_home`/`gem_path` scopes are not home-gated.
  - All yielded descriptors are `Command` subclasses with `.shell()`
    (`GemInstallCommand`/`GemUpdateCommand`/`GemRemoveCommand`); no harness
    normalizer change needed. `elevated: true` per-case plus `_sudo`/`_su`/
    `_doas` renders `sudo ...`, `su -c '<quoted shell>'`, `doas -n ...`.
  - `latest=True` raises inside the async generator body when
    `GemRemoteVersions` is empty for an unpinned request:
    `ValueError("gem: no remote version found for package '<name>'")`; the
    op-body validation `ValueError`s are likewise fixture-expressible via
    `exception:`. `present=False` removal reasons join the store-gate
    snapshot: `... not removable by gem (default or outside the writable
    store): bundler`.
- Surprises / suspected bucket-4 findings:
  - `gem.py` has an unreachable validation branch:
    `if override_platform_install_dir and (gem_home is not None or
    gem_path is not None): raise ValueError("override_platform_install_dir
    cannot be combined with gem_home/gem_path")`. Reaching it requires
    `user_install=True` (which the earlier check requires), but that already
    raises the scope `ValueError` (`gem.packages takes gem_home/gem_path only
    when user_install=False...`) first. Fixture
    `reject_platform_override_with_gem_path` asserts the actual scope
    message; flag the dead branch for follow-up cleanup (no behavioural hole).
- Pytest dedup (`tests/modules/gem/test_gem.py`):
  - 110 -> 43 collected (net `-67`: removed 61 test functions including two
    parametrized `test_gem_packages_rejects_invalid_*` with 5 and 3 rows,
    plus `_RecordingShellHost`, `LISTING_OUTPUT`, `_HOME_DIR_SED` and the
    unused `command_shell` import; module docstring rewritten). Kept Class C
    pytests: pure private helpers; gem shim subprocess resolution of the
    user pin and home-store chain; `SimulatedHost` fact seams/copy semantics
    and `send_command` mutators; real-transport `_RoutingShellHost` store
    gate and privileged read; `gather_fact` fan-out and command failure
    surfacing; structural `GemUpdateCommand`/empty-token descriptor checks,
    exports and unknown `**kwargs` absorption; multi-step
    `run`/`run_prepare`+`run_apply`/dry-run convergence.
- Commit & certification (`26ec7093` on `main`, not pushed):
  - Manifest global before -> after: enabled 179 -> 184, alias 17 -> 17,
    disabled 162 -> 160 (pending-triage 91 -> 89: facts 52 -> 51,
    operations 39 -> 38).
  - Pre-commit isolated worktree at `0c78cf55` with copied gem
    fixtures/manifest/test: explicit fixture loaders `-k gem`
    `112 passed, 2337 deselected`; `tests/modules/gem/test_gem.py`
    `43 passed`; `ruff check` clean.
  - Detached worktree `.cache/wt-gem-gate` at `26ec7093`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree):
    explicit fixture loaders `2289 passed, 160 skipped`; gem fixture
    loaders `112 passed, 2337 deselected`; gem module `43 passed`;
    `tests/core/test_fact_call_arity.py` `24 passed`; `ruff check .` clean;
    `zensical build --strict` `No issues found`.
  - Full `pytest -q`: `13575 passed` in 164.17s vs baseline `0c78cf55`
    `13642 passed` (exact net `-67` collected from removed pytests).

### `git` batch (2026-12-27, branch `main`, base `26ec7093`)

- Manifest: baseline had 10 disabled git entries: 6 pending-triage facts
  (`GitBranch`, `GitConfig`, `GitLocalCommit`, `GitRemoteBranchCommit`,
  `GitTag`, `GitTrackingBranch`), 3 pending-triage operations (`config`,
  `repo`, `worktree`) and `git.bare_repo` (`reemote.modules.git has no
  operation bare_repo`). Enabled the 9 pending entries and added 6 reemote-
  native fact leaves: `GitHeadDetached`, `GitIsRepo`, `GitRemoteUrl`,
  `GitSshKeyConfigured`, `GitStatus`, `GitSubmodule`. `bare_repo` stays
  disabled with its concrete reason. No aliases. Metadata:
  `git.repo.allowed_dropped_kwargs = ["user", "group", "ssh_keyscan"]`,
  `git.worktree.allowed_dropped_kwargs = ["user", "group"]`.
- 183 YAML cases across 15 enabled leaves (0 legacy JSON in enabled leaves;
  the 4 baseline `bare_repo` JSON cases remain untouched under the disabled
  dir): facts `GitBranch` 5, `GitConfig` 10, `GitHeadDetached` 6,
  `GitIsRepo` 6, `GitLocalCommit` 10, `GitRemoteBranchCommit` 8,
  `GitRemoteUrl` 7, `GitSshKeyConfigured` 6, `GitStatus` 6, `GitSubmodule` 7,
  `GitTag` 4, `GitTrackingBranch` 8 (= 83); operations `config` 24, `repo` 42,
  `worktree` 34 (= 100). Rewrote all 76 baseline enabled-leaf JSON cases to
  YAML (2 were initially omitted pending the bucket-4 mixed-case-key defect
  below and restored by the follow-up fix), kept all
  5 baseline YAML cases' stems and added native/gap coverage: guarded git probes and prefix/tab/SHA
  parsing, `shlex` quoting of repo/ref/remote/branch/key/value endpoints,
  first-line-only and fail-open (`None`/empty/clean) branches, valueless and
  first-`=` config rows, repo `.git` gate skipping fact reads, config scope
  precedence (`repo` wins over `system`), multi-value add/no-op, worktree
  `create`/new-branch/commitish/force/user/detached/`assume_repo_exists`,
  remove/pull/up-to-date/not-tracking no-ops, op-body errors via `exception:`
  (`create_requires_repo`, `create_invalid_repository`,
  `pull_from_bad_remote_branch`), repo clone/update/submodule/tag/branch/
  `clone=False`/`update=False` branches and sudo/su/doas elevation.
- Rewrite classes that appeared: JSON->YAML; fact return shape migrated from
  pyinfra dicts/scalars to reemote shapes (`GitConfig` -> `list[GitConfigItem]`
  `{key, values}` in first-appearance order; `GitTag` -> `list[GitTagInfo]`
  `{name}` preserving listing order; `GitSubmodule` -> `list[GitSubmoduleStatus]`
  `{path, sha, state, describe}` split on the last `" ("`; `GitStatus` ->
  `GitStatusSummary` `{dirty, staged, unstaged, untracked}`; `GitHeadDetached`
  -> tri-state bool/`None`; `GitIsRepo` -> bool via exact `"true"`;
  `GitRemoteUrl`/`GitSshKeyConfigured` scalar facts); `requires_command`
  dropped; fact commands aligned to reemote's guarded `test -d <repo> && (cd
  <repo> && git ...)` chains plus `git remote get-url [--push] <remote> | head
  -n 1` and the batched `ssh -T` probe; `git.repo` clone now renders
  `git clone <src> [--depth N] [--branch <b>] <dest>` (no `mkdir -p`/`cd`/
  `chown` wrapper, and `ssh_keyscan`/`user`/`group` dropped); worktree gates on
  `git._DirectoryExists` (`path=<dest>/.git`, `path=<worktree>`); upstream
  `pull_rebase from_remote_branch.json` renamed to
  `pull_rebase_from_remote_branch.yaml`.
- Canonical fact stub keys and contracts:
  - `git._DirectoryExists` -> `path=<path>` (only exists/absence probe used by
    ops; not a manifest leaf).
  - `git.GitConfig` -> `repo=<repo|None>, system=<bool>` (global reads use
    `repo=None, system=False`, system reads `repo=None, system=True`).
  - `git.GitBranch` -> `repo=<repo>`; `git.GitTag` -> `repo=<repo>`.
  - `git.GitLocalCommit` -> `ref=<ref>, repo=<repo>`.
  - `git.GitRemoteBranchCommit` -> `branch=<branch>, remote=<remote>,
    repo=<repo>`.
  - `git.GitTrackingBranch` -> `repo=<repo>`.
  - Other fact leaf keys follow their signature: `git.GitHeadDetached`
    `repo=<repo>`, `git.GitIsRepo` `repo=<repo>`, `git.GitRemoteUrl`
    `push=<bool>, remote=<remote>, repo=<repo>`, `git.GitSshKeyConfigured`
    `host=<host>, timeout=<secs>, user=<user>`, `git.GitStatus`
    `repo=<repo>`, `git.GitSubmodule` `repo=<repo>`.
  - All yielded descriptors are `Command` subclasses with `.shell()`
    (`GitConfigCommand`, `GitCloneCommand`, `GitFetchCommand`,
    `GitCheckoutCommand`, `GitPullCommand`, `GitRepoPullCommand`,
    `GitRemoteSetUrlCommand`, `GitSubmoduleUpdateCommand`,
    `GitWorktreeAddCommand`, `GitWorktreeRemoveCommand`); no harness
    normalizer change needed. `elevated: true` plus `_sudo`/`_su`/`_doas`
    renders `sudo ...`, `su -c '<quoted shell>'`, `doas -n ...`.
  - Op-body `OperationError`/`ValueError`s are fixture-expressible when raised
    while collecting the async generator (worktree `requires_repo`,
    `invalid_repository`, malformed `from_remote_branch`; repo `clone=False`
    missing repo) via `exception:` (4 such fixtures).
- Surprises / bucket-4 findings:
  - `git.config` (unlike pyinfra's `_normalise_config_key`) did not lowercase
    the section/variable names when matching existing `GitConfig` entries, so
    a mixed-case requested key against real git's lowercased key was treated
    as absent and re-written. Minimal reproducer: with
    `GitConfig` `repo=None, system=False` returning `[{"key":
    "init.defaultbranch", "values": ["main"]}]`, calling
    `git.config(key="init.defaultBranch", value="main")` yields
    `git config --global init.defaultBranch main` (`changed=True`) instead of
    the no-op `[]`; likewise `multi_value=True, key="Remote.origin.Fetch"`
    against `remote.origin.fetch` emits `--add`. Upstream cases
    `config/set_existing_mixed_case_key.json` and
    `config/add_existing_multi_value_mixed_case_key.json` were omitted rather
    than encoded with buggy expectations in `570dea81` and restored as YAML
    by the follow-up fix below. `config/set_subsection_differs_in_case.yaml`
    still rewrites because subsection case stays significant. RESOLVED in
    `ae855f05` (see the follow-up bullet below).
  - `GitCloneCommand` renders a dest-named clone without the upstream
    `mkdir -p`/`cd`/`chown` wrapper; `clone_path_dest` remains as a duplicate-
    contract regression case (same commands as `clone`), and `clone_keyscan*`
    cases now assert the dropped `ssh_keyscan` yields a plain clone.
  - `git.worktree` reasons and raise messages are stable strings asserted in
    fixtures: `worktree must be given a repository`, `Repository <repo> does
    not exist`, malformed `from_remote_branch` `ValueError` and
    `Repository <repo> does not exist and clone=False` for `git.repo`.
  - `git.repo` reads `git.GitConfig` `repo=<dest>, system=False` before
    origin-url reconciliation and `git.GitLocalCommit`/`GitRemoteBranchCommit`
    for pull decisions; `branch_switch_up_to_date` asserts fetch+checkout with
    no pull when local==remote.
- Pytest dedup (`tests/modules/git/test_git.py`):
  - 143 -> 49 collected (net `-94`: removed 94 test functions plus the
    `CannedShellHost` helper, the now-unused `pytest` and
    `OperationError` imports, and rewrote the module docstring; kept the 3
    `materialize_*` helpers). Removed all fact `CannedShellHost`/parse/command
    tests for manifest-backed facts, config/repo/worktree op-body branch tests
    now covered by YAML fixtures (including the four `exception:` fixtures), and
    redundant command-string tests. Closed 8 fixture gaps first (all verified
    in memory and via explicit loaders before pruning): `GitConfig/system_empty`,
    `GitLocalCommit/short_sha_rejected`,
    `GitRemoteBranchCommit/no_tab_single_column`,
    `GitRemoteUrl/push_custom_remote`,
    `GitSubmodule/describe_on_synced`, `GitTag/preserves_listing_order`,
    `GitTrackingBranch/changed_row_not_searched`, and
    `repo/submodules_up_to_date`.
  - Kept Class C pytests: `SimulatedHost` fact seams/copy semantics (12 facts,
    21 tests including gather_fact fan-out and namespace exports); descriptor
    `.shell()` rendering, quoting, elevation and unknown `**kwargs` absorption
    for `config`/`worktree`/`repo`; `send_command` seam mutations; end-to-end
    `run`/`run_prepare`+`run_apply`/dry-run convergence tests.
- Commit & certification (`570dea81` on `main`, not pushed):
  - Manifest global before -> after: enabled 184 -> 199, alias 17 -> 17,
    disabled 160 -> 151 (pending-triage 89 -> 80: facts 51 -> 45,
    operations 38 -> 35).
  - Pre-commit isolated worktree at `26ec7093` with copied git
    fixtures/manifest/test: git fixture cases `181 passed` (+ 1 disabled
    `bare_repo` skip); `-k git` loader slice `191 passed, 1 skipped` (the 10
    extra passes are cargo tests whose IDs contain `git`);
    `tests/modules/git/test_git.py` `49 passed`; `ruff check` clean.
  - Detached worktree `.cache/wt-git-gate` at `570dea81`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree):
    explicit fixture loaders `2470 passed, 151 skipped` (vs `2289 passed,
    160 skipped` at `26ec7093`: `+181` fixture passes, `-9` skips since 9 of 10
    git leaves enabled); git fixture cases `-k git` `191 passed, 1 skipped`
    (+10 cargo matches); `tests/modules/git/test_git.py` + fact-call-arity
    `73 passed` (49 + 24); `ruff check .` clean; `zensical build --strict`
    `No issues found`.
  - Full `pytest -q`: `13481 passed` in 162.33s vs baseline `26ec7093`
    `13575 passed` (exact net `-94` collected from removed pytests;
    `tests/fixtures` stays in `norecursedirs` while `pending-triage` entries
    remain, so the +181 fixture cases are certified only via the explicit
    loaders).
- Follow-up fix `ae855f05` (on `main`, base `dd791382` after the `go` batch,
  not pushed) resolving the bucket-4 `git.config` mixed-case-key defect:
  - Real git verified empirically: `init.defaultBranch` writes/reads as
    `init.defaultbranch`; `Remote.Origin.URL` stores as `remote.Origin.url`
    (subsection case preserved); `Remote.origin.Fetch` stores as
    `remote.origin.fetch`.
  - Added `_normalize_config_key` in `src/reemote/modules/git/git.py`
    (lowercases `parts[0]` and `parts[-1]`, preserves middle subsection
    parts, matching pyinfra's `_normalise_config_key` rule); applied to both
    stored entries and the requested key in `git.config`, and to stored
    entries in `git.repo`'s `remote.origin.url` lookup;
    `GitConfigCommand.shell()` still renders the user-supplied key verbatim.
  - `SimulatedHost.set_git_config` (`tests/simulated_host.py`) normalizes the
    key on write so the seam models git's canonical store spelling.
  - Restored `config/set_existing_mixed_case_key.yaml` (`init.defaultBranch`
    against stored `init.defaultbranch` -> `commands: []`, reason
    `git config init.defaultBranch is set to main`) and
    `config/add_existing_multi_value_mixed_case_key.yaml`
    (`Remote.origin.Fetch` multi-value against `remote.origin.fetch` ->
    `commands: []`); updated manifest `git.config.note`; added
    `test_git_config_end_to_end_mixed_case_key_converges` (module pytests
    49 -> 50 collected, covering SimulatedHost canonical store convergence
    and mixed-case seeded seam no-op).
  - Detached worktree `.cache/wt-gitcfg-gate` at `ae855f05`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree):
    explicit fixture loaders `2593 passed, 149 skipped`; git fixture slice
    `-k git` `193 passed, 1 skipped` (183 git cases + 10 cargo matches);
    `tests/modules/git/test_git.py` + `tests/core/test_fact_call_arity.py`
    `74 passed` (50 + 24); `ruff check .` clean; `zensical build --strict`
    `No issues found`; full `pytest -q` `13413 passed` in 168.01s.

### `go` batch (2026-12-27, branch `main`, base `570dea81`)

- Manifest: baseline had 2 disabled pending-triage go entries (`go.GoPackages`
  fact and `go.packages` operation). Enabled both and added 9 reemote-native
  leaf dirs (6 facts: `GoLatestVersion`, `GoVersion`, `GoEnv`,
  `GoInstalledSDKs`, `GoModuleInfo`, `GoBinaryBuildInfo`; 3 operations:
  `env`, `cache_clean`, `build`). No aliases and no
  `allowed_dropped_kwargs` were needed (`**kwargs` absorption is covered by
  kept pytests).
- 121 YAML cases across 11 enabled leaves (0 legacy JSON): facts
  `GoPackages` 10, `GoLatestVersion` 9, `GoVersion` 6, `GoEnv` 7,
  `GoInstalledSDKs` 4, `GoModuleInfo` 10, `GoBinaryBuildInfo` 10 (= 56);
  operations `packages` 38, `env` 11, `cache_clean` 5, `build` 11 (= 65).
  Rewrote the 12 baseline YAML cases in place and added 109 native cases:
  fact guards/quoting, empty/malformed fail-open outputs, hostile module/
  path tokens, filtered `GoEnv` reads, `GoPackages` row attachment and
  `module_path` retention, binary build header/build-row forms, pin and
  glob-pin install/removal, registry-aware latest install/upgrade/error,
  sudo/su/doas elevation, `go.env` unset-before-set batching, cache flag
  selection, `GoBuildCommand` `sh -c` rendering and toolchain idempotence.
- Rewrite classes that appeared: YAML->YAML rewrite (the baseline go leaves
  were already YAML); fact return shape migrated from pyinfra's
  `{path: [versions]}` dict to reemote's `list[GoPackageInfo]`
  (`{path, version[, module_path]}`; `module_path` only when the owning
  module differs from the command path); `requires_command: go` dropped
  (the fact command is self-guarded); `GoPackages` command widened to the
  first-GOPATH guard (`if [ -z "$BINDIR" ]; then GOPATH=$(go env GOPATH);
  [ -n "$GOPATH" ] || exit 0; BINDIR="${GOPATH%%:*}/bin"; fi;`), and the
  removal descriptor shares that guard; `go.packages` `=<version>` pins
  translate to `@<version>` tokens and reason strings assert the reemote
  contract (`1 package(s) to install`, `all packages present`, etc.).
- Canonical fact stub keys and contracts:
  - `go.GoPackages` (no-arg fact) -> bare `list[GoPackageInfo]` under
    `"go.GoPackages"`.
  - `go.GoLatestVersion` -> composite `module=<module>`; single-arg fact,
    e.g. `go.GoLatestVersion module=example.com/tool` -> `"v2"` or `null`.
  - `go.GoVersion` (no-arg fact) -> bare `GoVersionInfo` dict or `null`
    under `"go.GoVersion"`.
  - `go.GoEnv` -> composite `keys=(<sorted tuple repr>)`, e.g.
    `go.GoEnv keys=('GOFLAGS', 'GOPROXY')`; `go.env` always reads the
    sorted requested-key tuple via `process(host, keys=...)`.
  - `go.GoInstalledSDKs` (no-arg read) -> bare mapping; the custom-dir
    fixture declares `arg: {search_dirs: [...]}` plus the exact `command`.
  - `go.GoModuleInfo` -> `path=<path>` composite when an operation reads it;
    fixtures for the fact itself use no `facts` stub.
  - `go.GoBinaryBuildInfo` -> `path=<path>` composite (e.g.
    `go.GoBinaryBuildInfo path=/out/bin/app`) -> `GoBuildInfo` dict or
    `null`; `go.build` reads `GoVersion` plus `GoBinaryBuildInfo` for the
    output binary and skips both when `force=True`.
  - All yielded descriptors are `Command` subclasses with `.shell()`
    (`GoInstallCommand`, `GoRemoveCommand`, `GoEnvSetCommand`,
    `GoEnvUnsetCommand`, `GoCleanCommand`, `GoBuildCommand`); no harness
    normalizer change needed. `elevated: true` per-case plus `_sudo`/`_su`/
    `_doas` renders `sudo ...`, `su -c '<quoted shell>'`, `doas -n ...`;
    the build fixture also uses `_env: {GOOS: linux}` + `_sudo` to exercise
    `sudo env GOOS=linux sh -c '...'`.
  - `go.packages` `latest=True` raises `OperationError` inside the async
    generator when an installed unpinned package gets no registry answer;
    the fixture asserts it via `exception:` with `commands: []`.
- Surprises / bucket-4 findings:
  - `.gitignore`'s unanchored `build/` and `env/` rules swallowed the new
    native leaf dirs `tests/fixtures/modules/go/build` and `.../go/env`;
    force-added both paths. `check_namespace.py go` caught the omission.
  - `pytest -k go` also selects `cargo` tests (the substring `go` in
    `cargo`); the exact go fixture slice is
    `-k "(go_Go or go_packages or go_env or go_cache_clean or go_build) and
    not cargo"` (121 cases).
  - `GoPackages` and `GoBinaryBuildInfo` keep different compiler-version
    conventions: `GoPackages` needs a `mod` row after a `path` row and skips
    `(devel)`, while `GoBinaryBuildInfo` keeps `go_version` with its `go`
    prefix and preserves `(devel)` in `module_version`;
    `GoVersion`/`GoInstalledSDKs` strip a `go` prefix from the version.
  - No suspected bucket-4 reemote defects were found in the go surface.
- Pytest dedup (`tests/modules/go/test_go.py`):
  - 119 -> 50 collected (net `-69`: removed 69 test functions plus the
    now-unused `PYINFRA_COMMAND`, `PYINFRA_OUTPUT` constants and `json`
    import; module docstring rewritten). Removed all fixture-expressible
    fact command/parse/real-transport tests and operation idempotence/body
    tests now covered by the 121 YAML cases. Kept Class C pytests: pure
    pin/wildcard helpers; `SimulatedHost` fact seams and copy semantics for
    all seven facts; `gather_fact` fan-out and parameterized cache keys;
    structural descriptor rendering/empty/hostile/elevation tests;
    fact `CommandError` surfacing; unknown `**kwargs` absorption;
    `send_command` seam mutators; end-to-end `run`/`run_prepare`+`run_apply`/
    dry-run convergence; exports.
- Commit & certification (`dd791382` on `main`, not pushed):
  - Manifest global before -> after: enabled 199 -> 210, alias 17 -> 17,
    disabled 151 -> 149 (pending-triage 80 -> 78: facts 45 -> 44,
    operations 35 -> 34).
  - Authoring worktree `.cache/wt-go-work` at `570dea81`: go fixtures
    `121 passed`; explicit loaders `2591 passed, 149 skipped`; ruff clean.
  - Detached worktree `.cache/wt-go-gate` at `dd791382`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree):
    explicit fixture loaders `2591 passed, 149 skipped` (vs `2470 passed,
    151 skipped` at `570dea81`: `+121` fixture passes, `-2` skips from the 2
    enabled go leaves); go fixture slice `121 passed`;
    `tests/modules/go/test_go.py` + fact-call-arity `74 passed` (50 + 24);
    `ruff check .` clean; `zensical build --strict` `No issues found`;
    `check_namespace.py go` `OK`.
  - Full `pytest -q`: `13412 passed` in 169.31s vs baseline `570dea81`
    `13481 passed` (exact net `-69` collected from removed pytests;
    `tests/fixtures` stays in `norecursedirs` while `pending-triage` entries
    remain, so the +121 fixture cases are certified only via the explicit
    loaders).

### `gpg` batch (2026-12-27, branch `main`, base `ae855f05`)

- Manifest: baseline had 6 disabled pending-triage gpg entries (4 facts:
  `GpgKey`, `GpgKeyrings`, `GpgKeys`, `GpgSecretKeys`; 2 operations:
  `dearmor`, `key`). Enabled all 6 and added 9 reemote-native leaf dirs
  (3 facts: `GpgKeyDetails`, `GpgTrust`, `GpgVerify`; 6 operations:
  `delete_key`, `export_key`, `gen_key`, `import_key`, `refresh_keys`,
  `trust`). No aliases and no `allowed_dropped_kwargs` were needed
  (`**kwargs` absorption is covered by kept pytests).
- 146 YAML cases across 15 enabled leaves (0 legacy JSON; 33 upstream JSON
  files deleted): facts `GpgKey` 4, `GpgKeyDetails` 10, `GpgKeyrings` 9,
  `GpgKeys` 7, `GpgSecretKeys` 6, `GpgTrust` 5, `GpgVerify` 10 (= 51);
  operations `key` 30, `dearmor` 6, `import_key` 20, `export_key` 8,
  `delete_key` 7, `gen_key` 7, `trust` 11, `refresh_keys` 6 (= 95).
  Rewrote upstream cases against reemote's typed entries and added native
  coverage for command quoting, malformed/truncated colon records, empty
  outputs, stream-only install spool+install and selective/full removal,
  idempotent no-ops, dest keyring imports with a private `GNUPGHOME`,
  armor/secret export, gen/delete/trust/refresh, sudo elevation and
  op-body validation `ValueError`s.
- Rewrite classes that appeared: JSON->YAML for all 33 upstream fixtures;
  typed values (`GpgKey` file returns `list[GpgKeyInfo]`, `GpgKeyrings`
  returns `{path, format, keys}` entries, `GpgKeys`/`GpgSecretKeys` return
  `list[GpgKeyInfo]`); `GpgKey/key_from_url.json` dropped (reemote's fact
  rejects a URL `src` in-command instead of fetching); `requires_command`
  dropped; 7 upstream `key/keyserver_*.json` fixtures dropped because
  keyserver fetching is not part of `gpg.key` (covered by
  `refresh_keys` instead); `key/custom_mode.json` and `dearmor/custom_mode.json`
  dropped/fold into fixed `0644` install mode; destination keyring imports
  use per-dest temp `GNUPGHOME`; `key` install is stream-only via
  `GpgKeyUploadCommand`/`GpgImportUploadCommand` transfer dicts and
  deterministic sha1 spool paths (`/tmp/reemote-gpg-key-<sha1>/key.gpg`,
  `/tmp/reemote-gpg-import-<sha1>/import.gpg`); selective removal yields
  `GpgKeyDeleteKeysCommand` plus `GpgKeyEmptyCleanupCommand` for binary
  keyrings, whole-file `GpgKeyRemoveCommand` for armored all-match, and
  armored partial-match raises `ValueError`.
- Canonical fact stub keys and contracts:
  - `GpgKey`/`GpgKeyDetails`/`GpgVerify` fixtures have no `facts` stub
    (root fact cases); op lookups use composite keys where read.
  - `gpg._KeyringFileExists path=<dest>` -> bool.
  - `gpg.GpgKeyrings directories=('/etc/apt/keyrings',)` or
    `directories=('/etc/apt/keyrings', '/usr/share/keyrings')` -> list of
    `{path, format, keys}` entries; the fact command uses two `find` sweeps
    with a temporary `GNUPGHOME`.
  - `gpg.GpgKeys` and `gpg.GpgSecretKeys` -> bare lists of `GpgKeyInfo`
    (colon parser keeps only the last subkey and skips truncated
    records).
  - `gpg.GpgTrust` -> bare list of `{fingerprint, ownertrust}` entries;
    `GpgTrust.COMMAND` is `gpg --batch --export-ownertrust 2>/dev/null ||
    true` and levels 1..6 map into reemote's level names.
  - `GpgKey`, `GpgKeyDetails`, `GpgVerify` are root fact cases with no
    `facts` stub (no operation reads them through `FactCache`); the
    `GpgVerify` precedence is GOODSIG > BADSIG > NO_PUBKEY > ERRSIG and
    defaults to `{valid: false, status: error}`.
  - All yielded descriptors are `Command` subclasses with `.shell()`
    (`GpgKeyUploadCommand`/`GpgImportUploadCommand` are `TransferCommand`
    dicts handled by the harness's `_normalize_transfer`); `elevated: true`
    per-case plus `_sudo`/`_su`/`_doas` renders elevated shells.
- Surprises / bucket-4 findings:
  - No ignored files under the gpg leaves (unlike `go/build`, `go/env`,
    `uv/venv`); plain path-scoped `git add` captured all 146 YAML files.
  - `GpgKeyrings` command stitches two `find` passes and a temp
    `GNUPGHOME`; fixtures must assert the exact computed command via
    `GpgKeyrings.command(...)` rather than hand-writing it.
  - `GpgVerify`/`GpgKeyDetails` fact commands reject empty arguments with
    `ValueError`; those fact validation paths stay in pytests (fact cases
    have no `exception:` support).
  - `gpg.refresh_keys` normalizes str/list/tuple keyids to a tuple; the
    tuple form stays in a kept pytest while str/list forms are fixture cases.
  - No suspected bucket-4 reemote defects were found in the gpg surface.
- Pytest dedup (`tests/modules/gpg/test_gpg.py`):
  - 254 -> 114 collected (net `-140`: removed 110 test functions, kept 101
    functions; two refresh tests narrowed to the non-YAML tuple keyids and
    unknown-`**kwargs` absorption forms). Module docstring rewritten and 17
    newly unused constants removed. Removed all fixture-expressible fact
    command/parse and operation idempotence/validation tests; kept Class C
    coverage: fact validation and `SimulatedHost` seams/copy semantics,
    `gather_fact` fan-out, private keyid/spool helpers and keyring probe,
    structural descriptor rendering and elevation, unknown `**kwargs`
    absorption, `send_command` seam mutators, end-to-end
    `run`/dry-run/determinism, and the `gen_key` `real_name` meta-parameter
    collision regression. Review follow-up tightens the `import_key`,
    `delete_key` and `trust` unknown-`**kwargs` tests from command-count
    assertions to exact descriptor equality, and extends the
    `GpgKeyEmptyCleanupCommand` and `_KeyringFileExists` real-transport
    tests with unsafe-path shell-quoting assertions.
- Review follow-up fixtures: added `key/remove_by_id_other_keyring_in_dir.yaml`
  and `key/install_keyid_other_keyring_present_installs.yaml` (sibling
  keyring in the same directory must not be touched/matched when `dest` is
  set), `key/install_keyid_all_present_noop.yaml` (multi-keyid `all()`
  no-op with plural reason) and `key/remove_keyid_empty_working_dirs.yaml`
  (explicit empty `working_dirs` still raises the removal validation).
- Commit & certification (`99cff720` amended on `main`, not pushed):
  - Manifest global before -> after: enabled 210 -> 225, alias 17 -> 17,
    disabled 149 -> 143 (pending-triage 78 -> 72: facts 44 -> 40,
    operations 34 -> 32).
  - Explicit fixture loaders: before 2593 passed, 149 skipped -> after 2739
    passed, 143 skipped (+146 fixture passes, -6 skips from the 6 enabled
    entries); exact gpg fixture slice `-k "gpg and not RpmGpgKeys and not
    deb822_inline_gpg_key and not dnf_repo"` `146 passed`;
    `check_namespace.py gpg` `OK`.
  - Detached worktree `.cache/wt-gpg-gate3` at `99cff720`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree):
    explicit fixture loaders `2739 passed, 143 skipped`; exact gpg fixture
    slice `146 passed`; `tests/modules/gpg/test_gpg.py` `114 passed`;
    `tests/core/test_fact_call_arity.py` `24 passed`; `ruff check .` clean;
    `zensical build --strict` `No issues found`; full `pytest -q`
    `13273 passed` in 164.74s vs baseline `ae855f05` `13413 passed` (exact
    net `-140` collected from removed pytests; `tests/fixtures` stays in
    `norecursedirs` while `pending-triage` entries remain, so the +146
    fixture cases are certified only via the explicit loaders).

### `hardware` batch (2026-12-28, branch `main`, base `99cff720`)

- Manifest: baseline had 9 disabled pending-triage hardware fact entries (no
  hardware operations in manifest). Enabled 7 (`hardware.BlockDevices`,
  `hardware.CpuInfo`, `hardware.Cpus`, `hardware.Ipv4Addrs`,
  `hardware.Ipv6Addrs`, `hardware.Memory`, `hardware.NetworkDevices`) and
  aliased the 2 pyinfra-only names (`hardware.Ipv4Addresses ->
  hardware.Ipv4Addrs`, `hardware.Ipv6Addresses -> hardware.Ipv6Addrs`).
  Added 6 reemote-native fact leaf dirs with enabled entries:
  `DefaultIpv4Address`, `DiskStats`, `DmiInfo`, `LsBlk`, `SmbiosInfo`,
  `SwapEnabled`. No `allowed_dropped_kwargs` or `family` metadata was
  needed; all leaves hold fact cases only.
- 131 YAML cases across 15 manifest entries (0 legacy JSON; all 31 upstream
  JSON files deleted in the same edit): `BlockDevices` 7, `CpuInfo` 8,
  `Cpus` 7, `DefaultIpv4Address` 12, `DiskStats` 6, `DmiInfo` 4,
  `Ipv4Addresses` 1 (alias), `Ipv4Addrs` 17, `Ipv6Addresses` 1 (alias),
  `Ipv6Addrs` 17, `LsBlk` 9, `Memory` 9, `NetworkDevices` 23,
  `SmbiosInfo` 5, `SwapEnabled` 5. Converted the 31 upstream fixtures to
  YAML and authored 100 new cases covering parser branches and
  malformed/empty fallbacks previously exercised only by module pytests:
  block-device header/none/duplicate edges, lscpu flag splitting and
  colon truncation, cpus whitespace/decimal/blank handling, diskstats
  4-18 discard columns and beyond-flush truncation, DMI sysfs filtering
  and inner colons, IPv4/IPv6 JSON/ifconfig/text projections (aliases in
  listing order, incomplete/non-dict nodes, last duplicate section wins),
  `LsBlk` tree recursion and non-dict pruning, vmstat total/KB fallbacks,
  swapon header/blank handling, and `NetworkDevices` unusable entries.
- Rewrite classes that appeared: JSON->YAML for all 31 upstream fixtures;
  `requires_command` dropped (reemote hardware facts have no command gate);
  the two alias leaves reshaped the projected fact from pyinfra's scalar
  primary string to reemote's per-interface address list
  (`{"eth0": ["1.2.3.4", "5.6.7.8"]}` and `{"eth0": ["2a01::01"]}`)
  matching `Ipv4Addrs`/`Ipv6Addrs` return shapes; fact commands asserted
  verbatim as the module `COMMAND` strings.
- Canonical fact contracts / `shell_results`:
  - All leaves are root fact cases (no `facts` stub, no `arg`); every
    fact is a bare fact class dispatch under `hardware.<Fact>`.
  - `DefaultIpv4Address` runs two shells: primary route probe
    `ip -j route show default 2> /dev/null || ip route show default 2>
    /dev/null || route -n 2> /dev/null || true` seeded via `output`, plus
    the interface inventory command `ip -j addr show 2> /dev/null || ip
    addr show 2> /dev/null || ifconfig -a` seeded via `shell_results`
    (dict keyed by that exact command with `exit_status: 0` and `stdout`
    lines) so gateway-to-interface pairing resolves; direct-route,
    non-default, malformed JSON and empty cases assert `null`.
  - `hardware.Ipv4Addresses` / `hardware.Ipv6Addresses` aliases do not
    change the test method prefix (`hardware.Ipv4Addresses`), only the
    target fact and expected list-valued fact shape.
  - All fact commands are plain `Command` strings (no operation
    descriptors) so no harness normalizer change was needed.
- Surprises / bucket-4 findings:
  - The two alias leaves initially failed an in-memory probe with a
    scalar-vs-list fact shape mismatch (`Ipv4Addresses` and
    `Ipv6Addresses` upstream JSON projected a single primary address
    string); classified as bucket 3 alias projection and fixed in YAML
    plus manifest `target`/`note`, after which all 131 cases passed.
  - `DmiInfo`/`SmbiosInfo` values containing colons must keep inner
    colons while empty/whitespace values are dropped; `CpuInfo` truncates
    at the second colon instead.
  - `NetworkDevices` text JSON/ifconfig paths keep state for unusable
    entries and last duplicate section wins; `LsBlk` preserves integer
    sizes and `null` mountpoints.
  - No ignored files under `tests/fixtures/modules/hardware`; plain
    path-scoped `git add` captured all 131 YAML files and 31 deletions.
  - No suspected bucket-4 reemote defects were found.
- Pytest dedup (`tests/modules/hardware/test_hardware.py`):
  - 143 -> 49 collected tests (removed 94 fixture-expressible parse/
    transport test functions plus the `CannedShellHost` and
    `RoutingStubHost` stubs; removed the now-unused `Host` import and
    rewrote the module docstring). Kept Class C coverage: `SimulatedHost`
    fact seams (reads, default values, copy/deep-copy semantics; the
    `Cpus`/`Memory`/`SwapEnabled` facts have no copy-semantics test),
    `gather_fact` fan-out across hosts, and namespace export identity
    checks for each fact class and entry TypedDict.
- Commit & certification (`c00e18e4` on `main`, not pushed):
  - Manifest global before -> after: facts enabled 136 -> 149, alias
    15 -> 17, disabled 87 -> 78 (pending-triage 40 -> 33, other-disabled
    47 -> 45); operations unchanged (enabled 89, alias 2, disabled 56);
    total enabled 225 -> 238, alias 17 -> 19, disabled 143 -> 134
    (pending-triage 72 -> 65, other-disabled 71 -> 69).
  - `check_namespace.py hardware` `OK`; in-memory `make_fact_tests` probe
    `131 OK, 0 failures`.
  - Detached worktree `.cache/wt-hardware-gate` at `c00e18e4`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree):
    explicit fixture loaders `2870 passed, 134 skipped` (vs `2739 passed,
    143 skipped` at `99cff720`: +131 fixture passes, -9 skips from the 9
    enabled/aliased entries); hardware fixture slice `-k "hardware"`
    `131 passed, 2873 deselected`; `tests/modules/hardware/test_hardware.py`
    `49 passed`; `ruff check .` clean; `zensical build --strict`
    `No issues found`; full `pytest -q` `13179 passed` in 174.26s vs
    baseline `99cff720` `13273 passed` (exact net `-94` collected from
    removed pytests; `tests/fixtures` stays in `norecursedirs` while
    `pending-triage` entries remain, so the +131 fixture cases are
    certified only via the explicit loaders).

### `lxd` batch (2026-12-28, branch `main`, base `c00e18e4`)

- Manifest: upstream shape had `lxd.LxdContainers` (fact) and
  `lxd.container` (operation) as disabled pending-triage and no other lxd
  entries. Enabled all 30 entries (16 facts, 14 operations) with notes after
  adding 28 reemote-native leaf dirs; zero lxd pending-triage remain. No
  `alias`, `target`, `family`, `allowed_dropped_kwargs` or top-level
  `elevated` manifest metadata was needed; elevation is per-case.
- 206 YAML cases across 30 enabled leaves (65 fact, 141 operation; 0 legacy
  JSON; deleted the 7 upstream JSON files in the same edit:
  `LxdContainers/stripped.json` + the six `container/*.json` files):
  - Facts (16/65): LxdContainers 3, LxdImageAliases 4, LxdImages 4,
    LxdInstanceConfig 6, LxdInstanceSnapshots 6, LxdInstanceState 5,
    LxdInstances 4, LxdNetworks 4, LxdOperations 3, LxdProfiles 4,
    LxdProjectConfig 4, LxdProjects 3, LxdServerInfo 3,
    LxdServerResources 3, LxdStoragePools 3, LxdStorageVolumes 6.
  - Operations (14/141): container 7, image 10, image_alias 8, instance 22,
    instance_config 10, instance_state 11, instance_copy 7,
    instance_snapshot 9, network 11, operation 8, profile 9, project 11,
    storage_pool 9, storage_volume 9.
- Rewrite classes that appeared: JSON->YAML for the two upstream leaves;
  dropped `requires_command: lxc` from the LxdContainers fact case
  (reemote facts have no command-existence gate); replaced upstream
  `noop_description` with explicit `reason` and added reasons to upstream
  operation cases; added an elevated `_sudo: true` case to `container`
  (upstream had no elevation). All new cases are YAML.
- Coverage: every fact's default/remote/project command rendering,
  empty-project omitting `--project`, guarded single-target `lxc query`
  reads with `2>/dev/null || true`, URL percent-encoding of unsafe instance
  names and project values with spaces, quoting of unsafe project/pool
  names, empty stdout (`[]`/`{}`/`null`), snapshots projection (missing/null
  -> []), and passthrough of extra keys; every operation's
  create/update/delete/no-op branches with explicit reason strings,
  validation ValueErrors/OperationErrors, non-custom storage-volume
  collision errors, image-drift reporting only, reconciliation ordering and
  drift, stateless no-fact-read branches (`facts: {}`), remote/project
  scoping, sudo/su elevation, operation cancel-then-wait ordering, and
  cancel/wait validation errors.
- Canonical fact contracts / `facts` stub keys:
  - Fact cases use `arg` (scalar, positional list, or kwargs dict) with
    `output` single-line JSON; guarded empty stdout asserted as `fact:
    null` / `[]` / `{}` per fact.
  - Operation fact stubs use `fact_kwargs_str` composite keys with sorted
    kwargs and empty strings rendered as `k=`: bare `lxd.LxdContainers`,
    `lxd.LxdImages project=default, remote=`,
    `lxd.LxdInstanceConfig instance=web1, project=default, remote=`,
    `lxd.LxdOperations remote=`, `lxd.LxdProjects remote=`,
    `lxd.LxdStorageVolumes pool=default, project=default, remote=`.
  - Nested list values in operation kwargs (e.g.
    `config: [limits.cpu=2]`, `devices: [[eth0, nic, [network=lxdbr0]]]`)
    are coerced by `coerce_operation_arguments` into annotated tuple types
    automatically.
- Command descriptor handling:
  - All operation-command descriptors subclass `Command` with `.shell()`;
    `parse_commands` normalizes them to exact shell strings with no harness
    change.
  - Elevation cases set per-case `elevated: true` plus kwargs `_sudo: true`
    or `_su: true`, rendering `sudo ...` / `su -c '...'`.
  - `LxdOperationWaitCommand` subclasses `WaitCommand` (no `.shell()`);
    cases assert the normalized `{"wait": "LxdOperationWaitCommand"}` dict
    in the command list (e.g. cancel+wait `[lxc operation delete abc,
    {wait: ...}]`).
  - No new harness normalizer or `reemote-testing` release was needed.
- Surprises / bucket-4 findings:
  - `.gitignore`'s unanchored `instance/` rule ignores
    `tests/fixtures/modules/lxd/instance/`; plain `git add` silently omitted
    all 22 files. Force-added with
    `git add -f -- tests/fixtures/modules/lxd/instance`;
    `check_namespace.py lxd` flags the ignored files until staged.
  - `network/existing_config_drift` initially expected drift for config
    already matching the existing network entry; fixed to
    `ipv4.nat=false` so the set command is yielded.
  - Fingerprint detection only omits `--alias` for a 64-char lowercase hex
    sha256; both alias and fingerprint cache paths are covered.
  - No suspected bucket-4 reemote defects were found.
- Pytest dedup (`tests/modules/lxd/test_lxd.py`):
  - 156 -> 62 collected tests (removed 94: all fixture-expressible fact
    command/parse/real-transport tests and the pure operation body tests
    across all 14 operations). Kept: private helpers (6), exports/`__all__`
    (2), SimulatedHost fact seams (16, including copy-on-read; the mixed
    snapshots test narrowed to seam-only), descriptor shell rendering and
    `command_shell` elevation (18), `LxdOperationWaitCommand` (3),
    `container` unknown-`**kwargs` absorption (1), `send_command` seam
    mutators (9), end-to-end run/dry-run/determinism (7).
  - Kept `CannedShellHost` for wait polling; removed unused `OperationError`
    import and `SNAPSHOTS_DOC`/`UNMANAGED_NETWORK`/`CONTAINERS_OUTPUT`
    constants; rewrote the module docstring to scope fixtures vs remaining
    pytests.
- Commit & certification (`5f4cccd6` on `main`, not pushed):
  - Manifest global before -> after (base `c00e18e4`): facts enabled
    149 -> 165, alias 17 -> 17, disabled 78 -> 77 (pending-triage
    33 -> 32, other-disabled 45 -> 45); operations enabled 89 -> 103,
    alias 2 -> 2, disabled 56 -> 55 (pending-triage 32 -> 31,
    other-disabled 24 -> 24); total enabled 238 -> 268, alias 19 -> 19,
    disabled 134 -> 132 (pending-triage 65 -> 63, other-disabled 69 -> 69).
  - `check_namespace.py lxd` `OK` in the detached worktree (after the ignored
    `instance/` dir is tracked).
  - Detached worktree `.cache/wt-lxd-gate` at `5f4cccd6`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree):
    explicit fixture loaders `3076 passed, 132 skipped` vs `2870 passed,
    134 skipped` at `c00e18e4` (+206 lxd cases, -2 disabled skips); lxd
    fixture slice `-k lxd` `206 passed, 3002 deselected`;
    `tests/modules/lxd/test_lxd.py` `62 passed`;
    `tests/core/test_fact_call_arity.py` `24 passed`; `ruff check .` clean;
    `zensical build --strict` `No issues found`; full `pytest -q`
    `13085 passed` in 160.15s vs `13179 passed` at `c00e18e4` (exact net
    `-94` collected; `tests/fixtures` stays in `norecursedirs` while
    pending-triage entries remain, so the +206 fixture cases are certified
    only via the explicit loaders).

### `iptables` batch (2026-12-28, branch `main`, base `5f4cccd6`)

- Manifest: upstream shape had only four disabled pending-triage facts
  (`iptables.Ip6tablesChains`, `iptables.Ip6tablesRules`,
  `iptables.IptablesChains`, `iptables.IptablesRules`) and two disabled
  pending-triage operations (`iptables.chain`, `iptables.rule`). Replaced
  all six with 14 enabled fact entries and 8 enabled operation entries
  (10 fact + 6 operation reemote-native leaves added); zero iptables
  pending-triage remain. No `alias`, `target`, `family`,
  `allowed_dropped_kwargs` or top-level `elevated` metadata was needed;
  elevation is per-case.
- 210 YAML cases across 22 enabled leaves (55 fact, 155 operation; 0 legacy
  JSON; deleted the 26 upstream JSON files in the same edit plus the one
  dropped YAML fixture):
  - Facts (14/55): Ip6tablesChains 4, Ip6tablesPersistence 4,
    Ip6tablesRules 3, Ip6tablesRulesOrdered 2, Ip6tablesTables 2,
    Ip6tablesVersion 2, IpSets 4, IptablesChains 6, IptablesModules 2,
    IptablesPersistence 7, IptablesRules 6, IptablesRulesOrdered 6,
    IptablesTables 2, IptablesVersion 5.
  - Operations (8/155): chain 15, flush 12, ipset 15, policy 11,
    restore 12, rule 71, save 9, zero 10.
- Rewrite classes that appeared: JSON->YAML conversion for 26 upstream
  fixtures (4 fact JSONs, 5 chain JSONs, 17 rule JSONs) and rewriting the
  two existing upstream YAML fixtures (`Ip6tablesChains/nat_table.yaml`,
  `IptablesChains/table_quotes_injection.yaml`); replaced upstream
  `noop_description` with explicit `reason` (and added reasons to all
  operation cases), dropped `requires_command` from fact cases (reemote
  facts have no command-existence gate), and rewrote save-fact commands to
  include the `|| sudo -n` root fallback. All new cases are YAML and add
  empty/unparseable fact paths, quoting injection, IPv6 surfaces,
  idempotent no-ops, validation errors, wait forwarding and per-case sudo
  elevation (`elevated: true` + `_sudo: true`).
- Coverage: every fact's exact shell (including `|| sudo -n` root fallback
  for save/ordered/persistence reads and the world-readable
  proc/`lsmod`/`ipset` forms), table/chain/path quoting, empty/unparseable
  fail-open defaults, IPv6 siblings, ordered column parsing and chain
  filtering; every operation's full match rendering (protocol lowercasing,
  negations, typed matchers ctstate/multiport/limit/match_set/log_level/
  position, ICMP/ICMPv6 symbolic mapping and protocol module map,
  `--to-destination`/`--to-ports`/`--to-source` NAT shortcuts), idempotent
  no-op reasons, drift/synced persistence gating, explicit `ValueError`
  messages, wait validation/forwarding (`-w`, `-w N`) and sudo-wrapped
  shells.
- Canonical fact contracts / `facts` stub keys:
  - Fact fixtures supply explicit `command`, `output`, `fact` plus optional
    `arg` kwargs binding `process` (e.g. `{table: mangle}`,
    `{table: filter, chain: INPUT}`, `{path: '/tmp/my rules.v6'}`);
    `fact_kwargs_str` renders plain unquoted `key=value` strings, so
    operation `facts` keys are e.g.
    `iptables.IptablesChains table=filter` / `table=fi;lter` /
    `table=nat`, `iptables.Ip6tablesChains table=filter`,
    `iptables.IptablesRules table=filter` / `table=nat` / `table=fi;lter`,
    `iptables.Ip6tablesRules table=filter` / `table=nat`, `iptables.IpSets`
    (no args), `iptables.IptablesPersistence path=/tmp/rules.v4` /
    `path=/tmp/my rules.v4`, `iptables.Ip6tablesPersistence path=/tmp/rules.v6`
    / `path=/etc/iptables/rules.v6` / `path=/tmp/my rules.v6`.
- Command descriptor handling:
  - All eight operations yield `Command` subclasses with `.shell()`
    (`IptablesChainCommand`, `IptablesRuleCommand`,
    `IptablesPolicyCommand`, `IptablesFlushCommand`,
    `IptablesZeroCommand`, `IptablesSaveCommand`,
    `IptablesRestoreCommand`, `IpsetCreateCommand`,
    `IpsetDestroyCommand`, `IpsetEntryCommand`); `parse_commands`
    normalizes them to exact shell strings with no harness change.
    Elevation uses per-case `elevated: true` with `_sudo: true`, yielding
    `sudo <shell>` (including `sudo sh -c '...'` for save/restore).
  - No new harness normalizer or `reemote-testing` release was needed.
- Surprises / bucket-4 findings:
  - `rule/add_rule_quotes_port_injection.yaml` (upstream YAML) was dropped
    rather than rewritten: `iptables.rule` renders
    `destination_port`/`source_port` unquoted into the shell string, and
    the annotated `int | None` parameters still accept strings at runtime.
    Minimal reproducer:
    `iptables.rule(ctx, "INPUT", "ACCEPT", protocol="tcp", destination_port="22; reboot #", source_port="80 && reboot")`
    yields `iptables -t filter -A INPUT -p tcp --dport 22; reboot # --sport 80 && reboot -j ACCEPT`
    (upstream expected quoted `'22; reboot #'` / `'80 && reboot'`).
    Recorded as bucket 4 (library defect), not fixture drift; the `rule`
    manifest note points to this log.
  - Reason strings interpolate raw chain/table strings without shell
    quoting (e.g. `quotes_injection` reason is
    `iptables IN;PUT rule will be added`, not `iptables INPUT ...`); a
    fixture reason was corrected to match the source contract.
  - The elevated chains read proves `sudo -n true` availability once
    (`len(host.shells) == 3` in the kept transport test); persistence
    fact commands must record the exact quoted `sh -c '...'` probe (YAML
    single-quoted scalar escaping).
  - `fact_kwargs_str` does not quote values containing spaces/semicolons,
    so fixtures use the literal `table=fi;lter` / `path=/tmp/my rules.v4`
    keys seen above; operation `kwargs._sudo` is consumed by the loader
    and not passed to the operation.
- Pytest dedup (`tests/modules/iptables/test_iptables.py`):
  - 168 -> 75 collected tests (removed 93 fixture-expressible fact/op body
    tests and their now-unused section constants `IP6TABLES_SAVE_FILTER`,
    `IP6TABLES_RULES_FACT`, `SAVE_MANGLE_SHELL`, `IP6_SAVE_FILTER_SHELL`,
    `IP6_SAVE_MANGLE_SHELL`, `ORDERED_OUTPUT`, `ORDERED_FACT`,
    `IPSET_LIST_OUTPUT`; added `IptablesChains/mangle.yaml` and
    `Ip6tablesChains/mangle.yaml` backfills before deleting the baseline
    chain tests). Kept Class C coverage: two-tier transport
    (`CannedShellHost` denied/elevated, missing binary, refusal) and seam
    denied tests, pure parser/helpers, SimulatedHost fact seams with copy
    semantics (12) and gather_fact (2), wait helper/descriptor shell tests
    and privilege wrappers, `send_command` seam mutators (11), unknown-kwargs
    absorption for `chain`, validation-before-fact-read
    (`test_invalid_wait_fails_before_reading_facts`, six ops), and
    end-to-end run/dry-run/lockstep (8). Mixed tests narrowed: `rule` wait
    idempotence, typed-matcher/materialized seam round trips (including
    real `iptables-save` shell-reuse check, match_set, ICMP echo and
    ICMPv6 icmp6 module).
  - Rewrote the module docstring to scope fixture coverage vs remaining
    pytests; `ruff check` clean.
- Commit & certification (`3e603aea` on `main`, not pushed):
  - Manifest global before -> after (base `5f4cccd6`): facts enabled
    165 -> 179, alias 17 -> 17, disabled 77 -> 73 (pending-triage
    32 -> 28, other-disabled 45 -> 45); operations enabled 103 -> 111,
    alias 2 -> 2, disabled 55 -> 53 (pending-triage 31 -> 29,
    other-disabled 24 -> 24); total enabled 268 -> 290, alias 19 -> 19,
    disabled 132 -> 126 (pending-triage 63 -> 57, other-disabled 69 -> 69).
  - `check_namespace.py iptables` `OK`; explicit fixture loaders
    `3286 passed, 126 skipped` vs `3076 passed, 132 skipped` at
    `5f4cccd6` (+210 iptables cases, -6 disabled skips); iptables fixture
    slice `-k iptables` `210 passed, 3202 deselected`;
    `tests/modules/iptables/test_iptables.py` + `test_fact_call_arity.py`
    `99 passed`; `ruff check .` clean; `zensical build --strict`
    `No issues found`; full `pytest -q` `12992 passed` in 165.36s vs
    `13085 passed` at `5f4cccd6` (exact net `-93` removed pytests;
    `tests/fixtures` stays in `norecursedirs` while pending-triage entries
    remain, so the +210 fixture cases are certified only via the explicit
    loaders).
  - Detached worktree `.cache/wt-iptables-gate` at `3e603aea`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree).

### `pip` batch (2026-12-28, branch `main`, base `52bf3d6a`)

- Manifest: upstream shape had three disabled facts (`pip.Pip3Packages`
  missing class, `pip.PipPackages` pending-triage, `pip.PythonVersion`
  missing class) and three disabled pending-triage operations
  (`pip.packages`, `pip.venv`, `pip.virtualenv`). Replaced with
  `pip.Pip3Packages` alias -> `pip.PipPackages`, `pip.PipPackages` enabled,
  `pip.PythonVersion` alias -> `server.PythonVersion`, and all three
  operations enabled; zero pip pending-triage remain. No `family` or
  top-level `elevated` metadata was needed; elevation is per-case.
  `allowed_dropped_kwargs` was set: `packages` drops `virtualenv` and
  `virtualenv_kwargs`; `venv` and `virtualenv` drop `on_mismatch` and `venv`.
- 141 YAML cases across 6 enabled/alias leaves (15 fact, 126 operation; 0
  legacy JSON; 132 YAML files added and 9 existing upstream YAML fixtures
  rewritten; deleted the 30 upstream JSON files in the same edit plus 6
  dropped/merged YAML fixtures):
  - Facts (15): Pip3Packages 1, PipPackages 10, PythonVersion 4.
  - Operations (126): packages 90, venv 18, virtualenv 18.
- Rewrite classes that appeared: JSON->YAML conversion for all upstream
  JSONs; rewriting existing upstream YAML fixtures; stripped `idempotent`,
  `disable_idempotent_warning_reason` and `requires_command`; replaced
  `noop_description` with explicit `reason` (and added reasons everywhere);
  moved `virtualenv/use_stdlib_venv*.json` to `venv/use_stdlib_venv*.yaml`
  (stdlib branch is `venv=True`); dropped `PythonVersion/not_executable.yaml`
  and `PythonVersion/prerelease.yaml` (reemote parse raises `ValueError` and
  facts cannot assert exceptions), `virtualenv/requested_python_not_found.yaml`
  (strict `server.PythonVersion` raises instead of null),
  `virtualenv/broken_python_recreated.yaml` (covered by
  `broken_python_treated_as_missing.yaml`) and the two packages-side
  venv side-effect cases (`packages/recreate_broken_virtualenv.yaml`,
  `recreate_mismatched_virtualenv.yaml`, now covered in `venv`/`virtualenv`
  since reemote `packages` drops `virtualenv`/`virtualenv_kwargs`). Added
  backfills for every fixture-expressible pytest branch: PEP 440 pins and
  ranges, glob pins, removal bare-name dedup, requirements directions, shell
  quoting, sudo/su/doas elevation, unknown-kwargs cases, malformed PEP 508
  exceptions and non-requirement pass-through cases.
- Coverage: `PipPackages` freeze rows/skips/normalization/dedup/empty/quoting;
  `pip.packages` install/noop/bare/empty, pins and ranges, `latest`,
  `forcereinstall` stateless direction, removals, requirements, argv
  threading, malformed requirements (install/remove/latest + SCP-style URL),
  non-requirement inputs, quoting and elevation; `pip.venv` and
  `pip.virtualenv` create/noop/mismatch-recreate/removal/options/quoting/
  elevation; `server.PythonVersion` default/python3.12/venv path/leading blank
  line.
- Canonical fact contracts / `facts` stub keys:
  - `PipPackages` fixture command is `[quoted pip] freeze --all` with
    optional `arg: {pip: ...}`; composite keys are
    `pip.PipPackages pip=pip`, `pip=pip3`, `pip=testdir/bin/pip`,
    `pip=testdir/bin/pip3`, `pip=/opt/my venv/bin/pip` (values are sorted
    `[{name, version}]` lists).
  - `PythonVersion` alias fixtures carry `arg: {command: ...}` and the
    exact quoted command `python3 -c 'import sys;
    print('"'"'{}.{}.{}'"'"'.format(*sys.version_info[:3]))'` (spaced path
    quoted by `shlex.quote`), returning `{major, minor, micro}`.
  - Private `_VirtualenvPython` has no native fact leaf (uv precedent: not
    exported); operations stub it with `pip._VirtualenvPython path=/tmp/v`
    -> `{major, minor, micro}` or `null`, and read `server.PythonVersion
    command=python3.12` / `python3.9` / `python` where comparison needs it.
- Command descriptor handling:
  - All operation descriptors (`PipInstallCommand`, `PipUpgradeCommand`,
    `PipForceReinstallCommand`, `PipRemoveCommand`,
    `PipRequirementsCommand`, `PipVenvCreateCommand`,
    `PipVenvRemoveCommand`) are `Command` subclasses with `.shell()`;
    `parse_commands` normalizes them to exact shell strings with no harness
    change. Elevation uses per-case `elevated: true` with `_sudo: true`,
    `_su: true` or `_doas: true`.
  - No new harness normalizer or `reemote-testing` release was needed.
- Surprises / bucket-4 findings:
  - `Pip3Packages` is a pip3-selecting upstream alias: reemote exposes only
    `PipPackages` (takes `pip=` and returns the sorted list), so the leaf
    aliases to `pip.PipPackages` with `arg: pip3`.
  - `PythonVersion` moved to `server.PythonVersion` (command selects the
    interpreter, default `python3`); upstream's null-on-not-executable and
    pre-release cases cannot be expressed because the fact harness cannot
    assert the `ValueError` raised by reemote's parser.
  - SCP-style `name @ git@host:path` requirements are rejected by reemote's
    PEP 508 parser as malformed named requirements; the upstream
    `add_existing_package_with_url` case was rewritten to a supported
    `git+ssh://` URL and a dedicated `malformed_scp_style_requirement_rejected`
    fixture was added for the `ValueError` message.
  - Shell quoting changes require YAML single-quote escaping (e.g.
    `command: '''/opt/my venv/bin/pip'' freeze --all'`, quoted package
    tokens such as `'another>1'` and `'six==1.16.*'`).
  - `.gitignore`'s unanchored `venv/` swallowed the 17 new YAML fixtures under
    `tests/fixtures/modules/pip/venv`; they were force-added with
    `git add -f -- tests/fixtures/modules/pip/venv` and the isolated gate
    verifies their presence.
  - No bucket-4 reemote library defects found.
- Pytest dedup (`tests/modules/pip/test_pip.py`):
  - 189 -> 70 collected tests (net -119). Converted fixture-expressible fact
    parsing, command rendering/quoting/elevation, idempotence, latest,
    forcereinstall, removal, requirements, malformed-requirement exceptions,
    non-requirement pass-through and venv/virtualenv reconciliation cases to
    YAML before deletion; removed `FREEZE_OUTPUT`/`FREEZE_FACT` constants and
    unused imports (`command_shell`, `_normalize_name`).
  - Kept Class C coverage: `SimulatedHost` fact seams/copy semantics (2) and
    gather_fact (1); pure helpers (`_split_pin`, `_parse_requirement` reject
    14 / preserve 21, version matching helpers) (37); narrowed malformed
    requirement context check (3 kwargs rows, single spec, asserts
    `not ctx.changed` after exception); unknown-kwargs absorption for
    `packages` (renamed from absorbs_dropped_virtualenv_options) and `venv`
    (2); `send_command` seam mutators including glob pins (9); end-to-end
    run/dry-run/glob/cycle (5); `_VirtualenvPython` probe command/parse/seam
    (5); venv create/remove seams (3); venv end-to-end create/mismatch/dry
    run (3).
  - Rewrote module docstring to scope fixture coverage vs remaining pytests;
    `ruff check` clean.
- Commit & certification (`8bb2ed9f` on `main`, not pushed):
  - Rebased from `3e603aea` onto `52bf3d6a` (openrc batch landed on main
    while this batch ran); manifest keys were disjoint and the rebase
    applied cleanly.
  - Manifest global before -> after (base `52bf3d6a`): facts enabled
    185 -> 186, alias 17 -> 19, disabled 71 -> 68 (pending-triage 26 -> 25,
    other-disabled 45 -> 43); operations enabled 115 -> 118, alias 2 -> 2,
    disabled 52 -> 49 (pending-triage 28 -> 25, other-disabled 24 -> 24);
    total enabled 300 -> 304, alias 19 -> 21, disabled 123 -> 117
    (pending-triage 54 -> 50, other-disabled 69 -> 67).
  - `check_namespace.py pip` `OK`; explicit fixture loaders `3539 passed,
    117 skipped` vs `3398 passed, 123 skipped` at `52bf3d6a` (+141 pip cases,
    -6 disabled skips); `-k pip` slice `146 passed, 3510 deselected` (141 pip
    cases plus 5 unrelated names containing `pip`); `tests/modules/pip/test_pip.py`
    `70 passed`; `tests/core/test_fact_call_arity.py` `24 passed`;
    `ruff check .` clean; `zensical build --strict` `No issues found`; full
    `pytest -q` `12787 passed` vs `12906 passed` at `52bf3d6a` (exact net
    `-119` removed pytests; `tests/fixtures` stays in `norecursedirs` while
    pending-triage entries remain, so the +141 fixture cases are certified
    only via the explicit loaders).
  - Detached worktree `.cache/wt-pip-gate` at tree `8ae6748f` (the amended
    commit `8bb2ed9f` differs only in commit message; tree hash identical)
    with `PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree.

### `openrc` batch (2026-12-28, branch `main`, base `3e603aea`, commit `52bf3d6a`)

- Manifest: upstream shape had two disabled pending-triage facts
  (`openrc.OpenrcEnabled`, `openrc.OpenrcStatus`) and one disabled
  pending-triage operation (`openrc.service`). Replaced with 6 enabled fact
  entries (`OpenrcConfigFile`, `OpenrcEnabled`, `OpenrcRunlevels`,
  `OpenrcServices`, `OpenrcStatus`, `OpenrcVersion`; 4 reemote-native leaves
  added) and 4 enabled operation entries (`config`, `custom_runlevel`,
  `runlevel`, `service`; 3 native leaves added); zero openrc pending-triage
  remain. No `alias`, `target`, `family` or top-level `elevated` metadata
  needed; elevation is per-case. `allowed_dropped_kwargs: ["command"]` set
  on `service` (deliberately dropped pyinfra option).
- 112 YAML cases across 10 enabled leaves (32 fact, 80 operation; 0 legacy
  JSON; deleted all 16 upstream JSON files in the same edit):
  - Facts: OpenrcConfigFile 5, OpenrcEnabled 6, OpenrcRunlevels 5,
    OpenrcServices 6, OpenrcStatus 6, OpenrcVersion 4.
  - Operations: config 30, custom_runlevel 14, runlevel 9, service 26.
- Rewrite classes that appeared: JSON->YAML conversion (all 16 upstream
  JSONs); rewriting fact stubs from `openrc.OpenrcStatus` bools to the
  `openrc.OpenrcServices` raw state words reemote actually reads (with
  explicit joined reasons); native leaves for reemote-only facts/ops;
  stripped `idempotent`/`disable_idempotent_warning_reason` and
  `requires_command`; replaced `noop_description` with explicit `reason`
  everywhere; added shell-quoting injection, empty/unparseable fact,
  no-op reasons, validation `ValueError` exceptions and per-case sudo/su/
  doas elevation cases.
- Canonical fact contracts / `facts` stub keys:
  - `openrc.OpenrcServices runlevel=default` / `runlevel=boot` (raw state
    words map); `openrc.OpenrcStatus runlevel=...` (bool projection);
    `openrc.OpenrcEnabled runlevel=default` / `runlevel=boot`;
    `openrc.OpenrcConfigFile path=/etc/rc.conf` (raw content or `null`
    when absent); `openrc.OpenrcRunlevels` and `openrc.OpenrcVersion` use
    bare keys (no args). `fact_kwargs_str` renders sorted `key=value`
    with unquoted string values.
  - `openrc.service` always reads `OpenrcServices` (even with
    `running=None`) and reads `OpenrcEnabled` only when `enabled is not
    None`; `crashed` restarts, other non-started states start,
    `restarted`/`reloaded` require `is_running`, `running=None` leaves
    runtime alone, reasons joined with `"; "`.
  - `openrc.config` reads `OpenrcConfigFile path=<path>` with dest
    `/etc/rc.conf` or `/etc/conf.d/<service>`; validation `ValueError`s
    are raised before the fact read. Spool path is dest-derived sha1
    (`/tmp/reemote-openrc-config-<16hex>/config`: `/etc/rc.conf` ->
    `...-be251685697a0cf5/config`, `/etc/conf.d/sshd` ->
    `...-b5e9975698b4a19a/config`).
  - `openrc.custom_runlevel` validation exceptions: `runlevel name must
    not be empty`, `runlevel {r} cannot be stacked onto itself`; removal
    unstacks sorted targets before `rm -rf`; `present=False` ignores
    `stacked_to`.
- Command descriptor handling:
  - `RcServiceCommand`, `RcUpdateCommand`, `RunlevelCommand` and
    `OpenrcConfigInstallCommand` are `Command` subclasses with `.shell()`;
    `parse_commands` normalizes them to exact shell strings. Elevation
    via per-case `elevated: true` with `_sudo`/`_su`/`_doas`: `sudo ...`,
    `su -c '...'`, `doas -n ...`, including `doas -n sh -c '...'` for
    config install and `su -c` nested quoting.
  - `OpenrcConfigUploadCommand` is a `TransferCommand` with no `.shell()`;
    it normalizes via the default transfer normalizer to
    `{"command_type": "OpenrcConfigUploadCommand", "content": ..., "dest": ...}`
    and is never elevated (`command_shell` leaves it untouched).
    No new harness normalizer or `reemote-testing` release was needed.
- Surprises / bucket-4 findings:
  - `OpenrcConfigFile.command(path)` embeds a literal `\n` in the
    `printf '#reemote-openrcconfig\n'` shell string; YAML single-quoted
    or block scalars must preserve the backslash sequence exactly.
  - Fact harness output lists are joined with `\n` with NO trailing
    newline; cases asserting a trailing newline (or its absence) use
    YAML literal blocks (`output: |`) so the raw text is preserved.
  - `OpenrcVersion` absent/whitespace-only returns `None`; `OpenrcStatus`
    reads only `started` as True; `OpenrcRunlevels` ignores deeper
    headers and stacked runlevel names.
  - `-k openrc` selects 179 tests (112 fixture cases, 66 module pytests
    and 1 unrelated name match); focused fixture slice is 112 cases.
  - A concurrent `pip` batch rebased onto `52bf3d6a` immediately after
    this commit landed; its manifest changes are disjoint.
  - No bucket-4 reemote library defects found.
- Pytest dedup (`tests/modules/openrc/test_openrc.py`):
  - 152 -> 66 collected tests (net `-86`; removed 73 fixture-expressible
    test functions, accounting for parametrized rows). Kept Class C
    coverage: `CannedShellHost` fact seams (6), `gather_fact` fan-outs
    (5), descriptor rendering/elevation (9), unknown-kwargs absorption
    (`runlevel`, `custom_runlevel`, `config`; narrowed mixed
    `test_config_accepts_an_empty_value_and_absorbs_kwargs` to
    `test_config_absorbs_unknown_kwargs` with non-empty `value="YES"`),
    SimulatedHost `send_command` seam mutators (6), end-to-end service/
    runlevel/custom_runlevel/config convergence and dry runs (14), pure
    config transform helpers (11), spool/descriptor checks (4), and
    OpenrcConfigFile seam/gather/install seams (8). Removed now-unused
    constants (`RC_STATUS_OUTPUT`, `STATUS_FACT`, `SERVICES_FACT`,
    `RC_STATUS_BOOT_OUTPUT`, `ENABLED_BOOT_FACT`, `RUNLEVELS_OUTPUT`),
    unused `pytest` import and orphaned section blanks; rewrote module
    docstring to scope fixture vs pytest coverage; `ruff check` clean.
- Commit & certification (`52bf3d6a` on `main`, not pushed):
  - Manifest global before -> after (base `3e603aea`): facts enabled
    179 -> 185, alias 17 -> 17, disabled 73 -> 71 (pending-triage
    28 -> 26, other-disabled 45 -> 45); operations enabled 111 -> 115,
    alias 2 -> 2, disabled 53 -> 52 (pending-triage 29 -> 28,
    other-disabled 24 -> 24); total enabled 290 -> 300, alias 19 -> 19,
    disabled 126 -> 123 (pending-triage 57 -> 54, other-disabled
    69 -> 69).
  - Explicit fixture loaders `3398 passed, 123 skipped` vs `3286 passed,
    126 skipped` at `3e603aea` (+112 openrc cases, -3 disabled skips);
    `tests/modules/openrc/test_openrc.py` `66 passed`;
    `tests/core/test_fact_call_arity.py` `24 passed`; `ruff check .`
    clean; `zensical build --strict` `No issues found`; full `pytest -q`
    `12906 passed` in 169.09s vs `12992 passed` at `3e603aea` (exact
    net `-86` removed pytests; `tests/fixtures` stays in `norecursedirs`
    while pending-triage entries remain, so the +112 fixture cases are
    certified only via the explicit loaders).
  - Detached worktree `.cache/wt-openrc-gate` at `52bf3d6a`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree).


### `npm` batch (2026-12-28, branch `main`, base `8bb2ed9f`)

- Manifest: two upstream disabled pending-triage entries (`npm.NpmPackages`
  fact, `npm.packages` operation), both enabled in place. Added reemote-native
  enabled fact leaf `npm.NpmOutdated` (no upstream leaf exists) next to
  `npm.NpmPackages`; zero npm pending-triage remain. No `family`, top-level
  `elevated`, or `allowed_dropped_kwargs` metadata was needed; elevation is
  per-case via `elevated: true` with `_sudo`/`_su`/`_doas`.
- 85 YAML cases across 3 enabled leaves (15 fact, 70 operation):
  - `npm.NpmPackages`: 15 cases (packages, packages_extended, local_packages,
    missing_and_malformed, non_pinned_versions, top_level_only, empty_object,
    unparseable_output, malformed_dependencies, invalid_json, command_prefix,
    command_options, command_quotes_options, directory_quotes,
    directory_options).
  - `npm.NpmOutdated`: 6 cases (global_outdated, directory_command,
    prefix_executable_registry, directory_quotes_and_options, empty_object,
    unparseable_output).
  - `npm.packages`: 64 cases covering installs/no-ops, bare strings and empty
    requests, `=` pins translated to `@` and split at the last `=`, scoped
    names, glob pins via `fnmatchcase`, `latest` upgrades/gating, bare-name
    removal dedup, project/global scope and `ValueError` validations,
    stateless `package_json`, `ci`, options/env/quoting, and elevated
    sudo/su/doas.
  - Removed 6 legacy JSON fixtures (2 factual, 4 operation) and replaced 6
    upstream YAML fixtures (rewrote `packages_extended` and the four
    `scoped_*` operation cases; renamed `latest_dist_tag_already_installed`
    to `dist_tag_pin_installs` for reemote's literal `typescript=latest` pin
    behavior).
- Rewrite classes that appeared: JSON->YAML conversion; pyinfra tree/dict
  facts rewritten to JSON command output (`npm ls -g --depth=0 --json`,
  `npm outdated -g --json`) with sorted `NpmPackageInfo` /
  `NpmOutdatedInfo` entry lists; stripped `requires_command`,
  `noop_description` and `idempotent`; asserted explicit `reason` strings;
  converted pyinfra `@` versions to reemote `=` request pins (and verified the
  command renders npm `@` tokens); removal cases use bare names (pins stripped
  and duplicates collapsed); project-scope cases set `global_: false` with
  `directory`; package_json/ci validation errors rewritten as `exception:`
  cases (raised in the operation body before commands are yielded).
- Canonical fact contracts / `facts` stub keys:
  - `NpmPackages` fact command default
    `npm ls -g --depth=0 --json`; directory
    `! test -d somedir || (cd somedir && npm ls --depth=0 --json)`; prefix
    `NPM_CONFIG_PREFIX='/srv/npm prefix' npm ls -g --depth=0 --json`.
    `NpmOutdated` mirrors it with `outdated`.
  - Composite stub keys are full `fact_kwargs_str` strings with all defaults,
    e.g. `npm.NpmPackages directory=None, executable=None, prefix=None,
    registry=None` (and `directory=somedir`, `prefix=/p`,
    `executable=/opt/node/bin/npm`, `registry=https://registry.example.test`);
    `npm.NpmOutdated` uses the same key shape. Fact values are sorted lists of
    `{name, version}` or `{name, current, wanted, latest}`.
  - `NpmPackages` skips `missing`, malformed, non-string and nested entries;
    `NpmOutdated` skips incomplete/invalid entries; unparseable output and
    `{}` both fail open to `[]`; warning lines before the JSON are discarded
    by parsing from the first `{`.
- Command descriptor handling:
  - `NpmInstallCommand`, `NpmUpdateCommand`, `NpmRemoveCommand`,
    `NpmPackageJsonCommand` and `NpmCiCommand` are `Command` subclasses with
    `.shell()`; `parse_commands` normalizes them to exact shell strings with
    no harness change or `reemote-testing` release.
  - Project commands put `cd <quoted dir> &&` before the environment/executable;
    options follow scope (`--ignore-scripts --production --registry ...`);
    removal has no ignore-scripts/production options, quotes package tokens,
    and emits bare names.
- Surprises / bucket-4 findings:
  - Directory-form fact commands with a `registry` option contain a trailing
    space before the closing `)` (`... --registry URL )`) because
    `_npm_options` returns a trailing space; it is valid shell and fixtures
    assert the exact command string (gotcha, not a defect).
  - `NpmOutdated` is a public exported fact with no pyinfra fixture leaf, so it
    needed a native enabled leaf (not an alias).
  - `tests/fixtures` cannot assert fact `ValueError`/exception branches; the
    fact surface only covers fail-open `[]` outputs. Operation-body raises
    (scope/ci/package_json validation) are fixture-expressible.
  - No bucket-4 reemote library defects found.
- Pytest dedup (`tests/modules/npm/test_npm.py`):
  - 85 -> 30 collected tests (removed 55 fixture-expressible tests; kept 0
    new tests). Dropped now-unused `GLOBAL_OUTPUT`, `GLOBAL_FACT`,
    `OUTDATED_OUTPUT` constants and `command_shell` import; rewrote module
    docstring to scope fixture coverage vs remaining pytests; `ruff check`
    clean.
  - Kept Class C coverage: private helpers (`_split_version`,
    `_npm_package_spec`, `_npm_split_spec`, `_npm_env`, `_environment_key`,
    glob pin helpers), public export checks; SimulatedHost fact seams/copy
    semantics (3) and `gather_fact` fan-out; `NpmOutdated` seam; empty
    package-list descriptor rendering; `SimulatedHost` install/update/remove/
    package_json/ci seam mutators; unknown-kwargs absorption; real-transport
    `latest` option threading (CannedShellHost); glob-pin seam and end-to-end
    convergence; end-to-end run/run_prepare+run_apply install, removal,
    pinned removal, project scope and dry-run tests.
- Commit & certification (`725f46ac` on `main`, not pushed):
  - Rebased from initial base `3e603aea` onto current main `8bb2ed9f` after
    openrc (`52bf3d6a`) and pip (`8bb2ed9f`) batches landed concurrently;
    manifest auto-merged, gate re-run on the rebased tree.
  - Manifest global before -> after (base `8bb2ed9f`): facts enabled
    186 -> 188, alias 19 -> 19, disabled 68 -> 67 (pending-triage
    25 -> 24, other-disabled 43 -> 43); operations enabled 118 -> 119,
    alias 2 -> 2, disabled 49 -> 48 (pending-triage 25 -> 24,
    other-disabled 24 -> 24); total enabled 304 -> 307, alias 21 -> 21,
    disabled 117 -> 115 (pending-triage 50 -> 48, other-disabled 67 -> 67).
  - `check_namespace.py npm` `OK`; explicit fixture loaders `3624 passed,
    115 skipped` vs `3539 passed, 117 skipped` at `8bb2ed9f` (+85 npm cases,
    -2 disabled skips); npm slice `-k "npm and not pnpm"` `85 passed, 3654
    deselected`; `tests/core/test_fact_call_arity.py` `24 passed`;
    `ruff check .` clean; `zensical build --strict` `No issues found`; full
    `pytest -q` `12732 passed` vs `12787 passed` at `8bb2ed9f` (exact net
    `-55` removed pytests; `tests/fixtures` stays in `norecursedirs` while
    pending-triage entries remain, so the +85 fixture cases are certified
    only via the explicit loaders).
  - Detached gate worktree `.cache/wt-npm-gate` at tree `131af95e` (commit
    `2fca49fa`; amended commit `725f46ac` differs only in commit message,
    tree hash identical) with `PYTHONPATH=<wt>/src`; `reemote.__file__`
    verified inside worktree.


### `pnpm` batch (2026-12-28, branch `main`, base `725f46ac`)

- Manifest: six upstream disabled pending-triage entries (facts
  `pnpm.PnpmModulesUpToDate`, `pnpm.PnpmPackages`, `pnpm.PnpmVersion`;
  operations `pnpm.install`, `pnpm.packages`, `pnpm.run`), all enabled in
  place. Added two reemote-native enabled leaf dirs (no upstream leaf exists):
  fact `pnpm.PnpmOutdated` and operation `pnpm.update`; zero pnpm
  pending-triage remain. No `family`, top-level `elevated`, or
  `allowed_dropped_kwargs` metadata was needed; elevation is per-case via
  `elevated: true` with `_sudo`/`_su`/`_doas`.
- 117 YAML cases across 8 enabled leaves (45 fact, 72 operation):
  - `pnpm.PnpmModulesUpToDate`: 11 cases (up_to_date, not_up_to_date,
    directory_trailing_slash, directory_quotes_injection,
    directory_spaces_quoted, marker_whitespace_and_extra_lines,
    not_marker_first_line, empty_output, elevated_sudo/su/doas_read).
  - `pnpm.PnpmPackages`: 17 cases (packages, no_packages, invalid_output,
    unexpected_json_output, directory_packages, directory_quotes_injection,
    unsaved_and_linked_packages, warnings_and_multiple_projects,
    malformed_records_skipped, leading_bracket_in_warning_fails_open,
    unparseable_bracket, empty_output, directory_spaces_quoted,
    elevated_sudo/su/doas_read, global_elevated_sudo_read).
  - `pnpm.PnpmVersion`: 4 cases (version, empty_output, whitespace_trimmed,
    multiline_parts_joined).
  - `pnpm.PnpmOutdated`: 13 cases (outdated_packages, empty_object,
    empty_output, warning_only_output, unterminated_object, array_output,
    null_output, malformed_rows, directory_quotes_injection,
    directory_spaces_quoted, elevated_sudo/su/doas_read).
  - `pnpm.install`: 14 cases (upstream flags frozen_lockfile/no-frozen/
    ignore-scripts/hardlink/all-options/existing/needs-quotes plus
    package_import_method auto, directory spaces, up-to-date skip, elevated
    sudo/su/doas and up_to_date_elevated_sudo).
  - `pnpm.packages`: 37 cases covering installs/no-ops, bare strings and
    empty/None requests, `=` pins translated to `@` (split at last `=`;
    `=latest` unpinned), range/tag/glob/scoped pins, `latest` upgrade and
    pin-mismatch behavior, bare-name removal and repeated-name tokens,
    project/dev/directory scope and `ValueError` (dev without directory),
    quoting and elevated sudo/su/doas (including project and pinned
    satisfied no-op).
  - `pnpm.run`: 11 cases (run_script, run_with_args, single arg string,
    if_present with/without args, empty args list, directory spaces, quoting,
    elevated sudo/su/doas).
  - `pnpm.update`: 10 cases (single/multiple outdated, up_to_date_empty,
    deprecation_only_noop, current_equals_latest_noop, directory quotes/
    spaces, elevated sudo/su/doas).
  - All 39 legacy upstream YAML fixtures were rewritten in place (no JSON
    fixtures existed in this namespace).
- Rewrite classes that appeared: pyinfra dict/tree facts rewritten to pnpm
  JSON command output (`pnpm list --depth=0 --json`, `pnpm --global list
  --depth=0 --json`, `pnpm outdated --format json`, `pnpm --version`) with
  sorted unique `PnpmPackageInfo` / sorted `PnpmOutdatedInfo` entry lists;
  stripped `requires_command` and pyinfra `idempotent`/no-op keys; asserted
  explicit `reason` strings; converted pyinfra `@` pins to reemote `=`
  request pins; failure/validation `ValueError` converted to `exception:`
  cases raised in the operation body; project commands assert the `sh -c 'cd
  <q> && pnpm ...'` wrapper; elevated fact probes are wrapped `sh -c` inside
  `run_shell_privileged`.
- Canonical fact contracts / `facts` stub keys:
  - Fact commands: `PnpmModulesUpToDate` uses posixpath-normalized paths and
    `if cmp -s <current> <installed>; then echo up_to_date; else echo
    not_up_to_date; fi` (no space before `;`); `PnpmPackages` global
    `pnpm --global list --depth=0 --json`, directory `! test -d <q> || (cd <q>
    && pnpm list --depth=0 --json)`; `PnpmOutdated` directory `cd <q> && {
    pnpm outdated --format json; status=$?; if [ "$status" -eq 1 ]; then exit
    0; fi; exit "$status"; }`; `PnpmVersion` `pnpm --version`.
  - Composite stub keys are full `fact_kwargs_str` strings with all defaults,
    e.g. `pnpm.PnpmPackages directory=None, doas=False, su=False, sudo=False`
    (and `directory=/opt/app`, `directory=/opt/my app`,
    `directory=/app dir; rm -rf /` variants), `pnpm.PnpmModulesUpToDate
    directory=..., doas=False, su=False, sudo=False`,
    `pnpm.PnpmOutdated directory=..., doas=False, su=False, sudo=False`.
  - `PnpmPackages` merges `dependencies`, `devDependencies`,
    `optionalDependencies` across projects, excludes `unsavedDependencies`,
    returns sorted unique `(name, version)` entries and fails open to `[]`
    on invalid/non-list output and on a leading-bracket warning line
    (`[warn] ...` short-circuits the JSON search). `PnpmOutdated` fails open
    to `[]` on warning-only, empty, malformed, array or null output and
    ignores deprecation-only rows for update decisions. `PnpmVersion` joins
    output lines and strips whitespace (`""` when empty).
- Command descriptor handling:
  - `PnpmInstallCommand`, `PnpmUpdateCommand`, `PnpmRemoveCommand`,
    `PnpmProjectInstallCommand`, `PnpmProjectUpdateCommand` and
    `PnpmRunCommand` are `Command` subclasses with `.shell()`;
    `parse_commands` normalizes them to exact shell strings with no harness
    change or `reemote-testing` release.
  - All project commands wrap `sh -c 'cd <quoted dir> && pnpm ...'`; elevated
    sudo/doas execute the wrapper directly (`sudo sh -c '...'`, `doas -n sh -c
    '...'`), while `su` nests quoting as `su -c 'sh -c '"'"'...'"'"''`.
  - Pin spelling translation verified by probe: `odd=1=2` splits at the last
    `=` to name `odd=1`, version `2`, rendering token `odd=1@2`; `=latest` is
    treated as unpinned. Removal tokens are deduplicated per requested name
    only when pins repeat, and repeated removal keeps both bare tokens in the
    command when pyinfra semantics request duplicates.
- Surprises / bucket-4 findings:
  - `PnpmModulesUpToDate.command` has no space before `;` in the `cmp`
    one-liner, unlike the common shell style; fixtures assert the exact
    source string.
  - `PnpmPackages.parse` discards output when a warning line begins with `[`
    because JSON extraction takes the first `[`/`{` occurrence; an upstream
    quirk (not a defect) captured by
    `leading_bracket_in_warning_fails_open.yaml`.
  - Elevated fact su probes use nested `sh -c` quoting; generate expected
    strings with `shlex.quote(f'sh -c {shlex.quote(cmd)}')` rather than hand
    escaping.
  - `tests/fixtures` cannot assert lazy `.shell()` validation failures or
    `ValueError` raised at parse time; those remain in unit tests. Operation
    body raises (`dev` without `directory`) are fixture-expressible.
  - No bucket-4 reemote library defects found.
- Pytest dedup (`tests/modules/pnpm/test_pnpm.py`):
  - 98 -> 47 collected tests (net `-51`; removed 28 fixture-expressible tests,
    narrowed 7 mixed tests via replacements, kept 30 functions whose
    parametrized rows collect 47 tests). Removed now-unused
    `CannedShellHost`/`CannedPrivilegedHost` classes and `PACKAGES_OUTPUT`/
    `PACKAGES_FACT`/`OUTDATED_OUTPUT`/`OUTDATED_FACT` constants; rewrote
    module docstring to scope fixture vs pytest coverage; `ruff check` clean.
  - Kept Class C coverage: private pin/split helpers, public exports,
    SimulatedHost fact seams and copy semantics (3), `gather_fact` fan-outs
    (3), SimulatedHost `send_command` seam mutators (2), command descriptor
    rendering/quotation/elevation (4), unknown `**kwargs` absorption for all
    four operations, real-shell `pnpm outdated` exit-code wrapper, and
    end-to-end convergence through `run_prepare` + `run_apply` and `run`
    (including dry runs and elevated convergence).
- Commit & certification (`d94dc24c` on `main`, not pushed):
  - Manifest global before -> after (base `725f46ac`): facts enabled
    188 -> 192, alias 19 -> 19, disabled 67 -> 64 (pending-triage
    24 -> 21, other-disabled 43 -> 43); operations enabled 119 -> 123,
    alias 2 -> 2, disabled 48 -> 45 (pending-triage 24 -> 21,
    other-disabled 24 -> 24); total enabled 307 -> 315, alias 21 -> 21,
    disabled 115 -> 109 (pending-triage 48 -> 42, other-disabled 67 -> 67).
  - `check_namespace.py pnpm` `OK`; explicit fixture loaders
    `3741 passed, 109 skipped` with pnpm slice
    `117 passed, 3733 deselected`; `tests/modules/pnpm/test_pnpm.py`
    `47 passed`; `tests/core/test_fact_call_arity.py` `24 passed`;
    `ruff check .` clean; `zensical build --strict` `No issues found`; full
    `pytest -q` `12681 passed` vs `12732 passed` at `725f46ac` (exact net
    `-51` removed pytests; `tests/fixtures` stays in `norecursedirs` while
    pending-triage entries remain, so the +117 fixture cases are certified
    only via the explicit loaders).
  - Detached gate worktree `.cache/wt-pnpm-gate` at `d94dc24c` with
    `PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree.
  - Concurrent postgresql (`a005e50e`) and podman (`9c4040f8`) batches landed
    on `main` right after this commit; our commit touches only pnpm fixture
    paths, pnpm pytests and the pnpm manifest entries.

### `postgresql` batch (2026-12-28, branch `main`, base `d94dc24c`, commit `a005e50e`)

- Symbol mapping: all 7 `pending-triage` entries enabled against reemote
  (`facts`: `PostgresqlDatabases`, `PostgresqlRoles`; `operations`: `database`,
  `dump`, `load`, `role`, `sql`), plus 22 reemote-native enabled leaves
  (13 facts: `PostgresqlConnections`, `PostgresqlDefaultPrivileges`,
  `PostgresqlExtensions`, `PostgresqlIndexes`, `PostgresqlPrivileges`,
  `PostgresqlPublications`, `PostgresqlReplication`,
  `PostgresqlRoleMemberships`, `PostgresqlSchemas`, `PostgresqlSettings`,
  `PostgresqlSubscriptions`, `PostgresqlTables`, `PostgresqlTablespaces`;
  9 operations: `extension`, `index`, `membership`, `privilege`,
  `publication`, `schema`, `setting`, `subscription`, `tablespace`). No aliases
  or disabled entries added.
- Fixture layout/case counts: 29 enabled leaves / 203 YAML cases (15 facts / 35
  cases, 14 operations / 168 cases). All 22 upstream JSON files were rewritten
  to YAML and deleted; all 13 native fact and 9 native operation leaf dirs are
  new.
  - Facts: `PostgresqlDatabases` 3 (`multiple`, `empty_output`,
    `custom_connection_quoted`); `PostgresqlRoles` 3; `PostgresqlConnections`
    3; `PostgresqlExtensions` 3; remaining 11 fact leaves 2 each (upstream
    output/parse, `empty_output`, plus `anonymous_standby` for Replication).
  - Operations: `database` 16, `role` 21, `dump` 4, `load` 4, `sql` 4,
    `extension` 7, `index` 11, `membership` 8, `privilege` 41 (incl.
    `default_privs` default-privilege arm and validation cases), `publication`
    12, `schema` 7, `setting` 10, `subscription` 14, `tablespace` 9.
- Rewrite classes that appeared:
  - Stale pyinfra `postgres.*` fact stubs renamed to `postgresql.<Fact>` and
    keyed with the full canonical `fact_kwargs_str`
    `psql_database=None, psql_host=None, psql_port=None, psql_user=None`
    (sorted; `psql_database=appdb` etc for custom-connection cases).
  - Upstream positional connection args / `PGPASSWORD` command prefixes
    rewritten to `arg` dicts (`psql_user`, `psql_host`, `psql_port`) with
    `psql -d <db> -U <user> -h <host> -p <port> -Ac '<SQL>'` rendering (flag
    order `-d`, `-U`, `-h`, `-p`; all operands `shlex.quote`d).
  - Dropped credentials declared in manifest `allowed_dropped_kwargs`:
    `dump`/`load` `["psql_password"]`, `role` `["password", "valid_until"]`;
    upstream cases exercise them as dropped kwargs.
  - Stripped `requires_command`, `idempotent`, `noop_description` (replaced with
    explicit `reason`); added canonical empty-output fact cases; added
    operation no-op/drop/absent/elevation (`_sudo`/`_doas`), validation
    `ValueError` and drift `OperationError` cases; `database` fixture tablespace
    stubs use OID lookup; role CREATE renders full `LOGIN`/`NO*` clauses and
    ALTER lists sorted diff names; SQL identifiers/literals are quoted.
- Surprises / harness gotchas:
  - All postgresql operation descriptors are `Command` subclasses with
    `.shell()`; `parse_commands` normalizes them directly, so no
    `reemote-testing` change or release was needed.
  - Some validation errors occur **after** a fact read, so their fixture cases
    must seed the corresponding fact stub (`tablespace.requires_location`,
    `subscription` `connect=False`/`enabled=True` check,
    `privilege.default_privs_invalid_class_privileges`). Earlier checks
    (`index` required columns/method, `setting` required value/parameter,
    `privilege` object_type/grantee/object selectors) raise before reading
    facts. `exception:` catches all these because they are raised in the async
    generator body; no lazy `.shell()` raises here.
  - `subscription` deliberately ignores connection-string drift on existing
    subscriptions; no-op cases assert `commands: []` and an explicit reason.
  - Fact `empty_output` YAML uses `output: []` and the parser's fail-open empty
    shape (`{}` for the database/roles maps, `[]` for catalog list facts).
  - Ad-hoc fact/option stubs with nested dicts/lists round-trip through YAML
    fine; generate expected `psql` strings with `shlex.quote` rather than hand
    escaping (see `.cache/gen_postgresql_fixtures.py` for the verified corpus).
  - No bucket-4 (reemote library defect) findings.
- Pytest dedup (`tests/modules/postgresql/test_postgresql.py`):
  - 206 top-level tests -> 58 collected tests (net `-148`; all tests
    unparametrized). Kept Class C coverage: 9 private parser/quote/flag-order
    helpers, 16 `SimulatedHost` fact seam/copy/`gather_fact` tests, 6
    peer-auth transport/`CommandNotFound` and elevated-read tests, exports
    check, 6 unknown/dropped `**kwargs` absorption tests, 15 `send_command`
    seam-mutator tests, and 5 end-to-end `run`/`run_prepare`+`run_apply`/
    dry-run/determinism tests.
  - Removed 148 fixture-expressible canned-output/command-render tests after
    porting their coverage into YAML; removed unused `shlex`,
    `OperationError`, `command_shell`, `PostgresqlSqlCommand` imports and 15
    unused constants (`*_OUTPUT` for non-kept facts, `ROLE_ENTRY`,
    `INDEX_ENTRY`); rewrote module docstring to scope residual pytest coverage;
    `tests/modules/postgresql/test_postgresql.py` 58 passed, ruff clean.
- Manifest global before -> after (parent `d94dc24c` -> `a005e50e`; base
  includes the preceding pnpm batch): facts enabled 192 -> 207, alias 19 -> 19,
  disabled 64 -> 62 (pending-triage 21 -> 19, other-disabled 43 -> 43);
  operations enabled 123 -> 137, alias 2 -> 2, disabled 45 -> 40 (pending-triage
  21 -> 16, other-disabled 24 -> 24); total enabled 315 -> 344, alias 21 -> 21,
  disabled 109 -> 102 (pending-triage 42 -> 35, other-disabled 67 -> 67).
- Commit & certification (`a005e50e` on `main`, not pushed):
  - Commit contains `tests/fixtures/manifest.json`, the postgresql fixture
    tree and the pruned pytest file. (`tests/fixtures/manifest.json` was also
    swept/staged by concurrent shared-tree agents during earlier attempts; the
    final commit was created with an explicit tree that includes the intended
    postgresql manifest entries only relative to `d94dc24c`.)
  - `check_namespace.py postgresql` `OK`; explicit fixture loaders postgresql
    slice `203 passed, 3843 deselected`; full explicit loaders
    `3944 passed, 102 skipped`; full `pytest -q` `12533 passed`; `ruff check .`
    clean; `zensical build --strict` `No issues found`.
  - Detached gate worktree `.cache/wt-postgresql-gate` at `a005e50e` with
    `PYTHONPATH=<wt>/src`; `reemote.__file__` verified inside worktree; removed
    afterwards with `git worktree remove --force` (no `git worktree prune`).

### `podman` batch (2026-12-28, branch `main`, base `a005e50e`, commit `9c4040f8`)

- Manifest: baseline had 7 disabled pending-triage facts (`PodmanImages`,
  `PodmanNetworks`, `PodmanPods`, `PodmanPs`, `PodmanQuadlets`,
  `PodmanSystemInfo`, `PodmanVolumes`). Enabled all 7 and added 2
  reemote-native enabled fact leaves (`PodmanContainerInspect`,
  `PodmanImageInspect`) plus 8 enabled operation entries (`build`, `compose`,
  `container`, `container_exec`, `image`, `network`, `prune`, `volume`).
  Zero podman pending-triage remain; no aliases and no
  `allowed_dropped_kwargs` metadata were needed (elevation is per-case via
  `elevated: true` plus `_sudo`/`_su`/`_doas`).
- 151 YAML cases across 17 enabled leaves (62 fact, 89 operation; 0 legacy
  JSON, 13 upstream YAML fact files rewritten in place): facts
  `PodmanSystemInfo` 6, `PodmanPs` 6, `PodmanImages` 6, `PodmanVolumes` 6,
  `PodmanPods` 6, `PodmanQuadlets` 6, `PodmanNetworks` 6,
  `PodmanContainerInspect` 10, `PodmanImageInspect` 10; operations
  `container` 16, `image` 18, `build` 10, `volume` 8, `network` 11,
  `prune` 6, `compose` 12, `container_exec` 8.
- Rewrite classes that appeared: upstream YAML fact rewrite (stripped
  `requires_command`) with added empty/malformed/non-shape/scalar JSON
  fail-open cases; native inspect fact leaves for JSON-array first-object
  parse/None fail-open/shell-quoted references; reemote operation cases for
  reconciliation no-ops and reasons, full option shell quoting, body
  validation `exception:` errors, forced fact skips (`facts: {}`), and
  sudo/su/doas elevation.
- Canonical fact contracts / `facts` stub keys:
  - All 7 raw facts dispatch under their module `COMMAND` string as root
    fact cases (`podman system info --format=json`, `podman ps --format=json
    --all`, `podman image ls --format=json --all`, `podman volume ls
    --format=json`, `podman pod ps --format=json`, `podman quadlet list
    --format=json`, `podman network ls --format=json`). Operations seed
    composite keys `podman.<Fact> doas=False, su=False, sudo=False`
    (elevated variants flip `sudo`/`su`/`doas` to true).
  - `PodmanSystemInfo` fails open to `{}` on empty/malformed/non-object/
    scalar JSON; the other 6 raw facts fail open to `[]` on
    empty/malformed/non-list/scalar JSON.
  - `PodmanContainerInspect` / `PodmanImageInspect` are root fact cases
    with a computed `command` from `arg` (e.g. `arg: web app` plus `command:
    podman container inspect 'web app'`; `arg: registry.local:5000/my
    image:1` plus `command: podman image inspect 'registry.local:5000/my
    image:1'`). Parsing returns the first object of a JSON array, or `None`
    on empty/malformed/wrong-shape/null-element/scalar output; no podman
    operation reads these facts through FactCache.
- Command descriptor handling and operation contracts:
  - All 8 yielded descriptors are `Command` subclasses with `.shell()`
    (`PodmanContainerCommand`, `PodmanImageCommand`, `PodmanBuildCommand`,
    `PodmanVolumeCommand`, `PodmanNetworkCommand`, `PodmanPruneCommand`,
    `PodmanComposeCommand`, `PodmanContainerExecCommand`); `parse_commands`
    normalizes them with no harness change or `reemote-testing` release.
  - Operations validate inputs before fact reads: `container` requires an
    image when creating/recreating, `build` requires a context path,
    `compose` requires `project_directory` and pull in
    `None/always/missing/never`, `network` rejects
    `scope/ingress/attachable/aux_addresses` before reading `PodmanNetworks`,
    and `container_exec` requires a container and non-empty command. All are
    raised while collecting the generator and captured via `exception:`
    fixtures.
  - `podman.image` normalizes `docker.io/library/`, `:latest`, digests and
    ID prefixes and skips the fact read when `force=True`; `podman.build`
    skips `PodmanImages` tag checks when `tags` is empty or `force=True`;
    `podman.prune` and `podman.compose` are stateless (`facts: {}` fixtures).
    `elevated: true` plus `_sudo`/`_su`/`_doas` renders `sudo ...`,
    `su -c '...'`, `doas -n ...`.
- Surprises / bucket-4 findings:
  - `.gitignore`'s unanchored `build/` ignores
    `tests/fixtures/modules/podman/build/`; force-added the 10 files with
    `git add -f -- tests/fixtures/modules/podman/build` (`check_namespace.py`
    flagged the omission before commit).
  - `podman.container_exec` accepts `str | tuple[str, ...]`; the harness
    only coerces plain annotated `tuple[...]` args, and a union with `str`
    leaves a YAML list unchanged, so the argv tuple branch stays in a
    pytest while the shell-wrapped string branch and validation (including
    empty list rejection) are fixture cases.
  - `podman.compose` down always adds `--remove-orphans` by default and
    `-v` only with `remove_volumes`.
  - No suspected bucket-4 reemote defects were found.
- Pytest dedup (`tests/modules/podman/test_podman.py`):
  - 226 -> 65 collected (net `-161`; removed 35 fixture-duplicated
    functions, replaced one descriptor test with a narrowed tuple-argv test,
    narrowed 2 mixed tests to unknown-kwargs absorption, dropped unused
    `command_shell` import, and rewrote module docstring). Kept Class C
    coverage: raw JSON field order/null/newline preservation, default and
    seam deep-copy semantics, `gather_fact` fan-out, inspect elevated/
    privileged transport and unicode separators, fact-backed op identity,
    exports, SimulatedHost `send_command` mutators, prune tag/digest
    preservation, rootful/rootless store isolation, end-to-end
    dry-run/prepare/apply/lockstep convergence, unknown `**kwargs`
    absorption, tuple argv `container_exec`, and descriptor/exports checks.
- Commit & certification (`9c4040f8` on `main`, not pushed):
  - Manifest global before -> after (base `a005e50e`): facts enabled
    207 -> 216, alias 19 -> 19, disabled 62 -> 55 (pending-triage
    19 -> 12, other-disabled 43 -> 43); operations enabled 137 -> 145,
    alias 2 -> 2, disabled 40 -> 40 (pending-triage 16 -> 16,
    other-disabled 24 -> 24); total enabled 344 -> 361, alias 21 -> 21,
    disabled 102 -> 95 (pending-triage 35 -> 28, other-disabled 67 -> 67).
  - Pre-commit in-memory validation: 151 cases, 0 failures.
  - Detached worktree `.cache/wt-podman-gate` at `9c4040f8`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` and `tests.__file__`
    verified inside worktree): `check_namespace.py podman` `OK`; explicit
    fixture loaders `4095 passed, 95 skipped` with podman slice `-k podman`
    `151 passed, 4039 deselected`; `tests/modules/podman/test_podman.py`
    `65 passed`; `tests/core/test_fact_call_arity.py` `24 passed`;
    `ruff check .` clean; `zensical build --strict` `No issues found`;
    full `pytest -q` `12372 passed` in 158.68s (exit 0).

### `selinux` batch (2026-12-28, branch `main`, base `9c4040f8`, commit `4426235a`)

- Manifest: baseline had 9 disabled pending-triage selinux entries (5 facts:
  `FileContext`, `FileContextMapping`, `SEBoolean`, `SEPort`, `SEPorts`;
  4 operations: `boolean`, `file_context`, `file_context_mapping`, `port`).
  Enabled all 9 and added 16 reemote-native enabled leaves without upstream
  parity: 8 facts (`Booleans`, `KernelEnabled`, `Mode`, `Modules`,
  `PermissiveDomains`, `SELogin`, `SEUser`, `SelinuxConfigFile`) and 8
  operations (`autorelabel`, `config`, `kernel_enabled`, `login`, `mode`,
  `module`, `permissive_domain`, `restorecon`). Private `_Which` and
  `_AutorelabelPending` are not exported and stay as operation-fixture
  `facts:` stub keys only. No aliases, disabled additions,
  `allowed_dropped_kwargs`, `family`, or manifest-level `elevated` metadata
  were needed (elevation is per-case `elevated: true` + `_sudo`/`_su`/`_doas`).
- 176 YAML cases across 25 enabled leaves (13 facts / 62 cases; 12 operations /
  114 cases; 0 legacy JSON). All 32 upstream `.json` files were deleted in the
  same change and the 7 upstream port `.yaml` files were rewritten in place.
  - Facts: `SEBoolean` 3, `Booleans` 4, `FileContext` 4,
    `FileContextMapping` 5, `SEPort` 4, `SEPorts` 9, `Mode` 5,
    `KernelEnabled` 12, `SELogin` 3, `SEUser` 2, `Modules` 2,
    `PermissiveDomains` 4, `SelinuxConfigFile` 5.
  - Operations: `boolean` 9, `file_context` 8, `file_context_mapping` 7,
    `port` 14, `mode` 6, `kernel_enabled` 8, `login` 9, `module` 18,
    `permissive_domain` 6, `restorecon` 6, `autorelabel` 3, `config` 20.
- Rewrite classes that appeared: JSON->YAML with `requires_command` dropped;
  reemote fact return-shape migrations (`FileContextMapping` returns `null`
  for absent, multiple/prefix-ambiguous, equivalence, and non-context rows
  instead of pyinfra's `{}`); upstream port fixtures split into direct
  (`_Which("sepolicy")` resolved -> `SEPort` fact) and indirect
  (`SEPorts` map) dispatch cases; `file_context` unreadable/partial-component
  context cases; spool-and-install `config` operation (`SelinuxConfigUploadCommand`
  transfer + elevated `SelinuxConfigInstallCommand`); native coverage for
  every remaining reemote fact/op branch including shell quoting, no-op
  reasons, op-body exceptions, elevation and `_env`/`_sudo`/`_su`/`_doas`.
- Canonical fact keys and contracts:
  - `selinux.SEBoolean` -> `boolean=<name>`; `selinux.FileContext` ->
    `path=<path>`; `selinux.FileContextMapping` -> `target=<target>`;
    `selinux.SEPort` -> `port=<port>, protocol=<proto>`; `selinux.SEPorts` ->
    bare map key `selinux.SEPorts` (no args/kwargs); `selinux._Which` ->
    `command=sepolicy`; `selinux.SelinuxConfigFile` ->
    `path=/etc/selinux/config`.
  - Bare no-arg keys: `selinux.Mode`, `selinux.SELogin`, `selinux.SEUser`,
    `selinux.Modules`, `selinux.PermissiveDomains`,
    `selinux.KernelEnabled`, `selinux._AutorelabelPending`.
  - Fact harness JSON-round-trips results, so expected `SEPorts` fact keys
    must be quoted string ports (e.g. `"20"`), while operation `SEPorts`
    `facts:` stubs use integer port keys (e.g. `22:`). Fact `output` lists
    join with `\n` and no trailing newline; `SelinuxConfigFile` raw content
    marker is `#reemote-selinuxconfig\n`, with absent `null`, existing empty
    `""`, and multi-line string content preserved verbatim.
  - `SelinuxConfigFile` command uses `test -e <quoted path> && { printf
    '#reemote-selinuxconfig\\n'; cat -- <quoted path>; }`; config spool is
    deterministic `/tmp/reemote-selinux-config-efc9e480a54d0173/config`, and
    install inner shell is `mkdir -p /etc/selinux && cp <spool>
    /etc/selinux/config && chmod 0644 /etc/selinux/config && rm -rf
    /tmp/reemote-selinux-config-efc9e480a54d0173`.
- Command descriptor handling and operation contracts:
  - All shell-yielding descriptors are `Command` subclasses with `.shell()`
    (`SetseboolCommand`, `ChconCommand`, `SemanageFcontextCommand`,
    `SemanagePortCommand`, `SetenforceCommand`, `SemanageLoginCommand`,
    `SemoduleInstallCommand`, `SemoduleRemoveCommand`,
    `SemoduleEnableCommand`, `SemanagePermissiveCommand`,
    `RestoreconCommand`, `AutorelabelCommand`, `GrubbyCommand`,
    `SelinuxConfigInstallCommand`); no harness normalizer change was needed.
    `SelinuxConfigUploadCommand` is a `TransferCommand` normalized to
    `{command_type: SelinuxConfigUploadCommand, content, dest}` under
    `_normalize_transfer` and is never elevated by `parse_commands` even
    with `elevated: true` + `_sudo`.
  - `selinux.port` switches between direct `_Which("sepolicy")`/`SEPort`
    dispatch and indirect `SEPorts` lookup by seeding (or omitting) the
    `command_paths`/fact stubs; `kernel_enabled` escalates an empty-output
    `grubby --info=ALL` read through `sudo sh -c 'grubby --info=ALL'` and
    rejects non-bool values; op-body validation errors are captured via
    `exception:`; `sudo`/`su`/`doas` render `sudo ...`, `su -c '<quoted
    shell>'`, `doas -n ...`.
- Surprises / bucket-4 findings:
  - `selinux.port` reason string for a malicious protocol renders with the
    source's double slash: protocol `tcp; rm -rf /`, port `80` gives
    `setype for 'tcp; rm -rf //80' unset, will add` (not a typo in the
    fixture).
  - `FileContextMapping` returns `None` (not `{}`) when output has no match,
    several matching rows, a non-context equivalence row, or when the
    context is absent; fixtures pin all four fail-open shapes.
  - `SelinuxConfigUploadCommand` has no `shell()` and `command_shell()` never
    prefixes it with an escalator; the install command's whole `&&` chain
    sits inside `sh -c` so cleanup is elevated too.
  - No `.gitignore`-hidden paths under `tests/fixtures/modules/selinux`; no
    force-add was needed. No suspected bucket-4 reemote defects were found.
- Pytest dedup (`tests/modules/selinux/test_selinux.py`):
  - 220 -> 77 collected (net `-143`; 209 -> 77 top-level test functions,
    132 functions removed including parametrized rows). Removed all
    fixture-expressible fact command/parse and operation branch/descriptor
    tests after moving their coverage to YAML; narrowed
    `test_se_ports_filters_by_protocol_and_type` to seam-only
    `test_se_ports_seam_filters_by_protocol_and_type`.
  - Kept Class C coverage: `SimulatedHost` seam projections and copy
    semantics, descriptor dispatch via `send_command`, denial-escalation
    transport hosts (`DenialShellHost` and `CannedShellHost`), `gather_fact`
    fan-outs, private `_Which`/`_AutorelabelPending` probes (seam and real
    transport), `config` pure `_set_config_value` transforms, spool
    determinism, descriptor structure, seam mutators and end-to-end
    convergence, end-to-end `run`/`run_prepare`+`run_apply`/dry-run flows,
    unknown `**kwargs` absorption and public exports. Restored constants
    `GETSEBOOL_ALL_OUTPUT`/`BOOLEANS_FACT` for the kept gather test; rewrote
    module docstring; `ruff check` clean.
- Commit & certification (`4426235a` on `main`, not pushed; amended from
  `3b820768` with identical tree `910c9400...` to correct the message's
  JSON/YAML rewrite counts):
  - Manifest global before -> after (base `9c4040f8`): facts enabled
    216 -> 229, alias 19 -> 19, disabled 55 -> 50 (pending-triage 12 -> 7,
    other-disabled 43 -> 43); operations enabled 145 -> 157, alias 2 -> 2,
    disabled 40 -> 36 (pending-triage 16 -> 12, other-disabled 24 -> 24);
    total enabled 361 -> 386, alias 21 -> 21, disabled 95 -> 86
    (pending-triage 28 -> 19, other-disabled 67 -> 67).
  - Detached gate worktree `.cache/wt-selinux-gate` at the identical tree
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` and `tests.__file__` verified
    inside worktree): `check_namespace.py selinux` `OK`; explicit fixture
    loaders `4271 passed, 86 skipped` (selinux slice `-k selinux`
    `177 passed, 1 skipped` = 176 selinux cases + one files.File match and
    one disabled `server.Selinux` skip);
    `tests/modules/selinux/test_selinux.py` + `tests/core/test_fact_call_arity.py`
    `101 passed` (77 + 24); `ruff check .` clean; `zensical build --strict`
    `No issues found`; full `pytest -q` `12229 passed` in 158.22s (exact
    `-143` collected vs podman base `12372 passed`).
  - Gate and authoring worktrees removed with `git worktree remove --force`;
    no `git worktree prune` run.

### `zfs` batch (2026-12-28, branch `main`, base `4426235a`, commit `ebf81b55`)

- Manifest: baseline had 5 disabled `reemote.modules.zfs has no fact class`
  facts (`Datasets`, `Filesystems`, `Pools`, `Snapshots`, `Volumes`) and 4
  pending-triage operations (`dataset`, `filesystem`, `snapshot`, `volume`).
  All 5 facts became `alias` entries pointing at the renamed reemote classes
  (`Datasets -> zfs.ZfsDatasets`, `Filesystems -> zfs.ZfsFilesystems`,
  `Pools -> zfs.ZfsPools`, `Snapshots -> zfs.ZfsSnapshots`,
  `Volumes -> zfs.ZfsVolumes`) and all 4 operations became `enabled`. No
  native leaf dirs were added, no disabled additions, and no
  `allowed_dropped_kwargs`, `family`, or manifest-level `elevated` metadata was
  needed (elevation is per-case `elevated: true` + `_sudo`/`_su`/`_doas`).
- 89 YAML cases across 9 enabled leaves (5 facts / 18 cases; 4 operations /
  71 cases; 0 legacy JSON). All 20 upstream `.yaml` cases (5 facts, 15
  operations) were rewritten in place and 69 new YAML cases were added.
  - Facts: `Pools` 4, `Datasets` 5, `Filesystems` 3, `Snapshots` 3,
    `Volumes` 3.
  - Operations: `dataset` 39, `filesystem` 9, `snapshot` 11, `volume` 12.
- Rewrite classes that appeared: in-place YAML rewrite dropping
  `requires_command` and `noop_description`; pyinfra `extra_props` shorthand
  kwargs (e.g. `quota: 1T` on `dataset.set_props_extra`) moved into the
  `properties` mapping preserving merged insertion order so expected commands
  stay identical; native cases added for every reemote branch (sorted mapping,
  malformed/blank rows, last-row-wins, whitespace preservation, empty and
  no-match projections, create/clone/set/destroy, boolean `on`/`off`, size
  normalization, create-only fail/warn/ignore, quoted operands,
  `destroy_dependents`, recursive snapshot create and ignored recursive
  snapshot delete, volume size truthiness, noop reasons, validation
  exceptions and sudo/su/doas elevation).
- Canonical fact keys and contracts:
  - `zfs.ZfsPools` -> `zpool get -H all`; `zfs.ZfsDatasets` -> `zfs get -H
    all`. Both parse `name property value source`, ignore the source column,
    skip blank/malformed rows, let the last row win, and return a mapping
    sorted by object name. Empty output yields `{}`.
  - Projections `zfs.ZfsFilesystems`/`zfs.ZfsSnapshots`/`zfs.ZfsVolumes`
    have no `COMMAND`/`command()` of their own; they delegate to
    `load_fact(ZfsDatasets, host)` and filter the `type` property
    (`filesystem`/`snapshot`/`volume`). Fixture cases therefore declare
    `command: zfs get -H all` to seed the shell. Objects missing `type` are
    excluded, and empty output yields `{}`.
  - Operation `facts:` stubs use bare `zfs.ZfsDatasets` / `zfs.ZfsSnapshots`
    maps keyed by dataset/snapshot name (no `load_fact` kwarg suffix), e.g.
    `zfs.ZfsSnapshots: {tank/home@old: {type: snapshot, encryption: 'off'}}`;
    validation errors raised before the fact read use `facts: {}`.
- Command descriptor handling and operation contracts:
  - All yielded descriptors are `Command` subclasses with `.shell()`
    (`ZfsDatasetCommand`, `ZfsSnapshotCommand`); no harness normalizer change
    was needed. `shlex.quote` quoting renders operands with spaces/semicolons
    single-quoted.
  - `dataset`/`filesystem`/`volume` gate on `ZfsDatasets`; `snapshot` gates on
    `ZfsSnapshots`. Reasons: `"<name> is already present"`, `"<name> is
    absent, will create"`, `"<name> is absent, will clone from <origin>"`,
    `"<name> is absent, will create snapshot"`, `"<name> properties differ,
    will update"`, `"<name> is present, will destroy"`; create-only warn
    no-op suffix is `"; create-only properties left unchanged: encryption"`.
  - Sizes normalize to 1024-based units (`1G` == `1024M`, `1536M` == `1.5G`,
    raw bytes match) for create-only comparison; booleans compare as `on`/`off`
    and render `on`/`off`. Volume `size` is emitted as `-V <size>` only when
    truthy, so `0`, `"0"`, and `""` differ (`0`/`""` omit `-V`, `"0"`
    keeps it, numeric int keeps it); `sparse=True` adds `-s`.
  - `destroy_dependents=True` renders `-R` and overrides `recursive`; recursive
    snapshot deletion ignores `recursive` (no `-r`). `snapshot` refuses
    `origin` (ValueError) and `dataset` refuses `origin` when the name contains
    `@`. Both exceptions and invalid `create_only_mismatch` are raised before
    the fact read and captured via `exception:`.
- Surprises / bucket-4 findings:
  - The operation harness rejects non-formal kwargs even when the op signature
    has `**kwargs`; `allowed_dropped_kwargs` only silently strips listed names.
    Pyinfra's `extra_props` kwargs therefore cannot be expressed directly and
    were migrated to the explicit `properties` mapping; `**kwargs` absorption
    stays in pytest.
  - Create-only `warn` cases emit a Python `UserWarning` during operation
    collection (pytest reports it as a warning during loader runs) but the
    harness comparison intentionally stays strict.
  - No `.gitignore`-hidden paths under `tests/fixtures/modules/zfs`; no
    force-add was needed. No suspected bucket-4 reemote defects were found.
- Pytest dedup (`tests/modules/zfs/test_zfs.py`):
  - 106 -> 43 collected (net `-63`; 51 -> 27 top-level test functions; 25
    removed names - 24 fixture-duplicated tests plus the create-only warn test
    narrowed and renamed to `test_create_only_property_warn_emits_user_warning`).
  - Removed all fixture-expressible fact command/parse/projection tests and
    operation command/noop/validation/descriptor-matrix/dependent-destroy/
    size/boolean/volume-truthiness/snapshot cases after moving coverage to
    YAML; removed now-unused `POOLS_OUTPUT`, `OPERATION_CASES`, `quote`,
    `command_shell`, and `ZfsSnapshotCommand` imports; rewrote module docstring.
  - Kept seam and non-fixture-expressible coverage: `SimulatedHost` deep-copy
    and projection seams, `gather_fact` fan-out, exports, real-transport
    fact-cache path via `CannedShellHost`, `send_command` clone/destroy
    mutators, convergence/dry-run/determinism, unknown `**kwargs` absorption,
    one-shot iterator rejection, tuple property hashability,
    `test_commands_match_pyinfra`, and unknown-descriptor hard error.
- Commit & certification (`ebf81b55` on `main`, not pushed):
  - Manifest global before -> after (base `4426235a`): facts enabled
    229 -> 229, alias 19 -> 24, disabled 50 -> 45 (pending-triage 7 -> 7,
    other-disabled 43 -> 38); operations enabled 157 -> 161, alias 2 -> 2,
    disabled 36 -> 32 (pending-triage 12 -> 8, other-disabled 24 -> 24);
    total enabled 386 -> 390, alias 21 -> 26, disabled 86 -> 77
    (pending-triage 19 -> 15, other-disabled 67 -> 62).
  - Pre-commit in-memory `_run_case` validation: 89 cases, 0 failures.
  - Detached gate worktree `.cache/wt-zfs-gate` at `ebf81b55`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` and `tests.__file__` verified
    inside worktree): `check_namespace.py zfs` `OK`; explicit fixture loaders
    `4360 passed, 77 skipped` (zfs slice 89 passed); full `pytest -q`
    `12166 passed` in 160.07s vs base `12229 passed` (exact `-63` delta);
    `ruff check .` `All checks passed!`; `zensical build --strict`
    `No issues found`.
  - Gate and base worktrees removed with `git worktree remove --force`; no
    `git worktree prune` run.

### `snap` batch (2026-12-28, branch `main`, base `ebf81b55`, commit `f7fb90be`)

- Manifest: baseline had 3 pending-triage entries (`snap.SnapPackage`,
  `snap.SnapPackages` facts and `snap.package` operation); enabled all three and
  added 2 reemote-native leaves: fact `snap.SnapOptions` and operation
  `snap.options`. No aliases, `allowed_dropped_kwargs`, `family` or manifest
  `elevated` metadata.
- 76 YAML cases across 5 enabled leaves (0 legacy JSON; all 12 upstream JSON
  files deleted in the same edit): facts `SnapPackage` 9, `SnapPackages` 4,
  `SnapOptions` 14; operations `package` 21, `options` 28. Rewrote the 12
  upstream JSON cases to YAML plus 64 native/gap cases covering parsing,
  fail-open/empty branches, no-ops with reasons, quoting, elevation,
  canonical array convergence and op-body validation errors.
- Rewrite classes that appeared: JSON->YAML; upstream `snap-id` -> `snap_id`
  and `tracking` narrowed to `<track>/<risk>`; `requires_command` dropped;
  fact-level `command` declared explicitly for `SnapOptions` (callable
  `command(package)` with default empty arg cannot bind without it);
  operation fact stubs keyed `package=<name>` with explicit entries for every
  requested namespace; `elevated: true` + `_sudo`/`_su`/`_doas` cases;
  op-body `ValueError`s via `exception:`.
- Canonical fact keys/contracts:
  - `snap.SnapPackage package=<name>` -> `SnapPackageInfo` dict or `null`;
    `snap.SnapPackages` bare no-arg list; `snap.SnapOptions package=<name>`
    (default `system`) -> flattened dotted `dict[str, str]` (scalars stringified,
    arrays compact sorted JSON); empty/whitespace/"has no configuration"/
    no-snap-found/exit-127 missing client/known benign failures -> `{}`;
    denied login-user read retried elevated via `shell_results` sudo entry.
    Fact harness has no `exception:` support, so invalid JSON/non-dict shape and
    unexpected `CommandError` stay in pytests.
- Operation contracts:
  - `snap.package` reasons `no packages requested`, `N package(s) to
    install|refresh`, `all packages present`, `N package(s) to remove`, `no
    packages to remove`; installs yield before refreshes; `classic` only on
    install; quoting verified through `shlex.quote` probes; sudo/su/doas.
  - `snap.options` parses `[snap:]key=value` with last duplicate winning,
    dedupes package names in order, fans bare assignments to every package,
    rejects malformed/unknown-prefix options inside the async generator via
    `exception:`; reasons `snap options already configured` or
    `N option(s) to set for <name>` joined with `; `; arrays canonicalized
    compact sorted (equivalent arrays converge), JSON literal scalars preserved
    verbatim, empty value unsets (`snap set -s system proxy.http=`).
- Surprises / bucket-4 findings:
  - Fixture `SnapOptions` request needs `command: snap get -d <package>` for any
    `arg`/package; omitting `command` only works for no-arg default system.
  - `shlex.quote` treats `=` and `:` as safe but quotes hostile tokens such as
    `'lxd;reboot'`; assignment quoting renders `snap set -s 'lxd;reboot'
    'a=b;reboot'`.
  - Shared-tree concurrency trap: while editing in the primary checkout a
    concurrent `systemd` batch modified `tests/fixtures/manifest.json` between
    our sync and commit; staging the manifest path captured its foreign entries
    in the snap commit. The isolated gate caught this immediately (missing
    systemd leaf dirs). Fixed by rebuilding the commit tree with the intended
    snap-only manifest blob (parent `ebf81b55`) while leaving the shared
    working-tree/index systemd WIP untouched, then re-certifying at `f7fb90be`.
  - No `.gitignore`-hidden paths under snap leaves; no suspected bucket-4
    reemote defects found.
- Pytest dedup (`tests/modules/snap/test_snap.py`,
  `tests/modules/snap/test_snap_options.py`):
  - Snap module collected 118 -> 62 (net `-56`): `test_snap.py` 47 -> 18
    (29 functions removed), `test_snap_options.py` 47 -> 20 (18 functions
    removed; mixed JSON-literal test narrowed to seam convergence), while
    `test_snap_package.py` (9) and `test_snap_provision.py` (15) untouched.
  - Removed fixture-expressible fact parse/command and operation rendering/
    idempotence/quoting/elevation/exception tests. Kept Class C coverage:
    `CannedShellHost` transport integration (store-only snap planning,
    `gather_fact` over canned shells, unexpected `CommandError`, privilege
    method/denial convergence), `SimulatedHost` seam projections/copies/
    mutators, `gather_fact`, unknown `**kwargs` absorption, end-to-end
    `run`/`run_prepare`+`run_apply`/dry-run convergence, and all example
    lifecycle tests. Removed now-unused `shlex`/`command_shell` imports and
    `SNAPD_OUTPUT`; rewrote module docstrings and dropped dangling section
    headers; `ruff check` clean.
- Commit & certification (`f7fb90be` on `main`, not pushed):
  - Manifest global before -> after (base `ebf81b55`): facts enabled
    229 -> 232, alias 24 -> 24, disabled 45 -> 43 (pending-triage 7 -> 5:
    SnapPackage, SnapPackages; +1 native SnapOptions); operations enabled
    161 -> 163, alias 2 -> 2, disabled 32 -> 31 (pending-triage 8 -> 7:
    package; +1 native options); total enabled 390 -> 395, alias 26 -> 26,
    disabled 77 -> 74 (pending-triage 15 -> 12).
  - Detached gate worktree `.cache/wt-snap-gate` at `f7fb90be`
    (`PYTHONPATH=<wt>/src` from gate cwd; `reemote.__file__` and
    `tests.__file__` verified inside worktree): `check_namespace.py snap` `OK`;
    explicit fixture loaders `4436 passed, 74 skipped` (`-k snap` slice
    `107 passed, 4403 deselected`); `tests/modules/snap` `62 passed`;
    `tests/core/test_fact_call_arity.py` `24 passed`; `ruff check .` clean;
    `zensical build --strict` `No issues found`; full `pytest -q`
    `12110 passed` in 155.83s (exit 0; vs base `ebf81b55` `12166 passed`,
    exact net `-56` collected from snap pytest pruning).
  - Gate and authoring worktrees removed with `git worktree remove --force`;
    no `git worktree prune` run.

### `systemd` batch (2026-12-28, branch `main`, base `f7fb90be`, commit `2273f902`)

- Symbol mapping (all 22 manifest entries `enabled`, zero `alias`/`disabled`):
  - Upstream-parity JSON->YAML rewrites: facts `systemd.SystemdEnabled` (13),
    `systemd.SystemdStatus` (13) and operation `systemd.service` (82).
  - New reemote-native fact leaves: `SystemdDependencies` (8),
    `SystemdFailedUnits` (6), `SystemdNeedDaemonReload` (16),
    `SystemdServiceEnabled` (11), `SystemdServiceState` (11),
    `SystemdSystemState` (8), `SystemdTimers` (8), `SystemdUnitFiles` (7),
    `SystemdUnitProperties` (9), `SystemdUnitStatus` (11), `SystemdVersion` (5).
  - New reemote-native operation leaves: `daemon_reload` (13), `dropin` (24),
    `mask` (16), `preset` (19), `reset_failed` (7), `sysusers` (9),
    `timer` (38), `tmpfiles` (9).
  - Total 343 YAML cases (126 fact + 217 operation), 0 legacy JSON left.
  - Removed `requires_command` from rewritten facts; upstream `generated`
    `UnitFileState` now reads False (only `enabled`/`static` count as enabled);
    `SystemdStatus` active set includes `running/waiting/exited/listening/
    mounted/active/plugged`, invalid `Id` regex and stray no-`=` lines reset
    the current unit; `services` filter string/list/quoted forms; `--user` show
    facts wrap the probe `( ... 2>/dev/null || true )`, while
    `--global is-enabled` stays unwrapped.
  - `systemd.service` uses manifest `allowed_dropped_kwargs: ["command"]`;
    facts are keyed `SystemdServiceState`/`SystemdServiceEnabled`/
    `SystemdNeedDaemonReload` instead of pyinfra stubs; per-branch reason
    strings merge with `"; "` (daemon-reload and reset-failed prefixes
    first); timer suffix `.timer` preserved; `sleep` only emits stop/sleep/
    start with `restarted`; `now` only combines with an enable/disable change;
    `global_scope` rejects runtime options with the exact `ValueError`.
  - Scope flags across facts/ops: `--user`, `--machine=<machine>`,
    `--machine=<user>@<machine>`, `--machine=<user>@.host`, `--global`;
    hostile unit names shell-quoted (`'my-service; whoami.service'`).
- Surprises / constraints:
  - `dropin`/`timer` absorb `user_mode`/`machine`/`user_name` via `**kwargs`
    (read with `kwargs.get` in `_validate_global_scope`); the fixture harness
    rejects unknown non-formal kwargs, so manager-scope rejection cases stay
    in pytest.
  - Tuple-valued `on_calendar` (`("daily", "")`, `()`, `(1,)`) cannot be
    YAML-encoded (lists fail the type check), so those parametrized rows stay
    in pytest; scalar invalid values and Type/ValueErrors are fixture cases
    via `exception:`.
  - Verified every case in memory with `.cache/gen_systemd_fixtures.py`
    (13 fact leaves + 9 operation leaves, 343 cases ALL PASS) before writing.
  - No `.gitignore`-hidden paths under systemd leaves; no bucket-4 reemote
    defects found.
- Pytest dedup (`tests/modules/systemd/test_systemd.py`):
  - 283 -> 103 collected (net `-180`): 109 superseded test functions/helpers
    pruned by AST spans; module docstring rewritten; `StringCommand` import
    and dead constants (`_PROPERTY_READ`, baseline status/enabled outputs,
    `_PROPERTIES_OUTPUT`, `_STATUS_OUTPUT`, `_FAILED_OUTPUT`, `_TIMERS_OUTPUT`,
    `_UNIT_FILES_OUTPUT`, sysusers/tmpfiles spool constants, `_VERSION_OUTPUT`,
    `_DEPENDENCIES_OUTPUT`) removed; both timer invalid-field parametrizations
    narrowed to tuple-valued schedules only.
  - Kept coverage: `SimulatedHost` seams/copy/mutators, `gather_fact`,
    shadowing override/dropin daemon-reload resolution, manager-scope
    rejection with absorbed kwargs, descriptor rendering/spool helpers,
    `_SystemdConfFile`, mask/reset_failed/dropin/timer seam mutations and
    end-to-end dry-run convergence, export checks.
- Commit & certification (`2273f902` on `main`, not pushed):
  - Manifest global before -> after (base `f7fb90be`): facts enabled
    232 -> 245, alias 24 -> 24, disabled 43 -> 41 (pending-triage 5 -> 3:
    SystemdEnabled, SystemdStatus; +11 native facts); operations enabled
    163 -> 172, alias 2 -> 2, disabled 31 -> 30 (pending-triage 7 -> 6:
    service; +8 native operations); total enabled 395 -> 417, alias
    26 -> 26, disabled 74 -> 71 (pending-triage 12 -> 9).
  - Detached gate worktree `.cache/wt-systemd-gate` at `2273f902`
    (`PYTHONPATH=<wt>/src` from gate cwd; `reemote.__file__` and
    `tests.__file__` verified inside worktree): `check_namespace.py systemd`
    `OK`; explicit fixture loaders `4779 passed, 71 skipped`;
    `tests/modules/systemd/test_systemd.py` `103 passed`; full `pytest -q`
    `11930 passed` in 152.35s (exit 0; vs base `f7fb90be` `12110 passed`,
    exact net `-180` collected from systemd pytest pruning); `ruff check .`
    clean; `zensical build --strict` `No issues found`.
  - Gate and authoring worktrees removed with `git worktree remove --force`;
    no `git worktree prune` run.

### `mysql` batch (2026-12-28, branch `main`, base `2273f902`, commit `9dffeb6b`)

- Symbol mapping (all 27 manifest entries `enabled`, zero `alias`/`disabled`):
  - Upstream-parity JSON->YAML rewrites: facts `mysql.MysqlDatabases` (7),
    `mysql.MysqlUserGrants` (7), `mysql.MysqlUsers` (5) and operations
    `database` (17), `dump` (6), `load` (5), `privileges` (24), `sql` (5),
    `user` (32, incl. 4 validation exceptions).
  - New reemote-native fact leaves: `MysqlBinaryLogs` (6), `MysqlColumns` (4),
    `MysqlConnections` (4), `MysqlEngines` (4), `MysqlIndexes` (5),
    `MysqlPlugins` (4), `MysqlReplication` (4), `MysqlStatus` (4),
    `MysqlTables` (4), `MysqlVariables` (4).
  - New reemote-native operation leaves: `index` (16), `kill` (3),
    `optimize` (8), `plugin` (9), `replica` (14), `role` (15), `table` (9),
    `variable` (11).
  - Total 246 YAML cases (62 fact + 184 operation) across 13 fact leaves and
    14 operation leaves; all 50 upstream JSON files rewritten and deleted.
  - Removed `requires_command` from rewritten facts; canonical fact stubs use
    sorted connection kwargs (`mysql_database=None, mysql_defaults_file=None,
    mysql_host=None, mysql_port=None, mysql_user=None`), plus
    `hostname`/`user` (MysqlUserGrants), `database`/`table` (MysqlColumns,
    MysqlIndexes, MysqlTables). Upstream `MysqlUsers` JSON used verbatim.
  - `allowed_dropped_kwargs`: `mysql_password` for
    `database`/`dump`/`load`/`privileges`/`sql`; `password` and
    `mysql_password` for `user`.
- Operation/fact contracts verified against `mysql.py`:
  - `Mysql` connection flags: defaults-file first, positional database, then
    `-u`, `-h`, `-P`, all `shlex.quote`d; `SHOW GRANTS`/`SHOW BINARY LOGS`
    append `|| true`; denied reads retry elevated via `"sudo " + shell`
    `shell_results` seeding.
  - `MysqlUserGrants` role grants (backticked `role@host` -> `["ROLE"]`),
    GRANT OPTION capture, backslash escape collapse; `MysqlUsers` boolean
    `password_expired`/`is_role`/`account_locked`, `max_*` int coercion,
    `*_priv` folding, null Host/User row skipping.
  - Privileges: ALL/USAGE normalization, ROLE discarded from diff, ALL+GRANT
    OPTION two-step revoke and combined grant `WITH GRANT OPTION`, FLUSH
    PRIVILEGES after grants/revokes unless `flush: false`; user require
    validation OperationErrors, X509/SSL/resource clauses, auth_plugin drift;
    role member `user@host` validation/sorting and split on last `@`;
    index drift sorted-field OperationErrors; variable numeric vs literal
    rendering and RESET PERSIST stateless reason.
- Surprises / constraints:
  - Operation fixture cases marked `elevated: true` must list `sudo ` prefixed
    commands (the harness renders per-case `_sudo: true` commands with
    `command_shell(..., sudo=True)`); fact elevated `shell_results` keys are
    the exact `"sudo " + command` string.
  - `role/members_split_at_last_at` and
    `privileges/wildcard_hostname_and_string_privileges` needed both their
    implicit create-role/FLUSH commands in `commands`.
  - Upstream `MysqlUsers` output/fact round-trips unchanged through the
    reemote parser, including empty anonymous rows and `max_statement_time`
    text (`"0.000000"`).
  - No `.gitignore`-hidden paths under mysql leaves; `.qoder/skills` untracked
    in this checkout so reference.md updated on disk only; no bucket-4 reemote
    defects found.
- Pytest dedup (`tests/modules/mysql/test_mysql.py`):
  - 128 -> 62 collected (net `-66`): 66 fixture-expressible test functions
    removed by AST spans; dead constants `USERS_OUTPUT`, `BINARY_LOGS_OUTPUT`,
    `COLUMNS_OUTPUT`, `CONNECTIONS_OUTPUT`, `ENGINES_OUTPUT`, `INDEXES_OUTPUT`,
    `PLUGINS_OUTPUT`, `REPLICATION_OUTPUT`, `STATUS_OUTPUT`, `VARIABLES_OUTPUT`,
    `TABLES_OUTPUT`, `PLUGIN_ENTRY` removed; unused `OperationError` import
    dropped; module docstring rewritten; orphan operation section headers
    removed and a merged seam-header newline fixed.
  - Kept Class C coverage: private helper tests, all descriptor `.shell()`
    renderings and `command_shell` elevated forms, `SimulatedHost` seam
    copy-on-read and `send_command` mutations, CannedShellHost denied/missing
    client/non-auth transport fallbacks and elevated-read database planning,
    `op()` meta-parameter and extra `**kwargs` absorption, end-to-end
    `run`/`run_prepare`+`run_apply`/dry-run/determinism flows, `gather_fact`
    fan-out and top-level exports.
- Commit & certification (`9dffeb6b` on `main`, not pushed):
  - Manifest global before -> after (base `2273f902`): facts enabled
    245 -> 258, alias 24 -> 24, disabled 41 -> 38 (pending-triage 3 -> 0:
    MysqlDatabases/UserGrants/Users; +10 native facts); operations enabled
    172 -> 186, alias 2 -> 2, disabled 30 -> 24 (pending-triage 6 -> 0:
    database/dump/load/privileges/sql/user; +8 native operations); total
    enabled 417 -> 444, alias 26 -> 26, disabled 71 -> 62 (pending-triage
    9 -> 0). Manifest gained 18 entries (532 total).
  - Detached gate worktree `.cache/wt-mysql-gate` at `9dffeb6b`
    (`PYTHONPATH=<wt>/src`; `reemote.__file__` and `tests.__file__` verified
    inside worktree): `check_namespace.py mysql` `OK`; explicit fixture loaders
    `5025 passed, 62 skipped` (`-k mysql` slice `246 passed, 4841 deselected`);
    `tests/modules/mysql/test_mysql.py` `62 passed`;
    `tests/core/test_fact_call_arity.py` `24 passed`; `ruff check .` clean;
    `zensical build --strict` `No issues found`; full `pytest -q`
    `11864 passed` in 154.25s (exit 0; vs base `2273f902` `11930 passed`,
    exact net `-66` from mysql pytest pruning).
  - Gate worktree removed with `git worktree remove --force`; no
    `git worktree prune` run.

### `caddy` batch (2026-12-28, branch `main`, base `79607f40`, uncommitted)

- Upstream pyinfra has NO `caddy` module: `tests/fixtures/modules/caddy` did not
  exist and `manifest.json` had zero `caddy.*` keys (nothing copied or rewritten
  from JSON; all 9 leaves are reemote-native `enabled` with `note` fields, no
  `allowed_dropped_kwargs`). Added 94 YAML cases (29 fact, 65 op) across 5 fact
  leaves (`CaddyConfig` 6, `CaddyConfigValidation` 7, `CaddyServiceEnabled` 6,
  `CaddyServiceState` 5, `CaddyVersion` 5) and 4 op leaves (`config` 21,
  `packages` 23, `service` 17, `validate` 4). All verified in memory via
  `_run_case` against an empty scan dir BEFORE writing files, then via explicit
  loaders (`-k caddy` -> 94 passed exact count; full loaders `5120 passed,
  31 skipped`). Manifest global counts: facts enabled 258->263, alias 24,
  disabled 38; operations enabled 186->190, alias 2, disabled 24; total
  enabled 444->453 (0 alias/disabled delta, `pending-triage` stayed 0).
- Command descriptors: `CaddyConfigUploadCommand` is a `TransferCommand`
  normalizing to `{command_type, content, dest}` and is NOT sudo-wrapped under
  `elevated: true` (`_sudo: true`), while validate/install/remove shells ARE
  wrapped by `command_shell` (all other descriptors are plain `Command` with
  `.shell()`). `make_fact_tests` in v0.5.0 checks `primary_command in
  host.ran_shells` (membership, not first).
- Fact stub keys / shells:
  - `packages`: `server.LinuxDistribution` (bare dict; uses `family.lower()`
    mapped through `{"debian": "apt", "redhat": "dnf"}` and `name` in error),
    `apt.AptPackages`/`dnf.DnfPackages` (bare list of `{name, versions}`),
    `apt.AptUpgradable`/`dnf.DnfUpgradable` (bare list of `{name, installed,
    candidate}`, read ONLY when `present and installed and latest`).
  - `config`: `caddy.CaddyConfig path=<path>` and `files.File path=<path>`
    (op passes `path` positionally so both carry `path=...` kwargs_str);
    removal branches never read `files.File` and `present=False, reload=True`
    does NOT reload. Invalid `mode` raises `ValueError(f"invalid octal mode:
    {mode!r}")` BEFORE any fact read (leave `facts: {}` to prove it; even
    `present=False` validates mode first). `mode="0o"` also fails.
  - `service`: `caddy.CaddyServiceState service=<unit>` and
    `caddy.CaddyServiceEnabled service=<unit>` with `unit_name` normalized unit
    (`service="caddy"` still keys `service=caddy.service`). `restarted` and
    `reloaded` both check `is_running` (pre-action state), so a start on an
    inactive service does NOT also emit restart even with `restarted=True`;
    `restarted` wins over `reloaded`; `running=False` suppresses both.
- Surprises / gotchas verified:
  - `config` reason on a missing file (`files.File` -> `None`): `metadata_changed`
    is True via `not isinstance(metadata, dict)`, so a new-file install reason
    is `will install <path> (content differs; owner or mode differs)`, NOT just
    `content differs`. Hand expectation caught by pre-verification.
  - Projection facts without `command`/`COMMAND` (`CaddyConfig`,
    `CaddyServiceState`, `CaddyServiceEnabled`): declare `command` in YAML as
    the underlying shell (`FileContents.command(path)`,
    `SystemdServiceState.command(unit)`, `SystemdServiceEnabled.command(unit)`)
    so `shell_results` seeds it and primary-shell membership passes. Absent
    `CaddyConfig` also runs `_hidden_parent_command(path)` (seed in
    `shell_results`); unreadable marker `#reemote-filecontents-unreadable` or
    hidden parent triggers sudo re-read of `FileContents.command(path)`
    (`sudo sh -c ...`) and still-unreadable maps to `null`.
  - `CaddyConfigValidation` with `arg` carrying `sudo`/`su`/`doas`: `_primary_command`
    binds `command(**arg)` against `command(path)`, fails, and leaves declared
    `command` authoritative — set declared `command` to the exact privileged
    shell string (`sudo caddy validate ...`, `su -c '...'`, `doas -n ...`) so
    it is both seeded and present in `ran_shells`. Fact harness does NOT catch
    `exception` (`CommandNotFoundError` on exit 127 stays in pytest).
  - Foreign-WIP trap: shared checkout had an uncommitted `systemd.py` edit
    adding `"indirect"` to `SystemdServiceEnabled.ENABLED_STATES` (committed
    `HEAD` has only `"enabled", "static"`). Dropped the `indirect` fixture case
    so expectations pin committed `HEAD`, not another session's WIP.
- Pre-existing `HEAD` (`79607f40`) baseline breakage (left untouched; do NOT
  mistake for batch regressions):
  - `manifest.json` at `HEAD` contains 20 `docker.*` fact and 11 `docker.*`
    operation keys with NO `tests/fixtures/modules/docker` tree in git — both
    fixture loaders fail import-time `_check_manifest_matches_disk` on a clean
    checkout (also causing 2 failures in default `pytest`). Isolated gate
    removed ONLY those 31 dangling keys inside the disposable worktree copy.
  - `tests/waves/` (50 test files) imports `reemote.waves.*` after waves moved
    to `reemote.provision` -> 50 `ModuleNotFoundError` collection errors in
    `pytest -q`, plus 30 `ruff check .` `I001` errors in `tests/waves/`.
- Pytest dedup (`tests/modules/caddy/test_caddy.py`):
  - 21 -> 19 collected: deleted `test_version_parses_real_output_and_absence`,
    `test_packages_rejects_unsupported_family` (2 YAML `exception` cases) and
    `test_config_invalid_mode_and_install_shell_quoting` (mode ValueError YAML
    cases + path-with-spaces shell YAML cases). Narrowed
    `test_validation_real_transport_and_missing_executable` ->
    `test_validation_missing_executable_raises` (exit 127 only), renamed/
    narrowed `test_service_reconciles_state_and_non_idempotent_actions` ->
    `test_service_send_command_converges_running_and_enabled`, narrowed
    `test_config_metadata_change_and_remove` to `send_command` seam mutation,
    added `test_operations_absorb_unknown_kwargs` (`del kwargs` contract,
    rejected by fixture harness formal-kwarg check). Docstring rewritten.
  - Kept Class C: SimulatedHost seams/copy semantics, apt/dnf `send_command`
    mutators and state isolation, descriptor shell/`command_shell` checks,
    staged validate/install real-subprocess tests (incl. issue #103
    preserve-spool-on-success regression and atomic mv/cleanup), missing-spool
    `CommandError`, `run_prepare`/`run_apply` convergence, request hashability.
- Certification (uncommitted, detached gate worktree `.cache/wt-caddy-gate`
  with `PYTHONPATH=<wt>/src` and `reemote.__file__` proof; worktree-only copy of
  manifest stripped of the 31 pre-existing dangling docker keys):
  `check_namespace.py caddy` OK in main tree; `-k caddy` `94 passed, 5057
  deselected`; full explicit loaders `5120 passed, 31 skipped`; pruned
  `test_caddy.py` + `test_fact_call_arity.py` `43 passed`; `pytest -q
  --ignore=tests/waves` `9987 passed` (clean HEAD baseline `9987 passed, 2
  failed` on the docker mismatch -> exact net `-2` collected tests, 0 new
  failures); `zensical build --strict` `No issues found`; owned-path ruff clean.
  Gate and base worktrees removed with `git worktree remove --force`; no
  `git worktree prune`. `.qoder/skills` untracked/excluded in this checkout so
  `reference.md` updated on disk only. No bucket-4 reemote library defects.

### `docker_compose_v2` batch (2026-12-28, branch `main`, base `79607f40`, uncommitted native-only)

Native-only module (no upstream pyinfra `docker_compose_v2` fixture corpus and no
upstream `docker` parity claim): added 8 new `enabled` leaves and 90 `.yaml` cases,
all verified in memory and via TestGenerator discovery on YAML-loaded dicts before
pruning pytests. No `alias`/`disabled` entries. Left uncommitted (shared dirty
`main` checkout with active foreign sessions; no commits/worktrees performed).

- Leaf case counts (43 fact + 47 operation = 90):
  - Facts: `ComposeProjects` (12), `ComposeProjectServices` (13),
    `ComposeRenderedConfig` (7), `ComposeVersion` (11).
  - Operations: `compose` (21), `pull_or_build` (9), `service_exec` (10),
    `up_check` (7).
- Fact transport and parsing notes:
  - `process` joins `[stdout]` (single string) and `_json_rows` splits NDJSON
    fallback on `"\n"` alone; raw U+2028 inside JSON values survives when
    `yaml.safe_dump(..., allow_unicode=True)` round-trips (PyYAML emits `\L`
    escape or quoted scalar — always assert `yaml.safe_load(text) == data`).
  - Non-127 nonzero `exit_status` still yields `stdout` for both unprivileged
    (`host.run_shell`) and privileged (`run_shell_privileged_result`) reads.
  - Privileged fact cases work in fixtures by setting `arg: {sudo: true}` (or
    `su`/`doas`) and declaring the FULL elevated shell string in `command`
    (`sudo ...`, `su -c '...'`, `doas -n ...`): `arg` containing `sudo` fails
    `command(**arg)` binding so `_primary_command` returns `None`, and the
    declared `command` is both seeded and asserted in `host.ran_shells`.
  - Harness limit: fact fixtures have NO `exception:` support, so exit-127
    `CommandNotFoundError` stays in pytest (`test_privileged_fact_exit_127_...`).
- Operation fact stubs and normalization:
  - Bare list stubs under `docker_compose_v2.ComposeProjectServices` and
    `docker_compose_v2.ComposeProjects` match ALL call signatures (raw is a
    list, not a `=` mapping) and `FixtureFactCache` raises `KeyError` on any
    unseeded read — leaving `ComposeProjects` unseeded proves `down` skips it
    when service rows are non-empty (replaces monkeypatch pytest cleanly).
  - `ComposeProjects` inherits `_ComposeFact.process(cls, host, *args, **kwargs)`,
    so `fact_kwargs_str` on it renders `args=..., kwargs={...}`; prefer bare
    list stubs for it.
  - For `compose` down identity test, canonical `ComposeProjectServices` key is
    `compose_command=docker compose, doas=False, files=(), project_directory=/srv/app, project_name=app, su=False, sudo=True`
    (sorted param names: `su` sorts BEFORE `sudo`; `files` tuple renders `()`).
    Stubbing ONLY that `sudo=True` composite key proves `ctx.sudo` is forwarded.
  - `up_check` yields `ComposeUpCheckCommand` (a `WaitCommand`) which
    `parse_commands` normalizes to `{"wait": "ComposeUpCheckCommand"}` with no
    field visibility and no `sudo` wrapping -> field propagation and `.wait()`
    stay in pytest; op fixtures assert reason, fact-free yield, and body
    `OperationError` validations (`exception.name: OperationError`).
  - `elevated: true` + `_sudo`/`_su`/`_doas`/`_env` renders `command_shell` with
    `env` innermost (`sudo env IMAGE_TAG=v2 EXTRA='my tag' docker compose ...`).
    `_env` has no effect in `parse_commands` when `elevated` is false.
  - `allowed_dropped_kwargs` would strip `privileged`/`tty` BEFORE the op body
    runs, so `service_exec`'s `privileged`/`tty` `OperationError` rejection MUST
    stay in pytest. Unknown `**kwargs` (`future_option=True`) absorption also
    stays in pytest (harness rejects non-formal kwargs).
- Bucket-4 reemote library defect found (NOT fixed here, NOT encoded in fixture):
  - `ComposeProjects.process(host, compose_command="docker compose --ansi never")`
    silently runs default `docker compose ls --all --format json`.
  - Root cause: `ComposeProjects` inherits `_ComposeFact.process(cls, host, *args, **kwargs)`
    (`docker_compose_v2.py:184-212`), which calls `cls.command(*args)` (lines 195
    and 208) and drops keyword arguments like `compose_command`. Sibling facts
    (`ComposeVersion`, `ComposeProjectServices`, `ComposeRenderedConfig`) override
    `process` and forward `compose_command` positionally, so they are unaffected.
  - Minimal reproducer: seed `FixtureHost` only for default `LS_CMD`, then
    `await ComposeProjects.process(host, compose_command="docker compose --ansi never")`
    -> `host.ran_shells == ["docker compose ls --all --format json"]`.
  - Suggested separate fix: pass supported command kwargs through in
    `_ComposeFact.process` (e.g. `cls.command(*args, **command_kwargs)` filtered
    to non-privilege flags, or override `ComposeProjects.process` forwarding
    `compose_command` positionally like `ComposeVersion`).
- Pytest dedup (`tests/modules/docker_compose_v2/test_docker_compose_v2.py`):
  - 50 -> 31 collected (net `-19`). Deleted outright-superseded tests
    (`test_json_fact_transport`, `test_json_parser_accepts_ndjson_rows`,
    `test_version_parser`, `test_project_fact_commands_quote_and_forward_privilege`,
    `test_relative_compose_files_resolve_against_project_directory`,
    `test_compose_operation_matches_upstream_options_and_env`,
    `test_compose_down_matches_project_row_when_no_service_rows`,
    `test_compose_down_skips_project_list_when_services_present`,
    `test_compose_down_dir_basename_used_without_project_name`,
    `test_compose_down_reads_project_facts_at_request_identity`,
    `test_compose_rejects_invalid_pull`, `test_pull_or_build_order_and_validation`,
    `test_service_exec_shell_and_argv`). Narrowed 4 mixed tests to their Class C
    seam/mutator/kwargs/field aspects. Kept `privileged`/`tty` rejection, pure
    predicate/descriptor contracts, `**kwargs` absorption, `WaitCommand.wait`,
    end-to-end `run` and exports; added `service_exec` send_command no-mutation
    and exit-127 fact tests. Dropped now-unused `command_shell` import; updated
    module docstring to state pytest-vs-fixture split.
- Shared-tree foreign WIP and gate adaptation:
  - Pre-existing at base `HEAD` `79607f40` (verified via `git ls-tree`: 0 files
    under `tests/fixtures/modules/docker/` in HEAD while HEAD `manifest.json`
    still lists 31 `docker.*` keys) -> stock explicit loaders fail import-time
    `_check_manifest_matches_disk` regardless of `-k`.
    `check_namespace.py docker_compose_v2` still reports `OK`.
  - Verified via private loader gate at `.cache/dcv2_loader_gate` (copied
    `test_facts.py`/`test_operations.py`, symlinked module dirs, manifest copy
    omitting ONLY the foreign-missing `docker.*` keys): `-k docker_compose_v2`
    -> `90 passed`; module pytest `31 passed`; `test_fact_call_arity.py` `24 passed`;
    `ruff check` clean. No `.gitignore`-swallowed fixture paths. Full `pytest -q`
    collection fails on foreign removal of `reemote.waves` (39 wave ImportErrors);
    `pytest -q --ignore=tests/waves` -> `9934 passed, 3 failed, 15 errors`, all
    foreign WIP (`test_live_adapters_offline`/`test_live_capture_offline` tripping
    on the missing `docker.*` dirs, `crowdsec` `[0,0]==[0]`, `test_proxmox_article_examples`
    missing `guests/development_guests.json`); none touch `docker_compose_v2`.
    Scratch private gate and builder script cleaned up afterwards.

### `buildx` batch (native reemote-only module, working tree on `main`, uncommitted)

`buildx` has no upstream pyinfra module and had no manifest entries or leaf dirs.
Added 9 native `enabled` leaf dirs (5 facts, 4 ops) with 82 `.yaml` cases
(34 fact + 48 op), all hand-authored and verified via `_run_case` before writing.
Global manifest deltas from this batch alone (concurrent `crowdsec` and
`docker_compose_v2` batches landed in the shared tree during this work, so later
snapshots include theirs too): `facts` enabled `263 -> 268` (leaves 325 -> 330),
`operations` enabled `190 -> 194` (leaves 216 -> 220); `alias` and `disabled`
unchanged (`pending-triage=0` in this tree).

- Leaves and targets: `BuildxActiveBuilder`, `BuildxAvailable`, `BuildxBuilders`,
  `BuildxDiskUsage` import directly from `reemote.modules.buildx`. Private
  `_DockerImageTags` is NOT re-exported by `buildx/__init__.py`, so its native
  leaf dir `tests/fixtures/modules/buildx/_DockerImageTags/` pairs with manifest
  `"target": "buildx.buildx._DockerImageTags"` (`make_fact_tests` splits target on
  last dot and imports `reemote.modules.buildx.buildx` -> `getattr` finds the
  private class). `util.fact_name_for(_DockerImageTags)` is still
  `"buildx._DockerImageTags"` (namespace comes from package layout, not module
  file path), so op `facts:` stubs use that prefix.
- All four ops call `ctx.facts.get(FactCls, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas)`
  -> canonical `kwargs_str` is ALWAYS non-empty:
  `"doas=False, su=False, sudo=False"` (default) or e.g.
  `"doas=False, su=False, sudo=True"` (`_sudo: true`), `"doas=False, su=True, sudo=False"`
  (`_su: true`), `"doas=True, su=False, sudo=False"` (`_doas: true`). Seed composite
  top-level keys like `"buildx.BuildxBuilders doas=False, su=False, sudo=False"`
  (for `_DockerImageTags`: `"buildx._DockerImageTags doas=False, su=False, sudo=False"`).
  For early-return validation branches (`path=""`, `push`+`load`, empty `builder`)
  and non-load `build`, leave facts `{}` (or omit `_DockerImageTags`) to prove via
  strict `KeyError` that no fact read happens before raise/skip.
- `_DockerImageTags.parse` returns `set[str]`, but `util.json_roundtrip` serializes
  sets as SORTED lists -> expected `fact:` in YAML is a sorted string list, never a
  mapping or unsorted list.
- Fact `arg: {sudo: true}` (or `su`/`doas`) on `_BuildxFact` subclasses runs
  `run_shell_privileged` / `run_shell_privileged_result`; `FixtureHost` records the
  wrapped shell (`"sudo docker buildx ls --no-trunc"`, `"su -c 'docker buildx ls --no-trunc'"`,
  `"doas -n docker buildx version"`). Declared `command:` must be that wrapped string
  while `_primary_command` also seeds `COMMAND` (unwrapped) — both keys seeded so
  `primary_command in host.ran_shells` passes. `BuildxAvailable.process` elevated
  ignores stdout when `exit_status != 0` (even version text on stdout -> `False`);
  missing docker `CommandNotFoundError` raises stay in pytest (fact loader has no
  `exception:` support). Op-body `OperationError` raises (`"buildx.builder requires
  a builder name"`, `"buildx.use requires a builder name"`, `"buildx.build requires
  a context path"`, `"buildx.build cannot use push and load together"`) ARE caught by
  `exception: {name: OperationError, message: ...}` and omit `commands`.
- Descriptor/elevation/command findings: all 3 descriptors are `Command` dataclasses
  with `.shell()` -> plain strings when `elevated` false, `command_shell(...)` when
  `elevated: true` with `_sudo`/`_su`/`_doas` (`su -c 'docker buildx use '"'"'multi arch'"'"''`
  etc.). `keep_storage` maps to `--max-used-space`. `driver_opts`/`filters`/`build_args`
  YAML lists of 2-lists coerce cleanly to tuple-of-pairs via `coerce_operation_arguments`.
  `builder` reason precedence is single-string selection even when multiple command
  branches fire: `present=False` remove > recreate > `inspect_existing` bootstrap >
  `select_builder` > already-absent/in-state; e.g. inactive + not-selected yields
  BOTH `inspect` and `use` commands but `reason` is only `"builder X not running, will bootstrap"`.
- Pytest dedup: `tests/modules/buildx/test_buildx.py` went from 47 collected tests
  (28 functions) to 19 (12 kept functions, counting new 4-row parametrize):
  deleted 21 superseded functions (32 original collected items) and added
  `test_operations_absorb_unknown_kwargs` (4 rows) for unknown `**kwargs` absorption
  (which the fixture harness rejects by design). Kept: `BuildxAvailable`
  `CommandNotFoundError` matrix (5 rows), SimulatedHost seams/copy/elevated-store
  separation, `sudo/su/doas` flag forwarding to `run_shell_privileged`, `send_command`
  mutators/convergence, `run` dry + `run_prepare`/`run_apply` + `format_log`, hashability
  and exports. Removed unused `command_shell`, `_parse_buildx_builders` imports and
  `DISK_USAGE_OUTPUT` constant.
- `.gitignore` pitfall HIT: native op leaf `tests/fixtures/modules/buildx/build/` is
  swallowed by unanchored `build/` at `.gitignore:11`. Force-added it to the index
  (`git add -f -- tests/fixtures/modules/buildx/build`) — no commit made (user did
  not request commit, shared `main` has heavy foreign WIP). After force-adding,
  `check_namespace.py buildx` prints OK with no git-ignored problems.
- Gate surprises in shared `main` tree (all pre-existing/foreign, not buildx):
  - HEAD `79607f40` removed `tests/fixtures/modules/docker/` from disk while leaving
    31 `disabled` `docker.*` keys in `manifest.json`, breaking import-time
    `_check_manifest_matches_disk` in the main checkout.
  - Foreign uncommitted `src/reemote/modules/apt/apt.py` edit reads `ctx.facts.get(_AptProvides)`
    -> 29 `apt.packages` fixture cases fail with `KeyError: Missing test fact: apt._AptProvides`.
  - Isolated loader gate (copied loaders + module-dir symlinks + manifest copy dropping
    only keys missing on disk) gave: buildx `-k "TestFact_buildx or TestOp_buildx"` =
    `82 passed`; full explicit loaders `5427 passed, 31 skipped, 29 failed` (only those
    foreign apt failures). `tests/modules/buildx` + `test_fact_call_arity.py` + 3 buildx
    wave test files = `76 passed`; `ruff check` clean.

### `crowdsec` batch (native reemote-only module, working tree on `main`, uncommitted, 2026-12-28)

- Upstream pyinfra has NO `crowdsec` module: zero upstream JSON fixtures, zero
  `alias`/`disabled` entries. Added 14 native `enabled` leaf dirs under
  `tests/fixtures/modules/crowdsec/` (all 7 public facts + all 7 public ops,
  matching `__all__`) and 14 matching `manifest.json` entries with concise
  `note` fields. Base HEAD `79607f40`; left uncommitted on shared `main`
  (heavy foreign WIP; user did not ask to commit). `.gitignore` check:
  `git status --porcelain --ignored -- tests/fixtures/modules/crowdsec` showed
  no ignored fixture files (`build/` is not among crowdsec's leaf names).
- Fact leaves and case counts (76 fact cases total):
  `CrowdSecVersion` (12), `CrowdSecDecisions` (13), `CrowdSecCollections` (10),
  `CrowdSecBouncers` (10), `CrowdSecMachines` (12), `CrowdSecHubStatus` (8),
  `CrowdSecAcquisConfigFile` (11). Operation leaves and case counts (88 op cases
  total): `decision` (20), `bouncer` (12), `machine` (13), `collections` (12),
  `collection` (9), `hub_upgrade` (6), `acquis_config` (16). Total 164 cases.
- Canonical `fact_kwargs_str` keys for op `facts` stubs: all crowdsec ops pass
  `sudo=ctx.sudo, su=ctx.su, doas=ctx.doas` to `ctx.facts.get`, so default key is
  `"doas=False, su=False, sudo=False"` and elevated variants use
  `"doas=False, su=False, sudo=True"` / `"doas=False, su=True, sudo=False"` /
  `"doas=True, su=False, sudo=False"` (`su` sorts before `sudo`). Prefix is
  `crowdsec.<FactClass>`, e.g. `"crowdsec.CrowdSecMachines doas=False, su=False, sudo=False"`.
  Stub decision rows must include `"scope": "Ip"` (not just `"value"`/`"type"`)
  because `decision` matches `row.get("scope", "").lower() == scope`.
- Fact `command:` / `arg:` recipes:
  - None of the crowdsec facts override `command()`; harness `_primary_command`
    falls back to `fact_cls.COMMAND` unless `command:` is declared in YAML, and
    seeds BOTH `shell_results[declared_command]` and `shell_results[computed_command]`.
  - CrowdSec facts use `run_shell_privileged_result` for `sudo`/`su`/`doas`, so
    elevated fact `command:` must equal `_build_privileged_command(COMMAND, ...)`:
    `"sudo cscli ..."`, `"su -c 'cscli ...'"`, `"doas -n cscli ..."`.
  - `CrowdSecAcquisConfigFile.COMMAND == ""`; its `process` runs
    `sh -c <shlex.quote("test -e <q> && { printf '#reemote-crowdsec-acquis-config\\n'; cat -- <q>; }")>`
    (with `<q> = shlex.quote(path)`), so `command:` must be that exact `sh -c ...`
    string (inner single quotes appear as `'"'"'`). Use YAML
    literal block (`|`) for `output` carrying the marker line so the trailing
    newline survives (marker-only `| #reemote-crowdsec-acquis-config\n` -> `""`,
    bare marker without newline -> `""`, exit 1 without marker -> `null`).
  - Exit 127 raises `CommandNotFoundError` in `Host.run_shell` and in the
    elevated `_CrowdSecFact.process` branch — fact harness has NO `exception:`,
    so exit-127 cases stay in pytest. Non-127 exits are tolerated (`exit_status: 1`
    with non-matching output is fixture-expressible). Avoid privilege-failure
    stderr on nonzero elevated cases (`run_shell_privileged_result` raises
    `PrivilegeError` via `_is_privilege_failure`).
- Operation recipes and descriptor normalization:
  - `io:...` and `bytesio:...` YAML strings in `kwargs.content` become
    `StringIO`/`BytesIO`, so `acquis_config` stream content IS fixture-expressible.
    Streams already advanced to a nonzero offset before the op runs stay in pytest.
  - `TransferCommand` subclasses normalize via `_normalize_transfer` to
    `{"command_type": "<ClassName>", ...fields}` and are NEVER shell-wrapped even
    with per-case `elevated: true` + `kwargs` `_sudo`/`_su`/`_doas`:
    `_KeyUploadCommand` (`content`, `dest`), `CrowdSecMachinePasswordCommand`
    (`password`, `dest`), `CrowdSecAcquisUploadCommand` (`content`, `dest`). Only
    non-Transfer descriptors (`CrowdSecDecisionCommand`, `CrowdSecBouncerCommand`,
    `CrowdSecMachineAddCommand`, `CrowdSecMachineCommand`, `CrowdSecCollectionCommand`,
    `CrowdSecHubCommand`, `CrowdSecAcquisInstallCommand`) wrap to
    `sudo ...`/`su -c ...`/`doas -n ...` shells when `elevated: true`.
  - Spool paths are deterministic sha1[:16]: `_spool_path(kind, identity)` ->
    `/tmp/reemote-crowdsec-<kind>-<sha1(identity.encode())[:16]>/<kind>`;
    `machine` identity is `f"{machine_name}\0{credentials_path}"`, `bouncer` and
    `acquis_config` identity is the name/path string.
  - Op-body `ValueError`/`TypeError` validations (`decision` ip/range exclusivity
    and text checks, `bouncer` missing/blank `api_key` on create, `machine` blank
    `password`/`credentials_path`/`api_url`, `collections`/`collection` blank
    names, `acquis_config` mode regex `0?[0-7]{3}` and non-seekable/non-text
    `content`) ARE caught by `exception: {name, message}` — pass `facts: {}` for
    branches raising before the fact read to prove via strict `KeyError` that no
    fact is fetched. Lazy `.shell()` `ValueError`
    (`CrowdSecBouncerCommand` missing `api_key_path`) is NOT caught -> pytest.
  - No `allowed_dropped_kwargs`, `family` or `time` metadata needed (all ops
    accept `**kwargs` but harness rejects non-formal kwargs anyway, so
    unknown-kwargs absorption is verified in pytest).
- Pytest dedup: `tests/modules/crowdsec/test_crowdsec.py` went from 49 collected
  tests (22 top-level functions) to 32 collected tests (18 top-level functions),
  net `-17` collected in the default suite. Deleted superseded fact-parse/shell
  tests and single-step op planning/no-op/reason/validation/shell-quoting tests
  after converting their coverage into the 164 YAML cases. Kept (Class C):
  exit-127 `CommandNotFoundError` matrix (8 rows), `SimulatedHost` fact seams/
  copy semantics/elevated stores and `remote_files` bytes/str/None/missing
  acquis seam, lazy `.shell()` `ValueError`, secret `repr`/`str`/`command_shell`
  hiding and inner `rm -rf` spool cleanup shells, real `TransferCommand.transfer()`
  mkdir/chmod/upload sequences via a recording `Host` subclass, `_content` private
  helper edges (`seeks == [0, 0]` because it seeks before AND after `read()`),
  `SimulatedHost` `send_command` apply mutators + convergence, multi-step
  `run` dry/apply/second-step no-op + `format_log`, unknown `**kwargs` absorption
  via `op()`, `ctx` identity-store selection (`elevated_crowdsec_bouncers`), and
  public exports. Docstring updated to state fixture vs pytest scope.
- Gates (isolated sandbox worktree — see note below):
  - `test_facts.py` + `test_operations.py` `-k crowdsec`: `164 passed`.
  - Full explicit loaders in sandbox: `5427 passed, 31 skipped, 29 failed` vs
    identical-snapshot baseline `5263 passed, 31 skipped, 29 failed` (+164 passed,
    identical 29 foreign `apt.packages` `KeyError: apt._AptProvides` failures from
    foreign uncommitted `apt.py` edit).
  - `tests/modules/crowdsec/test_crowdsec.py` + `tests/core/test_fact_call_arity.py`:
    `56 passed` (`test_crowdsec.py` alone: `32 passed`). `check_namespace.py
    crowdsec`: OK. `ruff check src/reemote/modules/crowdsec tests/modules/crowdsec`:
    clean. `zensical build --strict` in worktree: clean. Default-suite
    `pytest --collect-only -q` node diff vs identical snapshot baseline: exact
    `-17` net (`10862` -> `10845`; 41 removed pytest nodeids all in
    `test_crowdsec.py`, 24 added pytest nodeids, 0 non-crowdsec node changes).
  - Why sandbox worktree was needed: HEAD `79607f40` is stale relative to shared
    `main` WIP (HEAD lacks `src/reemote/waves` and lacks `docker/` fixture dirs
    while HEAD `manifest.json` lists 31 `docker.*` keys; main working tree
    manifest also has those 31 orphaned `docker.*` keys while foreign docker
    session has deleted `tests/fixtures/modules/docker/`, so explicit loaders
    fail `_check_manifest_matches_disk` at import in main tree). Sandbox copied
    current `src/`, `tests/`, `pyproject.toml`, `docs/`, `examples/` into a detached
    worktree, pruned ONLY the 31 orphaned `docker.*` manifest keys inside the
    sandbox manifest (no repo file touched), and compared Baseline B vs Candidate C
    differing ONLY in crowdsec files. Baseline/Candidate also shared 92 pre-existing
    `tests/waves` collection errors and 25 pre-existing `tests/waves` ruff I001s.
  - `check_namespace.py crowdsec` global totals during run: facts
    `enabled=279 alias=24 disabled=38 (pending-triage=0)`; operations
    `enabled=205 alias=2 disabled=24 (pending-triage=0)` (includes concurrent
    foreign batches).
- BUCKET-4 LIBRARY DEFECT (reported separately, NOT fixed, fixture does NOT assert
  buggy output): `CrowdSecDecisions.parse` (`src/reemote/modules/crowdsec/crowdsec.py:193-196`)
  does `alerts = data if isinstance(data, list) else _rows(data, "alerts")` and
  then `alert.get("decisions")` without filtering `alert` to a dict when `data` is
  a bare top-level JSON list. Minimal reproducer:
  `CrowdSecDecisions.parse(['[1]'])` -> `AttributeError: 'int' object has no
  attribute 'get'` (and `['[1, {"decisions": []}]']` fails the same way). Wrapped
  form `{"alerts": [1, null]}` works (returns `[]`) because `_rows` filters dicts.
  Candidate fix (separate reviewed change): filter `alerts` through a dict-only
  helper (e.g. `[a for a in alerts if isinstance(a, dict)]` or reuse `_rows` on
  a `{"alerts": data}` wrapper). Fixture instead covers non-dict items in wrapper
  `alerts` (`alerts_non_dict_items_filtered`) and non-dict items inside a dict
  alert's `decisions` list (`non_dict_decision_rows_skipped`).

### `fail2ban` native-only batch (2026-12-28, branch `main`, base `79607f40`, uncommitted)

- No upstream pyinfra fail2ban module existed in the corpus (`tests/fixtures/modules/fail2ban`
  absent, 0 manifest keys). Created 6 native `enabled` leaves, all `.yaml` (63 cases total:
  32 fact + 31 op): facts `Fail2banJails` (12), `Fail2banBannedIps` (10), `Fail2banJailStatus`
  (10); ops `ensure_ip_banned` (11), `ensure_ip_unbanned` (11), `reload_config` (9). No
  `family` or `allowed_dropped_kwargs` metadata needed (default family Ubuntu; ops absorb
  `**kwargs` but unknown kwargs must stay in pytest because harness `allowed_dropped_kwargs`
  strips keys BEFORE invoking the op). All descriptors subclass `Command` with `.shell()` —
  default `parse_commands` fallback, no `reemote-testing` changes.
- Fact stub lookup keys (`ctx.facts.get(Fail2banBannedIps, jail, sudo=ctx.sudo, su=ctx.su,
  doas=ctx.doas)`): `fact_kwargs_str` applies defaults and sorts param names, so canonical
  composite key is e.g. `fail2ban.Fail2banBannedIps doas=False, jail=sshd, su=False, sudo=False`
  (and `sudo=True` / `su=True` / `doas=True` variants under `_sudo`/`_su`/`_doas`).
- Fact elevation: `process(..., sudo=True/su=True/doas=True)` passes `sudo` into
  `command(**arg)` binding which `command(jail=None)` rejects -> `_primary_command`
  returns `None`, so declared `command` is authoritative AND seeded. Privileged wrapper
  strings come from `_build_privileged_command` with NO `sh -c` wrap for plain tokens:
  `sudo fail2ban-client ...`, `doas -n fail2ban-client ...`, and `su -c '<shlex.quote(payload)>'`
  (nested single quotes become `'"'"'`).
- Exact `reason` contracts verified: `ensure_ip_banned` yields reason `"<ip> is not banned in
  jail <jail>, will ban it"` (easy to miss trailing `, will ban it` — in-memory `_run_case`
  caught hand-derived omission) and no-op `"<ip> is already banned in jail <jail>"`;
  `ensure_ip_unbanned` `"<ip> is banned in jail <jail>, will unban it"` / `"<ip> is already
  not banned in jail <jail>"`; `reload_config` `"Reloading fail2ban configuration for all
  jails"` or `"... for jail <jail>"`. `Fail2banJails.parse` preserves duplicate jail names
  and first `Jail list:` row wins; `Fail2banJailStatus.parse` lets last `Banned IP list:`
  row win and skips non-`\d+` counter values (default 0). `reload_config` cases omit `facts`
  to prove statelessness.
- Fact harness has NO `exception:` handling (`facts.py` `_run_case` only asserts `fact`), so
  exit-127 `CommandNotFoundError` cases stay in pytest (`test_missing_command_raises_for_both_transport_tiers`).
- Pytest deduplication: `tests/modules/fail2ban/test_fail2ban.py` 44 -> 28 collected tests
  (removed 7 functions / 19 collected: transport parse, total parsers, jail-list/status
  parser edges, jail quoting, ban idempotence without exact reasons, stateless reload;
  added 3 parametrized `**kwargs` absorption tests). Kept Class C: SimulatedHost seams/deepcopy/
  elevated-vs-login stores, privileged `run_shell_privileged_result` flag routing, exit-127
  and transport error propagation, `gather_fact` fan-out, frozen/hashable descriptors,
  `run()` convergence + `send_command` + `format_log` + `dry=True`, public exports, `op()`
  meta-kwarg stripping.
- Shared-tree/HEAD foreign breakage observed: HEAD `79607f40` itself carries 31 orphaned
  `docker.*` manifest keys with `tests/fixtures/modules/docker/` missing on disk, and 50
  `tests/waves/` files fail collection on `import reemote.waves...` (module moved to
  `reemote.provision`) plus `tests/waves`/`src/reemote/provision` I001 ruff errors. Certified
  in a detached worktree at HEAD overlaid with ONLY our files + 6 manifest keys (orphaned
  docker keys removed ONLY inside worktree copy): full explicit loaders `5089 passed,
  31 skipped`, `-k fail2ban` `63 passed, 5057 deselected`. Not committed per user scope.

### `incus` native-only batch (2026-12-28, branch `main`, base `79607f40`, uncommitted)

- No upstream pyinfra incus module existed (`tests/fixtures/modules/incus` and manifest
  keys both absent). Created 8 native `enabled` leaves, all `.yaml` (145 cases total:
  64 fact + 81 op): facts `IncusInstances` (16), `IncusStoragePools` (16),
  `IncusNetworks` (16), `IncusProfiles` (16); ops `ensure_storage_pool` (20),
  `ensure_network` (16), `ensure_profile` (22), `ensure_instance` (23). Default
  `family` Ubuntu (module is family-agnostic; per-case `family: Alpine` / `RedHat`
  cases prove no family gate). No `allowed_dropped_kwargs` (ops absorb real
  `**kwargs`, which harness `named_params` rejects — kept in pytest). All 9 yielded
  descriptors subclass `Command` with `.shell()` -> default `parse_commands`
  fallback, zero `reemote-testing` changes.
- Fact stub keys: every op calls `ctx.facts.get(FactCls, project=project, sudo=ctx.sudo,
  su=ctx.su, doas=ctx.doas)`, so canonical composite keys are
  `incus.IncusInstances doas=False, project=None, su=False, sudo=False` (with
  `project=<name>` and `sudo=True`/`su=True`/`doas=True` variants under `_sudo`/`_su`/
  `_doas` cases with per-case `elevated: true`).
- Fact shells and elevation: `command(project=None)` renders `<prefix> [--project <q>] --format json`.
  `arg` containing `sudo`/`su`/`doas` fails `command(**arg)` binding -> computed
  command `None` -> declared `command` authoritative. `_IncusJsonFact.process`
  elevates via `run_shell_privileged_result(shell, sudo=..., su=..., doas=...)` (NOT
  `run_shell_privileged`), and `FixtureHost` records `sudo incus ...`, `doas -n incus ...`,
  `su -c '<shlex.quote(shell)>'` (no `sh -c` inside payload).
- Reason / validation gotchas verified in memory:
  - `ensure_profile` wraps ALL non-empty reasons as `incus profile <name> will be updated (<seg>; <seg>)`
    — even a bare profile creation (`... will be updated (profile will be created)`),
    never a standalone create sentence. Segment order is config keys -> devices added ->
    devices updated. Multiple drifted props on one device yield multiple `device set`
    commands but list that device name ONCE in `devices will be updated`. Requested
    device `type` mismatch on an existing device is ignored (`type` excluded from both
    `device set` keys and no-op drift check). On create, `type` is excluded from
    `device add` key=value pairs and remaining properties keep original order.
  - `ensure_storage_pool` `source` drift raises `OperationError` with `repr` values
    (`current value None` unquoted when pool lacks `config.source`); all drift checks
    run before first yield so even a mutable drift listed before `source` yields no
    partial commands. Source equal to current never raises.
  - `ensure_instance` positional arg order is `(instance_name, image)`. Status compare
    lowercases (`"STOPPED"` starts when `running=True`), missing/None status -> `""`.
    With `running=False` only status `"running"` triggers `stop` (e.g. `"Errored"`
    is a no-op). Config `IncusSetCommand`s always precede `IncusStateCommand`.
  - `coerce_operation_arguments` coerces inner `config` lists to `tuple` per
    `tuple[tuple[str, str], ...]` annotation, so `_config_pairs` ValueError messages
    print `entry!r` as tuples (`invalid config entry ('k', 'v', 'extra'): expected (key, value)`),
    not lists. Validation runs inside `_collect()` before any `ctx.facts.get` — seed
    `facts: {}` to prove it. `shlex.quote("path=/srv/root")` stays UNQUOTED (`=` and `/`
    are safe chars); only that hand-written quote was corrected out of 145 cases.
  - YAML literal block (`output: |`) via custom representer preserves `U+2028`/`U+2029`
    exactly when dumped with `allow_unicode=True` — round-trip asserted per file.
- Pytest deduplication: `tests/modules/incus/test_incus.py` 38 -> 25 collected tests
  (20 -> 15 functions): removed 6 functions / 18 collected outright (parser totality,
  real transport + project quote, unicode line separators, source-drift reject,
  stopped init no-start, collection shape validation); narrowed 6 mixed op tests to
  `send_command` SimulatedHost mutator checks (dropping fixture-covered exact command
  lists); added 1 parametrized `**kwargs` absorption test (4 collected) and parametrized
  the stopped end-to-end over `vm` False/True (+1 collected, also pins VM type mutator).
  Kept Class C: SimulatedHost seams/deepcopy + elevated-store separation, privileged
  `run_shell_privileged_result` flag forwarding, exit-127 `CommandNotFoundError` (fact
  harness has no `exception:`), descriptor `.shell()`/`hash`/`command_shell` contract,
  `send_command` mutators across all 4 `IncusSetCommand` resources and start/stop,
  elevated-op state isolation, `run`/`run_prepare`/`run_apply`/`dry=True`/`format_log`/
  `format_plan` convergence, public exports.
- Isolated verification (detached worktree at HEAD `79607f40`, overlaid with ONLY owned
  files + 8 incus manifest keys; 31 orphaned `docker.*` keys dropped only in worktree
  copy): `-k incus` `145 passed, 5057 deselected`; full explicit fixture loaders
  `5171 passed, 31 skipped`; pruned `test_incus.py` `25 passed`; fact arity `24 passed`.
  Not committed per user scope.


### `fluent_bit` native-only batch (2026-12-28, branch `main`, base `79607f40`, uncommitted)

- Reemote-native module (`reemote.modules.fluent_bit`) with NO upstream pyinfra module: zero
  pre-existing manifest entries. Added all 4 public facts and all 4 public operations as
  native `enabled` leaves (`tests/fixtures/modules/<module>/<attr>/`, `.yaml` only, 118 cases):
  - Facts (31 cases): `FluentBitBufferStats` (10), `FluentBitConfigCheck` (6),
    `FluentBitPlugins` (6), `FluentBitVersion` (9). `__all__` also exports TypedDicts, a
    dataclass, and constants — not facts/ops (covered by `test_public_exports` in pytest).
  - Operations (87 cases): `configure` (14), `install` (28), `pipeline_include` (9),
    `service` (36). Inserted alphabetically inside module-block ordering of `manifest.json`
    (after `flatpak.*` / `flatpak.latest`); pure additions to `manifest.json` (0 removed lines).
- All command descriptors normalize via default `parse_commands` (no `reemote-testing` change):
  `FluentBitPackageCommand` and the `files.py` install descriptors subclass `Command` (`.shell()`),
  `RcServiceCommand` / `RcUpdateCommand` / `SystemctlCommand` likewise; `files.install` yields
  `InstallSpoolCommand` (a `TransferCommand` normalizing to
  `{"command_type": "InstallSpoolCommand", "content": ..., "dest": "/tmp/reemote-install-<sha1(dest)[:16]>/content"}`
  even under `elevated: true`), optional `InstallValidateCommand` and `InstallCommand`
  (`InstallCommand.shell()` emits `chmod 644 ...` for mode `"0644"`, i.e. leading zero stripped).
  Per-case `elevated: true` + `_sudo`/`_su`/`_doas` kwargs used on 12 cases to check privileged shell wrapping.
- Canonical `fact_kwargs_str` composite keys seeded in op cases (zero-arg facts use bare keys):
  `server.LinuxDistribution`, `server.InitSystem`, `apt.AptPackages`, `dnf.DnfPackages`,
  `apk.ApkInstalledPackages` (bare keys); arg'd facts:
  `files.FileContents path=<dest>`, `files.FileExists path=<dest>` (for `pipeline_include`),
  `systemd.SystemdServiceState machine=None, service=<unit>, user_mode=False, user_name=None`,
  `systemd.SystemdServiceEnabled global_scope=False, machine=None, service=<unit>, user_mode=False, user_name=None`
  (only read when `enabled is not None`), `openrc.OpenrcServices runlevel=default`,
  `openrc.OpenrcEnabled runlevel=default`. Leaving downstream facts unseeded proves lazy-read
  no-op branches (`FixtureFactCache` raises `KeyError` on unexpected reads).
- Harness/fact gotchas verified:
  - `run_shell` facts (`FluentBitVersion`, `FluentBitPlugins`, `FluentBitBufferStats`) raise
    `CommandNotFoundError` when seeded `exit_status: 127`, so 127 cases belong only to
    `FluentBitConfigCheck` (uses `run_shell_result`, parses exit 127 into `valid: False`).
  - `FluentBitBufferStats.command(host, port)` signature differs from `process(address, port)`:
    `arg: {address: ..., port: ...}` fails `command(**arg)` binding (`TypeError` -> `_primary_command`
    returns `None`), so declared `command` string is authoritative; also harness has no fact
    `exception:` support and `_primary_command` calls `command()` unguarded, so invalid-port
    `ValueError` (`port=0`, `65536`, `True`, `"2020"`) stays in pytest.
  - `FluentBitVersion` / `FluentBitConfigCheck` / `FluentBitPlugins` have no `command` attribute:
    set fixture `command` explicitly so `shell_results` seeds cleanly without warnings.
- Exact `reason` contracts asserted on all op cases (no-op `reason` asserted explicitly):
  - `install`: `"fluent-bit latest is not installed, will install"`,
    `"fluent-bit <v> is not installed, will install"`,
    `"fluent-bit <comma-joined ALL current versions> is already installed"` (joins all current
    versions, not only the matching pin — `_run_case` caught the hand-derived assumption),
    `"fluent-bit <current> is installed, will remove"`, `"fluent-bit is already absent"`;
    unsupported distro family raises `ValueError` before reading package facts.
    Dnf version pin renders `fluent-bit=<version>` (`f"fluent-bit={self.version}"`) — asserted
    as current library output, library code left untouched.
  - `service`: `running=True` + `restarted=True` on active unit yields restart; `running=False`
    suppresses restart; openrc `crashed` start uses `RcServiceCommand` action `restart` while
    reason says `"<service> is not started, will start"`, and combined stop+disable with
    `restart_on_change=False` orders `[stop, disable]`; unsupported init raises `ValueError`.
  - `configure`: writes main config (`validate=True` default) then `parsers.conf` and
    `plugins.conf` siblings (`validate=False` always), joining reasons with `"; "`, and appends
    service restart reason only when config changed and `restart_on_change=True`.
  - Body-time `ValueError`s raised inside `_collect` (`files.install` mode validation
    `Invalid file mode: '0648' expected octal digits (eg '0644' or '600')`, unsupported distro
    family `unsupported distribution for fluent_bit.install: <name>` incl. `None`, unsupported
    init `unsupported init system for fluent_bit.service: sysvinit`) ARE caught by fixture
    `exception: {name, message}` (5 cases verified via `_run_case`). Unknown `future_flag=True`
    `**kwargs` absorption kept in pytest (harness rejects non-formal kwargs unless
    `allowed_dropped_kwargs`).
- Pytest deduplication (`tests/modules/fluent_bit/test_fluent_bit.py`): 51 -> 25 collected
  (removed 39 old nodeids, added 13 narrowed/new nodeids, net -26). Kept Class C: SimulatedHost
  seams/copy semantics, `gather_fact` fan-out, `send_command` state mutators, invalid-port
  `command()` ValueErrors, real `/bin/sh` validator shell execution under fake sudo + quoted
  paths, `run_prepare`/`run_apply` invalid-config destination protection, `run` end-to-end
  convergence, unknown `**kwargs` absorption, `__all__` exports. Updated module docstring to
  state fixture vs pytest scope; removed unused constants/imports.
- Verification in isolated `.cache/fb-sandbox` copy (shared HEAD `79607f40` itself has 31 orphaned
  `docker.*` manifest keys with `tests/fixtures/modules/docker/` deleted on disk, plus 90
  pre-existing `tests/waves` collection errors from `reemote.waves`/`scripts` moves; sandbox pruned
  ONLY the 31 orphan `docker.*` keys in its manifest copy, copied `scripts/`):
  - `-k fluent_bit` explicit loaders: `118 passed, 5550 deselected`; `check_namespace.py fluent_bit`
    OK (8 enabled, 0 pending-triage); `tests/core/test_fact_call_arity.py` `24 passed`.
  - Full explicit loaders: `5583 passed, 31 skipped, 54 failed` — all 54 (`apk.packages` /
    `apt.packages`) re-ran identically WITHOUT `fluent_bit` present (foreign WIP).
  - Default pytest (`--ignore=tests/waves`) candidate vs HEAD `test_fluent_bit.py` baseline:
    `9904 passed, 2 failed, 15 errors` vs `9930 passed, 2 failed, 15 errors` — exact `-26` passed
    delta, `new_failures=[]`, `new_errors=[]`; `--collect-only` node diff also exactly `-26`
    with 0 non-`test_fluent_bit.py` node changes.
  - `zensical build --strict` inside sandbox (with `scripts/` copied): clean `rc=0`.
  - Ruff on owned paths clean; repo-wide `ruff check .` has pre-existing foreign I001 errors
    (e.g. `src/reemote/provision/__init__.py` and `tests/waves/*` importing `scripts`).
  - Note: running `ruff` inside a sandbox under `.cache/` reports `No Python files found` unless
    `--no-respect-gitignore` is passed (parent `.gitignore` ignores `.cache`). Also `scripts/`
    must be copied into sandboxes for `tests/waves` imports and the `zensical.toml`
    `scripts/hide_data_fields.py` markdown extension. Left uncommitted per user scope / policy.

### `firewalld` native-only batch (2026-12-28, branch `main`, base `79607f40`, uncommitted)

- No upstream pyinfra firewalld module: created all 27 native `enabled` leaves in
  `tests/fixtures/modules/firewalld/`, all `.yaml` (242 cases total: 52 fact + 190 op).
  6 public facts + 3 private probes: `FirewalldStatus` (7), `FirewalldDefaultZone` (3),
  `FirewalldZones` (9), `FirewalldServices` (4), `FirewalldIpSets` (5), `FirewalldPolicies` (9),
  `_FirewalldLockdown` (5), `_FirewalldPanicMode` (4), `_FirewalldServiceDefinition` (6).
  Private probes are NOT exported by package `__init__.py`, so their manifest entries use
  `"status": "enabled"` WITH `"target": "firewalld.firewalld._FirewalldLockdown"` (same for
  `_FirewalldPanicMode` and `_FirewalldServiceDefinition`) — `make_fact_tests` resolves
  `module_name, fact_name` from `target_name`, so submodule targets work without `alias`.
  18 ops: `zone` (14), `zone_service` (11), `port` (20), `interface` (11), `source` (12),
  `rich_rule` (13), `protocol` (11), `icmp_block` (11), `icmp_block_inversion` (9),
  `forward_port` (18), `forward` (9), `masquerade` (9), `service` (7), `ipset` (14),
  `default_zone` (5), `lockdown` (5), `panic` (5), `reload` (6). All descriptors have `.shell()`.
- Fact `command` field and two-tier elevation (`FixtureHost` has `privilege={"method": "sudo"}`):
  fixture seeds BOTH `command` and `shell_results`. `FirewalldDefaultZone.COMMAND`,
  `FirewalldZones.command(permanent)` are already `cmd || sudo -n cmd`; others use
  `_root_read_shell(cls.COMMAND)` (`f"{cmd} || sudo -n {cmd}"`) — including `FirewalldIpSets.command(p)`
  and `FirewalldPolicies.command(p)` and `_FirewalldServiceDefinition.command(service)` which
  are raw shells. When the unprivileged probe returns exit_status 1 (denied), the fact re-reads
  via `host.run_shell_privileged_auto(raw)` which emits `sudo <raw>` (`<raw>` is the UNWRAPPED
  command, not the `|| sudo -n` form). Compute exact expected strings by running a `FixtureHost`
  through `run_shell_privileged_auto` catching `UnseededShellError` — never hand-guess quoting.
  Seeding ONLY the elevated shell for a denied probe also strictly proves it ran (unseeded
  unprivileged path raises `UnseededShellError`). Note: permanent `FirewalldZones` output has no
  `(active)` marker, so parsed `active` is `False` on `permanent=True`.
- Canonical `fact_kwargs_str` keys (`process` defaults applied, sorted `k=v`):
  zero-arg facts use bare `firewalld.<Class>`; `FirewalldZones`/`FirewalldIpSets` use
  `"firewalld.FirewalldZones permanent=True"` / `"permanent=False"` (same for `FirewalldIpSets`);
  `service` op reads ONLY `_FirewalldServiceDefinition(service)` positionally ->
  `"firewalld._FirewalldServiceDefinition service=my-app"` (it never reads `FirewalldServices`).
  Leaving a scope unseeded in `facts` raises `KeyError` if read — used to prove `zone` reads ONLY
  `permanent=True` even when `permanent=False`, and membership/flag ops read ONLY runtime
  (`permanent=False`) when `permanent=False` (both scopes when `permanent=True`).
- Op scope/behavior recipes verified: `interface` renders `--change-interface=` on `present=True`
  vs `--remove-interface=` on `present=False`. `service` is additive-only on definition entries
  (adds missing `ports`/`source-ports`/`protocols`/`modules` in sorted order, never removes single
  entries; `present=False` with empty `entries` + options deletes whole definition; always writes
  `--permanent`). `ipset` always reads BOTH `FirewalldIpSets` scopes first; type mismatch on
  existing ipset raises `ValueError`; entry removal intersects requested with listed. `reload`
  is stateless (always changed; validates `mode` before yield -> `ValueError` caught by
  `exception:`). `Tuple` params (`ports`, `entries`, etc.) accept YAML lists via harness coercion.
- Pytest deduplication: `tests/modules/firewalld/test_firewalld.py` 136 -> 46 collected tests
  (net -90). Kept Class C: SimulatedHost seams/copy semantics, `send_command` seam mutators,
  `gather_fact` fan-out, command/seam descriptor constants, `**kwargs` absorption (`zone`),
  privilege seam (`sudo -n true` availability probe 3-shell sequence), `CommandNotFoundError` /
  `PrivilegeError` propagation, offline `firewall_reads_denied` seams, driver
  `run`/`run_prepare`/`run_apply`/dry-run/lockstep/determinism convergence, and added
  `PrivilegeUnavailableError` fallback tests for all 9 facts (`_NoEscalationHost` overriding
  `run_shell_privileged_auto`) plus 3 descriptor `.shell()` forms ops never yield
  (`permanent=False` target/text, service module removal).
- Certification (detached worktree `.cache/wt-firewalld-gate` at `79607f40` + ONLY firewalld
  overlay; removed via `git worktree remove --force`, never `prune`): HEAD itself carries 31
  orphaned `docker.*` manifest keys with no `tests/fixtures/modules/docker/` on disk (plus
  pre-existing `ruff check .` I001 errors in `src/reemote/provision` + `tests/waves` and
  `tests/waves` collection `ImportError: reemote.waves`) — dropped orphaned docker keys ONLY
  inside the worktree manifest copy. Results: `-k firewalld` `242 passed`; full explicit loaders
  `5268 passed, 31 skipped`; arity + module pytest `70 passed` (46 module tests);
  `check_namespace.py firewalld` OK; `pytest --ignore=tests/waves` `9899 passed`;
  `zensical build --strict` clean; `ruff check` clean on firewalld paths. Not committed per user scope.

### `logrotate` native-only batch (2026-12-28, branch `main`, base `79607f40`, uncommitted)

- No upstream pyinfra logrotate module existed (`tests/fixtures/modules/logrotate` and
  manifest keys both absent). Created 10 native `enabled` leaves, all `.yaml` (114 cases:
  40 fact + 74 op): public facts `LogrotateConfig` (12), `LogrotateStatus` (7),
  `LogrotateVersion` (7); private probe facts `_RuleFile` (5), `_TimerEnabled` (5),
  `_TimerState` (4) with `"status": "enabled"` + `"target": "logrotate.logrotate.<Private>"`
  (NOT `alias`, same pattern as firewalld private leaves; `fact_name_for` still gives
  `logrotate._RuleFile`); ops `rule` (40), `rotate` (10), `service` (16), `validate` (8).
  Default family Ubuntu; added one `family: Alpine` fact case and one `family: RedHat` op
  case proving no family gate. No `allowed_dropped_kwargs` (all 4 ops absorb real `**kwargs`,
  harness rejects unknown kwargs -> `**kwargs` absorption kept in pytest). No
  `reemote-testing` changes: `LogrotateUploadCommand` (`TransferCommand` dataclass with
  `content`/`dest`) uses default transfer normalizer; all other 5 descriptors subclass
  `Command` with `.shell()`.
- Fact stubs in op cases: `rule` calls `ctx.facts.get(_RuleFile, config_file)` -> composite
  key `logrotate._RuleFile path=/etc/logrotate.d/myapp` (quote YAML key when path has
  spaces). `service` calls zero-arg `_TimerState` / `_TimerEnabled` -> bare keys
  `logrotate._TimerState` (str or `null`) and `logrotate._TimerEnabled` (bool). Public facts
  take NO `sudo`/`su`/`doas` args (`process(host)` only), so `command` equals `COMMAND`
  (`_RuleFile.command(path)` for `_RuleFile`, where both `arg: {path: ...}` and `arg: [path]`
  bind cleanly against callable `command`).
- Fact/serialization gotchas verified via `_run_case`:
  - `LogrotateVersion` regex `\blogrotate(?:\s+version)?\s+([^\s]+)` matches ANY word after
    `logrotate` (`"Package logrotate build"` -> `"build"`); a non-matching banner before the
    real version line must not pair `logrotate` with a non-version word.
  - `LogrotateConfig` `output` must be ONE string containing `\0` (YAML double-quoted
    `"...\0..."` escapes round-trip via PyYAML; literal NUL bytes in YAML files are invalid).
    Do NOT use a list for NUL records (`_output_stdout` joins lists with `\n`, corrupting
    framing). `_parse_config_text` appends `line.strip()` inside scripts (so blank script
    lines become `""` in joined text), treats `}` inside an open script as script text, and
    drops stanzas with no closing `}` before EOF. Escaped `\#` in header paths unquotes to
    literal `#`; `create 'unclosed` and bare `create` land in `directives` with `create: null`.
  - `_RuleFile` marker is `#reemote-logrotate-file\n`: block scalar `output: |` with only the
    marker line yields `""` (existing empty file), NOT `null` (missing). `rule(present=False)`
    removes `current == ""` and no-ops only on `null`.
  - `shlex.quote` leaves plain `/var/log/app.log` UNQUOTED in rendered stanza headers but
    single-quotes globs like `'/var/log/myapp/*.log'` and space paths. Inline `echo endscript`
    inside a script is allowed (only whole `endscript` lines rejected by `^\s*endscript\s*$`).
- Op contracts verified: `rule` signature `rule(ctx, paths, ...)` has NO default for `paths`,
  so every `present=False` case must still pass `paths: []` (and `config_file` is validated
  even when `present=False`, while all other `present`-only checks are skipped). All
  `rule`/`validate`/`rotate` ValueErrors and `service` `TypeError` (`running and enabled must
  be booleans`) fire inside the generator body BEFORE fact reads -> fixture `exception:`
  catches them with `facts: {}` (omit `commands` on `exception` cases). `rule` compares raw
  text (`current == content`) so formatting-only drift reinstalls. `rule(present=True,
  validate=True)` yields upload dict + `sh -c 'cp <spool> <spool>.check && chmod 600 ... &&
  logrotate -d <spool>.check; rc=$?; rm -f ...; exit $rc'` + install `sh -c` shell; under
  `elevated: true` + `_sudo`/`_su`/`_doas` the upload dict stays unwrapped while validate and
  install get `sudo`/`su -c`/`doas -n` wraps. `service` always joins TWO reason segments with
  `"; "` (running first, boot second); `running=False` with `state != "active"` uses segment
  `"logrotate.timer running state already matches"`. `_TimerEnabled` is true ONLY for exact
  `"enabled"` (`static` -> `false`).
- Pytest deduplication: `tests/modules/logrotate/test_logrotate.py` 19 functions / 32
  collected tests -> 10 functions / 13 collected tests (net -19). Removed 12 superseded
  functions (25 collected tests); narrowed 4 mixed functions in place (3 transport+seam fact
  tests to SimulatedHost seams/copy semantics, descriptor shell/elevation test to frozen/hash/
  `__str__`); added 3 functions (6 collected tests) for `send_command` simulated store
  mutators across rule install/remove + timer start/enable/stop/disable, `**kwargs`
  absorption (4 ops), and `op()` meta-kwarg stripping. Kept upload `.transfer()` private
  0700-ownership/symlink guard shell + upload bytes test, `run()` dry/apply/repeat
  convergence with `format_plan`/`format_log`, exports + `gather_fact`.
- Certification in detached worktree `.cache/wt-logrotate-gate` at `79607f40` + ONLY
  logrotate files/manifest keys (`PYTHONPATH=<wt>/src` with `reemote.__file__` proof;
  orphaned 31 `docker.*` manifest keys pruned ONLY in worktree manifest copy): `-k logrotate`
  explicit loaders `114 passed`; full explicit loaders `5140 passed, 31 skipped` (baseline
  `5026 passed, 31 skipped`); arity + pruned module pytest + loaders together `5177 passed`;
  `check_namespace.py logrotate` OK. Default pytest `--continue-on-collection-errors`:
  baseline `10831 passed, 55 failed, 50 errors` vs candidate `10812 passed, 55 failed, 50
  errors` — exact `-19` passed delta and identical 105 failure/error node IDs (all pre-existing
  at HEAD, 0 new). `zensical build --strict` clean; ruff clean on owned test file (repo-wide
  `ruff check .` has 30 pre-existing I001 errors at HEAD in `src/reemote/provision` and
  `tests/waves`, zero logrotate hits). Shared checkout explicit loaders blocked by foreign
  31 orphaned `docker.*` keys and `test_fact_call_arity.py` by foreign mid-edit unparseable
  `tests/modules/netplan/test_netplan.py`. Left uncommitted per user scope; worktree removed.


### `netplan` native-only batch (2026-12-28, branch `main`, base `79607f40`, uncommitted)

- Reemote-native module (`reemote.modules.netplan`) with NO upstream pyinfra module and
  zero pre-existing manifest keys. Added all 4 public facts and all 3 public operations
  as native `enabled` leaves under `tests/fixtures/modules/netplan/<attr>/` (`.yaml` only,
  101 cases total): `NetplanConfig` (16), `NetplanRenderer` (10), `NetplanFiles` (8),
  `NetplanFile` (11); ops `config` (35), `absent` (9), `apply` (12). The 5 command
  descriptors are not fact/operation targets — exercised via op `commands` plus
  structural descriptor pytests (`__str__`/`not hasattr(shell)` for the transfer,
  frozen/hashable dataclass contract). All manifest entries carry `family: "Ubuntu"`
  (code itself is family-agnostic; examples are Ubuntu-only) and concise `note`; keys
  inserted as a module block between `mysql.*` and `npm.*`, pure additions to
  `manifest.json` (every pre-existing entry value unchanged; concurrent sessions
  appended their own blocks concurrently). No `allowed_dropped_kwargs` (ops accept real
  `**kwargs`, which `named_params` still rejects unless dropped pre-call — unknown
  `**kwargs` absorption tested in pytest instead).
- Canonical fact stub key: ops read `ctx.facts.get(NetplanFile, path)` positionally ->
  composite key `netplan.NetplanFile path=/etc/netplan/...` with value = file text,
  `""` (empty existing file), or `null` (absent/unobservable). `apply` is stateless:
  seed `facts: {}` on every case to prove it reads no fact. `config` validation errors
  (content `TypeError`, mode/suffix `ValueError`) also use `facts: {}` to prove they fire
  before any fact read. `config` fact lookup for `""` vs `None` matters: `current == content`
  makes `content: ""` a no-op against an existing empty file and an install over `None`.
- Command descriptor normalization (no `reemote-testing` change):
  `NetplanFileUploadCommand` is a `TransferCommand` dataclass -> normalizes even under
  `elevated: true` to `{"command_type": "NetplanFileUploadCommand", "content": ...,
  "dest": "/tmp/reemote-netplan-<sha1(dest)[:16]>/config.yaml"}` (transfers never elevate).
  `NetplanFileInstallCommand`, `NetplanGenerateCommand`, `NetplanFileRemoveCommand` and
  `NetplanApplyCommand` subclass `Command` with `.shell()` -> unelevated `.shell()` string
  (`install` is `sh -c '<mkdir && cp && [chown|chgrp] && chmod && rm -rf spool_dir>'` with
  inner single-quote escaping), and with per-case `elevated: true` + `_sudo`/`_su`/`_doas`
  become `sudo sh -c '...'`, `su -c 'sh -c '"'"'...'"'"''`, `doas -n sh -c '...'`, etc.
  `install` mode is `int(mode)` (`"0640"` -> `chmod 640`, `"600"` -> `chmod 600`, `"0000"`
  -> `chmod 0` because `not mode` is False for non-empty string). `chown user:group` /
  `chown user` / `chgrp group` runs BEFORE `chmod`. Spool path sha1 computed independently
  with `hashlib.sha1` in the generator script, never imported from `_spool_path`.
- Fact harness / two-tier specifics (`FixtureHost` `privilege={"method": "sudo"}`):
  - `NetplanConfig.command(key)` returns `netplan get [<q key>] || sudo -n netplan get ...`,
    matching `_root_read`'s probe shell exactly; harness seeds that primary shell from
    `output`/`exit_status`/`stderr`. On denial markers or filtered sudo-missing lines it
    re-reads via `run_shell_privileged_auto` -> shell `sudo netplan get [<q key>]` (seed in
    `shell_results`; leave unseeded when probing branches that must NOT fall back).
    `NetplanRenderer` runs the same keyed probe (`COMMAND` string) and `sudo netplan get
    network.renderer` on denial.
  - `NetplanFile` runs `sh -c '<test -e ... && { printf MARKER; cat ... || printf UNREADABLE; }>'`
    via `host.run_shell` (NOT `run_shell_result`). `output` MUST be a YAML literal block
    string with trailing newline (`output: |`) — a list joins without trailing newline and
    marker-only `["#reemote-netplan-file"]` fails `startswith(MARKER + "\n")` and misreads
    an empty existing file as `None`. Elevated fallback shell is `sudo ` + that exact
    `sh -c ...` string. Only exact `stdout == MARKER + "\n" + UNREADABLE + "\n"` triggers
    fallback; extra lines after `UNREADABLE` are content. Still-unreadable elevated output
    maps back to `None`. `NetplanFile.process` preserves content trailing newline verbatim
    (`fact: |`), whereas `NetplanConfig` `_netplan_text` `.strip()`s so `fact` uses `|-`/scalar.
  - `NetplanFiles` real shell path returns `parse(stdout.splitlines())` which strips blanks
    and preserves given order (sorting is done by `| sort` in shell, Python `parse` does
    NOT sort — Python-side sort is only in the `remote_files` seam). Missing dir `exit_status: 1`
    is tolerated by `run_shell` and yields `[]`.
  - Fact harness has NO `exception:` support -> exit-127 `CommandNotFoundError` cases for
    all 4 facts live in one parametrized pytest (note `NetplanFiles`/`NetplanFile` go through
    `Host.run_shell` -> `host._run_shell`, so a fake host overriding only `run_shell_result`
    must also override `_run_shell` to intercept them).
  - YAML `mode` MUST be quoted (`mode: "0640"`): unquoted `0640` parses via YAML octal to int
    384, which then fails `for char in mode` with `TypeError` instead of mode `ValueError`.
- Bucket-4 minor observations recorded for follow-up (library NOT edited; NOT pinned as
  fixture expectations):
  1. `_root_read` computes `target = "\n".join(combined.splitlines())` from `combined =
     f"{stdout}\n{stderr}"` (which normally ends in `\n`), so `target != combined` is true
     whenever stderr ends with a newline -> ANY non-zero probe exit with trailing-newline
     stderr returns `_DENIED` and re-reads privileged sudo instead of parsing partial stdout
     (with trailing-newline-less stderr and no denial markers it parses stdout directly).
     Minimal reproducer: `ProbeHost(exit_status=2, stdout="network:\n  version: 2\n",
     stderr="warning: partial read\n")` calls `run_shell_privileged_auto("netplan get")`.
  2. `NetplanRenderer.process` calls `cls.parse([text])` (whole joined `_netplan_text` string
     as ONE element) instead of `cls.parse(text.splitlines())`: multi-line real transport
     stdout `"networkd\nextra"` returns `"networkd\nextra"` and `"# comment\nnetworkd"`
     returns `None`, whereas pure `NetplanRenderer.parse(["networkd", "extra"])` returns
     `"networkd"`. Single-line renderer output is unaffected; pure `parse` multi-line edge
     contract kept in `test_netplan_renderer_parse_reduces_every_scalar_shape`.
- Exact op `reason` strings asserted: `config` `"netplan config already up to date (<path>)"`,
  `"netplan config <path> is absent, will install"`, `"netplan config <path> differs, will
  install"`, each changed form `+ ", will validate with netplan generate"` iff `validate=True`
  (metadata-only mode/user/group differences do NOT reopen idempotence on unchanged content).
  `absent` `"netplan config <path> present, will remove"` / `"netplan config already absent
  (<path>)"` (`absent` has no `.yaml` suffix gate and removes `.txt` files too). `apply`
  `"netplan apply"` (`timeout` ignored when `use_try=False`) / `"netplan try (rollback after
  <n>s)"`; `timeout <= 0` raises `ValueError("netplan try timeout must be a positive integer,
  got <n>")` even when `use_try=False`. `config` error messages include
  `type(content).__name__` (`not dict` / `not list`), `repr(mode)` and `repr(path)` verbatim
  (`coerce_operation_arguments` does NOT coerce `str` params from dict/list/int).
- Pytest deduplication (`tests/modules/netplan/test_netplan.py`): 61 -> 40 collected tests
  (61 -> 34 functions: removed 30 original test functions + unused `drain` helper, kept 31
  functions, added 3 parametrized functions collecting 9 tests; net -21). Pruned by AST
  line spans on HEAD source with span-deletion (preserves original spacing), replacing
  module docstring with fixture-vs-pytest scope statement, `ruff check --fix` for unused
  imports and removing the orphaned `# --- apply ---` banner. Kept Class C: pure private
  helpers (`_netplan_text`, `_dedent`, `_yaml_node`) and `NetplanRenderer.parse` list-input
  edges, `SimulatedHost` seams (`netplan_config`, `remote_files` sharing, `login_can_read` +
  0600 `file_stats` elevated read/convergence/removal), exit-127 `CommandNotFoundError` (4),
  `PrivilegeUnavailableError` -> None (3 across both tests), upload non-shell descriptor
  contract + frozen/hashable descriptors, `op()` `UnhashableArgumentError`, unknown
  `**kwargs` absorption across all 3 ops (3), `gather_fact` fan-out, `send_command` state
  mutators + unknown-descriptor `TypeError`, `run`/`run_prepare`/`run_apply`/`dry=True`
  lockstep/format_plan/format_log/determinism tests, public exports.
- Verification (shared `main` checkout carries concurrent WIP and HEAD itself has 31 orphaned
  `docker.*` manifest keys with no `tests/fixtures/modules/docker/` on disk, breaking loader
  import in shared tree — left untouched). Verified in detached worktrees at HEAD `79607f40`
  overlaid with ONLY netplan files + netplan manifest keys (orphaned `docker.*` keys removed
  ONLY inside worktree manifest copies): in-memory `_run_case` all 101 passed before YAML
  write (each YAML file `yaml.safe_load` round-trip asserted); real pytest `-k netplan` `101
  passed`; full explicit loaders `5127 passed, 31 skipped`; pruned `test_netplan.py` +
  `tests/core/test_fact_call_arity.py` `64 passed` (40 + 24); default `pytest -q
  --ignore=tests/waves` `9989 passed` baseline vs `9968 passed` candidate (exact `-21`,
  `new_failures=[]`, `new_errors=[]`); `ruff check` on owned paths clean and repo-wide
  `ruff check --no-respect-gitignore` identical to baseline (same 32 pre-existing foreign
  findings); `check_namespace.py netplan` OK (0 git-ignored case files); `zensical build
  --strict` clean `rc=0`. Worktrees removed with `git worktree remove --force` (never prune).
  Left uncommitted per user scope (shared `main` tree full of concurrent staged/unstaged WIP).

### `nftables` native-only batch (2026-12-28, branch `main`, base `79607f40`, uncommitted)

- Reemote-native module (`reemote.modules.nftables`) with NO upstream pyinfra module and
  zero pre-existing manifest keys. Added all 5 public facts and all 6 public operations
  as native `enabled` leaves under `tests/fixtures/modules/nftables/<attr>/` (`.yaml` only,
  149 cases total: 28 fact + 121 op): `NftablesRuleset` (7), `NftablesTables` (5),
  `NftablesChains` (6), `NftablesSets` (4), `NftablesRules` (6); ops `table` (9),
  `chain` (22), `set` (8), `set_elements` (9), `rule` (59), `ruleset` (14). All 6 command descriptors (`NftablesTableCommand`,
  `NftablesChainCommand`, `NftablesSetCommand`, `NftablesElementsCommand`,
  `NftablesRuleCommand`, `NftablesRulesetCommand`) subclass `Command` with `.shell()` ->
  generic normalizer returns `cmd.shell()` with NO `reemote-testing` change. Leaves have
  `status: "enabled"` and concise `note` only (no `family` override needed: code is
  family-agnostic, defaults `inet`); appended at end of `facts`/`operations` dicts
  preserving every foreign key/value untouched.
- Tuple-key dict-fact harness limitation (KEY lesson for YAML `facts` stubs): ops
  `table`, `chain`, `set`, `set_elements` look up `NftablesTables`/`NftablesChains`/
  `NftablesSets` results by TUPLE keys (`(family, name)` / `(family, table, name)`).
  `yaml.safe_load` rejects list keys (`ConstructorError: found unhashable key`) and
  `reemote_testing` `parse_value` never converts string dict keys back to tuples. So in
  pure YAML those 4 ops can ONLY stub `{}` (absent): create branches, `present=False`
  already-absent no-ops (`"<kind> <name> already absent"`), missing-set `set_elements`
  batch-add/sort/exclusive/empty cases, pre-fact `ValueError` `exception:` cases (omit
  `facts` entirely — `FixtureFactCache` raises `KeyError` on any unseeded read, proving
  validation fires before fact read), and `_sudo`/`_doas`/`_su` elevation. Positive
  tuple-key branches (existing-table no-op/remove, existing-chain policy/replace/priority
  diff/missing-current-priority, existing-set type replace and membership add/delete/
  canonical element matching) MUST stay in pytest on `SimulatedHost` (`send_command`
  seam mutators) — do not try to stub tuple keys from YAML. `rule` (`NftablesRules` list
  of dicts) and `ruleset` (stateless) are 100% YAML-expressible.
- Canonical `fact_kwargs_str` keys (`process` bound with defaults, sorted `k=v`):
  - `nftables.NftablesTables family=inet` (op passes `family` kwarg)
  - `nftables.NftablesChains family=inet, table=filter`
  - `nftables.NftablesSets family=inet, table=filter`
  - `nftables.NftablesRules chain=input, family=inet, table=filter` (alphabetical!)
- Fact two-tier read & `FixtureHost` (`privilege={"method": "sudo"}`, no fact seams):
  all 5 facts use `COMMAND = "nft -j list ruleset || sudo -n nft -j list ruleset"` (always
  declare `command` in YAML so primary command == computed command). Denial probe:
  `output` omitted, `exit_status: 1`, `stderr: "sudo: a password is required"`, and
  `shell_results` seeds `"sudo nft -j list ruleset"` (inner raw command, NOT the `||`
  form) -> `ran_shells == [COMMAND, "sudo nft -j list ruleset"]`. Fact harness has NO
  `exception:` -> `ValueError`/`TypeError` JSON parse failures and
  `CommandNotFoundError`/`PrivilegeError` propagation stay in pytest.
- Element & rule normalization gotchas verified in fixtures: set `elem` entries render
  canonical strings (`prefix` -> `a.b.c.d/len`, `{val, timeout, comment}` -> `<val>
  timeout <sec>s comment "..."` with bool via `json.dumps` -> `true`); set_elements
  compares by normalized key (`1m` == `60s`) but keeps the REQUESTED spelling in emitted
  `add element` batches sorted by normalized key. Ruleset flush inline prepends
  `"flush ruleset\n"` inside ONE `printf ... | nft [-c] -f -` `sh -c` transaction;
  `src`+`flush` uses `{ printf '%s\n' 'flush ruleset'; cat <qsrc>; } | nft ...` while
  `src` without flush uses plain `nft [-c] -f <qsrc>` (not `sh -c`). Rule `present=False`
  with multiple matching handles yields bare `nft delete rule ... handle <h>` commands
  (NOT a transaction `sh -c`). Live `nft 1.0.9` expr shapes (19 from `LIVE_RULE_SHAPES`
  plus 12 extra counter/limit/log/not/rt/`!=`/jump/comment variants) all converge to
  `commands: []` with `reason: "rule already present"` in YAML.
- Pytest deduplication (`tests/modules/nftables/test_nftables.py`): 33 -> 22 test functions,
  64 -> 40 collected tests (net -24 collected). Removed 15 original functions (incl.
  19-param `test_live_json_shape_converges`, 6-param `test_a_different_live_shape_still_changes`,
  4-param `test_mutable_and_limit_rules_are_idempotent`, 3-param `test_ruleset_empty_output_is_real_empty_state`,
  `test_descriptor_quotes_names_and_elevates` etc.) and renamed/narrowed the seam test to
  `test_seam_returns_deepcopy_and_elevates_on_reads_denied_flag`; also dropped now-unused
  `LIVE_RULE_SHAPES` and `live_host` (LIVE_RULE_SHAPES data now lives in the 19 YAML cases,
  so `nft_cases_ops.py` must not be re-run after pruning `test_nftables.py` — it imported
  `LIVE_RULE_SHAPES` from the pytest module); pruned via AST `lineno`/`end_lineno` block
  extraction joined with triple newlines. Kept Class C: JSON `ValueError`/`TypeError`,
  `CommandNotFoundError`/`PrivilegeError` (1), structural `test_descriptor_shells` (5),
  `SimulatedHost` seam deepcopy + `firewall_reads_denied` flag and `send_command` round-trips,
  positive tuple-key existing-object branches, 6 `run_fake_nft` real-bash fake-`nft` binary
  tests (exact argv/stdin capture + privilege wrapper). Added 4 new Class C functions
  (18 collected: 1 + 1 + 10 + 6): `PrivilegeUnavailableError` fallback on `NftablesRuleset`/`NftablesSets`
  (`_NoEscalationHost` overriding `run_shell_privileged_auto`), lazy `.shell()` `ValueError`
  10 params (policy w/o definition, unsupported chain/set/rule actions, multiline txn
  command, empty elements, delete w/o handle, replace w/o handles, ruleset neither/both
  `ruleset`+`src` — none catchable by op `exception:` because `.shell()` runs in
  `parse_commands` outside generator `_collect` `try`), and `**kwargs` absorption across
  all 6 ops (6 params, `future_flag=True` — note `ruleset` always sets `ctx.changed=True`).
- BUCKET 4 DEFECT (historical at batch time; FIXED per user follow-up — see
  `nftables` PrivilegeUnavailableError fallback fix follow-up below):
  on `PrivilegeUnavailableError` fallback (`nftables.py:281` `value = cls.parse([])`
  followed by line 282 `value[cls.CATEGORY]`), `_NftablesFact.parse` ALREADY returns
  `_parse_ruleset(output)[cls.CATEGORY]` (or list for `NftablesRules`), so double
  unwrapping raises: `NftablesTables` -> `KeyError: 'tables'`, `NftablesChains` ->
  `KeyError: 'chains'`, `NftablesRules` -> `TypeError: list indices must be integers or
  slices, not str`. Only `NftablesRuleset` (overrides `parse` + short-circuits) and
  `NftablesSets` (`process` override uses `_empty_ruleset()`) fall back cleanly. Minimal
  reproducer: host with `run_shell` returning `exit_status=1, stderr="sudo: a password
  is required"` and `run_shell_privileged_auto` raising `PrivilegeUnavailableError`;
  `await NftablesTables.process(host)` -> `KeyError`. Recommended fix for separate PR:
  use `_empty_ruleset()` at line 281 (like `NftablesSets` line 430) so line 282 indexes
  a full ruleset dict. Also note seam `firewall_reads_denied=True` does NOT make the
  privileged re-read return `_DENIED` — it returns the deepcopy of the seam (privileged
  seam read bypasses the denial flag), so `firewall_reads_denied` on a seam simulates
  unprivileged-denied-then-elevated-success.
- Certification (detached worktree `.cache/wt-nftables-gate` at HEAD `79607f40` + ONLY
  nftables fixture dir + `test_nftables.py` + 11 `nftables.*` manifest keys merged onto
  HEAD manifest with 31 orphaned `docker.*` keys removed ONLY in worktree manifest;
  worktree removed via `git worktree remove --force`, never prune; other sessions' worktrees
  `wt-lxc-gate`/`wt-netplan-fix` left alone): in-memory `_run_case` 149/149 passed before
  writing; real pytest `-k nftables` `149 passed` (0 skipped); full explicit loaders
  `5175 passed, 31 skipped`; pruned `test_nftables.py` + `test_fact_call_arity.py`
  `64 passed` (40 + 24); `pytest --ignore=tests/waves` `9965 passed` (pre-prune baseline
  `9988 passed, 1 failed` where the 1 failure was network-flake `test_php_xdebug`
  `http.client.IncompleteRead` passing on retry -> exact `-24` delta, 0 failures);
  `tests/waves` excluded in worktree because HEAD lacks untracked `reemote.waves`
  (nftables wave tests run green in shared tree: 106 passed incl. arity+module);
  `ruff check` clean on owned pytest; `check_namespace.py nftables` OK (0 ignored files);
  `zensical build --strict` clean `rc=0`. Left uncommitted per user scope.

### `netplan` edge-case fixes follow-up (2026-12-28, branch `main`, uncommitted)

Both bucket-4 observations from the netplan batch were fixed in
`src/reemote/modules/netplan/netplan.py` (user-requested reviewed change):
1. `_root_read` now compares `target` against `normalized = "\n".join(combined.splitlines())`
   (both 127 and denial checks), so newline-terminated non-denial stderr no longer
   trips `target != combined` and no longer triggers a spurious privileged fallback.
2. `NetplanRenderer.process` now calls `cls.parse(text.splitlines() if text else [])`
   instead of `cls.parse([text] if text else [])`, so multi-line real `netplan get
   network.renderer` output honours first-content-row and comment/blank skipping.

Regression coverage (proven RED on HEAD `netplan.py` before fix, GREEN after):
- 3 new YAML fact cases (netplan fixture total 101 -> 104): `NetplanConfig/`
  `nonzero_non_denial_trailing_newline_stderr_skips_fallback.yaml` (trailing-newline
  stderr + NO `sudo netplan get` seeded, so a wrong fallback raises
  `UnseededShellError`), and `NetplanRenderer/`
  `multi_line_first_content_row_wins.yaml` + `comments_and_blanks_skipped_over_transport.yaml`.
- 2 new test functions (3 collected tests) in `tests/modules/netplan/test_netplan.py`
  under `# --- Edge-case regressions` (`ProbeHost` asserting `host.privileged == []`
  and multi-line scalar reduction).
- Updated `netplan.NetplanConfig` and `netplan.NetplanRenderer` `note` strings in
  `manifest.json` to mention the covered branches.

Gates (isolated worktree at HEAD `79607f40` + netplan overlay, `PYTHONPATH=<wt>/src`):
`-k netplan` fixtures `104 passed`; full explicit loaders `5130 passed, 31 skipped`;
netplan pytest + `test_fact_call_arity.py` + netplan/systemd-networkd roles & article
tests `164 passed`; `pytest --ignore=tests/waves` `9971 passed` (0 failures, exact +3
over 9968); shared-tree netplan wave tests `30 passed`; `ruff check` clean on owned
files; `zensical build --strict` clean (`No issues found`). Worktree removed via
`git worktree remove --force`.

### `lxc` native-only batch (2026-12-28, branch `main`, base `79607f40`, uncommitted)

- No upstream pyinfra classic-LXC module: created all 12 native `enabled` leaves under
  `tests/fixtures/modules/lxc/`, all flat `.yaml` (150 cases total: 62 fact + 88 op).
  7 public facts: `LxcConfig` (8), `LxcConfigFile` (12), `LxcConfigPath` (8),
  `LxcContainerInfo` (9), `LxcContainers` (10), `LxcSnapshots` (8), `LxcTemplates` (7).
  5 ops: `attach` (12), `config` (20), `container` (28), `snapshot` (14), `state` (14).
  There were zero pre-existing `lxc.*` manifest keys. Manifest entries inserted in block
  order after `lxd.*` / before `mysql.*` with `"status": "enabled"` and concise `"note"`
  (flagging the `LxcConfig` `-c 'lxc.*'` caveat below). Default manifest `family` stays
  `"Ubuntu"` (none of the lxc ops branch on `host.family`); per-case `family: Alpine` /
  `RedHat` cases prove family independence. No `allowed_dropped_kwargs` (would strip the
  very kwargs a `**kwargs` test wants to exercise).
- Canonical `fact_kwargs_str` keys (`process` defaults applied, alphabetical `k=v`):
  bare `lxc.LxcContainers` is NOT bare — `process` has `sudo=False, su=False, doas=False`
  defaults so keys are e.g.:
  - `lxc.LxcContainers doas=False, su=False, sudo=False` (`sudo=True` / `su=True` / `doas=True` variants)
  - `lxc.LxcConfigPath doas=False, su=False, sudo=False` (etc.)
  - `lxc.LxcConfigFile container_name=web, doas=False, lxc_path=<base>, su=False, sudo=False`
  - `lxc.LxcSnapshots container_name=web, doas=False, su=False, sudo=False`
  - `lxc.LxcContainerInfo container_name=web, doas=False, su=False, sudo=False`
  Deliberately leaving an unneeded downstream fact unseeded proves lazy-read branches
  (strict `FixtureFactCache` raises `KeyError` on any read): `config` raises missing-container
  `ValueError` before reading `LxcContainers`; `snapshot(present=False)` without
  `snapshot_name` raises before reading `LxcSnapshots`.
- Fact command/elevation recipes:
  - Facts with `arg` call `cls.command(*args, **kwargs)` via `signature.bind`; passing
    `sudo`/`su`/`doas` in `arg` makes `bind` fail cleanly and `_primary_command` returns
    `None`, so the declared fixture `command` is authoritative and seeded. Never hand-guess
    elevated strings: generate via `FixtureHost._build_privileged_command` (or run
    `command()` with flags when bind-compatible). `LxcConfigFile` self-wraps in
    `sh -c '<inner>'`; under sudo/doas flattening renders `sudo sh -c '<inner>'` and
    `doas -n sh -c '<inner>'`, whereas `su` renders nested `su -c 'sh -c ...'` and combos
    render `doas -n sudo ...` / `sudo su -c '...'`. Plain `LxcCommand` shells under op
    `elevated: true` + `_sudo`/`_su`/`_doas` render `su -c '<sh>'` -> `sudo <...>` ->
    `doas -n <...>` (doas outermost).
  - `LxcConfigFile.parse` requires the exact `"#reemote-lxc-config\n"` prefix. Always write
    its `output` with YAML literal block scalar `output: |` (preserves trailing newline);
    a scalar `output: <marker>` becomes `marker + "\n"` -> parsed `fact: ""`, and
    `_output_stdout` list joining drops trailing newlines.
- Command descriptors under `parse_commands`:
  - `LxcCommand` and `LxcConfigInstallCommand` are `Command` subclasses with `.shell()` ->
    normalize to their shell strings (with elevation prefix when `elevated: true`).
    `LxcConfigInstallCommand.shell()` is `sh -c <q("mkdir -p <q(parent)> && cp <q(spool)> <q(dest)> && chmod 0644 <q(dest)> && rm -rf <q(spool_dir)>")>`
    with deterministic spool `/tmp/reemote-lxc-config-<sha1(dest)[:16]>/config`.
  - `LxcConfigUploadCommand` is a `TransferCommand` -> normalizes to
    `{"command_type": "LxcConfigUploadCommand", "content": ..., "dest": "<spool path>"}`
    (field `dest` holds the SPOOL path, not the target config path) and is NEVER prefixed
    with `sudo`/`doas` even when `elevated: true` (uploads run as the login user via scp).
  - YAML lists for `tuple[str, ...]` params (`template_args`, `config`, `options`) are
    coerced automatically by the op harness, including positional `args`.
- Verified behavior quirks encoded in cases:
  - `container` reasons join with `"; "`: default create `web will be created; web will be started`;
    `running=False` on create `web will be created; web already stopped`; existing running
    no-op `web already exists; web already running`. Order is `[create?, upload?, install?, start/stop?]`.
  - `state`: `restart=True` on a RUNNING container does stop+start (`web will be restarted`)
    even when `running=False`; `restart=True, running=True` on STOPPED only runs `lxc-start`.
  - `config` ALWAYS reads `LxcConfigPath`/`LxcConfigFile` then `LxcContainers` even when
    `restart=False` or unchanged; `present=True` with empty value writes `"lxc.env = \n"`
    (space before newline); restart reason `web configuration updated; will be restarted`
    / `web configuration already matches; will be restarted`.
  - `attach` is stateless (`ctx.changed=True`), reason uses Python `repr`:
    `will run 'echo hi' inside web`; inner `self.command` after `--` is verbatim (not
    `shlex.quote`d). `snapshot` create is stateless (`will snapshot <name>`), ignores
    `snapshot_name` in the yielded command (`lxc-snapshot` auto-names); delete reasons
    `snapshot <s> will be removed from <c>` / `snapshot <s> already absent from <c>`
    (empty `snapshot_name=""` gives double space `snapshot  already absent from web`).
- Harness limitations that kept tests in pytest (Class C):
  - Fact harness has NO `exception:` support, and `_primary_command` calls `command(...)`
    OUTSIDE a try/except when `signature.bind` succeeds -> invalid `container_name`
    `ValueError` tests stay in pytest.
  - Op `exception:` catches ONLY during async-generator `_collect()`. Lazy `.shell()`
    errors during `parse_commands` (e.g. `LxcCommand` non-ASCII/non-digit `as_user`
    check inside `.shell()`) escape -> kept in pytest (use ASCII-digit check in `attach`
    body for fixture `exception:` cases).
  - Op harness hardcodes `planning=False`, and `FixtureHost.run_shell` non-zero exits
    are tolerated except 127 (`CommandNotFoundError`); privilege errors on real
    `run_shell_privileged` map stderr/stdout markers (`"a password is required"`) to
    `PrivilegeError` vs `CommandError` — tested with a `Host` subclass overriding
    `_run_shell` returning exit-status/stderr results.
  - `allowed_dropped_kwargs` strips keys BEFORE calling the op, so true `**kwargs`
    absorption must be a pytest (`future_flag=True` -> 5 ops).
- Pytest deduplication: `tests/modules/lxc/test_lxc.py` 31 -> 41 collected (HEAD clean
  baseline was 28 collected; 3 foreign uncommitted planning-WIP tests were present in
  the shared tree and are preserved verbatim along with `_MissingLxcShellHost` and the
  `materialize(..., planning=...)` helper — leave them untouched on shared `main`).
  Removed 22 superseded function names (all pure parsers, command-rendering tests,
  parser/op duplicate behavior tests; mixed tests narrowed into Class C replacements).
  Added 9 focused Class C function names (multi-parametrized: 4 transport/elevation
  routings, 16 invalid-name `command()` ValueErrors across 4 name-taking facts, 127
  `CommandNotFoundError` for all 7 facts, 2 `CommandError`/`PrivilegeError` mappings,
  5 unknown-kwargs absorptions, etc.), `LxcConfigUploadCommand.transfer` real
  mkdir+upload test, `LxcConfigPath` non-missing-tool `CommandError` re-raise test, and
  seam-copy/`send_command`/spool/upload/`_transform_config` contract tests. Combined
  150 fixtures + 41 pytests hit 100% of executable statement lines in `lxc.py`
  (verified by `sys.settrace` line audit against `co_lines()` bytecode positions).
- Bucket-4 / live-CLI caveat RESOLVED (follow-up user request, still uncommitted):
  `LxcConfig.command` used to run `lxc-info -n <name> -c 'lxc.*'`, which failed live
  (liblxc `lxc_info.c` passes each `-c` value straight to `get_config_item` with no
  glob expansion: exit 0, empty stdout, `lxc.* invalid` on stderr). `LxcConfig.command`
  now reads `<lxcpath>/<name>/config` via a self-wrapped
  `sh -c 'p=$(lxc-config lxc.lxcpath 2>/dev/null) || p=; p=${p:-/var/lib/lxc}; f="$p/<name>/config"; if test -f "$f"; then cat -- "$f" || true; fi'`
  (shell-verified with mock `lxc-config`: custom lxcpath with spaces, missing file,
  empty `lxc-config` output and missing `lxc-config` binary all exit 0), parsed by
  unchanged `_parse_config`. All 8 `LxcConfig` YAMLs (elevated forms via
  `FixtureHost._build_privileged_command`: `sudo sh -c`, `doas -n sh -c`, nested
  `su -c 'sh -c ...'`), the manifest `note`, `test_lxc.py` (+1 regression test ->
  42 passed, 66 with arity) and `lxc_lxc_config.py` docstring updated; ops never read
  `LxcConfig`. Separate unfixed note: `lxc-snapshot` auto-named create fails on RUNNING
  dir-backed containers on liblxc 5.0.3/6.0.6 (`snapshot` create remains stateless).
- Certification (detached worktree `.cache/wt-lxc-gate` at `79607f40` + ONLY lxc overlay
  + foreign `src/reemote/modules/lxc/lxc.py` WIP copied for both baseline and candidate
  runs; removed via `git worktree remove --force`, never `prune`): dropped the 31
  pre-existing orphaned `docker.*` manifest keys ONLY inside the worktree copy (HEAD has
  `docker.*` manifest entries with no `tests/fixtures/modules/docker/` dir, which breaks
  loader import-time manifest/disk equality in every clean worktree). Results:
  `check_namespace.py lxc` OK (0 ignored files under lxc fixture dirs); focused
  `-k "TestFact_lxc_ or TestOp_lxc_"` collected exactly 150 and `150 passed`; full
  explicit loaders `5176 passed, 31 skipped` (+150 passed over the 5026 HEAD baseline);
  module pytest + `tests/core/test_fact_call_arity.py` `65 passed` (41 lxc + 24 arity);
  `pytest -q --ignore=tests/waves` `10002 passed` (clean `tests/waves` collection fails on
  pre-existing HEAD `reemote.waves` import errors); `ruff check` clean on lxc owned paths;
  `zensical build --strict` clean. Not committed per user scope (shared `main` branch).

### `pam_u2f` native-only batch (2026-12-28, branch `main`, base `79607f40`, uncommitted)

- Reemote-native module (`reemote.modules.pam_u2f`) with NO upstream pyinfra module: zero
  pre-existing manifest entries. Added 10 native `enabled` leaves (6 fact + 4 operation),
  all `.yaml`, **99 cases** (57 fact + 42 op).
  - Facts: `PamU2fInstalled` (6), `PamU2fConfig` (9), `PamU2fMappings` (8),
    `PamServiceU2fRule` (9), `_PamU2fFile` (13), `_PamU2fMetadata` (12).
  - Operations: `configure_pam_u2f` (8), `enable_pam_u2f_service` (12),
    `install_pam_u2f` (6), `sync_u2f_mappings` (16).
  - Private probes `_PamU2fFile` and `_PamU2fMetadata` are NOT exported by package
    `__init__.py`, so manifest entries use `"status": "enabled"` WITH
    `"target": "pam_u2f.pam_u2f._PamU2fFile"` / `"..._PamU2fMetadata"` (no library export
    edit needed). Inserted alphabetically inside a `pam_u2f` block between `openrc` and
    `pip` in both `facts` and `operations` (pure additions: 0 removed manifest lines).
- Command descriptors normalize with default `parse_commands` (no `reemote-testing` change):
  `PamU2fInstallCommand` / `PamU2fFileInstallCommand` / `PamU2fFilePermissionsCommand` are
  `Command` subclasses with `.shell()` (self-wrapped `sh -c ...`); `PamU2fFileUploadCommand`
  is a `TransferCommand` so `_normalize_transfer` yields
  `{"command_type": "PamU2fFileUploadCommand", "content": ..., "dest": spool, "label": ...}`
  even under `elevated: true` (TransferCommand is excluded from the elevated branch).
- MAJOR harness boundary discovered for `load_fact` projection operations:
  - `configure_pam_u2f`, `sync_u2f_mappings` and `enable_pam_u2f_service` read state via
    `load_fact(_PamU2fFile/_PamU2fMetadata, ctx.host, path, sudo=ctx.sudo, ...)` which calls
    `fact_cls.process(ctx.host, ...)` DIRECTLY — it does NOT call `ctx.facts.get(...)`, so
    operation `facts:` stubs are NEVER consulted by those three ops.
  - `make_operation_tests` (`reemote_testing/operations.py` v0.5.0) NEVER seeds
    `host.shell_results` from fixture data (`shell_results` string absent from file), so on
    `FixtureHost` those three ops always die with `UnseededShellError` on the first
    `_PamU2fFile` read — stateful happy-path branches (spool upload+install, permission
    repair, missing-service `OperationError`, rule append) are NOT fixture-expressible and
    MUST stay in pytest (`CannedShellHost`/`SimulatedHost`). Only `install_pam_u2f` uses
    `ctx.facts.get(PamU2fInstalled)` (bare key `"pam_u2f.PamU2fInstalled"`, 0-arg fact).
  - Body-time validations before `load_fact` ARE fully fixture-expressible via
    `exception: {name: ValueError, message: <exact>}` with `facts: {}` (proves validation
    precedes any fact read; `_run_case` returns before `assert_commands` so exception cases
    carry no `commands` key). `coerce_operation_arguments` coerces YAML `[[k, v], ...]` to
    `tuple[tuple[str, str], ...]` and nested `[[user, [c1]], ...]` inner lists per `tuple`
    annotation — always quote `mode: "0644"` in YAML.
  - Also: `parse_value` yields Python `list` (never `tuple`) for YAML sequences, so any op
    comparing a fact result against a tuple literal (`metadata == (0o644, "root", "root")`)
    cannot see equality from YAML `facts:` even when the cache IS used — keep such branches
    in pytest too (or fix `reemote-testing` if ever required).
- Fact-side recipes verified (57 cases green):
  - `PamU2fConfig`/`PamU2fMappings`/`PamServiceU2fRule` have no `command` attribute: they
    delegate via `load_fact` to `_PamU2fFile`, so YAML `command` = `_PamU2fFile.command(path)`
    seeds that unprivileged `sh -c` shell (found in `ran_shells`). `output` MUST use literal
    block `|` (`output: |` with `#reemote-pam-u2f-file` line) for marker+body and
    marker-only empty file (`"#reemote-pam-u2f-file\n"` -> `""`); without trailing `\n` after
    the marker, `startswith(MARKER + "\n")` fails and an empty file reads `None`. Use a
    `|` block for string `fact` expectations too so body trailing newlines round-trip
    (`output` feeds the raw `_PamU2fFile` `cat` stdout string, not a line list).
  - Unreadable marker exact form is `stdout == f"{MARKER}\n{UNREADABLE}\n"` (triggers only
    on exact equality): unprivileged `process` then re-reads via
    `run_shell_privileged_auto` on `FixtureHost` (`privilege={"method": "sudo"}`), whose
    shell is `"sudo " + cmd`; seed that key in `shell_results`. With `arg` including
    `sudo: true`/`su: true`/`doas: true`, `_primary_command` fails `command(path)` binding
    (`computed_command=None`, declared `command` authoritative) and `_PamU2fFile.process`
    goes straight to `run_shell_privileged` (unprivileged shell NEVER runs) — so declared
    `command` must be the privileged shell string itself (`sudo <sh-c>`, `su -c 'sh -c ...'`
    nested quote via `Host._build_privileged_command` capture, `doas -n <sh-c>`).
  - `_PamU2fMetadata.parse` returns tuple `(int(mode_str, 8), user, group)` — harness JSON
    round-trips it to a list `[420, "root", "root"]`; `int("0440", 8)` handles leading
    zero. `PamU2fMappings.parse` stores the full stripped line `user:entries` per user in
    line order (no dedup), splitting on first `:` only.
  - Fact harness has no `exception:` support: `PamServiceU2fRule.process` `ValueError` on
    bad `service` name and `PrivilegeUnavailableError` fallback (`_PamU2fFile` -> None,
    projections -> `{}`) stayed in pytest.
- Exact `reason` strings for `install_pam_u2f`: `"pam_u2f module is not installed"` /
  `"pam_u2f module is already installed"`; exact `ValueError` strings are plain
  f-string messages with `repr` (`f"duplicate pam_u2f setting: {key!r}"`,
  `"pam_u2f.conf must not exceed 4 KiB"`, `"U2F mapping mode must not grant execute or other permissions"`,
  rule message `"rule must be an active auth PAM rule using pam_u2f.so (for example: auth required pam_u2f.so cue)"`).
- Pytest deduplication (`tests/modules/pam_u2f/test_pam_u2f.py`): 19 -> 17 collected tests
  (19 -> 17 functions; 7 surviving functions also narrowed down to Class C cores).
  Removed outright/narrowed: parse/process CannedShellHost duplicates of fixture facts,
  `_validate_config`/`_validate_mappings`/`_validate_rule`/`mode` ValueError loops (now
  exact-message YAML `exception:` cases), duplicate `CannedShellHost` protected-file
  unreadable fallback and `_PamU2fFile` privilege flag checks already covered by fixtures
  and kept `test_operations_forward_requested_privilege_to_protected_reads`. Kept Class C:
  SimulatedHost `remote_files`/`file_stats` seams + returned-list copy isolation +
  `pam_u2f_installed` `send_command` seam, all `send_command` upload/install/permissions
  mutator + convergence loops (covers `TransferCommand.transfer()` upload and spool
  cleanup, which fixture harness never executes), `op()` `UnhashableArgumentError` and
  `unknown_option=True` `**kwargs` absorption, `OperationError` on missing PAM service
  file (raised after `load_fact`), rule-preservation no-op, privileged read flag routing
  (`sudo=True, doas=True` -> `privileged_shells`), `PrivilegeUnavailableError` fallback,
  fact invalid-service `ValueError`, pure `_render_config`/`_render_mappings` sorted text,
  descriptor `.shell()`/`str(upload)` credential-redaction/`command_shell` checks, real
  `sh -n` self-wrap syntax check and real `stat` subprocess read, `run_prepare`/`run_apply`/
  `run(dry=True)` convergence + plan/log credential non-leakage, public exports.

### `nftables` PrivilegeUnavailableError fallback fix follow-up (2026-12-28, branch `main`, uncommitted)

User-requested fix of the bucket-4 defect above (library change now in scope):
- `src/reemote/modules/nftables/nftables.py` `_NftablesFact.process` line 281 changed
  `value = cls.parse([])` -> `value = _empty_ruleset()` so line 282
  `value[cls.CATEGORY]` indexes a full ruleset dict for every category. All 5 facts now
  fall back cleanly when `PrivilegeUnavailableError` is raised during elevated
  `run_shell_privileged_auto("nft -j list ruleset")`: `NftablesRuleset` -> empty ruleset
  dict, `NftablesTables`/`NftablesChains`/`NftablesSets` -> `{}`, `NftablesRules` -> `[]`.
  `NftablesSets.process` override already used `_empty_ruleset()` and is unchanged.
- Regression coverage in `tests/modules/nftables/test_nftables.py`:
  `test_privilege_unavailable_falls_back_to_empty_state` expanded from 1 test (only
  ruleset+sets) to 9 parametrized cases (all 5 facts unfiltered + family/table/chain
  filter kwargs on tables/chains/sets/rules). Uses plain `CannedShellHost("",
  exit_status=1, stderr="sudo: command not found")` with NO mock of
  `run_shell_privileged_auto`: drives real `Host.run_shell_privileged_auto` ->
  `privilege_method()` probing `sudo -n true` and `doas -n true` and raising real
  `PrivilegeUnavailableError`. Asserts exact `host.shells == [NftablesRuleset.COMMAND,
  "sudo -n true", "doas -n true"]`. Note `SimulatedHost` cannot drive this transport
  path because its `nftables_ruleset` seam defaults to a non-None empty dict (always
  short-circuits `cls.SEAM` lookup). Also removed `PrivilegeUnavailableError` import
  (ruff) and `NftablesChains` import re-added. Module pytest count 40 -> 48 collected.
- Sensitivity & gates (isolated detached worktree `.cache/wt-nftables-bugfix` at HEAD
  `79607f40`, `PYTHONPATH=<wt>/src`): BEFORE overlaying fixed `nftables.py`, new test
  run against HEAD library failed with exact 6 expected errors (KeyError tables/chains,
  TypeError rules; 6 failed, 3 passed); AFTER overlaying fixed `nftables.py`: `-k
  privilege_unavailable` `9 passed`, `test_nftables.py` + `test_fact_call_arity.py`
  `72 passed` (48 + 24), `-k nftables` fixture loaders `149 passed` (0 skipped), full
  explicit loaders `5175 passed, 31 skipped`, `pytest tests/core -k privilege` `86 passed`.
  `ruff check` clean on both owned files; worktree removed with `git worktree remove
  --force`. Left uncommitted per user scope.
- Certification (detached worktree `.cache/wt-pam_u2f-gate` at `79607f40` overlaid with ONLY
  `tests/fixtures/modules/pam_u2f/`, pruned `test_pam_u2f.py` and manifest + our 10 keys;
  dropped the 31 orphaned HEAD `docker.*` keys ONLY inside worktree manifest copies):
  `-k pam_u2f` explicit loaders `99 passed, 5057 deselected`; full explicit loaders
  `5125 passed, 31 skipped` (rc=0); pruned `test_pam_u2f.py` + `test_fact_call_arity.py`
  `41 passed` (17 + 24; HEAD `test_pam_u2f.py` collected 19 -> exact -2 delta); default
  `pytest -q --ignore=tests/waves` `9987 passed` (rc=0, 0 failed; baseline 9989 - 2);
  `zensical build --strict` `No issues found` (rc=0); `ruff check` clean; `check_namespace.py
  pam_u2f` OK (0 git-ignored files). Worktree removed with `git worktree remove --force`
  (no `git worktree prune`). Left uncommitted per user scope (shared `main` tree carries
  foreign staged/unstaged WIP in `manifest.json` and many modules).

### `ruff` native-only batch (2026-12-28, branch `main`, uncommitted, native reemote-only)

No upstream pyinfra `ruff` module or fixture corpus: all 9 public surfaces (4 facts
`RuffVersion`, `RuffPath`, `RuffCheckIssues`, `RuffFormatDiff` and 5 operations
`installed`, `config`, `fix`, `format`, `check`) added as new `enabled` native leaves
with **97 `.yaml` cases** (31 fact + 66 op; per-leaf:
RuffVersion 8, RuffPath 5, RuffCheckIssues 12, RuffFormatDiff 6 = 31 facts; installed 25,
config 17, fix 11, format 8, check 5 = 66 ops). No `alias`/`disabled` entries, no
`allowed_dropped_kwargs`/`family` overrides. All cases verified in memory via real
`make_fact_tests`/`make_operation_tests` `_run_case` on YAML-round-tripped dicts
(`yaml.safe_load(yaml.safe_dump(...))`) before writing `.yaml`, then via stock explicit
loaders (`-k ruff`: 97 passed). Left uncommitted on shared dirty `main` (user did not
request commit; `.qoder` untracked).

- Harness/fact notes:
  - Fact fixtures still have NO `exception:` catcher -> `RuffCheckIssues`/`RuffFormatDiff`
    exit-127 `CommandNotFoundError` kept in pytest (`test_ruff_lint_and_format_facts_exit_127_raise`).
  - `RuffVersion`/`RuffPath` use `COMMAND` string constants; fixture `command` (or
    omitted `command` -> computed `COMMAND`) pins exact string and `host.ran_shells` membership.
  - `RuffCheckIssues` `process` passes `[stdout]` unsplit to `parse`, so raw U+2028 inside
    JSON strings survives `json.loads`; covered by `unicode_line_separator_preserved_in_json`.
- Operation notes:
  - `installed` reads `RuffVersion` (key `ruff.RuffVersion`) and, ONLY when `bin_dir is not None`,
    `RuffPath` (`ruff.RuffPath` — MUST be seeded whenever `bin_dir` kwarg is passed, even if
    `RuffVersion` is `None`). `bin_dir` compares `posixpath.normpath(bin_dir)` against
    `posixpath.dirname(RuffPath)` but `ctx.reason` interpolates raw `bin_dir` (trailing slash kept).
  - `fix`/`check` call `ctx.facts.get(RuffCheckIssues, paths, select, ignore, config, cwd)`
    positionally; `format` calls `ctx.facts.get(RuffFormatDiff, paths, config, cwd)`.
    After `coerce_operation_arguments` turns YAML lists into tuples (`tuple[str, ...]`),
    composite keys look like
    `ruff.RuffCheckIssues config=None, cwd=None, ignore=None, paths=('.',), select=None`
    (compute with `util.fact_kwargs_str` — Python tuple reprs inside string). Seeding ONLY
    the exact composite key proves exact fact-arg forwarding (mismatch -> `KeyError`).
  - `config` delegates to `files.install` (`files.FileContents path=<p>` + `InstallSpoolCommand`
    TransferCommand normalized as `{command_type, content, dest}` + `InstallCommand` shell
    `sh -c '...'`) and, ONLY when install content is unchanged (`ctx.changed` False), to
    `files.file` (`files.File path=<p>` -> `ChmodCommand`/`ChownCommand` or no-op reason
    `file <p> already exists`). Omitting `files.File` from `facts` on content-write cases
    proves the metadata pass is skipped. `present=False` skips `files.install` (omit
    `FileContents` to prove it) and delegates to `files.file(present=False)` (`rm -f` /
    `file <p> does not exist` / `<p> exists and is not a file` ValueError on `files.File: false`).
    Non-octal `mode` ValueError comes from `files.install` during `_collect`, so fixture
    `exception:` catches it (`Invalid file mode: '<m>' expected octal digits (eg '0644' or '600')`).
  - YAML `config` coercion limit: `config` is `tuple[tuple[str, Any], ...] | None`, so
    `coerce_operation_arguments` converts outer/inner pairs to tuples but leaves inner
    values typed `Any` as **lists** — nested TOML tables/arrays passed via fixture YAML hit
    `ValueError: unsupported TOML configuration value: list`. Flat key/value TOML writes
    (str/int/float/bool, quoted/non-ASCII keys) are fixture-covered; nested tuple TOML +
    `tomllib.loads` and non-finite float (`nan`/`inf`) rejection stay in `_toml_dumps` pytests.
  - `elevated: true` with `_sudo`/`_su`/`_doas` wraps `Command` shells (`sudo ...`,
    `su -c '...'`, `doas -n ...`) but never `InstallSpoolCommand` (TransferCommand stays
    unprivileged dict). Avoid `cwd` in elevated `fix`/`format` cases: `command_shell`
    renders bare `sudo cd ... && ...` prefix without `sh -c` wrap (library behavior, not pinned).
- Pytest dedup (`tests/modules/ruff/test_ruff.py`): 59 -> **25 collected** (net -34).
  Removed outright-superseded fact command/parse/transport tests, install rendering and
  pin/placement/removal/reject tests, config create/metadata/remove tests, fix/format/check
  plan/reason/exception tests. Narrowed or consolidated mixed seam tests into SimulatedHost
  deep-copy/seam checks, `apply`+`send_command`+re-prepare convergence for `installed` and
  `config`, and a single `test_ruff_descriptors_mutate_only_their_own_state` covering partial
  safe-fix filtering (`["B900", "E501"]` left), unsafe-fix filtering (`E501` with `fix: None`
  correctly remains), diff clearing and install removal clearing version/path. Kept pure
  `_toml_dumps`/`_has_applicable_fix` tests, added `test_ruff_operations_absorb_unknown_kwargs`
  (all 5 ops with `future_flag=True`), kept `run` dry/apply/converged, `run_prepare`+`run_apply`
  fresh-cache no-op, and public exports.
- Gates & shared-tree state:
  - `check_namespace.py ruff` OK; `git status --porcelain --ignored` shows no ignored fixture
    paths; stock explicit loaders import fine right now (earlier `docker.*` manifest orphans
    were cleaned by another session) and `-k ruff` -> 97 passed.
  - Full explicit fixture loaders: `6819 passed, 62 skipped, 54 failed` — ALL 54 failures are
    pre-existing/concurrent foreign `TestOp_apk_packages` (25) and `TestOp_apt_packages` (29),
    zero `ruff` failures (our changes are purely additive outside `apk`/`apt`).
  - `test_ruff.py` 25 passed; `tests/core/test_fact_call_arity.py` 24 passed; `ruff check`
    clean on `tests/modules/ruff/`. No library defects (bucket 4) found.

### `rustup` native-only batch (2026-12-28, branch `main`, uncommitted)

`rustup` has no upstream pyinfra module and had zero manifest keys or leaf dirs.
Added 7 native `enabled` leaf dirs (4 facts, 3 operations) with 80 hand-written
`.yaml` cases (30 fact + 50 op), all pre-verified in memory via `_run_case` before
writing files. Subsequently committed on dedicated branch `rustup-fixture-triage` (`7bb8666c`, parent `1fa740ce`) and pushed to origin; local uncommitted copies also remain in primary `main` working tree.

- Manifest keys (all `status: enabled`, concise `note`, no `family` override —
  default `Ubuntu`, cross-family surface): facts `rustup.RustupToolchains` (10),
  `rustup.RustupDefaultToolchain` (6), `rustup.RustupTargets` (8),
  `rustup.RustupComponents` (6); operations `rustup.toolchains` (23),
  `rustup.targets` (13), `rustup.components` (14). (verified on disk).
- Canonical `fact_kwargs_str` keys for op `facts` stubs (ops pass `rustup_home=`
  / `toolchain=` kwargs explicitly, never `sudo`/`su`/`doas` flags):
  `rustup.RustupToolchains rustup_home=None` (or `rustup_home=/srv/rust home`,
  unquoted value in `kwargs_str`), and for targets/components
  `rustup.RustupTargets rustup_home=None, toolchain=None` (`rustup_home` sorts
  before `toolchain`). Top-level composite keys `"<prefix> <kwargs_str>"` work
  directly.
- `RustupDefaultToolchain` has NO `command`/`COMMAND` attribute and delegates via
  `load_fact(RustupToolchains, host, rustup_home)`. In `make_fact_tests`,
  `_primary_command` returns `None` and declared YAML `command:` is used both to
  seed `shell_results` and to assert `primary_command in host.ran_shells`. So set
  explicit `command:` (`rustup toolchain list` or the `RUSTUP_HOME=...` prefixed
  form) on every `RustupDefaultToolchain` case — never omit `command:` (avoids
  `UnseededShellError` from `FixtureHost` and the "No command set" warning).
  Single-shell-count (`host.shells == [...]`) and `not hasattr(..., "COMMAND")`
  stay in pytest.
- Descriptor/command findings: all 7 `Rustup*Command` descriptors are frozen
  `Command` dataclasses with `.shell()` -> plain shell strings under default
  `elevated=False`, `command_shell` strings under per-case `elevated: true` with
  `_sudo`/`_su`/`_doas` (`sudo ...`, `su -c '...'`, `doas -n ...`). `+toolchain`
  selector precedes subcommand everywhere (`rustup +stable target add ...`) and
  `shlex.quote('+' + toolchain)` quotes hostile selectors as `'+stable; rm -rf /'`.
  Both `toolchain` validation `ValueError`s in `toolchains` fire in the op body
  BEFORE `ctx.facts.get` — `exception: {name: ValueError, message: ...}` with
  `facts: {}` proves via strict `KeyError` that no fact is read (profile guard
  precedes default+present=False guard). `profile`/`components`/`targets` are
  install-only; `toolchains` omitted + `default` set yields ONLY `rustup default`
  with reason `"default is unset, will set ..."`. Reason quirks: `elif requested:`
  always prints plural noun `"toolchains ... already installed"` even for one
  item, whereas install/uninstall reasons singularize `"toolchain"`.
- Pytest dedup (`tests/modules/rustup/test_rustup.py`): 48 -> 24 collected tests
  (-24 net). 31 original functions deleted outright (fact parse/command parity
  tests, descriptor `.shell()` rendering tests, single-step op planning/no-op/
  reason/`rustup_home`/`ValueError` tests), 1 mixed test narrowed to unknown
  `**kwargs` absorption parametrized over all 3 ops (3 rows), and 2 pure/transport
  checks added (`_toolchain_matches` boundary unit test and 4-row exit-127
  `CommandNotFoundError` matrix driven through real `Host.run_shell` via a
  `FakeShellHost._run_shell` returning `SimpleNamespace(exit_status=127)` — fact
  harness has no `exception:` support). Kept Class C: `_toolchain_channel`,
  `_rustup_shell`, `SimulatedHost` fact seams + copy semantics, `send_command`
  store mutators/reconciliation, `gather_fact` fan-out (3), single-shell
  composition contract, multi-step `run(dry=True)`/apply/re-run convergence with
  `format_log`, and public exports. Remember to restore the `# Copyright` /
  `# SPDX-License-Identifier` header when regenerating file header from AST.
- `.gitignore` / gates: none of `toolchains`/`targets`/`components` or fact leaf
  names are git-ignored (`git status --porcelain --ignored` clean). Isolated
  detached worktree at HEAD `1fa740ce` (`PYTHONPATH=<wt>/src`):
  HEAD baseline full explicit loaders `5026 passed, 62 skipped`; candidate
  (`HEAD` manifest + ONLY our 7 keys, our 7 leaf dirs, pruned `test_rustup.py`)
  `-k rustup` `80 passed`, full explicit loaders `5106 passed, 62 skipped`
  (exact +80, 0 new skips/failures), `test_rustup.py` + `test_fact_call_arity.py`
  `48 passed` (24 + 24; HEAD `test_rustup.py` had 48). Default `pytest
  --collect-only` delta exact `-24` (`11789 -> 11765`, full default `pytest -q` = `11765 passed` exit 0; `tests/fixtures` is in
  `norecursedirs` so fixture leaves never appear in default collection).
  `ruff check .` clean; `zensical build --strict` `No issues found`. In shared
  dirty `main`, concurrent foreign batches cause foreign `apt.packages` failures
  and moving pass totals — compare failure lists (`comm -13` on sorted `FAILED`
  lines) rather than raw pass deltas. Never re-sort whole `manifest.json` sections
  (existing keys are NOT sorted — `cargo.CargoPackages` precedes
  `cargo.CargoAvailableVersion`); insert new native keys without reordering any
  existing key (`json.dumps(..., indent=2) + "\n"`).

### `quadlet` native fixture batch (2026-12-28, branch `main`, base HEAD `79607f40` -> gated at `53e50bc3`, uncommitted)

Reemote-native module with NO upstream pyinfra module (pre-survey had zero `quadlet.*` manifest
entries and no `tests/fixtures/modules/quadlet/` dir). Same native-only workflow as
`fail2ban`, `docker_compose_v2` and `pam_u2f`; all 12 leaves are native `enabled` entries.

- Surface covered (12 native leaves, 136 `.yaml` cases, 0 skipped):
  - 5 public facts: `QuadletGeneratorPath` (6), `QuadletUnits` (9), `QuadletGeneratedUnits` (9),
    `QuadletLint` (8), `UserLingerEnabled` (7) = 39 cases.
  - 2 private idempotence facts given native leaves with explicit submodule `target`s
    (following concurrent native `pam_u2f`/`firewalld` precedent; neither is exported from
    `quadlet/__init__.py`): `quadlet._QuadletConfFile` (7, `target`:
    `quadlet.quadlet._QuadletConfFile`) and `quadlet._QuadletDirectory` (12, `target`:
    `quadlet.quadlet._QuadletDirectory`) = 19 cases. Fact total 58.
  - All 5 ops: `unit` (25), `directory` (21), `validate` (6), `service` (19), `prune` (7)
    = 78 cases.
  - Manifest counts at write time: facts `enabled` 327 -> 334, ops `enabled` 256 -> 261
    (global `enabled=595 alias=26 disabled=62`, `pending-triage=0`), inserted as an
    alphabetically sorted `quadlet.*` block between `postgresql` and `selinux` blocks
    (`manifest.json` preserves insertion order, NOT global alphabetical sorting).
- Harness contracts verified / reused:
  - `_QuadletConfFile` raw-content marker is `#reemote-quadlet-conf\n`; marker-only files
    need a YAML `output: |` block scalar so the trailing newline survives (a single-line
    list joins with no trailing `\n` and mis-parses).
  - `_QuadletDirectory.command(path, elevated=False)` returns a BARE `if [ -d ... ]; then ...`
    shell (no `sh -c` wrapper), whereas `elevated=True` wraps `sh -c <quoted>` and
    `Host.run_shell_privileged` wraps `sudo sh -c ...` / `su -c ...` / `doas -n sh -c ...`.
    In op `facts:` stubs its composite key includes defaults:
    `quadlet._QuadletDirectory doas=False, path=<path>, su=False, sudo=True` (keys sorted
    `doas, path, su, sudo`; `sudo=True` when op passes it).
  - Op fact-stub keys used: `quadlet._QuadletConfFile path=<target>`,
    `quadlet.QuadletGeneratedUnits units=('web.service',), user_mode=False`,
    `quadlet.QuadletUnits path=<path>`, and bare `quadlet.QuadletGeneratorPath`.
  - `unit` option validation `ValueError` message uses `{key!r}` quotes:
    `quadlet option 'PublishPort' has no values` (a candidate missing inner quotes fails
    exact message match — always probe real `str(e)`). Fact harness has NO `exception:`
    support; op `exception:` catches ONLY op-body raises, not lazy `.shell()` raises.
  - `QuadletFileUploadCommand` is a `TransferCommand` -> normalizes to
    `{"command_type": "QuadletFileUploadCommand", "content": ..., "dest": ...}` and is NEVER
    shell-elevated in `parse_commands` (no `elevated: true` string form). Its sibling
    `QuadletFileInstallCommand` renders `sh -c 'mkdir -p <parent> && cp <spool> <dest> &&
    chmod 0644 <dest> && rm -rf <spool_dir>'`, where spool is
    `/tmp/reemote-quadlet-<sha1(dest)[:16]>/quadlet.conf`.
  - `service` unit-name mapping: `.container` -> `.service`, `.pod` -> `-pod.service`,
    `.kube` -> `-kube.service`, `.volume`/`.network`/`.image`/`.build` keep suffix +
    `.service`, non-quadlet suffix used verbatim; bare `.container` raises op-body
    `ValueError` (`cannot derive a generated unit name from '.container'`). `enabled: "static"`
    is treated as enabled.
  - `validate` is stateless: yields 1 command with `ctx.changed == False`. Because op
    harness only asserts `not ctx.changed` on `commands: []`, its `not ctx.changed` with
    non-empty commands stays in pytest (`test_validate_stays_unchanged`).
  - `-k` pitfall: `-k quadlet` ALSO matches 6 `podman.PodmanQuadlets` fixture tests; use
    `-k "test_quadlet_"` to select exactly the 136 quadlet cases.
- Pytest deduplication (`tests/modules/quadlet/test_quadlet.py`): 58 -> 24 collected tests
  (net -34; 56 -> 21 test functions). Kept Class C: public export/`__all__`/namespace-only
  contracts, descriptor hashability, `QUADLET_SUFFIXES`, `bash -n` grammar check on lint and
  validate shells, transport error classes (`CommandNotFoundError` on exit 127,
  `PrivilegeError` on auth rejection — fact harness cannot assert exception types),
  `SimulatedHost` fact seams and copy/per-privilege-identity semantics (incl. private
  `_QuadletConfFile`/`_QuadletDirectory` `remote_files`/`directory_stats` seams and
  `quadlet_lint`/`quadlet_linger` seams), run-as user escalation (`sudo_user`/`su_user`/
  `doas_user`) in `_QuadletDirectory` real transport reads, `QuadletFileUploadCommand.__str__`
  and `.transfer()` (`mkdir -p` + `upload_file`), `validate` unchanged flag with non-empty
  commands, unknown `**kwargs` absorption on all 5 ops, and end-to-end `run`/`run_prepare`/
  `run_apply` SimulatedHost convergence.
- Gates & isolation: shared checkout had 54 concurrent foreign failures in `apk._ApkProvides`/
  `apt._AptProvides` fixtures (0 quadlet failures; `6722 passed` there). Certified in detached
  worktree `.cache/wt-quadlet-gate` at HEAD `53e50bc3` (`PYTHONPATH=<wt>/src`, verified
  `reemote.__file__` inside worktree; HEAD `53e50bc3` already allows folderless `disabled`
  manifest entries so NO manifest keys needed dropping; overlay = only `quadlet/` fixtures,
  pruned `test_quadlet.py` and our 12 manifest entries):
  - Full explicit loaders: baseline `5026 passed, 62 skipped` -> overlay `5162 passed, 62 skipped`
    (exact +136); `-k "test_quadlet_"` `136 passed`.
  - Pruned `test_quadlet.py` + `test_fact_call_arity.py`: `48 passed` (24 + 24).
  - Full non-wave `pytest --ignore=tests/waves -q`: baseline `9989 passed` -> `9955 passed`
    (exact -34 collected-test delta). Full `pytest` without ignoring `tests/waves` fails
    collection on 50 pre-existing `reemote.waves.*` ModuleNotFoundErrors at HEAD (baseline).
  - `ruff check` clean on `test_quadlet.py`; `check_namespace.py quadlet` OK with 0 ignored
    files; `zensical build --strict` `No issues found`. Worktree removed via
    `git worktree remove --force` (no `git worktree prune`). Left UNCOMMITTED (user did not
    request commit; shared `main` tree carries heavy concurrent WIP). No reemote library
    defects or `reemote-testing` harness changes found.

## caddy (verified batch entry, 2026-12-30)

- 9 native enabled leaves in `tests/fixtures/modules/caddy/` cover all 5 facts (`CaddyVersion`, `CaddyConfig`, `CaddyConfigValidation`, `CaddyServiceState`, `CaddyServiceEnabled`) and 4 ops (`packages`, `config`, `validate`, `service`). `check_namespace.py caddy` clean (0 pending-triage); deduplicated pytests in `tests/modules/caddy/` hold only fixture-inexpressible seams.
- Spool op `config` uses `_spool_path(dest)` (`/tmp/reemote-caddy-<sha1(dest)[:16]>/content`) — offline command replay requires literal `path` matching the recorded command. `mode` normalizes `"0644"`/`"644"`/`"0o644"` to int `644`. `packages` supports only `debian` (`apt`) and `redhat` (`dnf`) families (`ValueError` otherwise). `validate` is stateless (`changed=True` always); `service` `restarted` wins over `reloaded` and both apply only when `running` and already running.

## incus (verified batch entry, 2026-12-30)

- 8 native enabled leaves (145 YAML cases: 16 each for `IncusInstances`/`IncusStoragePools`/`IncusNetworks`/`IncusProfiles`, 23 `ensure_instance`, 16 `ensure_network`, 22 `ensure_profile`, 20 `ensure_storage_pool`) cover every symbol in `src/reemote/modules/incus/__init__.py` `__all__`; `check_namespace.py incus` OK (0 pending-triage). Resume pass recorded the missing batch entry and re-verified gates without regenerating leaves.
- Facts return name-keyed full-record dicts (`null`/malformed/empty/non-array -> `{}`), read `incus <noun> list [--project P] --format json` with composite `project` keys when project-scoped; descriptors all subclass `Command` with `.shell()` so no harness normalizer changes were needed. Elevation uses manifest/case `elevated` (`_sudo`/`_su`/`_doas`) — `sudo`/`su`/`doas` are op meta-params, not op kwargs.
- Op divergences pinned in fixture data: existing pool/network reconcile only requested config keys (driver/`network_type`/`source` creation-only; `source` mismatch raises `OperationError`); `ensure_profile` preserves device `type` on update and ignores stale keys/devices; `ensure_instance` uses `launch` only when missing and `running=True`, `init` when `running=False`, and never recreates on image/type drift; `config`/`devices` validation (`TypeError`/`ValueError`) runs before fact reads.
- Pytest deduplication (`tests/modules/incus/test_incus.py`): retains only SimulatedHost seams/copy/elevated-store isolation, privileged transport flag forwarding and exit-127 `CommandNotFoundError`, descriptor `.shell()`/`command_shell` quoting and hashability, `send_command` seam mutators, unknown `**kwargs` absorption, `run`/`run_prepare`/`run_apply` convergence and public export checks. Gates: fixture loaders `-k incus` 145 passed; `test_incus.py` + `test_fact_call_arity.py` 49 passed; `ruff check .` clean. Left uncommitted on shared `main`.

## lxc (verified batch entry, 2026-12-30)

- Classic LXC (reemote-native, no upstream pyinfra namespace): 12 native enabled leaves (`LxcConfig`, `LxcConfigFile`, `LxcConfigPath`, `LxcContainerInfo`, `LxcContainers`, `LxcSnapshots`, `LxcTemplates`; `attach`, `config`, `container`, `snapshot`, `state`) covering every fact and operation in `lxc.__all__`; `check_namespace.py lxc` OK (0 pending-triage, 0 missing surface). Resume pass verified existing leaves and recorded the missing batch entry without regenerating cases.
- Compound reads self-wrap in `sh -c <quoted>` so `sudo`/`doas` elevate the whole payload: `LxcConfig` resolves `lxc-config lxc.lxcpath` (default `/var/lib/lxc`) and `cat`s `<path>/<name>/config` rather than unsupported `lxc-info -c 'lxc.*'`; `LxcConfigFile` gates on `test -e` and emits `#reemote-lxc-config\n` before body. `LxcContainers` runs exact `lxc-ls -f -F NAME,STATE,IPV4,AUTOSTART -1` (no `--line-break`) and tolerates nonzero unprivileged exit stdout.
- Config-mutating ops (`config`, `container`) upload via `LxcConfigUploadCommand` (unprivileged `TransferCommand`, spool `/tmp/reemote-lxc-config-<sha1>...`) then elevated `LxcConfigInstallCommand`; `attach` renders verbatim after `--` with optional numeric `-u UID`; `snapshot` create is stateless auto-named (`lxc-snapshot -n <name>`) and delete reads `LxcSnapshots`. Elevation via case/manifest `elevated` (`_sudo`/`_su`/`_doas`); `exception:` asserts body-time `ValueError`s only (lazy `.shell()` UID errors stay in pytest).
- Pytest deduplication (`tests/modules/lxc/test_lxc.py`): retains SimulatedHost seam copy/mutation and `send_command` mutators, `run_shell_privileged` flag routing and exit-127/privilege error propagation, `.command()`/`.shell()` validation, upload/descriptor contracts, private transform helpers, unknown `**kwargs` absorption, `planning=True` missing-tool fallback, multi-step `run` convergence and public exports. Gates on resume: fixture loaders `-k lxc` 150 passed; `test_lxc.py` + `test_fact_call_arity.py` 66 passed; ruff clean. Left uncommitted.

## step_ca (verified batch entry, 2026-12-31)

- Smallstep certificate authority module (reemote-native, no upstream pyinfra namespace): 11 native enabled leaves, 75 YAML cases. Facts (22): `StepCaVersion` (4), `StepCliVersion` (4), `StepCaInitialized` (4), `StepCaConfig` (5), `StepCaCertInfo` (5). Operations (53): `ensure_user` (6), `install_binaries` (7), `ensure_directories` (4), `initialize_ca` (13), `configure_service` (6), `ensure_provisioner` (17). Manifest inserted between `snap.*` and `systemd.*`; `check_namespace.py step_ca` OK (facts enabled=347 alias=24 disabled=38; operations enabled=275 alias=2 disabled=24; pending-triage=0).
- Protected reads (`StepCaInitialized`/`StepCaConfig`/`StepCaCertInfo`) self-wrap their `if`/`case` compounds in `sh -c <quoted>` and retry denied login-user reads through `run_shell_privileged_auto`; fixture `shell_results` key is `sudo sh -c '<quoted command>'` (written as a YAML explicit block key `? |-`). Fact YAML `output` values `yes`/`no` must be quoted to stay strings, and multiline outputs/unit content use `|` block scalars for exact trailing newlines.
- Op fact-stub keys are canonical: `step_ca._StepGroup group=step`, `step_ca._StepUser user=step`, `step_ca._StepDirectory path=...`, `step_ca._StepFileStats path=...`, `step_ca._StepUnit path=...`, `step_ca._StepService service=step-ca.service`, `step_ca.StepCaInitialized config_path=...`, `step_ca.StepCaConfig config_path=...`, plus bare `step_ca.StepCaVersion`/`step_ca.StepCliVersion`. Descriptive `reason` strings are exact (`group will be created; user will be created`, `CA is already initialized`, `step-ca.service configuration will be reconciled`, `provisioner acme will be added`, etc.).
- Harness limitation: YAML sequences load as Python `list`, never `tuple`, so `ensure_directories` `_StepDirectory`/`_StepFileStats` tuple equality cannot express the fully-reconciled no-op branch; every unique directory yields a reconcile command in fixture cases and the no-op stays in pytest. Validation `ValueError`s and host-state `OperationError`s are both op-body raises and covered via `exception:`.
- Pytest deduplication (`tests/modules/step_ca/test_step_ca.py`): rewritten from 25 test functions to 16 (fixture-expressible parser cases, rendered-descriptor tests, validation loops and canned retry tests deleted); kept Class C only: parse `JSONDecodeError`/`TypeError` on invalid JSON/non-objects, SimulatedHost fact seams and copy semantics, `PrivilegeUnavailableError` -> `CommandError` without elevation, `_unit_content` `%`/`$` escaping, SimulatedHost op mutator convergence (`send_command`), fully-reconciled `ensure_directories` no-op, unknown `**kwargs` absorption, `OperationError` not `ValueError`, `gather_fact` fan-out, multi-step `run` dry/apply/repeat convergence and public exports. Gates: fixture loaders `-k step_ca` 75 passed; `test_step_ca.py` + `test_fact_call_arity.py` 40 passed; `ruff check .` clean. Left uncommitted on shared `main`.

## systemd_journald (verified batch entry, 2026-12-31)

- Reemote-native module (no upstream pyinfra namespace): 11 native enabled leaves, 104 YAML cases (46 fact + 58 op). Public facts (4): `JournaldConfig` (6), `JournaldDiskUsage` (11), `JournaldStorageMode` (12), `JournaldVerifyStatus` (6); private probe facts with explicit submodule targets: `systemd_journald._JournaldDropin` (5, `target`: `systemd_journald.systemd_journald._JournaldDropin`), `systemd_journald._JournaldPersistentDirectory` (6, same target pattern). Operations: `config` (20), `persistent` (13), `vacuum` (20), `rotate` (3), `flush` (3). Manifest blocks inserted after `systemd.SystemdVersion` (facts) and `systemd.tmpfiles` (operations); `check_namespace.py systemd_journald` OK (facts enabled=353, operations enabled=280, pending-triage=0).
- Fact recipes: `JournaldConfig`/`JournaldDiskUsage`/`JournaldStorageMode`/`JournaldVerifyStatus` all expose `COMMAND` strings; add explicit `command:` per case to avoid the no-command warning. `JournaldStorageMode.COMMAND` contains the literal marker printf with `\\n`; `JournaldVerifyStatus.parse` matches only the exact marker line. `_JournaldDropin.command(path)` is callable so fixture `arg: [<path>]` binds it; raw body output uses `|` block scalar (marker-only empty file yields `""`, marker without trailing newline yields `None`). `_JournaldPersistentDirectory.parse` returns a tuple JSON-round-tripped to a list (`"755 root root"` -> `["0755", "root", "root"]`).
- Op recipes: `config` fact key is `systemd_journald._JournaldDropin path=<dropin path>` (space in path or single quote stays literal inside the key string); spool path is `/tmp/reemote-journald-<sha1(dest)[:16]>/journald.conf`; upload normalizes to `{command_type, content, dest}` and is never shell-elevated, while install/remove/restart/directory/maintenance render `sudo`/`su -c`/`doas -n` wrappers under case-level `elevated: true` + `_sudo`/`_su`/`_doas`. `settings` tuple-of-pairs coerces from YAML lists; duplicate keys last-wins and sorted rendering. Validation ValueErrors in `config` and `vacuum` occur before fact reads, so `exception:` cases carry `facts: {}`. `persistent` uses bare `systemd_journald.JournaldConfig` + `_JournaldPersistentDirectory` + composite persistent dropin key; managed spool is `/tmp/reemote-journald-3c3e36f7551acec1/journald.conf`.
- Harness limitation: `persistent(enabled=True)` compares `_JournaldPersistentDirectory` against the tuple `("2755", "root", "systemd-journal")`, but YAML facts decode as a list, so the already-correct-directory no-op branch cannot be expressed in fixtures and stays in pytest (SimulatedHost convergence tests). Override `ValueError` cases seed all three facts and are fixture-covered.
- Pytest deduplication (`tests/modules/systemd_journald/test_systemd_journald.py`): 55 -> 36 collected tests; deleted fixture-superseded parser/transport/validation tests (disk usage parser, storage mode parser, verify parser, canned transport tests, invalid settings, later-dropin override, vacuum time/files validation, rotate/flush command checks), narrowed transport tests to SimulatedHost seam-only checks, replaced rotate/flush test with `test_operations_absorb_unknown_kwargs` covering all 5 ops. Kept Class C: SimulatedHost fact seams/copy isolation, descriptor rendering/elevation (`sh -n` syntax, local stub escalation), `send_command` mutators/convergence, pure `_parse_config`/`_render_config`/`_dropin_path`/`_parse_size`, gather_fact fan-out, end-to-end run dry/apply and exports. Gates: fixture loaders `-k systemd_journald` 104 passed; `test_systemd_journald.py` + `test_fact_call_arity.py` 60 passed; `ruff check .` clean. Left uncommitted on shared `main`.

## sysctl_d (verified batch entry, 2026-12-31)

- Reemote-native module (no upstream pyinfra namespace): 7 native enabled leaves, 63 YAML cases (15 fact + 48 op). Facts: `SysctlDropInFiles` (5), `SysctlDropInConfig` (7), `SysctlEffective` (3). Operations: `file` (16), `setting` (15), `reload` (8), `prune` (9). Manifest blocks appended at end of `facts`/`operations`; `check_namespace.py sysctl_d` OK (facts enabled=359 alias=24 disabled=38; operations enabled=286 alias=2 disabled=24; pending-triage=0).
- Fact recipes: composite fact keys carry defaulted kwargs, e.g. `sysctl_d.SysctlDropInConfig file_path=/etc/sysctl.d/50-network.conf`, `sysctl_d.SysctlDropInFiles path=/etc/sysctl.d`, `sysctl_d._SysctlDropInContent path=...`, bare `sysctl_d._BusyboxSysctl`. `SysctlDropInConfig` raw read emits `#reemote-sysctl-d-content\n` marker then body; absent/unreadable retries use `shell_results` keys: `sudo <raw command>` for the unreadable marker retry, and the generated `if [ -e <dir> ]; then [ -x <dir> ] || printf "#reemote-sysctl-d-path-hidden\n"; ... fi` compound (walking parents up to `/`) for hidden-parent absent files. `_SysctlDropInContent` parses marker-only as `""`, empty output as `None`, trailing newline on the unreadable marker suppresses the retry (parses `{}`); raw fact exceptions stay in pytest (no fact-harness `exception:` support).
- Op recipes: descriptors — `SysctlDFileUploadCommand` (`TransferCommand`, normalizes to `{command_type, content, dest}`, never shell-elevated; spool `/tmp/reemote-sysctl-d-<sha1(dest)[:16]>/sysctl.conf`), `SysctlDFileInstallCommand`/`SysctlDFileRemoveCommand`/`SysctlDReloadCommand` (`Command` subclasses, `.shell()` strings; `sh -c '...'` forms quote with `shlex`). Case-level `elevated: true` plus `_sudo`/`_doas` renders `sudo`/`doas -n` on install/remove/reload only. `SysctlDropInConfig` takes YAML `arg: {file_path: ...}`; `SysctlDropInFiles` repeats per path. `file` no-op gate requires BOTH `SysctlDropInConfig` equality AND `SysctlDropInFiles` listing containing the path; removal reload picks backend from `_BusyboxSysctl` (`false` -> `sysctl --system`, `true` -> busybox precedence loop). `setting` yields upload/install/reload slices (`apply: false` drops reload); no-op absent-key removal keeps absent config `{}`. `reload` honours explicit `busybox: true/false` (skips `_BusyboxSysctl` probe) or probes when omitted. `prune` allowlist reads `SysctlDropInFiles` + `_BusyboxSysctl`; `apply: false` emits only removals.
- Pytest deduplication (`tests/modules/sysctl_d/test_sysctl_d.py`): 36 -> 18 collected tests. Deleted fixture-expressible parser/descriptor/transport/validation tests and narrowed the rest; kept Class C only: SimulatedHost fact seams (`SysctlDropInFiles`/`SysctlDropInConfig`/`SysctlEffective` with copy isolation), private `_SysctlDropInContent` empty/absent/unreadable/elevated-retry/both-tier `PermissionError`, `_BusyboxSysctl` probe seam + single-shell transport, busybox precedence loop structure, upload descriptor hashability/non-shell and `send_command` `mkdir -p` upload seam, SimulatedHost file upload/install/reload convergence and `unknown_option=True` kwargs absorption, simulated busybox reload precedence, prune simulated removal convergence with probed busybox backend, simulated system reload precedence/masking, `run` dry/apply lockstep idempotence, `gather_fact` fan-out. Gates: fixture loaders `-k sysctl_d` 63 passed; `test_sysctl_d.py` + `test_fact_call_arity.py` 42 passed; `ruff check tests/modules/sysctl_d/test_sysctl_d.py` clean. Left uncommitted on shared `main`.
## sysctl (verified batch entry, 2026-12-31)

- Reemote-native module (no upstream pyinfra namespace; manifest held only disabled `server.Sysctl`/`server.sysctl` aliases): 5 native enabled leaves, 58 YAML cases. Facts (18): `Sysctl` (10), `SysctlFile` (5), `SysctlFiles` (3). Operations (40): `setting` (25), `conf` (15). Manifest blocks inserted between `step_ca.*` and `systemd.*`; `check_namespace.py sysctl` OK (facts enabled=359, operations enabled=286, pending-triage=0).
- Fact recipes: `Sysctl.COMMAND` parses `=` and BSD `:` rows, int-coerces whitespace-separated simple tokens (lists on multi-word/tab), keeps punctuated values raw, ignores rows without a separator, empty output -> `{}`, and quotes metacharacter keys; `command(keys=None)` via `arg: {keys: [...]}`. `SysctlFile.command(path)` marker `#reemote-sysctl-file\n` (body after marker; empty existing -> `""`; absent or marker-without-newline -> `None`). `SysctlFiles.COMMAND` marker `#reemote-sysctl-files <path>`, textual values (no int coercion), comments skipped, last wins, present empty file -> `{}`, empty output -> `{}`.
- Op recipes: fact-stub keys are bare `sysctl.Sysctl` and `sysctl.SysctlFile path=<path>`. Spool path is `/tmp/reemote-sysctl-<sha1(dest)[:16]>/sysctl.conf` (e.g. `/etc/sysctl.conf` -> `4bac2aa6ea0d0640`, `/etc/sysctl.d/99-reemote.conf` -> `5695ce26790159dc`); upload normalizes to `{command_type: SysctlFileUploadCommand, content, dest}` and is never shell-elevated, while install (`sh -c 'mkdir -p <parent> && cp <spool> <dest> && chown root:root <dest> && chmod 0644 <dest> && (! command -v restorecon ... || restorecon <dest>) && rm -rf <spool_dir>'`), reload (`sysctl -p <path>`) and set (`sysctl -w <key>=<value> [|| true]`) elevate via case-level `elevated: true` + `_sudo`/`_su`/`_doas`. `setting` reasons join runtime and persistence clauses with `"; "`; `settings` tuple-of-pairs coerces from YAML lists; `value` list coerces (list spelling normalizes like the string); `conf` duplicate keys reconcile last-wins.
- Pytest deduplication (`tests/modules/sysctl/test_sysctl.py`): 1304 -> 827 lines, 34 test functions plus `CannedShellHost` removed. Kept Class C only: pure `_normalize_value`/`_parse_conf`/`_edit_conf`/`_spool_path`, SimulatedHost fact seams/copy/`gather_fact`, descriptor structural contracts (non-shell transfer, install chain ordering, hashability), `op()` hashability errors and unknown `**kwargs` absorption, `send_command` seam mutators, multi-step `run`/`run_prepare`/`run_apply` convergence and `DeterminismError`, exports.
- Gates: `check_namespace.py sysctl` OK; fixture loaders `-k sysctl` 125 passed, 1 skipped (our 58 cases plus pre-existing `server.Sysctl`/`sysctl_d.*` cases); `tests/modules/sysctl/test_sysctl.py` 43 passed; `tests/core/test_fact_call_arity.py` 24 passed; `ruff check` clean. Left uncommitted on shared `main`.

## systemd_networkd (verified batch entry, 2026-12-31)

- Reemote-native module (no upstream pyinfra namespace; zero prior manifest entries): 8 native enabled leaves, 65 YAML cases (24 fact + 41 op). Facts: `NetworkdConfig` (4), `NetworkdLinks` (11), `NetworkdUnitFile` (5), `NetworkdUnits` (4). Operations: `network_unit` (23), `link_state` (8), `reconfigure_links` (6), `reload` (4). The four exported descriptor classes and two TypedDicts in `__all__` are not facts/operations and get no leaves. Manifest blocks inserted after `systemd_journald.*`; `check_namespace.py systemd_networkd` OK (facts enabled=363 alias=24 disabled=38; operations enabled=290 alias=2 disabled=24; pending-triage=0).
- Fact recipes: `NetworkdUnits`/`NetworkdLinks`/`NetworkdConfig` expose `COMMAND` (declare the same plain-scalar `command:` per case to avoid the no-command warning; the harness seeds both declared and computed so the command string is not actually pinned — structural COMMAND tests stay in pytest). Marker rows split with `rpartition(" ")` so a spaced path keeps its mode column; `mode` strings must be YAML-quoted (`'644'`). `NetworkdUnitFile.command(path)` is callable: use `arg: {path: ...}`; absent/marker-without-newline -> `null`, empty existing -> `''`, body kept verbatim after `#reemote-systemd-networkd-unit\n`. `NetworkdLinks` JSON is an object with `Interfaces`; `Flags` numeric > `FlagsString` tokens > sysfs `#reemote-systemd-networkd-link-flags <name> <flags>` rows; malformed/bare-list/empty -> `{}`; `Index` bools read `null`; `PrefixLength` bool drops the `/len` suffix.
- Op recipes: `network_unit` fact key is `systemd_networkd.NetworkdUnitFile path=/etc/systemd/network/<name>` (`null` for missing, exact text for present); spool is `/tmp/reemote-systemd-networkd-<sha1(dest)[:16]>/<basename>` (e.g. `20-eth0.network` -> `bf27455dab7f974a`). Upload normalizes to `{command_type: NetworkdFileUploadCommand, content, dest}` and is never shell-elevated; install is `sh -c 'mkdir -p /etc/systemd/network && cp <spool> <dest> && chmod 0644 <dest> && rm -rf <spool_dir>'` and remove is `rm -f <quoted path>`. Reload chains only for `.network`/`.netdev` writes/removals with `reload=True`; `.link` never reloads. Filename/content `ValueError`s are op-body raises before/after the fact read: filename errors need no facts, `requires content` needs the `null` fact seed. `link_state` seeds bare `systemd_networkd.NetworkdLinks` with minimal `{iface: {up: bool}}` records and raises op-body `OperationError` for unknown interfaces. Case-level `elevated: true` + `_sudo`/`_su`/`_doas` renders `sudo`/`doas -n`/`su -c` wrappers on install/remove/networkctl only.
- Pytest deduplication (`tests/modules/systemd_networkd/test_systemd_networkd.py`): ~35 test functions removed; kept Class C only: structural `COMMAND` glob/marker contracts, `bash -n` syntax check, dict key-order assertion (JSON round-trip cannot check order), SimulatedHost seams and copy isolation, exit-127 `CommandNotFoundError`, upload descriptor non-shell/`__str__`/hashability/`transfer()` mkdir, `_spool_path` determinism, unknown `**kwargs` absorption for all 4 ops, `run`/`run_prepare`/`run_apply` convergence, `gather_fact` fan-out, exports and `op()` hashability/meta-param checks.
- Gates: fixture loaders `-k systemd_networkd` 65 passed; `test_systemd_networkd.py` + `test_fact_call_arity.py` 44 passed; `ruff check` clean. Left uncommitted on shared `main`.

## tailscale (verified batch entry, 2026-12-31)

- Reemote-native module (no upstream pyinfra namespace; manifest held zero prior `tailscale.*` entries): 8 native enabled leaves, 81 YAML cases (31 fact + 50 op). Facts: `TailscaleStatus` (13), `TailscaleIPs` (6), `TailscalePrefs` (7), `TailscalePeerCount` (5). Operations: `ensure_authenticated` (12), `configure_node` (16), `ensure_connection_state` (11), `configure_ip_forwarding` (11). Manifest blocks appended at end of `facts`/`operations`; `check_namespace.py tailscale` OK (facts enabled=367 alias=24 disabled=38; operations enabled=294 alias=2 disabled=24; pending-triage=0).
- Fact recipes: all four facts read JSON via string `COMMAND` (`tailscale status --json` for Status/IPs/PeerCount, `tailscale debug prefs --json` for Prefs); elevated reads (`arg: {sudo/su/doas: true}`) require declared `command:` equal to the hosted wrapper string (`sudo ...`, `su -c '...'`, `doas -n ...`) so the fact-harness primary-command assertion passes; nonzero elevated exit still parses stdout, and `sudo: command not found` stderr stays Unknown rather than CommandNotFound (fixture case) while 127/CLI-absent error mapping stays in pytest (fact harness has no exception assertion). Normalized fields filter wrong types (Unknown/empty/[]/false), non-string IPs/routes, reject string booleans, preserve raw U+2028 in DNS names (YAML double-quoted escape, round-trip verified).
- Op recipes: fact stub key for elevated-aware reads is composite `tailscale.TailscaleStatus doas=False, su=False, sudo=False` (or with the matching flag True), same style for `tailscale.TailscalePrefs ...`; `configure_ip_forwarding` reads bare `sysctl.Sysctl`. `ensure_authenticated` yields un-elevated `TailscaleAuthUploadCommand` normalized to `{command_type, auth_key, dest}` (spool `/tmp/reemote-tailscale-auth-<sha256(auth_key)[:16]>/authkey`) followed by `TailscaleAuthenticateCommand.shell()` (`sh -c 'tailscale up --authkey=file:<spool> ...; rc=$?; rm -rf -- <spool_dir>; exit $rc'`, never key in argv); case-level `elevated: true` + `_sudo`/`_su`/`_doas` renders `sudo sh -c '...'`, nested-quoted `su -c 'sh -c ...'` and `doas -n sh -c '...'` on the authenticate command only. `configure_node` compares only requested non-None prefs via `TailscaleSetCommand`, folds implicit `0.0.0.0/0,::/0` routes when exit-node is effectively enabled, quotes hostile route flags, and reasons list changed internal keys (`advertise_routes`, `advertise_exit_node`, `accept_routes`, `accept_dns`, `shields_up`, `ssh_enabled`). `configure_ip_forwarding` yields `SysctlSetCommand` shells (`sysctl -w ...`, sudo/doas wrapped with `elevated: true`). Op-body `OperationError`s use `exception:`.
- Pytest deduplication (`tests/modules/tailscale/test_tailscale.py`): 20 test functions deleted (fixture-expressible parsers, transport parse tests, op branch matrices, nonzero-exit parse, wrapper-missing-sudo case); kept Class C only: SimulatedHost seams/copy isolation, `gather_fact` order, fact transport exceptions, exit-127/wrapper-error `CommandNotFoundError` mapping, descriptor frozen/hashable and quoting contracts, private `_auth_spool`, secret-spool transfer permissions and cleanup-on-every-exit shell test, plan/log/dry-run redaction, `send_command` seam mutators and multi-step `run` convergence (exit-node route modeling, connection state, forwarding), connection-state example preflight gate via `runpy`, unknown `**kwargs` absorption for all 4 ops, exports/hashability/meta params. Gates: fixture loaders `-k tailscale` 81 passed; `test_tailscale.py` + `test_fact_call_arity.py` 63 passed; `ruff check` clean. Left uncommitted on shared `main`.


### `ufw` native batch (2026-12-31, branch `main`, left uncommitted)

pyinfra has no upstream `ufw` namespace and Phase 3/4 shipped zero `ufw.*`
manifest keys, so all 8 public surfaces are reemote-native enabled leaves:
3 fact leaves (`UfwStatus` 11, `UfwRules` 6, `UfwApplications` 3 = 20 cases)
and 5 operation leaves (`state` 7, `default_policy` 9, `logging` 10, `reset` 2,
`rule` 71 = 99 cases), totalling 119 YAML cases. All 119 cases were pre-verified
in memory via `_run_case` on YAML-round-tripped dicts before writing files.

- Non-fact `__all__` exports (`UfwStatusInfo`, `UfwRule` TypedDicts, the five
  `Ufw*Command` dataclasses, `ufw` submodule) have no fixture leaf of their
  own; their shapes and `.shell()` renderings are pinned through the 3 facts
  and 5 ops, plus retained structural/positional-signature unit tests.
- `allowed_dropped_kwargs: ["ipv6"]` on `ufw.state` only: pins the deliberate
  decision that IPv6 toggle is not a `state` argument (`IPV6=yes` in
  `/etc/default/ufw` is a `files` recipe).
- Two-tier root-read probes in `FixtureHost`: `FixtureHost` sets
  `privilege={"method": "sudo"}`, so `run_shell_privileged_auto` skips the
  `sudo -n true` availability probe and runs `"sudo <command>"` directly.
  Denied-probe YAML cases seed `shell_results` under `"sudo ufw status ..."`
  (and `exit_status: 1, stderr: "sudo: a password is required"`) — `primary_command`
  only asserts membership in `host.ran_shells`, so a failed tier-1 probe still
  passes the command assertion. Missing `sudo` itself (`exit_status: 127`,
  `stderr: "sh: sudo: not found"`) reads as `_DENIED` via `_drop_probe_tool_noise`.
- `UfwRules` fallback (`FILES_COMMAND`): seed the wrapped string
  `f"{UfwRules.FILES_COMMAND} || sudo -n {UfwRules.FILES_COMMAND}"` in
  `shell_results` when `output` has no numbered rows (`Status: inactive`). Use
  a YAML block scalar (`output: |`) or exact `\n` strings for grep -H lines
  because tuple parsing reads whole lines and `comment=` hex. Inactive files
  denial (`Permission denied`) folds to `[]` (`files is _DENIED` branch).
- YAML list for `tuple[int | str, ...]` Union param (`port`, `from_port`):
  `coerce_operation_arguments` leaves a YAML list as a Python `list` (it does
  not tuple-ize inside that Union), so `port: [80, 443]` would render
  `"port [80, 443]"`. Use `"80,443"` strings in fixtures; keep `tuple` port
  normalization in `test_ufw.py` (tuple is hashable for real `op()` calls).
- Fact harness has NO `exception:` catcher: `CommandNotFoundError` (missing
  `ufw`) and `PrivilegeError` (refusal on both tiers) stay in
  `tests/modules/ufw/test_ufw.py` (parametrized over all 3 facts). Operation
  `ValueError` guards all raise inside the generator body and use `exception:`
  with exact `str(e)` (single quotes around `{direction!r}` values).
- `test_ufw.py` deduplicated from 137 collected tests to 40 (64 when run
  together with `test_fact_call_arity.py`'s 24 tests): kept SimulatedHost seam
  copy/mutator/denied-seam tests, `CommandNotFoundError`/`PrivilegeError`,
  `gather_fact` fan-out, `su` command_shell rendering and legacy positional
  dataclass signature, `_rule_to_tuple_line` serializer round-trip,
  `**kwargs` absorption across all 5 ops, tuple port normalization, and
  end-to-end `run_prepare`/`run_apply`/`run` convergence, lockstep and dry run.
  Full loader run and `ruff check .` green. No reemote library defects found.

## wireguard (verified batch entry, 2026-12-31)

- Reemote-native module (zero prior `wireguard.*` manifest entries, no upstream pyinfra leaf dirs): 16 native enabled leaves, 168 YAML cases (91 fact + 77 op: public facts 48 + private facts 43 = 91; ops `install_wireguard` 8, `ensure_keypair` 14, `configure_interface` 22, `sync_peers` 18, `manage_service` 15 = 77). Public fact leaves: `WireguardInterfaces` (9), `WireguardPublicKey` (10), `WireguardPeers` (11), `WireguardServiceState` (8), `WireguardConfig` (10). Private probe fact leaves registered with `"target": "wireguard.wireguard.<Class>"`: `_WireguardInstalled` (4), `_WireguardForwarding` (4), `_WireguardConfigTemplate` (8), `_WireguardFileMetadata` (10), `_WireguardKeyFile` (11), `_WireguardPeerConfigChecksum` (6). Non-fact `__all__` symbols (`WireguardPeerConfig` dataclass, `WireguardPeerInfo` TypedDict, `Wireguard*Command` descriptors, `wireguard` submodule) get NO leaves (tailscale precedent). Manifest entries appended at end of `facts`/`operations` preserving `json.dumps(indent=2) + "\n"`; `pending-triage=0`; all 168 cases pre-verified in memory via `_run_case` on YAML-round-tripped dicts before writing.
- `fact_kwargs_str` composite-only stubs pin exact fact forwarding: seeding ONLY composite keys (no bare `wireguard.<Fact>` key) makes `FixtureFactCache.get` raise `KeyError` on any arg/kwarg mismatch or unexpected extra fact read. Ops pass `sudo=ctx.sudo, su=ctx.su, doas=ctx.doas` to `_WireguardKeyFile` and `_WireguardPeerConfigChecksum`, whose `process` signatures have NO defaults for `sudo/su/doas` — stub keys must include `doas=False, interface=..., su=False, sudo=False` even when unelevated (helper kwargs overrides must spread the full flag dict, not partial `{doas: True}`). Facts read unelevated (`manage_service` reads `WireguardServiceState` with only `interface` -> bare key or `interface=wg0`).
- Elevated fact `command:` strings: for `COMMAND`-constant facts (`WireguardInterfaces`, `_WireguardInstalled`, `_WireguardForwarding`) the harness binds `fact_cls.command(*args, **kwargs)` for primary command unless `command:` is declared — declaring the exact wrapped shell (`(await FixtureHost()._build_privileged_command(raw, sudo=...))[0]`) and seeding it works for all facts; `sh -c <shlex.quote(...)>` self-wrapping is required because `WireguardInterfaces.COMMAND` and config/template commands are compound `sh -c`/`||` strings. Fact harness has NO `exception:` support (`command()` invalid-interface `ValueError`, `PrivilegeError`, `check=True` `CommandError` stay in pytest); YAML `mode` is decimal `384` (`0o600` unquoted in YAML 1.1 loads as string `'0o600'`). `_WireguardConfigTemplate` returns masked template strings (`PrivateKey = @REEMOTE_PRIVATE_KEY@` or `@REEMOTE_PRIVATE_KEY_MISMATCH@`); `WireguardConfig` YAML uses `output: |` literal block scalars so marker-only (`#reemote-wireguard-config\n`) strips to `""` (list output joins without trailing newline and would miss `MARKER + "\n"`).
- `configure_interface` is spool-and-install: `WireguardConfigUploadCommand` (a `TransferCommand` subclass with NO `.shell()`) normalizes to `{command_type, content, dest}` unwrapped even with `elevated: true`, followed by `WireguardConfigInstallCommand.shell()` wrapped via `command_shell` (`sudo sh -c '...'`, nested-quoted `su -c` etc.). `expected_cmds` helper built `OpContext` with matching `sudo/su/doas` and called `util.parse_commands(descs, ctx=ctx, elevated=elevated)` — note `expected_cmds` must pass `sudo/su/doas` matching `_sudo/_su/_doas` because `parse_commands` wraps `.shell()` when `ctx.sudo`/`elevated` applies. Keep `PrivateKey = <base64>` replacement exact (`CONFIG.replace(f"PrivateKey = {PRIVATE_KEY}", "PrivateKey = @REEMOTE_PRIVATE_KEY@")`); replacing bare `PrivateKey` produced `PrivateKey = PrivateKey = ...` and corrupted peer parsing.
- Pytest deduplication (`tests/modules/wireguard/test_wireguard.py`): 138 -> 134 collected (-9 duplicate functions, +5 parametrized `**kwargs` absorption tests). Deleted single-pass fixture-expressible op/parse/privilege-forwarding tests (9 functions); narrowed 5 mixed tests to SimulatedHost seams and `check=True` `CommandError`. Kept Class C: real privilege builder `sh -n` syntax + run-as token checks, real local shell execution (awk key masking/mismatch/missing-keyfile, atomic keypair `ln` no-replace, inline-key config install & cleanup on 5 failure modes, upload spool ownership/mode/symlink transfer guards, syncconf spool dir/mode beside config), `PrivilegeError`/`CommandError` transport propagation and secret redaction in error strings, invalid-interface `command()` `ValueError`, private `_render_config`/`_parse_config_peers` helpers, descriptor hashability/lazy `.shell()` `ValueError`/`not hasattr(upload, "shell")`, SimulatedHost copy/mutator multi-step convergence, `op()` `UnhashableArgumentError`, `run_prepare`/`run_apply`/`run` dry-run secret-free convergence, `wireguard_config.py` example secret-redaction smoke (`runpy`), exports. Gates: `check_namespace.py wireguard` OK; scoped loaders `-k wireguard` 168 passed; module pytest + `test_fact_call_arity.py` 158 passed; `ruff check .` clean. Left uncommitted on shared `main`.
