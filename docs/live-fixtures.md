# Live Fixtures

Live fixtures run reemote fact and operation scenarios against real SSH servers instead of the offline fixture simulator. They live under `tests/fixtures/live/`, are driven by `reemote-testing` (`reemote_testing.live`), and never run during bare `pytest -q` because `tests/fixtures` is listed in `norecursedirs` in `pyproject.toml`.

Live scenarios serve two purposes:

- **Direct validation** of a scenario on real machines over SSH (`run` or the live pytest adapter), checking convergence and pass-2 idempotence on each target family.
- **Offline fixture harvesting** (`harvest`): recording pass-1 shell output and facts on a real machine, building an offline YAML fixture candidate, and accepting it **only** if it passes differential replay through the real offline test factories. Verified candidates are spooled to `.cache/live-captures/` and promoted by a human into `tests/fixtures/modules/`.

## Safety model

- **Real SSH hosts only.** Inventory entries must use the SSH connector. Non-SSH connectors (for example `docker`) are refused at load time.
- **Explicit inventory on the CLI.** Both `run` and `harvest` require `-i` / `--inventory`. Omitting it is an argparse usage error (exit code `2`). A missing or invalid inventory, a non-SSH entry, an invalid `--family`, or a scenario schema error also exits `2`.
- **Safety tiers.** Every scenario declares `tier: isolated` or `tier: system-wide`.
  - `isolated` scenarios touch only scenario arguments and `${RUN_DIR}` (`/tmp/reemote-live-<run_id>`), which the session removes on exit on a best-effort basis.
  - `system-wide` scenarios (package installs, service changes, crontab changes) require `--allow-system-wide` on the CLI or `--live-allow-system-wide` in pytest. The gate is checked **before any scenario executes**: on the CLI it exits `2`; in pytest `pytest_runtestloop` raises a usage error (exit code `4`) listing every offending scenario and runs nothing.
- **Quarantine and timeouts.** Preflight failures, teardown failures, and scenario timeouts quarantine the host; later scenarios on that host report `quarantined` or `blocked` without running their operations.
- **Exit codes for `run` and `harvest`:**
  - `0`: `failed_pairs == 0` and no quarantined hosts. Selecting zero matching scenarios or zero hosts is a clean no-op that exits `0` and prints an explicit notice (`scenarios_selected: 0`). Pass `--require-executed` to exit `1` when `executed_pairs == 0` instead.
  - `1`: one or more failed pairs, teardown failures, or quarantined hosts (also `--require-executed` with zero executed pairs).
  - `2`: usage, configuration, inventory, schema, or unflagged `system-wide` tier error.

Use disposable or rebuildable test VMs for `system-wide` runs.

## Running live scenarios from the CLI

From the repository root, with `reemote-testing` installed from the pinned dev group:

```bash
# Offline validation of manifest and scenario schemas (never touches network):
uv run python -m reemote_testing.live validate

# Run isolated scenarios for one module on one host:
uv run python -m reemote_testing.live run -i inventory.json \
  --module files -k regular --host dev-ubuntu26

# Include system-wide scenarios explicitly:
uv run python -m reemote_testing.live run -i inventory.json \
  --module apt --allow-system-wide --require-executed
```

Useful `run` filters (also accepted by `harvest`):

| Flag | Meaning |
| --- | --- |
| `-i`, `--inventory` | Required path to the JSON SSH inventory. |
| `--module` / `--attr` | Repeatable module namespace and attribute (fact or op name) filters. |
| `--kind` | `facts` or `operations`. |
| `-k` | Substring filter on scenario id. |
| `--family` | Repeatable OS family filter: `Ubuntu`, `RedHat`, `Alpine`. |
| `--host` / `--tag` | Repeatable host-name glob or tag filters. |
| `--preflight` | Run preflight on all selected hosts up front. |
| `--report-json` / `--junitxml` | Write a redacted JSON report and/or JUnit XML. |
| `--timeout` | Per-step timeout override in seconds. |

## Pytest interface

Point pytest explicitly at `tests/fixtures/live` (or a specific test file) and pass `--live-inventory`:

```bash
uv run pytest tests/fixtures/live -q --live-inventory inventory.json
```

Pytest options:

- `--live-inventory` (fallback env `REEMOTE_LIVE_INVENTORY`) — arming inventory path. Without it, tests are clean no-ops: they pass without opening sockets and print `LIVE FIXTURES NOT ARMED`, plus session counters (`selected_hosts`, `executed_pairs`, `passed_pairs`, `failed_pairs`, `not_applicable_pairs`, `skipped_pairs`).
- `--live-allow-system-wide` (fallback env `REEMOTE_LIVE_ALLOW_SYSTEM_WIDE=1`) — required before any `system-wide` case may run while armed.
- `--live-family` (repeatable) and `--live-host` (repeatable) — narrow target hosts.
- `--live-capture` / `--no-live-capture` — write redacted diagnostic bundles on live failures. Default is **on** (`True`).

One YAML scenario file maps to one pytest test id. When multiple selected hosts match a scenario's `families`, the test passes only if every matching host passes; the assertion message breaks down per-host results and includes the diagnostic bundle path for failures.

## Failure diagnostic bundles

Capture-enabled live runs write redacted failure bundles when a scenario fails. On the CLI, `run` writes them only when `--capture` is passed; `harvest` enables capture (and therefore failure bundles) by default and can disable bundle writing with `--no-capture`. Pytest writes them by default via `--live-capture`.

The default spool root is `.cache/live-captures/<utc-timestamp>/`; pass `--capture-dir DIR` to choose a specific spool directory (when `--capture-dir` is set, that directory itself is used as the spool root). Spool directories under a `tests/` tree are refused with exit code `2` so raw captures can never land inside collected fixture directories. `.cache` is gitignored and is never imported by pytest or CI.

Layout:

```text
.cache/live-captures/<utc-timestamp>/
  verified/                       # candidates that passed both replay stages
    <module>.<attr>__live_<case>.yaml
    promotion.json                # index with verified: true and promotion hints
  rejected/                       # candidates that failed replay or pre-checks
    <name>.diagnostic.json
  refused/                        # metadata-only refusal markers (private key material)
    <name>.refused.json
  failures/                       # redacted bundles from failed live scenarios
    <scenario_id>__<host>.json
  harvest-report.json             # summary counts and file lists
```

A failure bundle records the scenario id, host, family, tier, phase, error type and message, traceback tail, pass-1 and pass-2 summaries, fact result, scenario definition, recorded `_run_shell` commands with exit statuses/stdout/stderr, transfers, preflight results, and privilege settings (redacted). `ScenarioReport.capture_path` and the pytest failure message point to this file.

### Secret redaction and private-key refusal

Before any bundle, candidate, report string, or stdout message is written, `redact` replaces every inventory secret (passwords, passphrases, `sudo_password`, `su_password`, and other password-like fields of length >= 4) and its base64 encoding with `***REDACTED***`. Private key blocks matched by the redaction pattern are replaced with `***REDACTED PRIVATE KEY***`.

A stricter guard runs **before** partial redaction: if a payload or serialized file contains inventory private key material or a `-----BEGIN ... PRIVATE KEY-----` header, it is **refused** rather than partially scrubbed. A refused failure bundle is not written (`capture_path` is `None` and a note is appended to session close errors); a refused candidate produces only a metadata-only marker in `refused/`.

Bundles are intended to be safe to attach to bug reports, but always review them before publishing.

## Harvesting offline candidates (`harvest`)

`harvest` runs live scenarios exactly like `run` (with capture enabled by default), then runs the offline differential replay gate and writes the spool layout above:

```bash
uv run python -m reemote_testing.live harvest \
  -i inventory.json --module files --attr File -k regular \
  --capture-dir .cache/live-captures/manual-sample
```

### How capture works

- Hosts are `RecordingHost` instances (subclasses of `Host` with no simulator seam stores). They delegate all transport and privilege-escalation behavior to the real `Host` implementation and record the exact `_run_shell(shell)` strings sent, including elevated wrapper command strings (not just the credential-free `safe` rendering).
- Recording is active **only** inside a pass-1 window (operation pass 1 or fact `process` call). Setup, pass 2, postcheck oracles, teardown, and session cleanup run with recording paused.
- Operations also run pass 1 with `RecordingFactCache` (`FactCache` subclass). It records a JSON-normalized value on **every** `get` call (including memoized cache hits) using the canonical `fact_kwargs_str` / `fact_composite_key` formatters shared with the offline harness. Emitted `facts` include both flat composite keys and consolidated nested `{fact_name: {kwargs_str: value}}` maps so keyed lookups never shadow one another.

### Candidate contents

Fact candidates carry portable `arg` (expanded `${RUN_DIR}` mapped to `/tmp/reemote-fixture-live`), `command` (primary command computed with `_primary_command` on the expanded live arg and mapped to the portable path), verbatim `output` stdout plus non-zero `exit_status` / non-empty `stderr` when applicable, remaining shells in `shell_results`, normalized `fact`, and a `capture:` provenance block.

Operation candidates are built from **pass 1 only** (never pass 2) and carry JSON-serializable `args`/`kwargs` (portable paths, `"io:..."` string buffers, top-level scenario `sudo`/`su`/`doas`/`env` hoisted to `_sudo`/`_su`/`_doas`/`_env` inside `kwargs`), `facts`, direct-shell `shell_results`, `commands` (pass-1 normalized commands, mapped to portable paths), `elevated: true` for elevated runs, non-empty `reason`, and `time` (ISO pass-1 start timestamp) when datetime values or clock-sensitive stamps are involved.

### Differential offline replay gate

Candidates are buffered in memory during the live async loop. Replay runs **synchronously after `asyncio.run(...)` returns** because offline test factories call `asyncio.run(...)` internally (calling `replay_candidate_snapshot` or `process_pending_candidates` on a running event-loop thread raises `RuntimeError`; running replay in a worker thread via `asyncio.to_thread` is supported).

For each candidate, replay:

1. Writes only `candidate.yaml` into a fresh temporary `candidate/<module>/<attr>/` directory.
2. Builds the real offline test class with `make_fact_tests` or `make_operation_tests` and runs the generated method via `tc.run(result)` with a `unittest.TestResult()`, requiring success and zero skips, errors, or failures. This enforces exact command strings, `FixtureFactCache` completeness, `parse_commands` equality, `reason` equality, and `freeze_time` semantics.
3. Checks differential equivalence with the live run: portable candidate `fact` equals portable live `fact` (facts), and portable `commands` and `reason` plus offline `ctx.changed` equal live pass-1 values (ops).

Candidates are pre-rejected before replay (and written to `rejected/` with diagnostics) for:

- `replay_conflict`: the same shell string ran more than once in the window with differing results.
- `expect_exception_not_harvestable`: expected-exception scenarios have no converged pass-1 command list.
- Non-JSON-serializable arguments (`non_json_kwargs`) or facts with no recorded `_run_shell` primary command.

Only candidates passing all stages are written to `verified/`, listed in `verified/promotion.json` with `"verified": true`, `suggested_target`, `manifest_section`, `manifest_key`, `manifest_snippet`, and provenance. A scenario that **fails** live execution never produces a candidate (it produces a failure bundle if capture is enabled). Harvest exits `1` if any live pair failed; `rejected/` candidates alone do not fail the run, so review the printed `verified` and `rejected` counts.

## Promoting verified candidates

Promotion is a deliberate human step — nothing ever writes directly into `tests/fixtures/modules/`.

1. **Review** the YAML files in `verified/` and `verified/promotion.json`. Discard unsuitable cases and check commands and `facts` make sense as offline fixtures.
2. **Copy and clean** into the offline tree. Strip the optional top-level `capture:` provenance block for a clean diff (offline loaders ignore unknown top-level keys, so keeping it is also harmless). Choose a descriptive filename stem inside `tests/fixtures/modules/<module>/<attr>/`.
3. **Update `tests/fixtures/manifest.json`**: confirm or set the `"<module>.<attr>"` entry `status` to `"enabled"` under `"facts"` or `"operations"`.
4. **Run offline gates.** Because `tests/fixtures` is in `norecursedirs`, pass explicit loader file paths:

   ```bash
   uv run pytest tests/fixtures/modules/test_facts.py -k <module_or_case> -q
   uv run pytest tests/fixtures/modules/test_operations.py -k <op_or_case> -q
   uv run ruff check .
   uv run pytest -q
   ```

### Scripted promotion helper

`reemote_testing.live.promote_candidate` performs steps 2 and 3 into a specified repository root (default current directory), refusing overwrites unless `overwrite=True`:

```python
from reemote_testing.live import promote_candidate

target = promote_candidate(
    ".cache/live-captures/manual-sample/verified/files.file__live_create.yaml",
    key="files.file",          # inferred from filename or capture.manifest_key if omitted
    repo_root=".",             # target checkout root (tests/fixtures/... underneath)
    target_name="live_create", # optional explicit YAML stem
    strip_capture=True,
    enable_manifest=True,
)
print(target)
```

`promote_candidate` requires the `<module>.<attr>` key to already exist in `tests/fixtures/manifest.json` so manifest/disk completeness checks stay consistent; it sets that entry's `status` to `"enabled"` and removes a `reason` field. To test promotion safely without modifying a working checkout, call it with `repo_root` pointing to a temporary copy of `tests/fixtures` and run the copied `test_facts.py` / `test_operations.py` loaders against that directory.

## Seed borrowing vs. harvesting

`seeds` (Phase 3) borrows **inputs** (`arg` / `args` / `kwargs`) from offline YAML fixtures and writes unvalidated skeletons to `.cache/live-seeds/` for a human to turn into live scenarios. `harvest` goes the other direction: it executes reviewed live scenarios on real hosts and turns verified pass-1 recordings into **expected offline fixture assertions** (`output`, `fact`, `facts`, `commands`) that must reproduce themselves offline before entering `tests/fixtures/modules/`.
