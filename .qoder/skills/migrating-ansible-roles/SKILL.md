---
name: migrating-ansible-roles
description: Migrate an Ansible role or playbook into a reemote role — a first-class library module under src/reemote/roles/ — or audit a role for migration feasibility and new implementation gaps. Use when the user asks to migrate, port, convert or translate an Ansible role/playbook to Python or reemote, to map Ansible tasks onto reemote facts, operations or actions, or to find where reemote lacks coverage for a role. Covers the wave/barrier role model (a deploy factory yielding requests and fact/act/checkpoint/control barriers, driven by run_waves), typed role variables (VarsSet/resolve_vars), the construct recipes in barrier form, the full module vocabulary, new-gap proof and filing, the role deliverable set (module + runnable example + docs page + offline test), and verification.
---

# Migrating an Ansible role to reemote

reemote is a configuration-management **library** shaped like Ansible —
inventory, facts, operations, idempotence — so a role migration is a *mapping*
task, not an architecture task. A migrated role is **library code**: a deploy
factory under `src/reemote/roles/<role>.py`, reached as
`from reemote.roles import <Role>Vars, <role>`, with a runnable example (a
standalone program in its own right, not a thin wrapper over a shared helper), a
docs page and an offline test. The role itself is library code, not a script.

Keep two kinds of example distinct. The per-role `examples/roles/<role>.py` is a
**runnable single-role quickstart**: it drives *one* role end to end against the
inventory and answers "how do I *run* this role?". It is **not** the lesson in
*using* a role as a component inside your own deploy — that **role-usage** lesson
(composing roles with `yield from scoped(...)`, capturing and consuming their
`<Role>Outputs`) lives in the general reference
`examples/roles/composing_roles.py` and in model rule 6 below. A migration ships
the quickstart for its own role; it does not add a per-role composition example.

The role model is the **wave/barrier** model (design `design/roles.md`,
"Alternative 3 / C1"): a role is one *resumable* per-host generator that yields
`OperationRequest`s **and** *barriers*. A barrier parks the generator until the
driver (`run_waves`) executes it and resumes the body with the result. This is
what lets the reads an Ansible play took *between* steps — a version probe, a
`stat` loop, a handler notification read, a control-side fetch — live **inside**
the deploy body instead of forcing a multi-`run()` split. The old
gather→snapshot→factory / two-deploy-split shape still exists, but only for
plain `run()` programs; a library role expresses those reads as barriers.

This is a long-running, multi-phase task. Work the phases in order, keep the
checklist, and never skip the gap analysis — an unmapped task silently dropped
is the classic migration failure.

## Authoritative references — read them first

The role shape is defined by the design note and the **shipped roles**, not by
`docs/migrating.md` (which still teaches the barrier-free `run()` idiom and has
not been rewritten for waves). Read, in this order:

- `design/roles.md` — the authoritative design. §3 the stage stream and `scope`;
  §4 the four barriers (incl. §4.3 the checkpoint-placement rule); §5 the wave
  loop (`run_waves`); §6 determinism relaxations + the one-wave dry; §8 role
  vars; §9 a role's anatomy; §10 worked roles; §17 roles as first-class library
  citizens (layout, module contents, the runnable example, `templates` extra,
  tests, docs skeleton).
- **The shipped roles are the ground truth** — read them before writing anything:
  `src/reemote/roles/repo_epel.py` (the simplest: fact / control barriers, no
  handler), `src/reemote/roles/apache.py` (the template role: act + fact +
  checkpoint barriers, a handler, Jinja2 rendering, an outputs dataclass),
  `src/reemote/roles/php.py`, plus `src/reemote/roles/__init__.py` (exports) and
  `src/reemote/roles/_render.py` (the sole jinja2/pyyaml import site).
- Their docs and tests, which are the deliverable models:
  `docs/roles/apache.md` + `docs/roles/repo_epel.md`, `examples/roles/apache.py`,
  `tests/roles/test_apache.py` +
  `tests/roles/test_repo_epel.py` + `tests/roles/test_exports.py`.
- `examples/roles/composing_roles.py` — the **role-usage** reference (not a
  per-role deliverable): how to embed shipped roles in your own deploy with
  `yield from scoped(...)`, capture each `<Role>Outputs` and consume it to drive
  the parent. Read it for the composition/output-capture pattern, not as a
  migration template.
- `docs/stages.md` (barriers), `docs/rolevars.md` (typed variables),
  `docs/guide.md#roles-are-resumable-deploys` (the narrative).
- `docs/migrating.md` and `docs/articles/migrating.md` — still the best
  **construct-level** Ansible→reemote mapping (which operation a task becomes,
  the module vocabulary, "What Reemote is not"). Use them for *what* a task maps
  to; translate the *program shape* they prescribe (two-deploy split,
  gather→snapshot→factory) into the barrier form per
  [construct-recipes.md](construct-recipes.md).

Supporting docs: `docs/modules/<mod>.md` (every operation/fact signature),
`docs/handlers.md`, `docs/core.md`, `docs/drivers.md`, `docs/hosts.md`,
`docs/actions/actions.md`.

## The model rules that shape every role

Full detail in [project-surface.md](project-surface.md).

1. **A role is a factory returning a `Deploy`.** `<role>(v: VarsSet[<Role>Vars])
   -> Deploy`, where `Deploy = Callable[[Host], Generator[StageItem, Any, Any]]`.
   The factory closes over the resolved variables; the inner `deploy(host)`
   generator is the per-host body. `run_waves` runs the body **once per host** —
   there is no prepare/apply re-invocation and no `DeterminismError` on the wave
   path. Keep the body a pure function of its vars and the barrier results it
   receives anyway.
2. **The body yields two kinds of `StageItem`**: an `OperationRequest` (via
   `op(...)`, exactly what a `run()` deploy yields) and a **barrier**. There are
   four barriers, because they are the four things a *synchronous* generator body
   cannot do for itself:
   - `value = yield fact(FactClass, ...)` — read remote state (one host).
   - `result = yield act(ActionClass, ...)` — run an action now (one host); the
     `Result` is **data**, a non-zero exit never raises.
   - `report = yield checkpoint("name")` — close the current wave and read its
     `ApplyReport`, sliced to scope (no host contact).
   - `value = yield control(async_func, ...)` — await control-side IO whose input
     is per-host state (controller, not host).
3. **A built barrier must be yielded**, and every `op()` argument must still be
   **hashable** (`UnhashableArgumentError`): tuples not lists, no dicts. A stream
   (`io.BytesIO`) is hashable but identity-compared — under `run_waves` there is
   one pass, so building it in the body is correct (hoisting it to module level
   would share one consumed stream across hosts).
4. **`checkpoint` must immediately follow the stage it reports on.** It reads only
   the wave that just ended; two checkpoints in a row mean the second closes an
   empty wave and silently notifies nobody.
5. **Handlers are an in-stream checkpoint**, not a two-deploy split:
   `notified = changed_hosts(yield checkpoint("configure done"), NOTIFYING)` then
   `yield from handler(plan, notified)(host)`. `changed_hosts` reads the
   `ApplyReport` a checkpoint yields unchanged.
6. **Roles compose with `yield from`, not `compose`/`sub_deploy`.** Those two are
   request-only and raise `DeployRequestError` on a barrier. Tag a child's report
   path with `scoped("label", deploy)`; capture its outputs with
   `out = yield from scoped("apache", apache(v))(host)`. A role **must return its
   outputs on every path**, including the family guard's early return.
7. **The OS/family guard is the body's opening `if`** (`if host.family !=
   "Ubuntu": return <Role>Outputs(...)`), not a `when=` on every request — an
   off-target host emits no requests, no barriers and no log lines at all.
8. **Typed variables, not `host.extra` spelunking.** The role's defaults are a
   frozen pydantic `<Role>Vars` model with **unprefixed** fields (`extra="forbid"`,
   sequences as `tuple`); `resolve_vars(<Role>Vars, "<prefix>", inventory)` binds
   the inventory's prefixed extra keys; the body reads `hv = v.for_host(host)`.
9. **`run_waves` owns the hosts.** Barriers never close a connection and a role
   must not either; the driver closes every host once in its own `finally`.
10. **Transfers never elevate**; root-owned writes use the spool-and-install
    family (`files.install`, `files.transform`, `files.download_url`, …) with
    `sudo=True` on the request. Run-as users/passwords come from the inventory
    `privilege` section, never from an operation.
11. **A role must not depend on itself** — a `yield from` cycle degrades to a
    `RecursionError` the driver re-raises as `RoleRecursionError`.

## Workflow

Copy this checklist and track progress across the whole task:

```
Migration Progress:
- [ ] Phase 0: Scope agreed (deliverable, target OS, role paths)
- [ ] Phase 1: Role fully read; role-at-a-glance map written
- [ ] Phase 2: Coverage table — every task mapped or marked GAP
- [ ] Phase 3: New gaps proven, classified, ranked; resolutions decided
- [ ] Phase 4: Role shape designed (vars model / barriers / waves / deploys)
- [ ] Phase 5: Role module + example + docs + tests implemented
- [ ] Phase 6: Verified (offline tests, dry run, idempotent re-run, gates)
- [ ] Phase 7: Report delivered (coverage, gaps, deviations, run instructions)
```

### Phase 0 — Scope

Agree with the user (AskUserQuestion when available) before deep work:

- **Deliverable**: feasibility audit only / a full role (module + example + docs +
  tests) / role + library extensions (new facts/operations). Audits are
  analysis-only — write no code until asked.
- **Target platform**: a multi-OS role does *not* force a multi-OS migration.
  Fixing one target (the shipped roles' precedent is Ubuntu for apache, RedHat
  for repo_epel) collapses `include_vars` dispatch to frozen module constants and
  an off-target host to the family guard's early return. Use a `fact(
  LinuxDistribution)` barrier only when multi-OS is actually required.
- **Role paths**: scope to the role's *default* path. Opt-in branches
  (default-false `when:` flags, e.g. build-from-source) are scoped out early
  unless requested — their gaps are boundary matters, not blockers.
- **Real hosts**: the example connects for real and mutates targets. Never run
  against real hosts without explicit user approval; offline verification
  (Phase 6) needs none.

### Phase 1 — Read the role completely

Read *every* file that shapes behavior: `tasks/*.yml` (all included files),
`handlers/main.yml`, `defaults/main.yml`, `vars/*.yml`, `templates/*.j2`,
`files/`, `meta/main.yml`, README. Produce a **role-at-a-glance** map: task
graph, OS dispatch mechanism, variable sources and precedence, loops, registered
facts, handler fan-in (which tasks notify which handler), opt-in branches. Note
every construct that becomes a **barrier** (a `command:`/`shell:` probe → `act`;
a `stat`/`register` read → `fact`; a `notify` → `checkpoint`; a control-side
fetch fed by per-host state → `control`) and every variable that becomes a
`<Role>Vars` field.

### Phase 2 — Coverage table

Map **every task** (and every handler) to a reemote target. Use
[vocabulary.md](vocabulary.md) for the Ansible-module→operation map and
[construct-recipes.md](construct-recipes.md) for the barrier-form constructs.
Verify signatures in `docs/modules/<mod>.md` or the module source — never map
from memory of Ansible semantics alone; parameter names and idempotence rules
differ. **Read the `changed` predicate, not just the signature**: a keyword can
exist without the Ansible behavior. See "Proving coverage" in
[gap-analysis.md](gap-analysis.md).

| # | Ansible task (module + key args) | reemote target | Status | Evidence |
|---|---|---|---|---|
| 1 | `apt: name=apache2 state=present` | `op(apt.packages, packages=("apache2",), sudo=True)` | covered | docs/modules/apt.md |
| 2 | `command: apache2 -v` + `register` | `yield act(Shell, command="…apache2 -v")` | barrier | docs/stages.md |
| 3 | `template: … notify: restart` | control-side render → `files.install` + `checkpoint` → `service_handler` | recipe | docs/roles/apache.md |
| 4 | `docker_container: …` | — | GAP | gap-analysis.md |

Status vocabulary: **covered** (a direct operation), **barrier** (a fact/act/
checkpoint/control read the body needs — name it in the evidence), **recipe**
(a documented shape change), **workaround** (possible with a deviation — record
it), **GAP** (no faithful mapping — Phase 3). A task may need several rows.

### Phase 3 — Gap analysis (new gaps only)

Follow [gap-analysis.md](gap-analysis.md). Historically-known gaps are fixed and
are **no longer tracked here** — this phase is only for a *new* gap that blocks
*this* role. The essentials:

- **Prove absence before claiming it**: enumerate the owning module's full
  surface (`__all__`, docs members, sibling facts/operations under different
  names), then corroborate with identifier greps. A zero-match grep alone is not
  evidence.
- **Remember the barrier model closes the old *shape* gaps.** Handlers,
  `register`+`when`, fact-fed templates, `include_vars` dispatch and
  build-from-source are all expressible in-stream now; they are recipes, not
  gaps. A genuine gap today is almost always a **missing operation/fact/action**
  (a module reemote does not ship), not a shape limitation.
- **Classify** each new gap: deliberate boundary (never propose eroding it),
  workaroundable deviation, or genuine library gap.
- **Rank** core-blocking vs feature-only; optional features never block the
  default-path migration.
- **Resolve**: workaround first; a library extension is a separate, user-approved
  workstream using the sibling skills (`migrating-pyinfra-facts`,
  `migrating-pyinfra-operations`, `converting-inplace-to-spool-install`).
  Surface design conflicts with AskUserQuestion — never silently drop a feature
  or silently pick an approach. File a GitHub issue per genuine gap that will
  outlive the migration.

### Phase 4 — Design the role shape

Decide the structure before writing code. The module skeleton (mirrors
`apache.py`):

```
module docstring       # what it does, target family, the wave stream, the Dn deviations
role constants         # defaults/main.yml + vars/<OS>.yml, frozen for the one target
class <Role>Vars       # frozen pydantic model, unprefixed fields, tuple sequences
@dataclass <Role>Plan  # optional: one host's resolved targets (the pure half)
@dataclass <Role>Outputs  # optional: only if a composing role consumes them
pure helpers           # parse_*, *_transform, render_*, configure_plan, notifying_names
def install(...) -> Deploy     # sub-deploy factories: each returns a per-host generator
def configure(plan) -> Deploy
def handler(plan, notified) -> Deploy
def <role>(v: VarsSet[<Role>Vars]) -> Deploy:   # the factory
    def deploy(host): ...       # the body: guards, barriers, yield from sub-deploys, return outputs
    return deploy
__all__ = [...]
```

Sequence rules: order the body so dependencies hold (repos before packages,
installs before the probe that reads the installed binary, config before the
checkpoint that reports it, checkpoint before the handler it notifies). Each
barrier closes a wave; a wave with no records is not appended, so the wave count
is host-dependent. Worked end-to-end example:
[worked-example.md](worked-example.md).

### Phase 5 — Implement the deliverable set

A migrated role is **five artifacts**, all modelled on apache:

1. **`src/reemote/roles/<role>.py`** — the module above. Import from the library
   internals the shipped roles use (`from ..core import op`; `from ..stages
   import Deploy, StageItem, act, checkpoint, control, fact`; `from ..rolevars
   import VarsSet`; `from ..handlers import changed_hosts, service_handler`;
   `from ..modules import apt, files, systemd`; `from ..actions import Shell`).
   Give every request a stable `name=` (the notification channel). Record every
   deliberate deviation in the module docstring, numbered `D1…Dn`, naming the
   Ansible behavior and why it changed.
2. **`src/reemote/roles/__init__.py`** — add `from .<role> import (...)` and
   extend `__all__` to match the module's own `__all__`. `roles/__init__.py` is
   **never** star-imported into `reemote/__init__.py` (a role name would shadow a
   module namespace — `postgresql`); `tests/roles/test_exports.py` pins both
   facts and will fail if either half drifts.
3. **`examples/roles/<role>.py`** — the **runnable single-role quickstart**: a
   standalone program (~100–170 lines, model `examples/roles/apache.py`) that
   drives *this one* role end to end. It is not a role-usage/composition lesson
   — it neither composes roles nor reads their outputs; that pattern is the
   separate `examples/roles/composing_roles.py` reference (model rule 6), which a
   migration does not reproduce per role. Shape: a long usage docstring with the
   `Run it with::` line, then `from reemote import resolve_vars, run_waves,
   validate_inventory` (plus the typed errors you catch) and `from reemote.roles
   import <Role>Vars, <role>`, and an `async def main()` that loads
   `inventory.json`, calls `validate_inventory`, resolves the vars with
   `resolve_vars(<Role>Vars, "<prefix>", inventory[, overrides=...])`, builds the
   deploy (`deploy = <role>(vars_set)` — a plain sync factory is *called*, not
   awaited), runs `run_waves(inventory, deploy, dry=True)` for a one-wave preview
   and then `run_waves(inventory, deploy)` for the apply, printing `report.tree()`
   after each. Grouped `except` clauses map the typed errors — `(OSError,
   json.JSONDecodeError)`, `InventoryError`, `(ValueError, TypeError)` (a
   rejected var or the body's own hard error), and `(CommandError,
   HostConnectionError, PrivilegeError)` — each to a one-line `ERROR:` on stderr +
   `raise SystemExit(1)`. End with `if __name__ == "__main__":
   asyncio.run(main())`. There is **no shared runner**: every role example is a
   complete program in its own right, so `run_examples.py` and
   `tests/test_examples.py` discover it like any other example (its `async def
   main()` is skipped as a deploy entrypoint, so it drains to an empty run).
4. **`docs/roles/<role>.md`** — the docs page, modelled exactly on
   `docs/roles/apache.md` (skeleton in [project-surface.md](project-surface.md)).
   Register it under the `Roles:` nav in `mkdocs.yml`. Repo-file links must be
   GitHub blob URLs (`https://github.com/kimjarvis/reemote/blob/main/…`) — a
   relative link escaping `docs/` fails the strict mkdocs gate.
5. **`tests/roles/test_<role>.py`** — the offline test, modelled on
   `tests/roles/test_apache.py` (harness in [project-surface.md](project-surface.md)).

**Renderer dependencies.** reemote ships no Jinja2 and no YAML library. A role
that renders a template imports them **only** through `reemote.roles._render`
(`from reemote.roles._render import jinja2, yaml`, or `jinja2_environment()` for
Ansible's whitespace defaults), **inside** the render function — never at module
scope and never in `roles/__init__.py`, so `import reemote.roles` stays clean
without the extra. Such a role needs `reemote[templates]`; document
`pip install "reemote[templates]"` in the example docstring and the docs page §2.
A role that renders with plain f-strings (like `php`) needs no extra.

**Resolve the linter's effective rule set before writing code**: `uv run ruff
check --show-settings`. This repo has no `[tool.ruff]` section, yet ruff enforces
a broad set (UP/B/RET/PLR/SIM/RUF, S110/S112, TRY002/TRY004, …) — "no config"
does **not** mean "E4/E7/E9/F only". Lint a skeleton early.

### Phase 6 — Verify

Offline first (no real hosts, no approval needed):

- **`uv run pytest tests/roles/ -q`** then the whole suite `uv run pytest tests/
  -q`; `uv run ruff check .`; docs touched → `NO_MKDOCS_2_WARNING=1 uv run
  --group docs mkdocs build --strict`. `uv` is not always on the tool shell's
  PATH — fall back to `~/.local/bin/uv` or `.venv/bin/…`.
- The test drives the **real wave driver** against `SimulatedHost`:
  `report, _hosts = await run_waves(inventory, <role>(v), host_factory=factory,
  dry=dry)`, where `factory = lambda entry: hosts[entry["host"]]` returns the
  **same persistent** host objects so pass 2 observes pass 1. There is no
  import-by-path, no snapshot dict, no triple-`run()` replay — the barriers
  inside the body are the snapshot points and the driver runs them.
- **Assert the migration's two claims**: (1) *convergence* — run the role, run it
  again against the same hosts, the second pass reports no change anywhere
  (`changed_entries(second) == []`); (2) *handler gating* — the handler line
  exists only on the pass whose `checkpoint` found a changed notifying request.
  Also pin `report.tree()` snapshots (first pass / converged / dry preview), the
  barrier sequence and wave numbers, the family guard (an off-target host records
  nothing), and `dry` (stops at the first barrier, `unknown until run`, nothing
  applied). Unit-test the pure helpers directly (a transform is a fixpoint
  `t(t(x)) == t(x)`; a parser; a renderer).
- **Seed the seams the barriers read**: an `act` probe rides the action seam
  (`host.shell_results`, keyed by the exact rendered shell; `host.ran_shells`
  records what ran); a `fact` read needs its store seeded (`apt_packages`,
  `remote_files`, `file_stats`, `links`, `directory_stats`, `linux_distribution`,
  …); a `control(files.fetch_url, …)` barrier is answered by monkeypatching the
  namespace's `_fetch_url_bytes` (`files._fetch_url_bytes`, or `apt._fetch_url_bytes`
  for a deb822 key) so no network is touched. Each bridge/seed is a *simulation*
  limit, not a library bug — say so in the test docstring.

Against real hosts (only with user approval): `uv run python
examples/roles/<role>.py` — one pass prints a `dry=True` one-wave preview (it
parks at the role's first barrier) and then the real apply — then **run it
again**: the second pass must report no change and queue no handler.

### Phase 7 — Report

Deliver: the coverage table (Phase 2), any **new** ranked gaps with evidence and
chosen resolutions (Phase 3), the wave/barrier diagram (which barrier closes
which wave and why), every deliberate deviation `Dn` from Ansible semantics, and
run instructions. For an audit, end by offering the next actions (implement the
role / implement a library improvement) — do not start them unasked.

When a genuine new gap will outlive the migration, **file one GitHub issue per
gap** and back-fill the number into the code comment, the module docstring and
the role doc. The workflow — in-workspace scratch body files, `gh issue create
--body-file`, `gh api` instead of `gh issue view`, repo-relative citations — is
in [gap-analysis.md](gap-analysis.md) §"Filing gap tickets". Also report where
*this skill's* guidance was missing or wrong, with file:line evidence, so it can
be corrected.

## Reference files

| File | Read it when |
| --- | --- |
| [project-surface.md](project-surface.md) | You need any API detail: the wave model, `run_waves`, the four barriers, `VarsSet`/`resolve_vars`, the role package layout, the docs-page skeleton, the test harness, the module catalog, errors, environment |
| [construct-recipes.md](construct-recipes.md) | A task uses handlers, host_vars, include_vars, templates, validate, lineinfile, get_url, register/when, build-from-source, loops, or any meta construct — each in its **barrier** form |
| [vocabulary.md](vocabulary.md) | Mapping an Ansible module to its reemote operation/fact/action (all domains) |
| [gap-analysis.md](gap-analysis.md) | A task has no obvious mapping: absence proof, coverage proof, classification, ranking, resolution paths, filing a **new** gap ticket, report templates |
| [worked-example.md](worked-example.md) | Designing or writing the role: a complete role→library migration (module + example + docs + test) |

## Notes

- Operations report `changed` only on a real fact-resolved delta; a non-zero
  command exit raises `CommandError` (fail-fast) — a `changed` log entry is
  trustworthy, which is what makes `changed_hosts` a sound notification read on a
  checkpoint's `ApplyReport`.
- An `act` barrier never raises on a non-zero exit — the `Result` is data, so the
  body checks `result["exit_status"]` itself and raises (apache raises
  `ValueError`, which the example's `main()` maps).
- Stateless operations (`restarted`, `reloaded`, `daemon_reload`, waits,
  `apt.update`, …) always report changed — keep them behind a handler/checkpoint
  or a guard, never unconditional in a converged body.
- `files.install`/`transform`/`download_url` idempotence is **content-only** (mode/
  owner drift needs a paired `files.file`), and the text read-back is two-tier
  (unprivileged `cat`, then an elevated re-read when the login user cannot read),
  so a `0640` service-owned file converges too. A **binary** install
  (`content: bytes`) compares `RemoteFileSha1` and its read-back stays
  unprivileged, so the dest needs a login-readable mode (`0755`).
- reemote is Linux-only, a library not a CLI, has no OS-name translation — pick
  the right package module per target yourself.
