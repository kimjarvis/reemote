---
name: add-operation-examples
description: Add runnable inline code examples to a reemote operation function's docstring Examples section (e.g. apk.packages, dnf.packages, systemd.service, files.put). Use when asked to add, write or improve docstring examples for a reemote operation under src/reemote/modules/, or to show how an operation is called with op(). Every example must reflect the real public API and parameter schema.
---

# Add inline examples to a reemote operation docstring

A reemote operation (`async def <name>(ctx, ...)`) documents itself with a
Google-style docstring whose `Examples:` section is rendered directly by
mkdocstrings on `docs/modules/<mod>.md`. This skill adds **short `op(...)`
call snippets** inside that section — the way a caller actually drives the
operation — without disturbing the trailing "Examples can be found in
``examples/...``" pointer to the full runnable script.

Canonical result (do not deviate): the `apk.packages` docstring in
`src/reemote/modules/apk/apk.py`.

## What an example is (and is not)

- An example is a **call site**: it builds an `OperationRequest` with `op()`,
  naming the operation by its namespace (`apk.packages`, `dnf.packages`,
  `systemd.service`, `files.put`, ...). It is *not* a full deploy program — no
  `run()`, no inventory, no `main()`. The full end-to-end program lives in the
  `examples/` script the pointer line references.
- **Write each call as `yield op(...)`.** Requests are built inside a deploy
  generator (`def deploy(host: Host) -> Generator[OperationRequest]:`), which
  yields them, so the `yield` shows the real call shape — a bare `op(...)` that
  only constructs the request would mislead the reader into thinking the
  operation runs immediately.
- Import only from the **public API**: `from reemote import op, <mod>` (add
  other public names — e.g. `server`, `files` — as needed). Never import from
  `reemote.modules...` internals, and never reference a command descriptor
  (they are not documented API objects).
- `op(...)` kwargs must stay **hashable**: sequences are spelled as tuples
  (`packages=("htop", "tree")`), never list/dict literals. `sudo`/`su`/`doas`
  and `name` are valid `op()` meta-parameters to show; `when` is fine as an
  illustrative guard on a line the reader can skip.

## Workflow

Copy this checklist and track progress:

```
Add-examples Progress:
- [ ] Step 1: Read the operation signature and body
- [ ] Step 2: Pick representative examples (one per distinct dimension)
- [ ] Step 3: Write the snippets
- [ ] Step 4: Insert under Examples: above the pointer line
- [ ] Step 5: Verify (ruff + zensical build --strict)
```

### Step 1: Read the operation signature and body

Open the operation in `src/reemote/modules/<mod>/<mod>.py`. Note every
parameter, its type, its default, and — from the generator body — what each
flag actually changes (which command it renders, which branch it takes). The
`Args:` block and the `#` comments below the docstring state the semantics and
any deliberate deviations from pyinfra.

**If there is an equivalent pyinfra operation** (`pyinfra/operations/<mod>.py`,
or its docs at https://pyinfra.com/operations/<mod>.html), use pyinfra's
documented examples for **inspiration on which call shapes are worth showing** —
the option combinations pyinfra chose to illustrate usually mark the meaningful
dimensions. But the snippets must reflect **reemote's** signature and behaviour,
not pyinfra's: drop/rename any option reemote does not have (recorded in the
`#` comments) and never copy pyinfra's `Hosts`/`State` call form.

### Step 2: Pick representative examples

Choose a **small, non-repetitive** set — one snippet per dimension that changes
what a caller must know:

- The **primary/common** call (e.g. install a couple of packages).
- Each **mutually exclusive direction or mode** that isn't the default (e.g.
  removal via `present=False`; upgrade via `latest=True`).
- Any **operation-specific modifier** worth surfacing (e.g. apk's
  `no_cache=True`/`no_scripts=True`; a `path`/`filename` override; version
  pins like `"nginx=1.24.0-r0"`).

Rules of thumb:

- If the parameters are **obvious** (a single required name plus trivial flags),
  **one example is enough** — do not pad.
- Do not repeat a snippet that only differs by a package/service name.
- Prefer 2–4 snippets; more than that usually means you are being repetitive.
- Comment each snippet with a one-line intent and, where useful, the concrete
  shell it produces (`# -> apk add --no-cache curl`) so the reader sees the
  effect.

### Step 3: Write the snippets

Use a fenced `python` block. Keep names realistic but minimal. Model the shape
on `apk.packages`:

````python
from reemote import op, apk

# Install two packages (Alpine writes the root-owned apk DB, so elevate with doas)
yield op(
    apk.packages,
    name="Install baseline packages",
    packages=("htop", "tree"),
    doas=True,
)

# Remove packages
yield op(
    apk.packages,
    name="Remove old packages",
    packages=("htop",),
    present=False,
    doas=True,
)
````

- Show privilege escalation the way the operation's own comments advise (apk →
  `doas`; apt/dnf/systemd → `sudo`) — but do not over-explain; one intent
  comment per snippet is enough.
- Use the parameter names exactly as the signature spells them.

### Step 4: Insert under `Examples:` above the pointer line

In the docstring, the `Examples:` section keeps its existing pointer sentence
**last**. Put the fenced block **immediately under `Examples:`** and keep the
"Examples can be found in ..." line after a blank line:

```python
    Examples:
        ```python
        from reemote import op, <mod>

        # <intent>
        yield op(...)

        # <intent>
        yield op(...)
        ```

        Examples can be found in ``examples/modules/<mod>/<mod>_<name>.py``.
```

Indentation is exact and matters for rendering: `Examples:` sits at the
docstring's own indent (4 spaces), and the fenced block plus every code line are
indented **4 more spaces** than `Examples:` (8 spaces total). The closing ```
fence aligns with the opening one. Do not change the pointer line's text.

Use `SearchReplace` targeting the unique `Examples:` + pointer lines of the
specific operation (disambiguate with surrounding docstring text if the phrase
repeats in the file).

### Step 5: Verify

```bash
uv run ruff check src/reemote/modules/<mod>/<mod>.py   # docstring is valid, no format break
uv run --group docs zensical build --strict            # block renders, zero warnings
```

The snippets are documentation comments, not executed code, so pytest is
unaffected; the strict docs build is the real gate (it renders the operation
from source).

## Notes

- These are **docstring** examples for readers of the API page. They are
  separate from the runnable scripts under `examples/` (which the pytest suite
  discovers and drains); do not touch those here.
- If the operation has no meaningful non-default parameters, a single snippet is
  the correct outcome — resist inventing variations.
- Keep the fenced block's Python syntactically valid even though it is not run;
  a broken snippet reads as a bug in the library.
