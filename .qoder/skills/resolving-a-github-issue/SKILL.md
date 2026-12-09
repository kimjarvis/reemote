---
name: resolving-a-github-issue
description: End-to-end GitHub workflow for resolving a numbered reemote issue on a dedicated branch — read the issue, create a branch, fix the code, ask whether the fix is OK, run the gates, commit the branch, push, comment on and close the issue, fast-forward merge into main, and delete the branch. Use when asked to fix, address, resolve or close a GitHub issue in this repo, or to run the issue-to-main branch workflow with the gh CLI and git.
---

# Resolving a GitHub issue

The fixed, branch-based lifecycle that turns a numbered reemote GitHub issue
into merged `main`. Run the ten steps **in order**; each lists the exact command
and the gotchas learned the hard way. The branch is named for the issue number
(this repo uses the bare number — issue #3 → branch `3`). The remote is
`git@github.com:kimjarvis/reemote.git` and `gh` is already authenticated as the
repo owner.

This skill is about the **process only**. The actual code fix in Step 3 is out
of scope — defer it to the relevant domain skill (`migrating-pyinfra-operations`,
`migrating-pyinfra-facts`, `converting-inplace-to-spool-install`).

## Workflow

Copy this checklist and track progress:

```
Issue Progress:
- [ ] Step 1: Read the issue
- [ ] Step 2: Create a branch
- [ ] Step 3: Fix the code
- [ ] Step 4: Ask whether the fix is OK
- [ ] Step 5: Run the gates
- [ ] Step 6: Commit the branch
- [ ] Step 7: Push
- [ ] Step 8: Comment on and close the issue
- [ ] Step 9: Merge into main (fast-forward)
- [ ] Step 10: Delete the branch
```

### Step 1: Read the issue

```bash
cd /home/kim/reemote && gh issue view <N> --json number,title,state,body,labels
```

Always request explicit `--json` fields. A bare `gh issue view <N>` aborts with a
GraphQL error because the Projects-classic `projectCards` field is deprecated —
the `--json` form avoids that query entirely.

### Step 2: Create a branch

Branch from an up-to-date `main`, named for the issue number:

```bash
git checkout main && git pull --ff-only && git checkout -b <N>
```

### Step 3: Fix the code

Implement the change the issue asks for, using the appropriate domain skill.
Keep the working tree scoped to this issue — do not fold in unrelated edits.

### Step 4: Ask whether the fix is OK

Before gating or committing, present the implemented fix and get the developer's
explicit approval (use the AskUserQuestion tool when available). **Do not commit
an unapproved fix.** If the fix touches a documented design decision or has a
plausible alternative, surface the choice here rather than assuming.

### Step 5: Run the gates

All three must be green before committing. Use the project `.venv` (bare
`python`/`mkdocs` resolve to a miniconda env without the project deps):

```bash
cd /home/kim/reemote
.venv/bin/ruff check .                                    # -> "All checks passed!"
.venv/bin/python -m pytest tests/ -q                      # -> all passed
NO_MKDOCS_2_WARNING=1 .venv/bin/mkdocs build --strict     # -> exit 0, no real warnings
```

- The pytest pass **count is a moving baseline** — only zero failures matter.
- `mkdocs build --strict` always prints an MkDocs 2 / Material EOL **INFO**
  notice containing the word "warning"; `NO_MKDOCS_2_WARNING=1` suppresses it.
  Trust the **exit code** and grep for line-start `WARNING`/`ERROR`.
- If a gate fails, fix and re-run all three; never commit on a red gate.

### Step 6: Commit the branch

Scope the commit. Check `git status --short` first: `.idea/` and `.qoder/` are
untracked and **deliberately excluded** — stage only tracked modifications:

```bash
git add -u          # never `git add .` — it would add .idea/ and .qoder/
git commit -F - <<'EOF'
<type>: <one-line summary>

<why + what changed>

Refs #<N>
EOF
```

Use a conventional prefix (`fix:`, `feat:`, `docs:`) and end with `Refs #<N>`.

### Step 7: Push

```bash
git push -u origin <N>
```

### Step 8: Comment on and close the issue

Summarize what was done. For a long formatted body, write it to a temp file
**inside the repo** (the Write tool cannot write to `/tmp` — it is outside the
workspace), post it, then delete it:

```bash
gh issue comment <N> --body-file .issue<N>_comment.md
rm -f .issue<N>_comment.md      # or delete via the file tool
```

Keep the comment factual: the change, the files/joints touched, and the gate
results. Then close the issue — the fix is pushed, so it is resolved:

```bash
gh issue close <N>
```

Close **after** the push (Step 7) and after the comment, so the issue carries
its resolution summary when it closes. Do not wait for the merge.

### Step 9: Merge into main (fast-forward)

```bash
git checkout main && git merge --ff-only <N> && git push origin main
```

`--ff-only` enforces the fast-forward this workflow expects (the branch is
`main` plus the new commit). If it refuses, `main` has diverged — **stop and
reconcile**; never force. A normal (non-force) push to `main` is fine here;
**never force-push `main`**.

### Step 10: Delete the branch

```bash
git branch -d <N>                 # safe delete; succeeds only when merged
git push origin --delete <N>
git pull                          # confirm main is up to date
```

## Notes

- Order matters: the issue comment and close (Step 8) happen **after** the
  push and **before** the merge, so the issue records the fix and closes while
  the branch still exists.
- Every remote-affecting step (push, merge-push, branch delete) is done only as
  this workflow directs; the merge to `main` and branch deletion are the
  explicit end state, not optional cleanups.
- `git branch -d` (lowercase) is the guard: it fails if the branch is not fully
  merged, which is the desired safety check before deleting.
