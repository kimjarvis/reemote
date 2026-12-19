---
name: migrating-pyinfra-operations
description: Migrate a pyinfra operation (e.g. dnf.packages, systemd.service, files.link, server.wait) into the reemote project. Use when the user asks to port, migrate, mirror, or add a pyinfra operation to reemote, or mentions operation parity with pyinfra. Covers the async-generator operation, its typed command descriptor(s), exports, SimulatedHost seam, pytests, docs page entry, and runnable example.
---

# Migrating a pyinfra operation to reemote

A reemote operation is an **async generator** with the fixed signature
`async def <name>(ctx: OpContext, ...) -> AsyncGenerator[Command]`. It reads
facts through `await ctx.facts.get(FactClass, ...)`, decides whether a change
is needed, sets `ctx.changed` / `ctx.reason`, and **yields one typed command
descriptor per mutation**. It never touches the host directly — the driver
(`send_command`) maps each descriptor onto a host action. Every operation has
two lives:

1. **Prepare phase**: materialized against pre-deployment state to compute
   `(changed, reason, commands)` for the plan; nothing is sent.
2. **Apply phase**: re-materialized per lockstep step (fresh `FactCache`) and,
   when `changed`, each yielded descriptor is sent.

Because the same generator body runs in both phases and the driver pairs the
Nth request across hosts, the request sequence **must be deterministic**: never
branch the generator body on a mutable fact (that raises `DeterminismError`).

Descriptors come in three kinds (see `src/reemote/commands.py`):

- **Shell** (`Command`): implements `shell() -> str`; the driver runs it over
  asyncssh (elevated when the request is flagged `sudo`/`su`).
- **Transfer** (`TransferCommand`): implements `async transfer(host)`; copies
  bytes over the connection (scp), never a shell, always unprivileged.
- **Wait** (`WaitCommand`): implements `async wait(host)`; polls a fact until a
  predicate holds or `WaitTimeoutError` aborts the run.

> An idempotent operation needs a fact to compare against. Migrate or add that
> fact first with the sibling skill `migrating-pyinfra-facts`; this skill covers
> the operation side and assumes the facts it reads already exist (or are added
> alongside).

## Resolve conflicts with established design decisions

pyinfra operations sometimes assume capabilities reemote **deliberately does
not have**. When any part of the migration conflicts with an established design
decision, do not silently pick an approach and do not silently drop the feature:
**identify the conflict and ask the developer to choose how to resolve it** (use
the AskUserQuestion tool when available), presenting the plausible options and
their trade-offs. Proceed only once the developer has decided.

Worked example — file transfer. A pyinfra operation may upload or download a
file named by a **controller-side path** (`files.put`/`files.get` accept
`str | IO[Any]`, plus `add_deploy_dir`/`create_local_dir`/`force`). reemote
does **not** support passing file locations on the controller: transfers take a
seekable **IO-like object only**, and those local-path options are dropped. So a
migrated operation that moves bytes must use an IO stream, not a path — but
*how* to reconcile the specific pyinfra option (drop it, map it to a stream
helper, or something else) is a decision to surface to the developer, not to
assume.

Established decisions to check the pyinfra design against (non-exhaustive):

- **Library only, no CLI**; demo content lives in `examples/`, never `src/`.
- **IO-only transfers**: no controller-side path strings; identity-stable,
  seekable streams (per-host sinks for a download that writes its destination).
- **`sudo`/`su`/`name` are meta-parameters** consumed by `op()`, never operation
  parameters; run-as users and passwords come from the inventory `privilege`,
  never the operation.
- **Operations are async generators**; deploy generators stay sync and
  branch-free (determinism guard). Facts are phase-unaware.
- **Descriptors are frozen, hashable, and not rendered in the docs API.**
- **dnf** (not apt) is the package-management target.

When a conflict is found: name the specific pyinfra behavior, state the reemote
decision it clashes with, propose the resolutions with their trade-offs, and let
the developer pick. Record the chosen deviation in a `#` comment below the
operation's docstring
("pyinfra's ... is deliberately dropped/changed because ...").

## Workflow

Copy this checklist and track progress:

```
Migration Progress:
- [ ] Step 1: Study the pyinfra operation
- [ ] Step 2: Implement the command descriptor(s)
- [ ] Step 3: Implement the operation generator
- [ ] Step 4: Export it
- [ ] Step 5: Add the SimulatedHost seam
- [ ] Step 6: Write pytests
- [ ] Step 7: Document it in docs/
- [ ] Step 8: Write the example script
- [ ] Step 9: Verify (pytest + ruff + zensical)
```

### Step 1: Study the pyinfra operation

Read the pyinfra source (installed copy or GitHub `pyinfra/operations/<module>.py`)
and note:

- The operation function name, its **option set** (names, defaults, semantics)
  and which options are pyinfra global/meta arguments rather than real params.
- The shell command(s) it builds (pyinfra's `_<name>` command builders) and
  which **facts** it reads to decide idempotence.
- The **documented example** from pyinfra's docs and the assertions from
  pyinfra's own operation tests — reemote's tests reuse both for parity.
- Any pyinfra options or behaviors to deliberately drop; record them in the
  `#` comments below the docstring (existing modules state e.g. "pyinfra's
  `reloaded`, `command`, `user_mode` ... options are deliberately dropped").
- Any point where the pyinfra design **conflicts with an established reemote
  decision** (see *Resolve conflicts with established design decisions* above):
  surface it and ask the developer how to resolve it *before* implementing,
  rather than assuming an approach or silently dropping the feature.

Decide the target reemote module: an existing namespace under
`src/reemote/modules/` (`dnf`, `files`, `server`) or a new
`<module>/<module>.py` package mirroring their layout (facts, operations and
their descriptors all live in one source).

### Step 2: Implement the command descriptor(s)

Add each descriptor under the `# --- Operations ---` section, beside the
operation that yields it. A descriptor is a `@dataclass(frozen=True)`; pick the
base for how it executes (see `DnfInstallCommand`, `PutCommand` and
`WaitForFactCommand` as the three canonical models):

```python
@dataclass(frozen=True)
class NameCommand(Command):
    """One-line summary of the shell it renders."""

    packages: tuple[str, ...]          # hashable fields only
    extra_args: str | None = None

    def shell(self) -> str:
        parts = ["dnf", "install", "-y"]
        if self.extra_args:
            parts.append(self.extra_args)
        parts.extend(self.packages)
        return " ".join(parts)
```

Conventions:

- Fields must be **hashable and stable across phases**: use tuples (not lists),
  and for a `WaitCommand` pass module-level fact classes and predicates (never
  a lambda built inside the generator) and `kwargs` as a sorted tuple of items.
- Quote user-supplied strings in `shell()` with `shlex.quote`.
- A **non-shell** descriptor (transfer/wait) has no `shell()`; give it a
  `__str__` — that is the loggable form `command_shell` falls back to. Implement
  `async transfer(self, host)` or `async wait(self, host)` respectively.
- Only a brand-new descriptor *base* needs a driver change; a concrete
  descriptor subclassing `Command`/`TransferCommand`/`WaitCommand` is dispatched
  by `send_command` automatically.
- Descriptors are **not** rendered in the docs API (see Step 7); they are still
  exported for tests and re-use.

### Step 3: Implement the operation generator

The docstring **must** follow the apk pattern (canonical model: `apk.packages`
in `src/reemote/modules/apk/apk.py`): a one-line description, `Args:`
(rendered as "Parameters:"), `Yields:`, a `**Raises:**` block, and `Examples:`
— in that order, with **all other prose in `#` comments below the docstring**.

````python
async def name(
    ctx: OpContext,
    service: str,
    running: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """One-line summary.

    Args:
        ctx (OpContext): Execution context for the operation.
        service (str): Name of the service to manage.
        running (bool, optional): Whether the service should be running.
            Defaults to True.
        **kwargs: Additional keyword arguments.

    Yields:
        Command: Generated <module> service commands.

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError
    ```

    Examples:
        Examples can be found in ``examples/modules/<mod>/<mod>_<name>.py``.
    """

    # pyinfra ``<module>.<name>`` parity.
    #
    # State which options are stateless (always yield), which compare a fact,
    # and any deliberate deviations from pyinfra. Note whether the commands
    # need root ("flag the request ``sudo=True``"). ``**kwargs`` absorbs
    # pyinfra's global arguments (``op()`` already strips
    # ``name``/``sudo``/``su``).
    reasons: list[str] = []
    state = await ctx.facts.get(SomeFact, service)
    if running and state != "active":
        ctx.changed = True
        reasons.append(f"{service} not running, will start")
        yield NameCommand(action="start", unit=service)
    else:
        reasons.append(f"{service} already running")
    ctx.reason = "; ".join(reasons)
````

Conventions:

- **Fixed signature**: the first parameter is always `ctx: OpContext`; the rest
  are the operation's options as keyword arguments. `sudo`/`su`/`name` are
  meta-parameters handled by `op()` — they are *not* operation parameters.
- **Idempotent** options compare against a fact and yield only on a difference;
  **stateless/non-idempotent** options (`clean`, `update`, `daemon_reload`,
  `restarted`, a wait) always yield, like pyinfra's non-idempotent operations.
- Always set `ctx.reason` (even when unchanged — the plan shows it). Build it
  from a `reasons` list joined with `"; "` when several commands may yield.
- Keep the generator body **branch-free with respect to mutable facts** so the
  request sequence is identical in both phases.

Docstring conventions (enforced — a new operation that deviates is incomplete):

- **One-line summary** with no parity note; the pyinfra parity note and every
  other explanatory paragraph live in `#` comments below the docstring,
  starting `# pyinfra ``<module>.<name>`` parity.`.
- **`Args:`** is Google style: `ctx (OpContext): Execution context for the
  operation.` first, every option typed (`(bool, optional)`,
  `(str | None, optional)`, ...) with its default stated as a final
  "Defaults to X." sentence, and `**kwargs: Additional keyword arguments.`
  last. A `**kwargs` documented in `Args:` **must** be annotated
  `**kwargs: Any` in the signature — an unannotated one aborts
  `zensical build --strict` (griffe cannot resolve the type).
- **`Yields:`** is `Command: Generated ... commands.` for an idempotent
  operation, or e.g. `Command: The ... command, always (the operation is
  stateless).` for a non-idempotent one.
- **`**Raises:**`** is a markdown block (not a Google `Raises:` section)
  holding a fenced `python` code block with the exception names
  comma-separated in alphabetical order. Derive the list from the
  operation's **own code path**:
  the union of the `**Raises:**` lists of every fact it awaits
  (`ctx.facts.get` propagates them directly), plus direct validation raises
  in the generator body (e.g. `ValueError`), plus operation-specific
  descriptor failures (e.g. `WaitTimeoutError` for a wait). Generic driver
  apply-time errors (`CommandError`, `PrivilegeError`, apply-time
  `CommandNotFoundError` from the yielded shells) are **excluded**. When
  nothing on that path raises (a stateless op with no validation), the fence
  contains `None`.
- **`Examples:`** is plural (a singular `Example:` renders as an admonition)
  and reads `Examples can be found in
  ``examples/modules/<mod>/<mod>_<name>.py``.` — the script Step 8 creates.

### Step 4: Export it

Keep every `__all__` alphabetically sorted. Note the split: **descriptors and
facts are re-exported at the top level, but the operation function is reached
through its namespace** (`dnf.packages`), not the top level.

1. The module source's `__all__` (`src/reemote/modules/<mod>/<mod>.py`): add
   the operation function *and* its descriptor classes.
2. The module package `__init__.py` (`src/reemote/modules/<mod>/__init__.py`):
   re-export the operation, the descriptors and the submodule, so both
   `<mod>.<name>` and `<mod>.NameCommand` work.
3. The top-level `src/reemote/__init__.py`: import + `__all__` the new
   **descriptor** classes (alongside the existing ones). Do *not* add the
   operation function here.
4. For a brand-new namespace only: add it to `src/reemote/modules/__init__.py`
   (`from . import ... <newmod>` + `__all__`) and to the top-level
   `from .modules import ...` line and `__all__`.

### Step 5: Add the SimulatedHost seam

In `tests/simulated_host.py`:

- Extend `execute_command`'s `match` with a case for each new descriptor,
  mapping it to a state mutation. An unknown descriptor must stay a hard
  `TypeError` so new command types cannot be silently ignored.
- Add any state field the operation's facts read (with a
  `field(default_factory=...)` and a comment naming the fact it backs) and a
  mutation method invoked only via `execute_command`.
- A transfer/wait descriptor: mirror the existing `PutCommand`/`GetCommand`
  (content store) and `WaitForFactCommand` (`check_wait`) handling; a wait on a
  fact the simulation does not model is a hard `TypeError`.
- Update the class docstring's seam list and the module docstring's bullet
  listing which facts read which fields.

### Step 6: Write pytests

Add tests in `tests/modules/<mod>/test_<mod>.py` (create the package with an
empty `__init__.py` if new). Async tests need no decorator
(`asyncio_mode = "auto"`). Reuse the file's `CannedShellHost` and local
`materialize(host, request)` helper. Cover, following the existing style:

- **Descriptor rendering**: `shell()` output, and `command_shell(cmd, sudo=...,
  su=...)` for the elevated forms; a non-shell descriptor renders via `__str__`
  and has no `shell()`.
- **Idempotence**: action-needed → `ctx.changed`, the reason, and the yielded
  descriptor list; already-in-state → not changed, the reason, and `commands ==
  []`.
- **Option parity**: one test per pyinfra option/branch (reuse pyinfra's own
  operation-test assertions), plus `**kwargs` absorbing an unknown argument.
- **Simulated seam**: `send_command(host, descriptor)` mutates the state field.
- **End to end** through `run` / `run_prepare` + `run_apply`: the plan
  (`format_plan`), the apply log (`format_log`, including the `$ <shell>`
  lines), lockstep ordering, `dry=True` sending nothing, and — where a branch is
  tempting — a `DeterminismError` guard test.
- **Privilege** (if the op needs root): `sudo=True` flows into the log as
  `sudo <shell>`; the run-as user and password come from the inventory
  `privilege`, never the operation, and the password never appears in the log.

### Step 7: Document it in docs/

- `docs/modules/<mod>.md`: add the operation function to a
  `::: reemote.modules.<mod>.<mod>` `members:` list under `## Operations`
  (create the page and its `zensical.toml` nav entry for a new module). Narrative
  prose explains the option set, the idempotence rule and any dropped pyinfra
  options, mirroring `docs/modules/server.md`.
- **Never** add a typed descriptor to any `members:` list, and never write a
  `[`NameCommand`][reemote.modules...]` crossref to one — descriptors are not
  rendered API objects, so a crossref breaks `zensical build --strict`. Refer to
  them only as plain inline code in prose. (The base classes in
  `reemote.commands` stay documented on `docs/commands.md`.)
- `docs/examples/modules/<mod>.md`: add a `## <Title>` heading plus a
  `::: <example_module_name>` block with `options: members: []` (mkdocstrings
  renders the example's own docstring, so the script stays the source of
  truth), plus its prose, and add the operation's API crossref to
  `docs/index.md`. Re-check any count wording ("six/seven scripts") on the
  page. A script added to an already-listed example directory needs no
  `zensical.toml` change; a new directory must be added to the python handler
  `paths`.

### Step 8: Write the example script

Create `examples/modules/<mod>/<mod>_<op_snake>.py`, modeled on
`examples/modules/dnf/dnf_packages.py` (shell op),
`examples/modules/files/files_put.py` (transfer) or
`examples/modules/server/wait_for_httpd.py` (wait):

- Long module docstring explaining the inventory → `deploy` → dry-run → apply
  flow, the operation's idempotence, and a `Run it with:: uv run python
  examples/...` line.
- Module-level `INVENTORY` of real hosts (web1/web2 on `192.168.0.x`, `kjarvis`
  user, `id_ed25519` key) — examples connect for real; the pytest suite never
  does.
- `def deploy(host: Host) -> Generator[OperationRequest]:` (sync, branch-free)
  yielding `op(<mod>.<name>, name="...", <options>, sudo=True-if-root)`.
- `async def main()` running `run(INVENTORY, deploy, dry=True)` then
  `run(INVENTORY, deploy)`, printing `format_plan` / `format_log`. `run` closes
  the hosts it opened in its own `finally`.
- Import from the public API only: `from reemote import Host, OperationRequest,
  <mod>, format_log, format_plan, op, run`.
- A transfer's IO source/sink must be a **module-level constant** (compared by
  identity across phases); a `get` needs a **per-host** sink in a module-level
  dict keyed by `host.name`. Example module-level code runs at Zensical import
  time, so any object must be constructible at import (`io.BytesIO`, not a temp
  file).

### Step 9: Verify

```bash
uv run pytest tests/ -q                       # all tests, no network
uv run ruff check .                           # lint
uv run --group docs zensical build --strict   # docs render, zero warnings
```

## Notes

- Operations *describe* work; facts *read* state. An operation sets
  `ctx.changed`/`ctx.reason` and yields descriptors; it never opens a shell or
  mutates the host itself — `send_command` does, in the apply phase only.
- `LogEntry.changed`/`reason` come from the plan (`materialize`), not the
  command's exit status; a shell that exits non-zero raises `CommandError`
  (fail-fast) rather than being reported as applied.
- The prepare `FactCache` persists across a host's requests and prepare never
  sends, so two identical operations both show `changed` in the *plan*; only the
  apply log (per-step cache recreation) shows the second as a no-op.
- When pyinfra's operation is keyed on a normalized name (like systemd units),
  share the normalization helper between the fact and the operation, and
  document that simulated state must use the normalized form.
- Transfers and waits are unprivileged: `sudo`/`su` do not apply to them.
