---
name: update-test-matrix
description: Update docs/matrix.md (the published "Test Matrix" page) after examples have been run -- folding a full sweep or a partial re-sweep into its per-OS tables, or correcting one row from a solo re-run. Covers the current page shape, evidence sources, per-OS cell attribution from fleet logs, guard/egress markers, unsupported-family Prohibited markers, re-run verdict precedence, scoped markdown edits that do not corrupt sibling tables, structural and link validation, and the strict zensical build check. Use when asked to update, refresh, fold into, correct or validate docs/matrix.md after running examples or a sweep. The sweep-examples skill defers to this skill for keeping the matrix current.
---

# Updating the Test Matrix after example runs

`docs/matrix.md` is the committed standing record of how every example under
`examples/` last fared per tested OS. It is published through `zensical.toml`
(`{ "Test Matrix" = "matrix.md" }`, URL path `/matrix/`). The `sweep-examples` skill
defers here after a sweep; this skill also handles folding a single resumed
re-run or a partial directory sweep.

The page is **moving state and often carries concurrent-session WIP**. Before
editing, always re-read its current headings in both the working tree and
`origin/main`:

```sh
grep -nE '^#+ ' docs/matrix.md
git show origin/main:docs/matrix.md | grep -nE '^#+ '
```

Never assume a fixed shape, row count, or section set from an earlier capture.

## Current page shape (trunk, verified 2026-12-14)

- `# Example Test Matrix`
- `## Legend` -- a `Cell | Meaning` table covering every marker (`✅`, `❌`, `🕒`, `⚠️`, `🚫`, `(blank)`).
- `## Tested operating systems` -- a `Column | Host | Observed distribution |
  Family` table, one row per host.
- `## Matrix` -- one `###` group per example directory (`examples/<dir>`), each
  directly followed by one table:
  `| Example | <OS col 1> | ... |` then `| --- | ... |` then one body row per
  example script. At the time of writing there are 84 groups and 7 OS columns
  (`CentOS 9`, `Alma 10.3`, `Alpine 3.22`, `Alpine 3.25`, `Ubuntu 22.04`,
  `Ubuntu 24.04`, `Ubuntu 26.04`); treat the live file as authority.
  Group order is `core/*` (alphabetical), `modules/*` (alphabetical),
  `articles/*`, `roles`; rows within a group are sorted by filename.
- Each row's first cell is a bold linked filename pointing at
  `https://github.com/kimjarvis/reemote/blob/main/<relpath>`, e.g.
  `[**action_script.py**](...)`. The label is the bare filename -- never append
  CLI flags or invocation arguments to it, and never create a second row for
  an invocation variant.
- **A provisioning script is not an example and never gets a matrix row.** A
  directory's standalone provisioning helper -- the non-rendered
  `provision_<module>.py` provision/teardown program that its examples assume
  was already run (e.g. `examples/modules/uv/provision_uv.py`, invoked with
  `-i/--inventory` and `-p/--present True|False`) -- is excluded from the row
  roster even if the sweep ran it. Delete any existing row that links to one,
  including an invocation-argument label such as
  `[**provision_uv.py --inventory inventory.json --present True**](...)`.
- A table's column header belongs to that table; select tables by their own
  header width rather than assuming every table on the page has the same width.

**Strictly headings and tables.** There is no prose, no intro paragraph, no
per-section italic count caption (`_N examples: X passed, Y failed._`). Every
heading is followed directly by its table with a single blank line between
blocks, and the file ends with one newline.

**Derived sections were removed and must not be reintroduced:** the provenance
table, `## Column totals` and family rollup, `## Where the failures point at an
OS`, `## Limits of this capture`, and the roles `Cause | Examples | Hosts`
table are gone from trunk. Older branches/commits may still carry them; do not
copy them back or recompute them into existence. (Only if the target branch
genuinely still has them, reconcile their numbers from the same cells.)

### Legend semantics

- `✅` -- the example executed successfully on that OS.
- `❌` -- the example did not execute successfully on that OS.
- `🕒` -- still running when its budget expired.
- `🚫` -- the example does not target that OS because its family is outside the
  families on which the software is supported or recommended. The authoritative
  source for a module example directory is its provisioning script's
  `SUPPORTED_FAMILIES` tuple (e.g. `SUPPORTED_FAMILIES = ("Ubuntu", "Alpine")`
  in `provision_<module>.py`); if the provisioning script (or a directory with
  no provisioning script) does not define `SUPPORTED_FAMILIES`, assume all host
  families are supported. Reemote supports exactly three families: `"Alpine"`,
  `"Ubuntu"` and `"RedHat"`. The example's own family guard or supported-family
  filter (e.g. `is_supported(host)`, `host.family == "Alpine"`) is the fallback
  authority for non-module directories and for directories with no
  `SUPPORTED_FAMILIES` constant. Put `🚫` in every column whose OS family is
  excluded, whether or not the sweep produced a log line for the row. Never use
  `🚫` on a supported family's column.
- `⚠️` -- could not complete for a reason outside the example (host lost DNS
  mid-sweep, earlier-row/host state such as a half-configured package or snap
  store proxy blocked it, or a preflight-egress skip on a download-based
  example). Not a verdict on the example.
- `(blank)` -- did not run on that OS for a reason other than unsupported
  family: eligibility filter, skipped roster, or the row was killed before its
  log named that host. Blank also means "never live-run yet"; it is **not**
  evidence of a defect and does not prove a family guard. Derive family support
  from the example source/docs, not from a blank cell. The page's `## Legend`
  table must include the `🚫` row whenever the marker is used.

`## Tested operating systems` column labels come from the sweep's own
`server.LinuxDistribution` capture, never from host names (names drift;
`ubuntu22` has run Ubuntu 26.04). Families are `RedHat`, `Alpine`, `Ubuntu`.
If the inventory changed hosts or releases, update the
`## Tested operating systems` table and every matrix table's column header
together, keeping column order consistent across the page.

## Evidence to gather

Locate the actual run's evidence directory under `.cache/` -- names move
(`.cache/sweep`, `.cache/sweep-1208`, `.cache/sweep135*`, ...). Inspect its
format before parsing; do not blindly trust an older scratch helper.

- Verdict ledger: `results.txt` lines shaped
  `[{index}/{total}] {PASS|FAIL|TIMEOUT} exit={code} {secs:6.1f}s {relpath}`,
  plus `summary.json` if present.
- Per-child output: `logs/<relpath>.log` (nested form) or flat
  `a__b__c.py.log` (runner form) -- check which this run wrote.
- Re-run evidence: solo 300s re-runs (`rerun_results.txt`, `rerun_logs/`) and
  lock-gated victim re-runs. Ledger keys may carry CLI flags
  (`x.py --apply`); strip flags to match the `relpath` used in the page.
- `inventory.json` for the roster and the sweep's `LinuxDistribution` capture
  for column labels, plus each example directory's provisioning script
  (`provision_<module>.py`, or a directory-specific `provision_*.py`) read for
  its `SUPPORTED_FAMILIES` tuple (e.g. `SUPPORTED_FAMILIES = ("Ubuntu",
  "Alpine")`). If the constant is not found, assume all host families are
  supported. Where there is no constant, fall back to each example's family
  guard/supported-family list (and module docs) for the `🚫` cells.
- Current roster and valid links: live `examples/**/*.py` plus
  `git ls-tree -r --name-only origin/main -- examples/`. Exclude non-program
  assets staged into containers (e.g.
  `examples/articles/docker_compose_v2/assets/app/app_runtime.py`) and exclude
  standalone provisioning helpers (the non-rendered `provision_<module>.py`
  provision/teardown program that a directory's examples assume was already
  run, e.g. `provision_uv.py` -- it is not an example). Add rows for examples
  added since the last capture, delete rows for removed examples and for such
  provisioning helpers; keep one row per example script.

## Full sweep versus partial re-sweep

- **Full sweep** (every `*.py` under all four trees): tables may be rebuilt
  from this run, but still regenerate the row set from the current
  `examples/**/*.py` roster, minus non-program assets and standalone
  provisioning helpers (the non-rendered `provision_<module>.py` programs),
  and do not carry old cells over. Stamp
  unsupported-family columns with `🚫` from each example's current family guard
  during the rebuild.
- **Partial/named-directory sweep or resumed run**: fold only into the matching
  sections/rows. Never publish a partial run as the full matrix. Preserve every
  unrun row and cell verbatim; if rewriting a whole section, re-hold rows the
  run never touched (e.g. `deprovision_*.py` or scripts outside the subset) so
  they are not deleted. Leave existing `🚫` cells in place rather than blanking
  them.
- **Verdict precedence when several passes cover one row**: solo 300s re-run >
  lock-gated re-run > subset sweep > older capture. A timeout-killed script, a
  row dying on `Could not get lock ... held by process N` whose holder matches
  a just-killed install, or a row that failed only on post-boundary boot
  connectivity while the readiness gate had not settled is **UNCLASSIFIED, not
  a failure**: re-run it, then fold that pass's verdict. Do not publish
  unclassified rows as `❌`. A script still running at its final 300s budget is
  `🕒`.

## Per-OS cell derivation (never spread a row verdict)

One script drives the whole host roster and reports a single exit status, and
`run()` aborts at the first host fault. Therefore:

- **Unsupported family -> 🚫.** First read the directory's provisioning script
  for `SUPPORTED_FAMILIES` (a tuple of family names such as
  `SUPPORTED_FAMILIES = ("Ubuntu", "Alpine")`). Reemote supports exactly three
  families -- `"Alpine"`, `"Ubuntu"` and `"RedHat"` -- so every family not in
  that tuple is excluded; for example `SUPPORTED_FAMILIES = ("Ubuntu",
  "RedHat")` means `🚫` in the Alpine columns. If the constant is not found,
  assume all host families are supported and fall back to each example's family
  guard or supported-family filter from its source and module docs (e.g.
  `is_supported(host)`, `host.family == "Ubuntu"`, `is_apk`, or a stated
  exclusion such as "ufw is not supported or recommended on RedHat"). Map every
  column to its Family in `## Tested operating systems`. For each column whose
  family is outside the supported/recommended set, write `🚫` in the row -- even
  when the row has no log line for that host and whether the capture is fresh
  or inherited. Never write `🚫` for a supported family (that column takes its
  run verdict or blank from the evidence rules below).
- **Other guards/skips -> blank.** Recognise the log's skip lines:
  `== Skipped (<reason>): host1, host2 ==` and
  `host: <request> [skipped: when guard <name>]` (or `[skipped: ...]`). If the
  only host-bearing output is a skip statement on a supported family, that
  cell is blank. `when=is_*` guards in the example source are a sanity check
  for the guard run, not the outcome authority on supported families.
- **PASS -> ✅ only for hosts the log actually names.** Detect every naming
  shape used in the corpus: `host:` prefix plan lines, `== host: ... ==`
  driver headers, bare `host` lines, JSON map keys `"host": {`, JSON fields
  `"host": "name"`, and `host <word> {payload}` lines. When a script prints
  its inventory roster under the load header and only summary lines, that
  roster is the whole per-host evidence -- mark those named hosts passed.
  Leave unmentioned supported-family hosts blank rather than filling the row,
  and leave unsupported-family cells `🚫`.
- **FAIL/TIMEOUT -> ❌/🕒 only on the host(s) whose own log line carries the
  fault.** Siblings the run never reached stay blank, not crossed out. If the
  log names no specific host, blank the entire row rather than spreading the
  verdict across it. Fault markers include `command failed on <host> (exit N)`,
  `ERROR`/`FAILED` lines naming `on <host>`, lines starting `<host>` with
  `error`/`failed`/`refused`/`timed out`/`not found`/`exit N`, and
  unsupported-distribution messages. Map distribution words to the current
  roster's columns (`alpine` -> Alpine hosts; `ubuntu`/`debian` -> Ubuntu;
  `almalinux`/`rocky`/`centos`/`stream`/`redhat`/`fedora` -> RedHat), never to
  a stale host list.
- **⚠️ -> environmental block.** Use when the reason is outside the example:
  host lost DNS mid-sweep, earlier row/host state blocked it, or the host
  failed the egress preflight (c) and the example is download-based. Record
  the host and condition; a failed egress host contributes `⚠️` to
  download-based rows rather than a silent `✅` or a false `❌`.

## Editing safely

- Re-read `docs/matrix.md` immediately before editing. Scope every edit to one
  heading range (`## Matrix` -> a specific `###` group, or the whole Matrix
  for a full rebuild). **Never** run an unscoped global regex replacement:
  other tables and rows reuse identical GitHub blob links, so a file-wide pass
  corrupts unrelated rows/sections.
- Preserve untouched rows and existing blank guard cells verbatim. A section
  rewrite helper that deletes and re-adds a section must re-hold rows the run
  did not cover. Stamp `🚫` from the current family guard into every
  unsupported-family column and never downgrade an existing `🚫` to blank.
- When the page uses `🚫`, ensure its `## Legend` table has a `🚫` row
  describing unsupported or not-recommended OS families; add it in the same
  edit if missing.
- Watch known scratch-helper traps: a helper may unconditionally insert
  `## Column totals` before `## Matrix` when absent (suppress/patch it out and
  verify headings after); a helper's `HOSTS` list may be stale (`alpine25` vs
  the actual `alpine325`, silently blanking a whole column); log paths may be
  nested while the runner wrote flat names; ledger keys may include CLI flags.
- Do not add prose, captions, or removed derived sections. Do not create a
  second row for an invocation variant, and do not keep or reintroduce a row
  for a standalone provisioning helper (the non-rendered `provision_<module>.py`
  program its examples assume was already run): its `--present False` teardown
  is not an example row either. When a section you are editing still carries
  such a row (e.g. `examples/modules/uv/provision_uv.py`), delete it.

## Validation

Write a scratch validator under `.cache/` (never commit it) and run it after
editing:

1. **Shape.** Enumerate live headings; confirm the expected `#`/`##`/`###`
   structure and that deleted sections did not reappear (unless the target
   branch's real shape still carries them). Assert there are no non-empty,
   non-heading, non-table lines (no prose or count captions).
2. **Widths and symbols.** Parse every matrix table; assert every body row's
   cell count equals its own table header width (do not hardcode a page-wide
   column count). Allowed symbols are `✅`, `❌`, `🕒`, `⚠️`, `🚫`, and empty.
   Assert `rows * OS columns == sum(all markers) + blanks` and no unknown
   symbol. Cross-check every row's `🚫` cells against the directory's
   provisioning script `SUPPORTED_FAMILIES` (absent constant = all three
   families `"Alpine"`, `"Ubuntu"`, `"RedHat"` supported, so no new `🚫` from
   it), falling back to the example's family guard/supported set where there is
   none: every column whose OS family is unsupported must be `🚫`, and no
   supported-family cell may be `🚫`.
3. **Links.** Every row link must start with
   `https://github.com/kimjarvis/reemote/blob/main/`, its path must exist on
   `origin/main` (`git ls-tree -r --name-only origin/main -- examples/`,
   fallback to a cached list only when offline), and the path's basename must
   match the bold label exactly -- no invocation arguments or CLI flags may
   trail the filename. A link to a script absent from `main` is stale. A row
   linking to a standalone provisioning helper (e.g.
   `examples/modules/uv/provision_uv.py`) is invalid and must be deleted, not
   kept.
4. **Diff check.** Diff changed rows' cell strings against the previous capture
   (`git diff`, `git show HEAD:docs/matrix.md`) and read the log of every
   changed row. Read a prior fault marker from the page's own cell symbol, not
   from a possibly stale ledger `verdict`. A `blank -> 🚫` change in an
   unsupported-family column is expected when a row adopts the marker; verify
   it against the example's family guard. Confirm no `❌`/`🕒` leaked onto an
   unreached sibling, no `✅` on an unmentioned host, and no run verdict
   overwrote a `🚫`.
5. **Reconcile only what exists.** On the trimmed trunk there are no derived
   totals tables -- reconcile the matrix cells only and do not recreate them.
   If a branch genuinely carries derived tables, recompute every tally from
   the same matrix cells and fix mismatches before finishing.
6. **Strict docs build.** Run the venv zensical binary explicitly (uv may be
   absent from a non-interactive PATH; a zero-byte log plus non-zero rc means
   the command never ran -- check `command -v`/`wc -c`):

   ```sh
   /home/kim/reemote/.venv/bin/zensical build --strict
   ```

   Zensical writes to the shared `site/` directory and has no `--site-dir`
   flag. If concurrent builds may touch the tree, copy `zensical.toml` to a
   temporary config in the repo root with
   `site_dir = ".cache/<private-matrix-site>"` and pass `-f <temp-config>`.
   Expect rc=0 with `No issues found` (the full build takes ~30s). Optionally
   census the rendered `<site-dir>/matrix/index.html`: select matrix tables by
   header cell count, confirm body-row and cell counts match the source
   validator (a mismatch is a build/render defect), and check stylesheet hrefs
   are relative if previewing via `file://`.
