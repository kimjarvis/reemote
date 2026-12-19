---
name: migrating-pyinfra-facts
description: Migrate a pyinfra fact (e.g. dnf.DnfPackages, systemd.SystemdEnabled, linux.LinuxName) into the reemote project. Use when the user asks to port, migrate, mirror, or add a pyinfra fact to reemote, or mentions fact parity with pyinfra. Covers the fact class, exports, SimulatedHost seam, pytests, docs page entry, and runnable example.
---

# Migrating a pyinfra fact to reemote

A reemote fact is a plain class with an `async def process(cls, host, ...)`
classmethod that gathers the raw value and returns it. Facts are phase-unaware,
never yielded by generators, and read through `FactCache.get` (or directly via
`gather_fact` / `process` in examples). Every fact has two transport paths:

1. **SimulatedHost seam**: `getattr(host, "<state_field>", None)` — if the test
   host exposes the state field, return a copy of it directly.
2. **Real transport**: `await host.run_shell(cls.COMMAND)` over asyncssh, then
   parse the stdout with a pure `parse` classmethod.

## Workflow

Copy this checklist and track progress:

```
Migration Progress:
- [ ] Step 1: Study the pyinfra fact
- [ ] Step 2: Implement the fact class
- [ ] Step 3: Export it
- [ ] Step 4: Add the SimulatedHost seam
- [ ] Step 5: Write pytests
- [ ] Step 6: Document it in docs/
- [ ] Step 7: Write the example script
- [ ] Step 8: Verify (pytest + ruff + zensical)
```

### Step 1: Study the pyinfra fact

Read the pyinfra source (installed copy or GitHub `pyinfra/facts/<module>.py`)
and note:

- The fact class name, its `command` (the shell run on the host), and its
  `process`/parser logic including edge cases (headers, blank lines, hint
  lines, dedup, sorting).
- The **documented example result** from pyinfra's docs and the canned outputs
  from pyinfra's own fact tests (`tests/test_facts.py`) — reemote's tests
  reuse both verbatim for parity.
- Any pyinfra options or behaviors to deliberately drop; record them in the
  comment block below the fact's docstring (existing modules state e.g.
  "pyinfra's `reloaded` ... options are deliberately dropped").

Decide the target reemote module: an existing namespace under
`src/reemote/modules/` (`dnf`, `files`, `server`) or a new
`<module>/<module>.py` package mirroring their layout.

### Step 2: Implement the fact class

Add the fact under the `# --- Facts ---` section of the module source,
following the house pattern (see `DnfEnabledModules` in
`src/reemote/modules/dnf/dnf.py` for the class structure, and the fact
documentation style below for the docstring):

````python
class FactName:
    """One-line summary of the question the fact answers.

    **Commands:**

    ```bash
    <the exact shell issued on the host>
    ```

    **Returns:**

    ```python
    <ReturnType>
    ```

    **Raises:**

    ```python
    HostConnectionError
    ```

    Examples:
        Examples can be found in ``examples/modules/<mod>/<mod>_<fact_snake>.py``.
    """

    # Mirrors pyinfra's ``<module>.<FactName>``: <what it parses and what is
    # ignored>. Note deliberate deviations from pyinfra here. Developer-facing
    # prose lives in comments like these, never in the rendered docstring.

    #: Shell used to gather the value over SSH.
    COMMAND = "<the pyinfra command>"

    @classmethod
    def parse(cls, output: Iterable[str]) -> <ReturnType>:
        """Parse <command> rows into <return shape>. Pure and testable."""

    @classmethod
    async def process(cls, host: Host) -> <ReturnType>:
        state = getattr(host, "<state_field>", None)
        if state is not None:
            # SimulatedHost seam: read the in-memory state directly.
            return <copy of state>
        # Real transport: gather over asyncssh from the host's connection.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())
````

Fact documentation style (canonical reference: `ApkAutoremovablePackages` and
its entry type `ApkPackageVersion` in `src/reemote/modules/apk/apk.py`):

- The fact class docstring has exactly five parts, in order: a one-line
  summary; a `**Commands:**` label followed by a fenced ```` ```bash ```` block
  showing the exact shell issued on the host (parameterized facts show a
  placeholder, e.g. `apk info -a <package> 2>/dev/null || true`); a
  `**Returns:**` label followed by a fenced ```` ```python ```` block showing
  the return type (including `| None` when absent values report `None`); a
  `**Raises:**` label followed by a fenced ```` ```python ```` block listing
  the exception names; and an `Examples:` section pointing at the runnable
  example script.
- The three labels are bold, capitalized and plural markdown headings:
  `**Commands:**`, `**Returns:**`, `**Raises:**` — never the old lowercase
  `command:`/`return:`/`raises:` forms and never singular. They are markdown
  labels, NOT Google docstring sections (the filtered-out `process`/`parse`
  methods are what actually raise, so a Google `Raises:` table would be
  wrong); `**Raises:**` goes after `**Returns:**`, before `Examples:`.
- `**Raises:**` content rule: every real-transport fact lists
  `HostConnectionError` (raised from connect); add `CommandNotFoundError`
  (exit 127) only when the command lacks a `|| true` guard — a guarded
  command masks 127 in the shell. `parse` is pure/total and never raises.
- The example-pointer heading MUST be the plural `Examples:` — the singular
  `Example:` is not a griffe Google section alias and silently renders as a
  collapsible admonition box instead of an inline section.
- The fact's entry TypedDict docstring contains ONLY an `Attributes:` section
  (no summary line, no prose) — one entry per field, describing shape and
  empty-value defaults.
- All other developer-facing prose — pyinfra parity notes, deliberate
  deviations, parsing mechanics, example payloads — lives in `#` comments
  below the docstring (or below the TypedDict's `Attributes:` docstring).
  Comments never render in the docs.
- Never delete existing docstring text when restyling: convert it to `#`
  comments so it stays available to developers.
- This style applies to facts and their entry TypedDicts only. Operations
  keep their own Google style (`Args:`/`Yields:`/`Examples:`) — do not
  restyle operation docstrings.

Conventions:

- Arguments a fact takes (e.g. a service name) are positional parameters of
  `process` after `host`; quote user-supplied strings in shell with
  `shlex.quote`.
- Return copies at the seam (`set(...)`, `list(...)`, `dict(...)`) so callers
  never mutate simulated state.
- Keep parsing in `parse` (or a module-level helper prefixed `_`) so tests can
  feed canned output; `process` only chooses the transport.
- Docstrings are Google style, `#:` comments document UPPERCASE constants
  (Zensical renders constants' `#:` comments but filters the constants
  themselves out of the API page).
- Name the fact after pyinfra's, prefixed by the module (`DnfRepoList`,
  `SystemdServiceEnabled`); pick a `<state_field>` name that cannot collide
  with `Host` inventory fields (`tags`, `roles`, ...).

### Step 3: Export it

Update all three `__all__` lists and imports, keeping them alphabetically
sorted:

1. The module source's `__all__` (`src/reemote/modules/<mod>/<mod>.py`).
2. The module package `__init__.py` (`src/reemote/modules/<mod>/__init__.py`)
   — re-exports everything so both `<mod>.fact_op` and `<mod>.FactName` work.
   For a brand-new module also add it to `src/reemote/modules/__init__.py`.
3. The top-level `src/reemote/__init__.py` (import + `__all__`), so examples
   can `from reemote import FactName`.

### Step 4: Add the SimulatedHost seam

In `tests/simulated_host.py`:

- Add the `<state_field>` dataclass field with a `field(default_factory=...)`
  matching the fact's return type, plus a comment naming the fact it backs.
- Update the class docstring's seam list and the module docstring's bullet
  listing which facts read which fields.
- Only if the migration also adds an operation: extend `execute_command`'s
  `match` with the new command descriptor (an unknown descriptor must stay a
  hard `TypeError`).

### Step 5: Write pytests

Add tests in `tests/modules/<mod>/test_<mod>.py` (create the package with an
empty `__init__.py` if new). Async tests need no decorator
(`asyncio_mode = "auto"`). Cover, following the existing dnf test style:

- **Real-transport parity**: a `CannedShellHost` (defined at the top of
  `test_dnf.py` — reuse the pattern) returns pyinfra's documented example
  output verbatim; assert `process` returns pyinfra's documented example
  result.
- **Parser edge cases**: headers, blank lines, hint lines, dedup/sorting —
  reuse the canned outputs from pyinfra's own fact tests.
- **Simulated seam**: construct `SimulatedHost(name="h", <state_field>=...)`
  and assert `process` returns it, bypassing the shell.
- If an operation consumes the fact: cache behavior, changed/reason reporting,
  and lockstep properties as the existing tests do.

### Step 6: Document it in docs/

- `docs/modules/<mod>.md`: add the fact to the `::: reemote.modules.<mod>.<mod>`
  `members:` list under `## Facts` (create the page and its `zensical.toml` nav
  entry for a new module). Add the entry TypedDict right after its fact.
- After building, check the rendered page shows the fact's
  `**Commands:**`/`**Returns:**`/`**Raises:**` blocks and inline `Examples:`
  section, and the entry TypedDict's `Attributes:` — and that no comment
  prose leaked into the output.
- `docs/examples.md`: mention the new example where the read-only
  fact-gathering examples are listed, and add a `::: <example_module_name>`
  block with `options: members: []` in the right section — mkdocstrings
  renders the example's own docstring, so the script stays the source of
  truth.

### Step 7: Write the example script

Create `examples/modules/<mod>/<mod>_<fact_snake>.py`, modeled on
`examples/modules/dnf/dnf_enabled_modules.py`:

- Long module docstring explaining the inventory → `Host.from_inventory` →
  `gather_fact` → print flow, and a `Run it with:: uv run python
  examples/...` line.
- Module-level `INVENTORY` of real hosts (web1/web2 on `192.168.0.x`,
  `kjarvis` user, `id_ed25519` key) — examples connect for real; the pytest
  suite never does.
- `async def main()` that gathers the fact with `gather_fact(hosts, FactName)`,
  closes every host with `aclose` in a `finally`, and prints results in
  inventory order with `json.dumps(..., indent=2)`.
- Import from the public API only: `from reemote import FactName, Host,
  gather_fact`.

### Step 8: Verify

```bash
uv run pytest tests/ -q          # all tests, no network
uv run ruff check .              # lint
uv run --group docs zensical build # docs render (site/ is generated output)
```

## Notes

- Facts must stay deterministic and side-effect free: `process` only reads.
  Operations set `ctx.changed`/`ctx.reason` and yield descriptors; facts never
  touch either.
- When pyinfra's fact is keyed on a normalized name (like systemd units),
  share the normalization helper between fact and operation and document that
  simulated state must use the normalized form.
- A wait on a new fact (`WaitForFactCommand`) requires a matching branch in
  `SimulatedHost.check_wait`; an unsupported fact there is a hard error.


