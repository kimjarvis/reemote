# reemote project surface — everything a role migration touches

Authoritative detail lives in `design/roles.md`, `docs/` and `src/reemote/`; this
file is the map. Paths are relative to the repo root `/home/kim/reemote`.

## Layout

- `src/reemote/` — the library: `core.py` (requests/`op`/composition/scope),
  `stages.py` (the stream types: `Deploy`, `StageItem`, `Barrier`, the four
  barrier classes and their constructors, `scoped`, `RoleRecursionError`),
  `drivers.py` (`run`/`run_prepare`/`run_apply` **and** the wave loop
  `run_waves`/`WaveReport`/`format_waves`), `rolevars.py` (`VarsSet`,
  `resolve_vars`, `RoleVarsError`), `hosts.py` (inventory/`Host`/transport),
  `actions.py` (`Shell`/`Script`/`WaitForConnection`, the deploy guard),
  `handlers.py` (`changed_hosts`, `service_handler`), `commands.py` (descriptor
  bases), `connectors/docker.py`, `modules/<name>/<name>.py` (facts + operations
  + descriptors per namespace).
- `src/reemote/roles/` — **migrated roles, first-class library citizens**:
  `<role>.py` (one per role), `_render.py` (the sole jinja2/pyyaml import site),
  `__init__.py` (explicit re-exports; never star-imported into `reemote/__init__.py`).
- `docs/` — MkDocs site source. `guide.md` (narrative, incl. *Roles are resumable
  deploys*), `stages.md` (barriers), `rolevars.md` (typed variables), `core.md`,
  `drivers.md`, `hosts.md`, `handlers.md`, `commands.md`, `exceptions.md`,
  `actions/actions.md`, `modules/<mod>.md` (rendered API per module),
  **`roles/<role>.md`** (the per-role migration docs, wired into the `Roles:` nav
  in `mkdocs.yml`), `migrating.md` (the construct-level migration guide — still
  barrier-free `run()` shape), `articles/migrating.md` (the Ansible→Python thesis).
- `examples/roles/` — the runnable examples: `<role>.py`, one standalone program
  per migrated role (the **runnable single-role quickstart** — how to *run* that
  one role), plus `composing_roles.py`, the general **role-usage** reference (how
  to *embed* shipped roles in your own deploy — `yield from scoped(...)`,
  capturing and consuming `<Role>Outputs`). Legacy `examples/roles/ansible-*/`
  monoliths are the pre-wave scripts; a new migration does **not** create one,
  and does **not** add a per-role composition example either.
- `tests/` — offline pytest suite; `tests/simulated_host.py` is the `SimulatedHost`
  framework (structural pattern matching over command descriptors);
  `tests/roles/test_<role>.py` are the per-role wave tests, `test_exports.py`
  pins the `roles.__all__` contract; `tests/test_examples.py` statically enforces
  the example rules.
- `inventory.json` — the repo examples' shared inventory (groups incl. `centos`,
  `alpine`, `ubuntu`).
- `design/roles.md` — the authoritative design note (gitignored, outside the
  mkdocs `docs_dir`). Read it for any rule this file summarizes.

## The wave execution model

A **role** is a deploy **factory**: an ordinary function that closes over
resolved variables and returns a per-host generator.

```python
Deploy = Callable[[Host], Generator[StageItem, Any, Any]]
StageItem = OperationRequest | Barrier
Barrier = FactRequest | ActionRequest | CheckpointRequest | ControlRequest
```

The generator body yields two kinds of item: an `OperationRequest` (exactly what
a `run()` deploy yields, built with `op(...)`) and a **barrier**. A barrier parks
the generator until the driver executes it and resumes the body with the result
via `gen.send(value)`.

- `await run_waves(inventory, deploy_func, *, host_factory=Host.from_inventory,
  dry=False) -> (WaveReport, list[Host])` drives the stream: **one wave per
  prepare/apply cycle**, lockstep across hosts. It materializes each request once
  and applies it immediately (no determinism re-invocation, so no
  `DeterminismError` on the wave path), runs the parked barriers concurrently at
  each rendezvous, closes the wave, and resumes every generator with its barrier
  results. It validates the inventory up front (`InventoryError`) and **owns and
  closes the hosts it built** in its own `finally`.
- `WaveReport` holds one `StageRecord` per (host, item): `record.wave`,
  `record.host`, `record.planned` (a `PlannedOperation` for a request step),
  `record.barrier` (the barrier object, for a barrier step) and `record.outcome`
  (what the barrier sent back). `report.records` is the flat list;
  `report.merged()` returns an `ApplyReport`-shaped view whose `.log` is the
  `LogEntry` list `changed_hosts` reads; `report.tree()` renders the wave tree the
  example prints. A wave with no records is not appended, so the wave count is
  host-dependent.
- `format_waves(report)` renders a `WaveReport`; `report.tree()` delegates to it
  (mirrors `format_plan`/`format_log` for `run`).
- `dry=True` is a **one-wave preview**: no barrier ever runs, the first parked
  barrier is recorded `unknown until run` and the loop stops, because a barrier's
  outcome may depend on requests that were planned but never applied.
- The old `run(inventory, deploy) -> (plans, report, hosts)` still exists and is
  untouched (a deploy runs twice: prepare against pre-state, apply against live
  state, and both passes must yield the identical sequence or `DeterminismError`).
  It is the barrier-free driver for standalone programs; **a role uses
  `run_waves`**, not `run`.

### The four barriers (`reemote.stages`)

| Barrier | Constructor | Sends back | Host contact |
|---|---|---|---|
| `FactRequest` | `fact(FactClass, *a, **kw)` | the fact's value | one host |
| `ActionRequest` | `act(ActionClass, *a, **kw)` | a `Result` TypedDict | one host |
| `CheckpointRequest` | `checkpoint(name)` | the wave's `ApplyReport`, sliced to scope | none |
| `ControlRequest` | `control(async_func, *a, **kw)` | the coroutine's return value | controller |

- **`fact(FileExists, path="/etc/motd")`** reads remote state into the body's
  control flow: `exists = yield fact(FileExists, path=…)`. The driver runs
  `await fact_cls.process(host, *args, **kwargs)` for each parked host
  concurrently. A fact barrier is a *read* — executed, never simulated in dry —
  and involves no `FactCache`: it is an explicit, fresh read.
- **`act(Shell, command="apache2 -v", name="apache -v")`** runs an action now:
  `result = yield act(Shell, …)`. A non-zero exit is **data** in the `Result`
  (`exit_status`/`stdout`/`stderr`), not an exception; transport and privilege
  failures still raise. Because the driver executes it *outside* the pull, a
  `gather_action(...)` written directly in the body still raises
  `ActionInDeployError`.
- **`checkpoint("configure done")`** touches no host:
  `report = yield checkpoint("configure done")`. It closes the current wave and
  sends back an `ApplyReport` holding the log entries of the wave that just
  ended, filtered to entries whose `scope` starts with the checkpoint's own
  scope. The yielded value *is* an `ApplyReport` — the same type `run` returns —
  so `changed_hosts(report, NAMES)` reads it unchanged. **A checkpoint must
  immediately follow the stage it reports on**: two in a row mean the second
  closes an empty wave and reads nothing.
- **`control(files.fetch_url, url)`** awaits an async callable on the
  **controller**: `text = yield control(files.fetch_url, plan.key_url)`. It exists
  for control-side IO whose input is per-host state (a variable, a fact, a
  report) and so cannot be hoisted into an `async def` factory. It runs once per
  *host* parked on it — an inventory-wide fetch belongs in an `async def` factory
  instead (awaited once by the program's `main()`).

### Contract rules

- **Roles compose with `yield from`, not the request helpers.** `compose` and
  `sub_deploy` sequence `OperationRequest`s only; a barrier handed to either
  raises `DeployRequestError` naming the wrapper and the barrier type.
- **A built barrier must be yielded.** Each constructor charges the body's
  built-versus-yielded counter (the same one `op` charges), so a barrier built
  and dropped is reported as a lost request.
- **A role must not depend on itself.** A `yield from` cycle degrades to a
  `RecursionError` the driver catches and re-raises as `RoleRecursionError`.
- **`run_waves` owns the hosts.** Barriers never close a connection, and a role
  must not either.
- **`scoped(label, deploy)`** tags every item a deploy yields with a report path
  (`scope` tuple), so the tree and a checkpoint slice can tell which role emitted
  an item — **without** rewriting `OperationRequest.name` (which `changed_hosts`
  matches on). `scope` is report-only: excluded from the dedupe/effective
  identity. The wrapper forwards `send()` values inward and propagates the inner
  generator's return value outward, so `out = yield from scoped("apache",
  apache(v))(host)` both feeds barriers and captures outputs.

## Typed role variables (`reemote.rolevars`)

A role's static inputs are a frozen pydantic model the role module defines — one
field per knob, each with a default, each named **without** a prefix.

```python
class ApacheVars(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    listen_port: int = 80
    packages: tuple[str, ...] = ()          # tuple, never list
    vhosts: tuple[VHost, ...] = (...)        # nested frozen models allowed

vars = resolve_vars(ApacheVars, "apache_", inventory)   # -> VarsSet[ApacheVars]

def apache(v: VarsSet[ApacheVars]) -> Deploy:
    def deploy(host):
        hv = v.for_host(host)               # this host's resolved ApacheVars
        yield op(files.file, name="…", path=f"/etc/apache2/{hv.server_name}.conf")
    return deploy
```

- `resolve_vars(cls, prefix, inventory, *, overrides)` → `VarsSet[V]`. Precedence,
  lowest to highest: `model field defaults < the entry's prefixed extra keys <
  overrides`. The prefix binds an extra key to a field (`apache_listen_port: 8080`
  sets `listen_port`); keys without the prefix are ignored (they belong to another
  role or stay as raw `host.extra`). `overrides` are bare field names applied to
  **every host uniformly** — a per-host value belongs in the inventory extra.
- `VarsSet[V]` is a frozen dataclass: `for_host(host)` and `__getitem__(name)`
  return one host's resolved model; `.values` is a read-only mapping.
- Errors: a prefixed key naming no field raises `RoleVarsError` (a `ValueError`)
  naming the key and every valid field; a bad *value* raises pydantic's
  `ValidationError` (also a `ValueError`). Both fire while the inventory is
  resolved — before any host is contacted — and the example's `main()` maps them.
- **Hashability**: the model is frozen, so it stays hashable. `op` rejects
  unhashable request arguments (`UnhashableArgumentError`), so a variable that
  reaches an operation must be a `tuple` or a scalar — declare sequence fields as
  `tuple[...]` and pydantic coerces a list from the inventory.

## The role deliverable set (model: apache)

A migrated role is five artifacts. Read the shipped `apache` set as the model.

### 1. `src/reemote/roles/<role>.py`

Module contents, in order (mirrors `apache.py`):

- **Module docstring**: what the role does and its target family; the wave stream
  (numbered waves, which barrier closes each); an explicit list of the deliberate
  deviations, numbered `D1…Dn`, each naming the Ansible behavior and why it
  changed; a note that the factory returns its outputs on every path.
- **Role constants**: `defaults/main.yml` + `vars/<OS>.yml` frozen to the one
  target (service/daemon names, roots, package tuples, version tables, bundled
  template text, spool dirs, pinned key ids).
- **`class <Role>Vars(BaseModel)`**: frozen, `extra="forbid"`, unprefixed fields,
  `tuple` sequences, optional `@field_validator`s and nested item models (e.g.
  `VHost`/`SslVHost`).
- **`@dataclass(frozen=True) <Role>Plan`** (optional): one host's resolved
  targets — the pure half of the old plan freeze, built by a `configure_plan`/
  `resolve_*` helper from the vars + barrier results.
- **`@dataclass(frozen=True) <Role>Outputs`** (optional): only where a composing
  role consumes them (`ApacheOutputs(version, service)`). A role that publishes
  nothing returns `None`.
- **Pure helpers**: `parse_*`, `*_transform` (a `lineinfile` fixpoint),
  `render_*` (imports `_render` inside), `ports_items`, `configure_plan`,
  `notifying_names`.
- **Sub-deploy factories**: `def install(...) -> Deploy`, `def configure(plan) ->
  Deploy`, `def handler(plan, notified) -> Deploy` — each returns a per-host
  generator yielding `op(...)` requests.
- **The role factory**: `def <role>(v: VarsSet[<Role>Vars]) -> Deploy:` with the
  inner `def deploy(host) -> Generator[StageItem, Any, <Role>Outputs]:` body —
  `hv = v.for_host(host)`, the family guard's early return, the barriers, the
  `yield from` sub-deploys, and the `return <Role>Outputs(...)`.
- **`__all__`**: the module's public names (the vars model, the factory, and the
  outputs dataclass if any).

An `async def` factory is allowed for inventory-wide control-side IO; it returns
exactly a `Deploy` once awaited, and the example's `main()` awaits it once.

### 2. `src/reemote/roles/__init__.py`

Append `from .<role> import (<Role>Outputs, <Role>Vars, <role>)` and extend
`__all__: list[str]` to match the module's own `__all__`. It is **never**
star-imported into `reemote/__init__.py` — a role name would shadow a module
namespace (`reemote.postgresql` is the operation module; inside a hypothetical
`roles/postgresql.py` it is aliased `from reemote.modules import postgresql as
pg`). It must not eagerly import `_render` (that would require the `templates`
extra to touch any role). `tests/roles/test_exports.py` pins all three facts and
fails if `__all__` drifts from the modules on disk.

### 3. `examples/roles/<role>.py` — the runnable single-role quickstart

A complete program in its own right (model `examples/roles/apache.py`), not a
wrapper over a shared helper. It shows how to *run* this one role end to end; it
is **not** the role-usage lesson. Composing roles with `yield from scoped(...)`
and consuming their `<Role>Outputs` — using a role as a component inside a larger
deploy — is the separate `examples/roles/composing_roles.py` reference, which a
migration does not reproduce per role:

```python
# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0
"""Run the ``<role>`` role against an inventory, end to end. … Run it with:: …"""
import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError, HostConnectionError, InventoryError, PrivilegeError,
    resolve_vars, run_waves, validate_inventory,
)
from reemote.roles import <Role>Vars, <role>


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        vars_set = resolve_vars(<Role>Vars, "<prefix>", inventory)
        deploy = <role>(vars_set)          # a plain sync factory: called, not awaited
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print(report.tree())               # one-wave preview
        report, _hosts = await run_waves(inventory, deploy)
        print(report.tree())               # the real apply
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    # …three more grouped clauses, same two lines each: InventoryError;
    # (ValueError, TypeError); (CommandError, HostConnectionError, PrivilegeError).


if __name__ == "__main__":
    asyncio.run(main())
```

`main()` loads + validates the inventory, resolves the vars, builds the deploy
once, runs a `dry=True` one-wave preview and then the real `run_waves` pass,
prints `report.tree()` after each, and maps the grouped typed errors
(`InventoryError`, `CommandError`, `HostConnectionError`, `PrivilegeError`,
`OSError`/`json.JSONDecodeError`, `ValueError`/`TypeError`) each to a one-line
`ERROR:` + exit 1. Pass a call-site `overrides=` mapping (keyed by the model's
**unprefixed** field names) to `resolve_vars` to demonstrate the override
channel, as `apache.py` does. There is **no shared runner**: `run_examples.py`
and `tests/test_examples.py` discover this file like any other example, and its
`async def main()` is skipped as a deploy entrypoint (it exposes no `host`
entrypoint), so it drains to an empty run offline.

### 4. `docs/roles/<role>.md` — the docs page skeleton

Modelled exactly on `docs/roles/apache.md`. The page carries the **full §1–§9
narrative in source**, but the RENDERED site shows only two things: the role's
public factory function(s) and a minimal variables table. Everything else — the
prose, the coverage/deviation tables, the transcripts — lives inside
`<!--- … --->` HTML comment blocks. **Hide prose by commenting it out, never by
deleting it**, so the source keeps the guidance for a reader of the repo. (`<!---`
is `<!--` + `-`; `--->` is `-` + `-->`; both are valid comment delimiters.)

**Rendered layout, top to bottom (this order is load-bearing):**

1. `# <role> — <short description>`.
2. **Provenance table** (two-column), visible: Role (the upstream Ansible role,
   GitHub link), Module (`reemote.roles.<role>`, blob URL), Example/Runner
   (`examples/roles/<role>.py`, blob URL), Target (OS family), Variables
   (`<prefix>`-prefixed keys → `<Role>Vars`). **The Variables row is a plain code
   span `` `<Role>Vars` ``, NOT a `[`<Role>Vars`](#3-variables)` link** — the
   `## 3. Variables` heading sits inside a comment block, so that anchor never
   resolves and mkdocs emits an INFO (`no such anchor`) on the strict build.
3. A `<!--- … --->` block holding the hidden intro, the "reads are barriers"
   snippet, **§1 What it is** (the Ansible-task→reemote-request coverage table,
   status ∈ {covered, barrier (Dn), recipe, deviation (Dn)}, plus any library-gap
   note), **§2 Install** (`pip install "reemote[templates]"` where it renders;
   the SSH + passwordless-sudo prerequisite — every request carries `sudo=True`,
   reemote has no play-level `become`), and the **§3 Variables** heading + its
   precedence / tuple-not-list / inert-knob prose. The block ends with `--->`.
4. **The API mkdocstrings block, rendered with NO section heading** — it comes
   *before* the variables table, and there is no visible `## 4. API` title:
   ```
   ::: reemote.roles.<role>
       options:
         show_root_heading: false
         show_root_toc_entry: false
         members:
           - <role>
   ```
   `members:` names **exactly** the public factory function(s) — a role with two
   factories lists both (postgresql lists `postgresql` and `postgresql_data`).
   Internal `<Role>Vars` / `<Role>Outputs` dataclasses and helper functions
   (install/configure/handler) must never appear. `show_root_heading: false` and
   `show_root_toc_entry: false` suppress the module heading/TOC entry, but they
   do **not** suppress a module-level docstring's prose — so the role module's
   `src/reemote/roles/<role>.py` keeps its long explanatory module docstring
   **commented out line-by-line with a leading `# `** (apache.py is the model).
   Editing only the markdown cannot suppress root prose pulled from source.
5. **`**Variables:**`** — a plain bold label (not a numbered heading) followed by
   the visible `<Role>Vars` table (Field / Type / Default / Inventory key). Only
   the summary table renders; sub-model tables (e.g. §3.1 vhost fields) stay in
   the next hidden block.
6. A second `<!--- … --->` block holding the hidden variables-precedence prose,
   any sub-model tables, **§5 Run it** (the standalone-program snippet, `uv run
   python examples/roles/<role>.py`, the `dry=True` one-wave preview, the
   **"Run it twice"** idempotence claim), **§6 What it does** (the wave table +
   the load-bearing ordering rules), **§7 Transcript** (`report.tree()`: first
   pass, converged rerun, variants), **§8 Deliberate deviations** (the `D1…Dn`
   table), and **§9 Scoped out**. Ends with the page's final `--->`.

**Role factory docstrings are one-liners**: a single summary line describing the
operation, then Google-style `Args:` / `Returns:` / `Raises:` sections only — no
multi-paragraph explanation between the summary and `Args:`. E.g. apache's
"Install and configure Apache on Ubuntu hosts, and run its handler.";
postgresql's "Install, initialize, configure and start PostgreSQL (pass A,
normal view)." and "Manage users, databases and privileges (pass B, ``postgres``
view)." Put any longer narrative in the module docstring (commented out) or the
page's hidden blocks, not in the rendered factory docstring.

Register the page under the `Roles:` nav in `mkdocs.yml`
(`- <role>: roles/<role>.md`). Repo-file links must be GitHub blob URLs
(`https://github.com/kimjarvis/reemote/blob/main/…`) — a relative link escaping
`docs/` fails the strict mkdocs gate.

**Verify against the BUILT HTML, not the markdown source.** Run
`NO_MKDOCS_2_WARNING=1 .venv/bin/mkdocs build --strict` (must exit 0 with no
WARNING/ERROR and no `no such anchor` INFO), then check `site/roles/<role>/index.html`.
The `<!---` / `--->` markers survive as raw HTML comments into the built page, so
a plain `grep` reads straight through hidden content and gives false positives —
**strip comments first** (`re.sub(r"<!--.*?-->", "", html, flags=re.DOTALL)`)
before asserting that a string is absent, that the factory anchor precedes the
variables, or that no `4. API` heading is visible.

### 5. `tests/roles/test_<role>.py` — the offline wave test

Modelled on `tests/roles/test_apache.py` / `test_repo_epel.py`:

```python
from reemote import run_waves
from reemote.roles import <Role>Vars, <role>
from reemote.rolevars import resolve_vars
from tests.simulated_host import SimulatedHost

def make_inventory(**overrides): ...      # a target host + one to be skipped,
                                          # <prefix>-prefixed extra keys
def seed(host: SimulatedHost): ...        # pre-state stores
def make_hosts(inventory): ...            # dict[str, SimulatedHost]

async def run_role(inventory, hosts, *, dry=False):
    v = resolve_vars(<Role>Vars, "<prefix>", inventory)
    def factory(entry):                   # PERSISTENT hosts: same object each pass
        return hosts[entry["host"]]
    report, _hosts = await run_waves(inventory, <role>(v), host_factory=factory, dry=dry)
    return report
```

Assertions that carry the migration's claims:

- **first pass deploys** — the requests ran and changed the seeded stores.
- **one stream replaces the N-deploy split** — the barrier sequence
  (`[type(b).__name__ for b in barriers(report)]`) and the wave numbers
  (`waves(report)`) are what the design says; `report.merged().log` order matches.
- **convergence** — run twice against the same hosts, `changed_entries(second) ==
  []`. This proves the barriers are honest, not that a frozen plan was reused.
- **handler gating** — the handler line exists only on the pass whose `checkpoint`
  found a changed notifying request; a converged host has no handler record.
- **family guard** — an off-target host records nothing (`host_records(report,
  "web1") == []`) and mutates nothing.
- **dry** — stops at the first barrier (`unknown until run`), fetches/applies
  nothing.
- **tree snapshots** — pin `report.tree()` for first pass / converged / dry.
- **pure helpers** — a transform is a fixpoint, a parser reads its field, a
  renderer emits the expected bytes; var validation raises `ValidationError` /
  `RoleVarsError`.

Report accessors used: `report.records`, `record.wave`/`.host`/`.planned`
(`.request.name`/`.kwargs`)/`.barrier`/`.outcome`, `report.merged().log`
(`LogEntry.name`/`.host`/`.changed`/`.reason`), `report.tree()`.

## Core API (`reemote.core`, exported at package root)

- `op(func, *, name="", sudo=UNSET, su=UNSET, doas=UNSET, when=None, **kwargs)
  -> OperationRequest`. `name`/`sudo`/`su`/`doas`/`when` are meta-parameters,
  never forwarded. Privilege flags accept `bool` or the `Privilege` tri-state
  (`ON`/`OFF`/`UNSET`). `when` is a stable module-level predicate over static
  host data (in a role the family guard is usually the body's opening `if`
  instead). Every kwarg is `hash()`-checked → `UnhashableArgumentError` on
  lists/dicts. Building a request without yielding it → `DeployRequestError`.
- `OperationRequest` — frozen dataclass; carries `scope: tuple[str, ...]` (report
  path, excluded from the effective identity); equality is maximal (name
  included), streams compare by identity.
- `compose(*subs, dedupe=False)` / `sub_deploy(sub, *, name_prefix="", sudo=…,
  when=None)` — **request-only** wrappers for `run()` programs; a barrier raises
  `DeployRequestError`. A role composes with `yield from` + `scoped` instead.

## Actions (`reemote.actions`)

- `Shell`: `command=` (verbatim), `env=`, `sudo`/`su`/`doas` bools → `Result`
  TypedDict (`exit_status: int | None`, `stdout: str`, `stderr: str`). In a role
  it is reached through the `act` barrier: `result = yield act(Shell, command=…)`.
- `Script` (alias `server.script`): runs a file **already staged on the host**
  (stage it with `files.put`/`files.install` first). `path=`, `args=` (iterable),
  `interpreter=`, `env=`, privilege bools.
- `WaitForConnection`: `timeout=300.0`, `retry=5.0`; exhaustion raises fatal
  `ConnectionTimeoutError`.
- `gather_action(hosts, ActionClass, …)` / `gather_fact(hosts, FactClass, …)` are
  the *barrier-free* fan-outs for `run()` programs; calling `gather_action`
  inside a role body raises `ActionInDeployError` — use `act`/`fact` barriers.

## Handlers (`reemote.handlers`)

- `changed_hosts(report, names) -> frozenset[str]` — hosts whose **named** entries
  reported `changed` (skipped entries never queue). Reads the `ApplyReport` a
  `checkpoint` barrier yields, unchanged.
- `service_handler(hosts, services, *, action="restarted"|"reloaded"|"running",
  sleep=None, name=None, sudo=True, when=None)` — factory closing over the frozen
  set; returns a deploy yielding one `systemd.service` request per service for
  notified hosts only. Empty set → empty deploy (converged no-op).
  `restarted`/`reloaded` act only on a *running* unit; the default `running=True`
  starts a stopped one. `sleep=N` splits a restart into stop / `sleep N` / start.
- `restart_handler` / `reload_handler` — thin wrappers pinning the action; only
  `restart_handler` forwards `sleep=`. **Not faithful substitutes for an Ansible
  command handler**: on a stopped unit the reload/restart verb is skipped and the
  unit is *started instead* — the handler's own command never runs. A
  command/shell-bodied handler is an `act` barrier in the body (or, for a
  notifying set, `changed_hosts` on a checkpoint then an `act` on the notified
  host), interpreting the `Result` and raising on non-zero.
- In a role the handler is a sub-deploy `def handler(plan, notified) -> Deploy`
  invoked after the checkpoint: `notified = changed_hosts(yield
  checkpoint("configure done"), notifying_names(plan))`, then `yield from
  handler(plan, notified)(host)`. A per-host body has exactly one verb, so it
  yields one request (no `by_action` partition, no `compose`).

## Inventory and hosts (`reemote.hosts`)

Entry schema (`InventoryEntry`, pydantic, `extra="allow"`): six recognized keys —
`host` (name, required), `family` (required, one of `RedHat`, `Ubuntu`, `Alpine`),
`connection` (dict, required), `privilege` (dict), `tags` (list) and `roles`
(dict of per-role variables). **Every other key is preserved** as `host.extra`
— this is the channel
`resolve_vars` binds a role's `<prefix>`-prefixed variables from (and the raw
`host_vars` mechanism for a `run()` program). `validate_inventory(inventory)`
checks a whole list.

- `connection`: `address` (aliases `host`/`hostname`), `username` (alias `user`),
  `key_path`, `port`, `password`, `passphrase`, `known_hosts`, `proxy_command`,
  `tunnel`, keepalive/timeout knobs, `asyncssh_connect_kwargs`. `connector:
  "ssh"` (default) or `"docker"`. `kbdint_auth` is forbidden.
- `privilege`: `sudo_user`/`sudo_password`, `su_user`/`su_password`, `doas_user`.
  The run-as user is chosen **here**, never per request.
- `Host.from_inventory(entry)` materializes one entry; `Host` fields: `name`,
  `family`, `connection`, `privilege`, `tags`, `roles`, `extra`. An entry that
  still carries the retired `group` key raises `InventoryError`.

## Module catalog (21 namespaces)

Operations are reached as `<mod>.<name>`; facts/descriptors are also exported at
package root. Full signatures: `docs/modules/<mod>.md`. Class-style names are
facts, lower-case functions are operations.

| Module | Operations |
| --- | --- |
| `apk` | packages, virtual, hold, autoremove, repository |
| `apt` | packages, repo, sources_file, ppa, key, deb, mark, update, upgrade, dist_upgrade, auto_remove |
| `dnf` | packages, repo, key, rpm, module, update, makecache, clean |
| `snap` | package |
| `flatpak` | packages |
| `pip` | packages, venv, virtualenv |
| `crontab` | crontab |
| `files` | file, directory, link, copy, move, put, get, install, transform, download, edit, flags, unarchive, ini_option |
| `git` | repo, config, worktree |
| `systemd` | service, daemon_reload, mask, reset_failed, dropin, tmpfiles, sysusers, preset |
| `openrc` | service, runlevel, custom_runlevel, config |
| `firewalld` | zone, zone_service, port, interface, source, rich_rule, protocol, icmp_block, forward_port, masquerade, service, ipset, default_zone, lockdown, panic, reload |
| `iptables` | chain, policy, rule, flush, zero, save, restore, ipset |
| `ufw` | state, default_policy, logging, reset, rule |
| `server` | user, group, user_authorized_keys, hostname, etc_hosts, kill, locale, security_limit, modprobe, mount, timezone, wait, wait_service (+ `script` action alias) |
| `sysctl` | setting, conf |
| `selinux` | mode, boolean, file_context, file_context_mapping, port, login, module, permissive_domain, restorecon, autorelabel, config |
| `hardware` | (facts only: Cpus, CpuInfo, DmiInfo, SmbiosInfo, BlockDevices, LsBlk, DiskStats, NetworkDevices, Ipv4Addrs, Ipv6Addrs) |
| `gpg` | key, import_key, export_key, delete_key, dearmor, gen_key, trust, refresh_keys |
| `mysql` | database, user, table, index, privileges, role, replica, plugin, variable, sql, dump, load, kill, optimize |
| `postgresql` | database, role, membership, schema, extension, table, index, privilege, publication, subscription, setting, tablespace, sql, dump, load |
| `lxd` | instance, instance_config, instance_state, instance_copy, instance_snapshot, container, image, image_alias, profile, project, network, storage_pool, storage_volume, operation |

Key facts for migrations (non-exhaustive — enumerate the module for the rest):
`server.LinuxDistribution` (`name`, **`family`** = Ansible `os_family`, `major`,
`minor`), `server.User`/`Users`/`Groups`/`Hostname`/`Mounts`/`Timezone`/`Which`/
`Port`/`Processes`/`Env`/`PythonVersion`/`InitSystem`/`FipsEnabled`,
`files.File`/`FileExists`/`FileContents`/`FileLink`/`DirectoryEntries`/
`FindFiles`/`FindDirectories`/`FindLinks`/`FindInFile`/`FindInFiles`/`Md5File`/
`Sha256File`/`Sha384File`/`RemoteFileSha1`, `dnf.DnfPackages`/`DnfRepositories`/
`RpmGpgKeys`, `pip.PipPackages`, `apt.AptPackages`/`AptSources`/`AptKeys`/
`AptHeldPackages`/`AptUpgradable`/`AptUpdateStamp`,
`systemd.SystemdServiceState`/`SystemdServiceEnabled`/`SystemdUnitFiles`,
`crontab.Crontab`/`CrontabEntries`, `git.GitStatus`/`GitLocalCommit`/
`GitRemoteBranchCommit`, `postgresql.PostgresqlRoles`. In a role these are read
through a `fact(...)` barrier, not `gather_fact`.

Notable semantics (verify in the module source before relying on them):
`apt.packages(latest=True)` is fact-gated on `AptUpgradable` (converged → no-op);
`dnf.packages(latest=True)` upgrades unconditionally (no upgradable fact ships) —
gate it behind a `dnf check-update` probe (`act` barrier) if the role needs
`state=latest` idempotence. `apt.repo`/`sources_file`/`key`/`ppa` take
`update_cache=True`; `apt.repo(present=False)` removes the line from every
line-based sources file; `apt.sources_file(signed_by=<http(s) URL>)` fetches and
installs the armored key itself. `dnf.key(keyid=…)` and `gpg.import_key(dest=…,
keyid=…)` are fingerprint-idempotent. `files.download_url`/`install` take text or
binary content; `files.unarchive(creates=…)` gates in-operation; `files.copy` is
full remote-src parity; `files.move` is stateless. `dnf.repo`/`dnf.key`/`apt.key`/
`gpg.key` reject URL/filename `src` — key content arrives as a control-side IO
stream (fetch it with a `control(files.fetch_url, …)` barrier or in an `async def`
factory). `files.ini_option` edits one option in one section, preserving the rest.

## Errors you will meet

`InventoryError` · `RoleVarsError` (unknown prefixed var key) · pydantic
`ValidationError` (bad var value) · `UnhashableArgumentError` (list/dict arg) ·
`DeployRequestError` (built-but-unyielded request, or a barrier handed to
`compose`/`sub_deploy`) · `DeterminismError` (`run()` path only — phases
diverged) · `OperationError` · `ActionInDeployError` (a `gather_action` in a
body) · `RoleRecursionError` (a `yield from` cycle) · `CommandError` (non-zero
exit, fail-fast) · `CommandNotFoundError` (127) · `HostConnectionError` ·
`PrivilegeError` · `ConnectionTimeoutError` · `WaitTimeoutError`. The example's
`main()` maps the subset a live run surfaces to a one-line `ERROR:` + exit 1.

## Runnable pattern library

- **The shipped roles are the patterns**: `src/reemote/roles/repo_epel.py`
  (fact + control barriers, no handler), `src/reemote/roles/apache.py` (act +
  fact + checkpoint barriers, a handler, Jinja2 via `_render`, an outputs
  dataclass), `src/reemote/roles/php.py` (f-string rendering, no extra). Their
  examples: `examples/roles/{repo_epel,apache,php}.py` (each standalone). Their
  docs: `docs/roles/{apache,php,repo_epel}.md`.
  Their tests: `tests/roles/test_{apache,repo_epel,php}.py` +
  `tests/roles/test_exports.py`.
- Barrier-free `run()` idioms (for standalone programs, not roles) live under
  `examples/core/composition/` (`handler_restart.py`,
  `two_deploy_split.py`, `conf_d_cleanup.py`, the `composed_*.py` set) and
  `examples/core/actions/`. `docs/migrating.md` teaches these; a role translates them
  into barriers per [construct-recipes.md](construct-recipes.md).
- Per-operation examples: `examples/modules/<mod>/` (e.g.
  `files/files_transform.py`, `files/files_block.py`, `files/files_download_url.py`,
  `gpg/gpg_import_key.py`).

## Environment and gates

- Tooling runs through **uv**: `uv sync` builds `.venv` (Python 3.14). Bare
  `python`/`mkdocs` on PATH is a miniconda without project deps — always `uv run
  …` (or `.venv/bin/…`). If bare `uv` silently produces no output it is absent
  from the tool-shell PATH: use `/home/kim/.local/bin/uv` or `.venv/bin/python -m
  pytest` / `.venv/bin/ruff` directly.
- Gates: `uv run pytest tests/ -q` (offline, SimulatedHost) · `uv run ruff check
  .` · docs: `NO_MKDOCS_2_WARNING=1 uv run --group docs mkdocs build --strict`
  (exit 0 required; grep line-start WARNING/ERROR — an INFO notice contains the
  word "warning" even on success). A new role touches all three (module + tests,
  docs page + `mkdocs.yml` nav).
- **Ruff's effective rule set is broad even with no config**: there is no
  `[tool.ruff]` in `pyproject.toml` and no `ruff.toml`, yet UP/B/RET/PLR/SIM/RUF,
  S110/S112, TRY002/TRY004 and more are enforced. Resolve it with `uv run ruff
  check --show-settings` before writing code.
- Runtime deps: asyncssh, distro, pydantic. **Neither Jinja2 nor PyYAML is a
  runtime dep** — a template-rendering role imports them through
  `reemote.roles._render` inside the render function, and needs the
  `reemote[templates]` extra (`pip install "reemote[templates]"`). `import
  reemote.roles` stays clean without it; the `ImportError` arrives only when a
  template actually renders.
- `tests/simulated_host.py`: extending it for a new descriptor is part of any
  library change (unknown descriptors stay a hard `TypeError`). For a role's
  convergence test, seed every store the barriers and operations read (including
  `file_stats`, `links`, `directory_stats`, the question-keyed
  `find_results`/`grep_files`, and `shell_results` for an `act` probe) and
  monkeypatch the fetch seam for a `control(files.fetch_url, …)` barrier.
