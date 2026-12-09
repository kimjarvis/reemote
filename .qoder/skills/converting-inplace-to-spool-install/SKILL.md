---
name: converting-inplace-to-spool-install
description: Convert a reemote in-place protected-file operation (descriptors that mutate a root-owned file with `sh -c 'echo ... >>'` or `sed -i`) into a spool-and-install operation (read the file's text with a dedicated raw-content fact, apply a pure transform, scp the result to a /tmp spool named after the managed file, then install it with an elevated `sh -c`). Use when the user asks to convert, rewrite, port or align an operation with the spool-and-install write family, asks why an operation edits a protected file in place, or names apt.repo, apt.key, files.install, dnf.repo or apk.repository as the model. Covers the read-back fact, the transforms, the two descriptors, exports, SimulatedHost seam, pytests, docs and example prose, and the gate set.
---

# Converting an in-place operation to spool-and-install

A reemote operation that writes root-owned state belongs to one of two families,
decided by whether the payload is **whole content** or a **delta**:

- **In-place**: descriptors render `sh -c 'echo <line> >> <file>'` or
  `sed -i /<pattern>/d <file>`, so a shell tool mutates the protected file. This
  is pyinfra's approach.
- **Spool-and-install**: the file's text is copied off the host, edited
  *functionally on the controller*, pushed back to a world-writable `/tmp` spool
  over scp, and an elevated `sh -c` overlays the protected file with it. For
  every future conversion the text comes from a **dedicated raw-content fact**
  (never a parsed fact's entries) and the spool is a **dest-derived sha1** path
  — see *Decide before coding*. Members:
  `files.install`, `apt.key`, `apt.sources_file`, `apt.repo`, `apk.repository`,
  `dnf.repo` (write branch), `dnf.key`, `gpg.key`, `gpg.import_key`,
  `sysctl.setting`/`sysctl.conf`, `systemd.dropin`/`tmpfiles`/`sysusers`,
  `server.user_authorized_keys` (state verbs stay in-place; `delete_keys`
  rewrite included), `server.etc_hosts`.

Two library invariants force the shape of a conversion:

1. **Transfers never elevate.** A `TransferCommand` rides the connection's scp
   channel as the login user, so the request's `sudo` cannot put a file under
   `/etc`; root-owned content writes therefore need the `/tmp` spool plus a
   separate elevated shell descriptor. `command_shell` never elevates a transfer
   rendering, so the log shows an unprivileged `$ scp ...` line followed by a
   `$ sudo sh -c '...'` line — two privilege levels in one request, by design.
2. **The determinism guard.** Both deploy phases re-run the generator body and
   the driver compares the resulting `OperationRequest` values, so spool names
   must be deterministic (no timestamps, no random names) and every descriptor
   field must be hashable and value-stable (a `str` payload, wrapped in
   `io.BytesIO` only at transfer time).

The canonical completed conversion — study it before starting — is `apt.repo` in
`src/reemote/modules/apt/apt.py`
(`_repo_line_pattern`, `_repo_spool_path`, `_add_repo_line`, `_remove_repo_line`,
`AptRepoUploadCommand`, `AptRepoInstallCommand`); see
[apt-repo-worked-example.md](apt-repo-worked-example.md) for its concrete code and
the full touchpoint list. `apk.repository` is the second completed conversion and
the one that proves the spool derivation is a rule rather than a consequence of
`apt.repo`'s multi-file `filename` option: it manages exactly one path and still
derives the name from it.

## Decide before coding

Two of the design choices are **settled project decisions** — do not re-litigate
them and do not ask the developer about them:

- **Raw content comes from a dedicated content fact.** The current text is read
  with an in-namespace raw-content fact (`test -e` + marker + `cat`, returning
  `str | None`) applied inside the operation. Never rebuild the file from a
  *parsed* fact's entries (that destroys comments, blank lines, ordering and any
  line the parser skips), never import another namespace's fact, and never yield
  an scp *download* descriptor (that would put a transfer in the prepare phase and
  break the fact/operation split). If the namespace has no such fact yet, **add
  one** — it is a first-class deliverable of the conversion, with its own exports,
  docs entry and tests.
- **The spool always lives inside a dest-derived sha1 directory**: the spool
  *file* is `/tmp/reemote-<ns>-<op>-<sha1(dest)[:16]>/<op>.<ext>`, returned by a
  module-level `_spool_path(dest)` helper, the `files.install` / `apt.repo`
  pattern. Never spool to a bare path at the top level of `/tmp`, and never use a
  fixed spool constant even when the operation edits exactly one file today: the
  derived directory is deterministic either way, it keeps two requests that ever
  target different paths from clobbering each other, the install `rm -rf`s the
  whole directory so no leftover lands in `/tmp`, and it matches every sibling
  conversion. An operation with no dest file (`dnf.key`, `gpg.import_key`)
  derives the directory from a fixed byte constant instead.

What still needs the developer (AskUserQuestion, recommended option first) is the
one judgment call and anything genuinely operation-specific:

1. **Is a conversion even the right call?** Convert when the operation must
   *preserve the rest of a protected file* and the edit is only fixpoint-safe if
   it knows the file's current text (append-without-duplicating, delete-a-line-
   among-others). Do **not** convert when the payload is not the file's text
   (a redirect of tool output — `iptables.save`, `mysql.dump`, `postgresql.dump`,
   `gpg.export_key`; a `touch`; `mkdir`/`rm -rf`; `files.file`/`link`/`directory`
   state verbs) or when a CLI tool owns the file (`apt.ppa`, `git.config`).
2. **Any existing validation or semantic the conversion puts in tension** — e.g.
   whether an unparseable value should keep raising or adopt the sibling
   operation's tolerance. Preserve it by default (the conversion changes the
   *write mechanism* only) and ask only when the new shape makes the old rule
   questionable.

Record each chosen deviation from pyinfra in the `#` comment block below the
operation's docstring, as the existing modules do.

## Workflow

Copy this checklist and track progress:

```
Conversion Progress:
- [ ] Step 1: Triage, and ask only about the open judgment calls
- [ ] Step 2: Inventory every touchpoint of the old form
- [ ] Step 3: Add the raw-content fact (reuse only if the namespace has one)
- [ ] Step 4: Write the pure transforms
- [ ] Step 5: Write the upload + install descriptors
- [ ] Step 6: Rewrite the operation body
- [ ] Step 7: Update the exports
- [ ] Step 8: Replace the SimulatedHost seam
- [ ] Step 9: Run ruff EARLY
- [ ] Step 10: Rewrite the pytests
- [ ] Step 11: Update docs and example prose (incl. cross-namespace refs)
- [ ] Step 12: Gates
```

### Step 1: Triage, and ask only about the open judgment calls

Apply question 1 of *Decide before coding*. If the answer is "no", stop and say
so — keeping an operation in-place is a legitimate outcome, and the reason belongs
in the operation's `#` comments and the docs page. The read-back fact and the
spool path are already settled there, so only raise a second question when the
conversion puts an existing validation or semantic in tension.

### Step 2: Inventory every touchpoint of the old form

Grep the exact old descriptor class names and the SimulatedHost mutator names
across `src/`, `tests/`, `examples/` and `docs/` before editing anything; the
conversion touches all four trees and a missed doc reference breaks
`mkdocs build --strict`. Also grep the *other* namespaces for the operation's
name and the old class names in their **docstrings and `#` comments**, not just
their docs pages — sibling pages (`apk.md`, `server.md`, …) and sibling
descriptor docstrings (a `server.py` descriptor once named apk's
append wrapper as its own precedent) compare their own in-place idiom against
this one and go stale
silently, and no gate catches them.

### Step 3: Add the raw-content fact

Reuse the namespace's existing raw-content fact when there is one (`AptSourcesFile`
backs both `apt.sources_file(present=False)` and `apt.repo`; `DnfRepoFile` is the
pattern's origin). Otherwise add one — a parsed fact is **not** a substitute, and
neither is another namespace's content fact:

- `PATH`/`command(path)` renders
  `test -e <quoted path> && { printf '#reemote-<marker>\n'; cat -- <path>; }`.
  The bare `&&` is safe on a missing file: `Host.run_shell` only raises on exit
  127, and an empty stdout simply reads as `None`.
- The marker is what separates *absent* (`None`) from *present but empty*
  (`""`) — never collapse the two, or the removal direction cannot delete an
  empty leftover. A sibling parsed fact that tolerates a missing file with
  `|| true` still needs this separate fact for its text.
- `process()` short-circuits on the simulated seam first
  (`getattr(host, "remote_files", None)` → decode, else `None`), then falls back
  to `host.run_shell`. Duck-type the seam; never import `tests/`. The fact is a
  documented object: it needs the standard docstring template, its exports and a
  `docs/modules/<ns>.md` `members:` entry (unlike the descriptors).
- **Never import another namespace's fact.** The zero-cross-module-import
  invariant is why `apt.repo` reads `AptSourcesFile` and not `files.FileContents`.

### Step 4: Write the pure transforms

Module-level functions beside the operation, one per direction:

```python
def _add_line(content: str | None, line: str) -> str:
    if not content:
        return f"{line}\n"
    regex = re.compile(_line_pattern(line))
    if any(regex.match(row) for row in content.splitlines()):
        return content          # fixpoint: never duplicate what the file holds
    separator = "" if content.endswith("\n") else "\n"
    return f"{content}{separator}{line}\n"
```

- Both directions share one anchored, escaped whole-line pattern
  (`re.sub(r"([\.\\\+\*\?\[\^\]\$\(\)\{\}\-])", r"\\\1", line)` wrapped in
  `^.*` / `.*$`), so the append never duplicates a line the removal would delete.
- Signatures are `(content: str | None, ...) -> str`, idempotent
  (`f(f(x)) == f(x)`) and side-effect free, so both phases derive the same
  content from the same fact value.
- Preserve the untouched lines, their order, comments and the file's own trailing
  newline; keep the mode reset (`chmod 0644`) in the install, not in the text.
- Because both directions share the contains-match, **the append is gated by the
  removal's pattern too**: adding a line whose text already appears anywhere in
  the file — even inside a comment, or in a differently-spaced tagged line —
  becomes a content-level no-op instead of the extra line `echo >>` wrote. That
  is the one *behaviour* change the conversion makes, so it needs a docs sentence
  and a test of its own, not just a passing fixpoint assertion.

### Step 5: Write the upload + install descriptors

Add the spool-name helper first — every conversion derives it from the managed
path, even a single-file operation (`apt.repo`'s `_repo_spool_path`, the
`files.install` `_install_spool_path` pattern; a fixed constant is not the house
shape any more):

```python
def _spool_path(dest: str) -> str:
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-<ns>-<op>-{digest}/<op>.<ext>"
```

Then the two frozen dataclasses beside the operation (full text in the worked
example):

```python
@dataclass(frozen=True)
class <Ns>UploadCommand(TransferCommand):
    content: str  # whole transformed text — hashable, stable across phases
    dest: str  # the /tmp spool file (inside a sha1-derived directory)

    def __str__(self) -> str:  # the loggable form command_shell falls back to
        return f"scp <<what it is>> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        # scp does not create parent directories and the spool now lives inside
        # a sha1-derived /tmp directory, so mkdir -p it first. Unprivileged:
        # /tmp is world-writable and a transfer never elevates.
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class <Ns>InstallCommand(Command):
    spool: str
    dest: str

    def shell(self) -> str:
        spool, dest = shlex.quote(self.spool), shlex.quote(self.dest)
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        # rm -rf the whole sha1-derived spool directory, not just the file, so
        # no leftover lands at the top level of /tmp.
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        inner = f"mkdir -p {parent} && cp {spool} {dest} && chmod 0644 {dest} && rm -rf {spool_dir}"
        return f"sh -c {shlex.quote(inner)}"
```

The `&&` chain **must** be wrapped in `sh -c`: a bare `sudo` prefix elevates only
the first command and leaves the cleanup running as the login user. All paths are
`shlex.quote`d. An empty `content` is a legitimate payload (a removal that empties
the managed file), so never special-case it in the descriptor.

### Step 6: Rewrite the operation body

Keep the existing presence/idempotence comparison first, so pyinfra's verbatim
no-op reasons survive, then add the content stage:

1. compare against the semantic fact (e.g. `AptSources`) → the original
   `'... exists'` / `'... does not exist'` no-ops;
2. `current = await ctx.facts.get(<ContentFact>, path)`;
3. `new = _add_line(current, line)` or `_remove_line(current, line)`;
4. **the two content-level no-ops the in-place form could never reach**: `new == current`
   means nothing to write, even when step 1 said a change is due (an unparseable or
   differently-scoped entry); set a distinct reason naming the managed path;
5. otherwise `ctx.changed = True`, `spool = _spool_path(path)`, set the "will be
   added to / removed from <path>" reason, and `yield` the upload (content = the
   transformed text, dest = the spool) then the install (spool, path).

Delete the old in-place descriptors. Update the `#` comment block: state the
family change, that the spool name is derived from the managed path so two
requests can never share one, that the transfer stays unprivileged regardless of
`sudo`, and that pyinfra's timestamped sed backup is gone (its timestamp is
non-deterministic across phases).

### Step 7: Update the exports

Three `__all__` sites: the module source, `src/reemote/modules/<ns>/__init__.py`
(import + `__all__` + docstring) and the top-level `src/reemote/__init__.py`
(descriptors and facts — the top level re-exports both). Remove the old
descriptor names from all three. The two sort orders are **different rulesets** and
only `ruff check` settles them, so verify rather than reason once and apply the
rule literally:

- `from ... import (...)` blocks (I001) sort **case-insensitively**, so an
  `XRepoUploadCommand` lands *after* `XRepository`/`XRepositoriesFile` (`s` < `u`
  in "repositories" vs "upload") while `XRepoInstallCommand` stays *before* them
  (`i` < `s`). Lowercase private helpers sort after every CamelCase member.
- `__all__` lists (RUF022) sort by literal **ASCII**, so the same
  `XRepoUploadCommand` precedes `XRepositories` (`U` < `s`). The two blocks in the
  same file therefore legitimately hold the same names in different orders.

### Step 8: Replace the SimulatedHost seam

In `tests/simulated_host.py`:

- swap the two `match` arms: `case <Ns>UploadCommand(content=content, dest=dest):
  self.put_file(io.BytesIO(content.encode()), dest)` and
  `case <Ns>InstallCommand(spool=spool, dest=dest): self.install_<ns>_<file>(spool, dest)`.
- replace the line-mutator helpers with one `install_*` method that mirrors the
  real install: `pop` the spool (return silently when it is absent — the paired
  `apt.key`/`apt.sources_file` mutators' tolerance), drop the entries the
  *previous* file text parsed into, write the new bytes, and refresh **every**
  field facts consult for that path together: `remote_files`, `existing_files`,
  `file_stats` (root/root, mode 644, size) and the parsed semantic store. The
  refresh must be content-based, not append-only, so a repeat install never
  duplicates an entry.
- update the seam-field comments that name the old mutators, and any sibling
  namespace's docstring that called itself "the `add_<x>_line` mirror".

### Step 9: Run ruff EARLY

```bash
.venv/bin/python -m ruff check .            # NEVER `ruff format`, in any form
```

Doing this before writing tests and docs collects ISC004 (implicit concatenation
inside a literal needs inner parentheses), UP012 (`b"..."` over `"...".encode()`),
I001/RUF022 ordering and the `**kwargs: Any` annotation in one cheap pass.

### Step 10: Rewrite the pytests

In `tests/modules/<ns>/test_<ns>.py`, mirroring the spool-and-install tests
already in the file (`apt.sources_file`, `apt.key`) rather than the old
echo/sed ones. The set a conversion must cover:

- **Descriptor rendering**: the upload's `__str__` and that `command_shell` never
  prefixes it with sudo; the install's `shell()` equals
  `f"sh -c {shlex.quote(inner)}"`, and `command_shell(cmd, sudo=..., su=...)`.
- **Spool determinism** (mandatory, because the name is always derived): the same
  `dest` maps to the same spool in both phases, a different `dest` maps to a
  different one, and the name keeps its `/tmp/reemote-<ns>-<op>-` prefix. If you
  assert quoting, put a space in the *directory* you assert on — `shlex.quote`
  leaves space-free paths unquoted, so `"/etc/apk repos/wei rd"` proves the
  quoting while `/etc/apk/repositories.d` silently does not — and assert through
  `shlex.split(shell)[2]`, never a raw substring of the quoted text.
- **The new content fact**, on both transports: the `remote_files` seam branch
  (absent path → `None`, empty file → `""`) and at least one `CannedShellHost`
  test feeding the real `test -e`/marker/`cat` stdout, since the seam short-circuit
  means the rest of the suite never executes the parse.
- **Transform purity**: idempotence, other lines preserved, trailing-newline
  handling, and the `None` (absent file) input.
- **Both no-op levels**: the fact-level no-op (unchanged from before) *and* the new
  content-level fixpoint no-op in each direction. Seed `remote_files` with the
  managed path in **every removal test** as well as the semantic seam field: an
  absent file now no-ops at the content stage, where the old `sed -i` form used
  to run against a missing path — a removal test that only seeds the parsed store
  silently stops exercising the install at all.
- **Seam**: upload alone writes only the spool; install alone moves it and updates
  existence/stats/parsed store; install without its spool changes nothing; a
  repeat install does not duplicate.
- **End to end**: add → noop across two `run()`s; `filename`-scoped add → remove
  (assert the emptied file and the `content=""` spool); the log contains
  `    $ scp ... -> <spool>` and `    $ sudo sh -c ...`; `dry=True` sends nothing;
  two identical requests in one deploy (apply-phase no-op); add-then-remove in one
  deploy.

### Step 11: Update docs and example prose

- `docs/modules/<ns>.md`: the operations-overview line, the operation's own
  paragraph (family, spool naming rationale, the two content-level no-ops, the
  deviations from pyinfra), the Example sentence, and — when Step 3 added one —
  the facts-overview line, the new fact's own paragraph and its `members:` entry
  (a fact is a rendered API object, so it belongs in the list its descriptors do
  not).
- `docs/examples/modules/<ns>.md`: the narrative for the example.
- `examples/modules/<ns>/<ns>_<op>.py`: the module docstring's description of what
  the operation sends (requests usually stay unchanged). Keep the deploy generator
  sync and branch-free; `tests/test_examples.py` statically scans examples, so a
  stale import in one fails the suite.
- **Cross-namespace audit**: revisit every sibling docs page that contrasts its own
  in-place idiom with this operation (`docs/modules/apk.md` for `apt.repo`) and
  re-check each claim. Add one sentence where the divergence is now real; leave
  claims about the shared *line-match* semantics alone if they are still true.
- Descriptors are **not** rendered API objects: never add one to a `members:` list
  or write a `[XCommand][reemote.modules...]` crossref to it — plain inline code
  only. A crossref to an undocumented fact/object breaks `--strict`.

### Step 12: Gates

```bash
.venv/bin/python -m ruff check .
.venv/bin/python -m pytest tests/ -q
NO_MKDOCS_2_WARNING=1 .venv/bin/python -m mkdocs build --strict
```

Capture each to a file with an explicit `echo "exit=$?"` marker and read the file
back (the shell tool intermittently returns empty output for piped or redirected
commands; an empty block is a transport artifact, never a verdict). Then grep the
old descriptor and mutator names across the repo to prove none survive, and
delete any temporary probe files you created in the workspace root.

## Notes

- The conversion changes the **write mechanism only**: parameters, pyinfra's
  no-op reasons and the semantic fact comparison must survive verbatim, or the
  parity claim in the `#` comments becomes false.
- `content` on a transfer descriptor is a `str`, not a stream: a fresh
  `io.BytesIO` per phase would be a different object and trip the determinism
  guard, while `str` compares by value.
- Two descriptors in one request run at different privilege levels — that asymmetry
  is the family's signature, not a bug, and belongs in both the docstring comment
  and the docs paragraph.
- A predictable `/tmp` spool name avoids *collisions*, not a hostile local user; on
  a multi-tenant host it remains a symlink-race exposure, the trade-off every
  spool-and-install operation here already makes. Say so rather than implying the
  name is a security property.
- Batched `SearchReplace` edits that span a docstring/comment seam can garble the
  wrapping of adjacent prose — anchor on short unique lines and re-read the region.
- `dnf.repo` shows the acceptable hybrid: whole-content writes spool, and a
  whole-file *removal* legitimately stays an in-place `rm -f`. Converting an
  operation does not obligate you to spool a branch that has no content to spool.
