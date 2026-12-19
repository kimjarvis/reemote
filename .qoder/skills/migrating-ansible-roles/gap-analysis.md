# Gap analysis — proving, classifying and resolving *new* unmapped tasks

Phase 2 marks rows **GAP**; Phase 3 (this file) turns each mark into a *proven,
classified, ranked* finding with a chosen resolution. This phase is only for a
**new** gap that blocks *this* role. Historically-tracked implementation gaps have
been fixed and are no longer catalogued here — do not go looking for them, and do
not carry a stale snapshot into a report. The two failure modes to avoid are
unchanged: silently dropping a task, and reporting a gap the library actually
covers.

## The barrier model removed the old *shape* gaps

Before the wave model, many constructs looked like gaps because a deploy could
not observe a fact or its own outcome mid-run: handlers, `register`+`when`,
fact-fed templates, `include_vars` dispatch, build-from-source, a `stat`/`creates`
gate. **These are all expressible in-stream now** as `fact`/`act`/`checkpoint`/
`control` barriers (see [construct-recipes.md](construct-recipes.md)) — they are
recipes, not gaps. A genuine gap today is almost always a **missing operation,
fact or action** (a module reemote does not ship, or an operation whose `changed`
predicate does not match the Ansible behavior), not a shape limitation. Classify
against the documented deliberate boundaries ("What Reemote is not" in
`docs/articles/migrating.md`) before calling anything a gap.

## Coverage-table discipline

The Phase 2 table is the contract with the user: nothing in the role is invisible.

- One row per Ansible task; split compound tasks (`get_url` + `rpm_key` = two
  rows: `files.download_url` + `dnf.key`).
- Non-task rows too: defaults/vars precedence, handler fan-in, loops, `become`,
  tags, `serial`, check-mode expectations, opt-in branches.
- Status vocabulary is fixed: **covered** / **barrier** / **recipe** /
  **workaround** / **GAP**. A `barrier` row names the barrier in its evidence; a
  `workaround` row names the deviation in its Notes; a `GAP` row carries the
  absence proof below before Phase 3 ends.
- Evidence column: the docs page or source file proving the mapping's *signature*
  (parameter names and defaults are reemote's, not Ansible's) **and its `changed`
  predicate** — see "Proving coverage" below.

## Proving absence — before writing GAP

A zero-match grep alone is **not** evidence: reemote names hide behind unexpected
words (`server.etc_hosts`, `files.flags`, `FindInFiles`, `crontab.crontab`,
`service_handler(action="reloaded")` were all misreported as missing by name-only
searches). Protocol:

1. **Name the owning namespace** from the task's domain (cron → `crontab`; uri →
   `files` (`fetch_url`); waits → `server`; archives → `files`; no obvious owner
   → check all modules via `docs/modules/index.md`).
2. **Enumerate the full surface**: `__all__` in
   `src/reemote/modules/<mod>/<mod>.py`, the member list in
   `docs/modules/<mod>.md`, and the package-root exports in
   `src/reemote/__init__.py`. Read operations **and facts and descriptors** — a
   fact plus a transform, or a fact plus an `act` barrier, often composes the
   "missing" operation.
3. **Check sibling names** for the capability under a different word (hosts-file
   edits → `server.etc_hosts`; `find contains=` → `FindInFiles`; chattr
   attributes → `files.flags`; reload handlers → `reload_handler`; a scheduled
   entry → `crontab.crontab`).
4. **Corroborate with greps** across `src/reemote/modules/`: the operation name,
   plausible class names, and the shell strings an implementation would contain
   (`rsync`, `tar -x`, `npm install`, `setfacl`, `setfattr`,
   `update-alternatives`, `ssh-keyscan`, `swapon`, `/etc/fstab`). Zero matches
   everywhere = absence corroborated.
5. **Record the evidence** in the gap entry: which surfaces were enumerated, which
   patterns were grepped. Re-prove at report time — this library evolves.

Tooling notes: use the Grep tool (RE2 syntax — no lookahead/lookbehind). The Grep
tool cannot see dot-directories such as `.qoder/`, and multi-file shell greps have
silently returned empty on this repo; treat an empty shell result as suspect,
never as proof — enumerate skill text with Read or a Python interpreter.

## Proving coverage — the signature is not the semantics

The mirror image of the absence proof: **a keyword existing does not mean the
Ansible behavior exists.** Before marking a row `covered`, read the operation's
`changed` predicate and its command-selection branch, not just its signature.

- A `state=latest`-style keyword may upgrade *unconditionally* without checking
  whether an upgrade exists — Ansible's `state=latest` is idempotent, so an
  unconditional upgrade is a gap even when the signature matches. (`apt.packages`
  gates on `AptUpgradable`; `dnf.packages` does not — recipe 11.)
- Stateless operations (`restarted`, `reloaded`, `daemon_reload`, `apt.update`
  with `cache_valid_time=0`) always report `changed=True`. In a converged body
  they break the no-op second pass and fire every handler on every run.
- Content writes are idempotent on **content only** (mode/owner drift → a paired
  `files.file`). The read-back is two-tier: `FileContents` cats unprivileged first
  and re-reads elevated with `sudo` when the login user cannot read, so a `0640`
  service-owned file converges too (recipe 14).
- A `**kwargs`-absorbing operation swallows an unknown Ansible keyword silently —
  the spelling looks plausible and is inert. Grep the parameter name in the owning
  module; zero matches means the spelling is absent, however plausible it looks.
- A fact may exist under a name that suggests broader coverage than it has:
  `hardware.DmiInfo` reads firmware identity, **not** memory, and `server.Mounts`
  reads `/proc/self/mountinfo`, which does not list swap areas or `/etc/fstab`
  entries. Read what the fact actually returns before calling a `setup`-fact row
  covered.

Rule: for every `covered` row, be able to name the fact the operation compares
against and what makes it report *no* change. If you cannot, the row is
`workaround` or `GAP`, not `covered`.

## Classification

Every proven gap gets exactly one class:

| Class | Meaning | Examples | Action |
| --- | --- | --- | --- |
| **Deliberate boundary** | the library refuses by design; docs/article say so | URL/filename `src` on key/deb/rpm ops; no `files.template`; no per-request `become_user`; transfers never elevate; `backup:` dropped as non-deterministic; the op-level `uri` POST/headers surface | reshape per the recipe; **never propose eroding it** |
| **Workaroundable** | composable from existing primitives (often a barrier), with a deviation | known_hosts → `files.transform` or an `act` ssh-keyscan; assemble → concat + install; reboot → `act(Shell)` + `act(WaitForConnection)`; dnf `latest` → an `act` check-update probe | implement the workaround, record the deviation |
| **Genuine library gap** | no faithful composition exists | a container-management module, `acl`/`xattr`, an npm/gem *module*, a memory/swap fact, `/etc/fstab` entry management | rank it; propose an extension (a user-approved workstream) |
| **Out of scope** | the target platform/OS is unshipped | pacman/zypper/pkgng (Arch/SUSE/BSD), Windows | a Phase 0 scope decision, not a library bug |

Classification can move after proof: "no cron module" looked genuine, then a
`/etc/cron.d` drop-in made it workaroundable, and the shipped `crontab` namespace
made it **covered** — enumerate the surface before ranking. Boundary vs gap is the
critical distinction: boundaries are documented design, gaps are absences.

## Ranking

- **Core-blocking**: the role's central purpose cannot be expressed (a container
  role whose every task is `docker_container`; a Node-app role built on the `npm`
  module). The migration cannot proceed faithfully without a decision — surface it
  to the user **before** implementing anything.
- **Feature-only**: auxiliary or opt-in tasks (a cron log-rotation, an optional
  build-from-source branch). Never blocks the default-path migration; workaround +
  deviation note, or descope with approval.

Rank by the role's purpose, not by the gap count. Present core-blocking gaps
first, each with options and a recommendation.

## Resolution paths

1. **Workaround first** (default): compose existing primitives — usually a barrier
   plus a request — and record the deviation in the coverage table and the final
   report. Most "gaps" in real roles resolve here.
2. **Library extension** — a separate, user-approved workstream (a Phase 0
   deliverable decision). Use the sibling skills, which cover the full seam
   (descriptor, exports, SimulatedHost, pytests, docs page, runnable example,
   gates):
   - `migrating-pyinfra-operations` — a new operation (pyinfra has parity
     candidates for most gaps);
   - `migrating-pyinfra-facts` — a new fact;
   - `converting-inplace-to-spool-install` — aligning a protected-file write with
     the spool-and-install family.
3. **AskUserQuestion** when the choice is a scope/design conflict (workaround vs
   extension vs descope; which target OS). Never silently pick, never silently
   drop.
4. **`resolving-a-github-issue`** when the gap is a tracked issue in this repo —
   the issue-to-main branch workflow.
5. **File a ticket per gap** when the user asks for it, or when a genuine gap will
   outlive the migration — the workflow is below.

## Filing gap tickets (GitHub)

One issue per gap, not one per role. What works in this repo:

1. **Write the body to a file inside the workspace.** The file tools refuse paths
   outside it (`/tmp` is rejected), so use a gitignored scratch directory —
   `dist/gap-tickets/gap-<n>.md` — and delete the files when the issues exist.
2. `gh issue create --title "<module>: <one-line absence>" --body-file <path>
   --label enhancement`. A long `--body` string hits the tool shell's
   command-length limit; `--body-file` does not.
3. **Read issues back with `gh api repos/<owner>/<repo>/issues/<N> --jq '.title,
   .body'`**, not `gh issue view <N>` — the latter fails on the Projects-classic
   GraphQL deprecation (`repository.issue.projectCards`).
4. Body structure: the Ansible construct and the role task that needs it → the
   absence proof (file + line ranges, enumerated surface, greps) → classification
   and rank → the workaround used and its deviation → the proposed fix with an
   in-repo precedent → acceptance criteria → what disappears from the role's
   second pass once it lands.
5. **Cite repo-relative paths with line ranges**, never `file:///home/…` links —
   those do not render on GitHub.
6. **Back-fill the issue number into the deliverable**: the code comment, the
   module docstring's deviation list and the role doc (`docs/roles/<role>.md`)
   carry `(#N)`. A workaround with no ticket number is invisible to the next
   reader.
7. **Check the existing issues first.** A stale one may already claim the gap, or
   claim it wrongly — comment with the disproving evidence and recommend closing;
   do not close someone else's issue unasked.

## Report templates

Gap entry (Phase 3 artifact, reused in the Phase 7 report):

```
### GAP-<n>: <Ansible module/construct> — <one-line summary>
- Task(s): <file:line or task name>
- Evidence: enumerated <module(s)> (__all__ + docs members + root exports);
  greps: <patterns> → 0 matches
- Class: deliberate boundary | workaroundable | genuine gap | out of scope
- Impact: core-blocking | feature-only — <what the role loses>
- Options: 1) <workaround + deviation>  2) <extension sketch>
- Resolution: <chosen option + who approved it>
- Ticket: #<N> — filed, or "not filed: <boundary / scoped out / already tracked>"
```

Audit summary (the Phase 7 deliverable when the scope is audit-only):

```
# Migration audit: <role name>
## Verdict
<one paragraph: feasible as-is / feasible with workarounds / blocked — why>
## Coverage
<counts: N covered, N barrier, N recipe, N workaround, N GAP> + the full table
## Gaps (ranked, core-blocking first)
<gap entries — NEW gaps only, each with its absence proof>
## Deviations
<every workaround: Ansible behavior vs reemote behavior, one line each>
## Next actions
<implement the role / extend the library / descope — offer, don't start>
```
