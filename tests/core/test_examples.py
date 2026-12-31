# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Hygiene checks for the runnable scripts under ``examples/``.

Operation examples drive *real* SSH hosts, so the suite never executes them end
to end: the demo inventory is shared and the operations mutate it. Their
arguments still have to satisfy the request hashability rule --
``compose(dedupe=True)`` hashes every ``args``/``kwargs`` value, so
``OperationRequest.__post_init__`` rejects an unhashable one -- and only a few
examples are reachable from any other pytest. So the examples are covered three
ways, all of which stay offline:

* **statically** -- every ``op(...)`` call in every example is scanned for
  a mutable container: a ``list``/``dict``/``set`` or comprehension,
  a call that returns one, or a name bound to either (including values unpacked
  with ``**``);
* **dynamically** -- every example module is *imported* (module-level code
  builds the constants its deploys use and opens no connection, the same
  import the docs build already performs) and each deploy-shaped entrypoint is
  drained against a lazily built host, so the requests really are constructed
  and really are hashed. ``op()`` construction sends nothing, so no transport
  is ever reached. A deploy that yields a *barrier* is drained only up to that
  first barrier (``drain(..., until_barrier=True)``) -- resuming past it would
  inject ``None`` where the driver's fact value, action ``Result``, wave report
  or control return belongs -- so a barrier-bearing stream cannot masquerade as
  a lost request (§11.8). No barrier-free example is affected.
* **isolatedly** -- an example that imports a sibling helper by bare name is
  re-imported with only its own directory on ``sys.path``, because running it by
  path is what a reader does and one process sharing ``sys.path`` can hide a
  helper that lives elsewhere.

One documentation gate covers the whole corpus: every run command an example or
a docs page states goes through ``uv``, so a reader never follows an instruction
that runs the script against an arbitrary interpreter.

Four deliberately network-free scripts -- the in-memory role demonstration,
the in-memory proxied apt demonstration, the in-deploy action guard, and the
connection-wait stand-in -- are additionally run end to end as subprocesses,
because they can be executed without touching the demo hosts at all. The wave
demonstrations under ``examples/core/waves/`` used to be on that list as
in-memory SimulatedHost runs; they now drive the real inventory hosts over
``run_waves`` (each undoes its own changes), so they are covered by the
static and dynamic checks here, and their live evidence lands in the test
matrix after a sweep.
"""

import ast
import importlib.util
import json
import pathlib
import re
import subprocess
import sys
import types

import pytest

from reemote import (
    Host,
    Result,
    apk,
    apt,
    dnf,
)
from reemote.core import OperationRequest
from reemote.stages import Barrier, CheckpointRequest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
EXAMPLES_ROOT = REPO_ROOT / "examples"

# Containers and calls that produce one: both are unhashable, so both are
# rejected at request construction. ``tuple(...)``/``frozenset(...)`` are the
# sanctioned way to build an immutable value, so they stop the search.
MUTABLE_CONTAINERS = (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)
MUTABLE_CONSTRUCTORS = {"list", "dict", "set", "sorted"}
MUTABLE_METHODS = {"split", "splitlines", "items", "keys", "values", "copy"}
IMMUTABLE_WRAPPERS = {"tuple", "frozenset"}

# Entrypoints that close over a *fact snapshot* (or a frozen apply-outcome
# set) rather than a host. The value built here mirrors the shape the example
# reads between its runs, so the deploy body can be exercised offline; keyed
# by script and function name, because two scripts share the factory name but
# not the fact behind it.
SNAPSHOT_ARGS = {
    (
        "examples/core/composition/two_deploy_split.py",
        "build_configure_nginx",
    ): lambda name: {name: ("nginx",)},
    (
        "examples/core/composition/conf_d_cleanup.py",
        "build_cleanup_conf_d",
    ): lambda name: {
        name: [
            "/etc/datadog-agent/conf.d/cpu/conf.yaml",
            "/etc/datadog-agent/conf.d/legacy_check/conf.yaml",
        ]
    },
    (
        "examples/core/actions/deploy_action_deploy.py",
        "build_configure_nginx",
    ): lambda name: {name: Result(exit_status=0, stdout="nginx/1.24.0", stderr="")},
}


# Entrypoints that only behave inside a driver run. The in-deploy action guard
# reads a flag ``run`` sets, so calling the deploy on its own lets the action
# through instead of raising -- the request it would build is a static literal
# (covered by the scan below) and the script is run end to end further down.
DRIVER_ONLY_ENTRYPOINTS = {
    ("examples/core/actions/action_in_deploy_guard.py", "illegal_deploy"),
    # Every parent request in the outputs-relay demo is built *after* the
    # scoped child's fact barrier, so a break-at-barrier drain reaches none of
    # them; the op literals are covered by the static scan and the full body
    # by the live sweep run of the script over the real inventory hosts.
    ("examples/core/waves/role_outputs_relay.py", "parent"),
}

# The in-memory ``env`` demonstration, named here because the roster test below
# runs it on its own and the offline collection runs it with everything else.
APT_PROXY_EXAMPLE = "examples/core/environment/environment_apt_proxy.py"

# Scripts that run without a connection: in-memory hosts, or a guard that fires
# during prepare before any transport is opened. The wave demonstrations under
# ``examples/core/waves/`` used to be here as in-memory SimulatedHost runs;
# they now drive the real inventory hosts (each example undoes its own
# changes), so their harness coverage is the static and dynamic checks above
# and their outcome evidence is the test matrix's, from the live sweep.
OFFLINE_EXAMPLES = (
    "examples/core/composition/composed_family_tag_roles.py",
    APT_PROXY_EXAMPLE,
    "examples/core/actions/action_in_deploy_guard.py",
    # The connection wait overrides ``Host.connect`` on stand-in hosts instead of
    # rebooting a demo machine, so both the retry-to-success and the fatal
    # timeout paths run in memory, one family at a time.
    "examples/core/actions/action_wait_for_connection.py",
)


# A synthetic one-host-per-family roster for the inventory-reading offline
# examples: no test examines the repository's inventory.json hosts.
OFFLINE_INVENTORY = [
    {"host": "u1", "family": "Ubuntu", "connection": {}},
    {"host": "r1", "family": "RedHat", "connection": {}},
    {"host": "a1", "family": "Alpine", "connection": {}},
]

# Extra CLI arguments an offline example requires. Every inventory-reading
# example takes a required ``--inventory`` path; the end-to-end test writes a
# temporary copy of OFFLINE_INVENTORY there rather than reading the repo file.
OFFLINE_EXAMPLE_ARGS: dict[str, list[str]] = {
    "examples/core/composition/composed_family_tag_roles.py": [
        "--inventory",
        "inventory.json",
    ],
    APT_PROXY_EXAMPLE: ["--inventory", "inventory.json"],
    "examples/core/actions/action_in_deploy_guard.py": [
        "--inventory",
        "inventory.json",
    ],
}


def example_files() -> list[pathlib.Path]:
    """Every example script, in a stable order."""
    return sorted(
        path for path in EXAMPLES_ROOT.rglob("*.py") if "__pycache__" not in path.parts
    )


def relative(path: pathlib.Path) -> str:
    """The path as it appears in docs and run commands."""
    return path.relative_to(REPO_ROOT).as_posix()


# --- static: no mutable container reaches an op(...) ------------------------


def assigned_values(tree: ast.Module) -> dict:
    """Every name assigned anywhere in the module, mapped to its value node.

    Used to follow ``packages=MY_PACKAGES`` back to the literal or call that
    produced it, since the request would carry exactly that object.
    """
    bound: dict[str, ast.expr] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    bound.setdefault(target.id, node.value)
    return bound


def mutable_reason(node: ast.expr, bound: dict, seen: frozenset) -> str | None:
    """Why *node* itself would be unhashable as a request value, if it would.

    ``seen`` guards the name-following recursion; a ``Call`` whose result is
    unknown is left alone (that is the dynamic check's job).
    """
    if isinstance(node, MUTABLE_CONTAINERS):
        return type(node).__name__
    if isinstance(node, ast.Name):
        if node.id in seen:
            return None
        target = bound.get(node.id)
        if target is None:
            return None
        return mutable_reason(target, bound, seen | {node.id})
    if isinstance(node, ast.Call):
        func = node.func
        names = (
            {func.id}
            if isinstance(func, ast.Name)
            else {func.attr}
            if isinstance(func, ast.Attribute)
            else set()
        )
        if names & (MUTABLE_CONSTRUCTORS | MUTABLE_METHODS):
            return "result of a mutable-returning call"
    return None


def is_immutable_wrapper(node: ast.expr) -> bool:
    """Whether *node* spells ``tuple(...)``/``frozenset(...)``: hashable."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in IMMUTABLE_WRAPPERS
    )


def find_mutable(node: ast.expr, bound: dict, seen: frozenset = frozenset()) -> str | None:
    """The first unhashable container at or below *node*, pruning safe spots."""
    reason = mutable_reason(node, bound, seen)
    if reason:
        return reason
    if isinstance(node, ast.JoinedStr):
        return None  # an f-string renders a str: always hashable
    if isinstance(node, ast.Subscript):
        # ``MAPPING[key]`` yields the mapping's *value*, not the mapping, and
        # that value's type is only known at run time -- the dynamic check
        # builds those requests for real.
        return None
    if is_immutable_wrapper(node):
        return None  # tuple(...)/frozenset(...) is the sanctioned spelling
    for child in ast.iter_child_nodes(node):
        found = find_mutable(child, bound, seen)
        if found:
            return found
    return None


def is_op_call(node: ast.AST) -> bool:
    """Whether *node* calls ``op`` -- the request builder in every example."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "op"
    )


def mutable_op_arguments(source: str, rel: str) -> list[str]:
    """Offending ``op(...)`` arguments in one module's source, as notes."""
    tree = ast.parse(source)
    bound = assigned_values(tree)
    offenders = []
    for call in ast.walk(tree):
        if not is_op_call(call):
            continue
        # args[0] is the operation function itself, never a data value.
        checked = [(f"args[{index}]", expr) for index, expr in enumerate(call.args[1:])]
        for keyword in call.keywords:
            if keyword.arg is not None:
                checked.append((f"kwargs[{keyword.arg!r}]", keyword.value))
                continue
            # ``**MAPPING`` spreads a dict: the dict is consumed here, so only
            # its *values* end up in the request.
            spread = keyword.value
            if isinstance(spread, ast.Name):
                spread = bound.get(spread.id, spread)
            if isinstance(spread, ast.Dict):
                for key, value in zip(spread.keys, spread.values):
                    if value is None:  # ``**other`` nested inside a dict literal
                        continue
                    reason = find_mutable(value, bound)
                    if reason:
                        location = f"kwargs(**{getattr(key, 'value', '?')})"
                        offenders.append(f"{rel}:{call.lineno} {location}: {reason}")
                # A spread of a computed mapping cannot be resolved here; the
                # dynamic check builds those requests for real.
                continue
        for location, expr in checked:
            reason = find_mutable(expr, bound)
            if reason:
                offenders.append(f"{rel}:{call.lineno} {location}: {reason}")
    return [note for note in offenders if note]


def test_no_example_passes_a_mutable_container_to_op():
    """The documented immutable-container rule holds across every example.

    Examples are not executed by the suite (they target the shared demo
    hosts), so this scan is what keeps their ``op(...)`` calls legal: an
    unhashable value would raise ``UnhashableArgumentError`` at the deploy line.
    """
    offenders = []
    for path in example_files():
        offenders += mutable_op_arguments(path.read_text(), relative(path))

    assert not offenders, "op(...) arguments must stay hashable:\n" + "\n".join(offenders)


# The scan is only worth having if it really bites, so both directions are
# pinned: each planted offender must be named, and the legal spellings --
# including the ones the pruners above exist to allow -- must stay quiet.
PLANTED_OFFENDERS = {
    "a list literal": 'op(dnf.packages, packages=["nginx"])\n',
    "a name bound to a list": 'PACKAGES = ["nginx"]\nop(dnf.packages, packages=PACKAGES)\n',
    "a mutable-returning call": "op(dnf.packages, packages=sorted(names))\n",
    "a list nested in a tuple": 'op(dnf.packages, packages=(["nginx"],))\n',
    "a value spread from a constant": (
        'SPEC = {"packages": ["nginx"]}\nop(dnf.packages, **SPEC)\n'
    ),
}

LEGAL_SPELLINGS = (
    'op(dnf.packages, packages=("nginx",))\n',
    "op(dnf.packages, packages=tuple(sorted(names)))\n",
    'op(dnf.packages, name=f"{len(names)} packages", packages=("nginx",))\n',
    'SPEC = {"packages": ("nginx",)}\nop(dnf.packages, **SPEC)\n',
    # A subscript yields the mapping's value, which the scan cannot type; the
    # dynamic check builds those requests for real.
    "op(files.edit, transform=SPOOL_TRANSFORMS[host.name])\n",
)


@pytest.mark.parametrize("kind", sorted(PLANTED_OFFENDERS))
def test_the_scan_flags_a_planted_offender(kind: str):
    found = mutable_op_arguments(PLANTED_OFFENDERS[kind], "planted.py")

    assert found, f"the scan missed {kind}"


@pytest.mark.parametrize("source", LEGAL_SPELLINGS)
def test_the_scan_accepts_the_legal_spellings(source: str):
    assert not mutable_op_arguments(source, "planted.py")


# --- dynamic: import each example and really build its requests --------------


def import_example(path: pathlib.Path):
    """Import one example module by file path, without touching ``main()``.

    Every example guards its entrypoint with ``if __name__ == "__main__"``, and
    its module-level code only builds constants, so importing is side-effect
    free and opens no connection.
    """
    name = "example_module_" + relative(path).replace("/", "_").removesuffix(".py")
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {relative(path)}"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def required_parameters(node: ast.FunctionDef) -> int:
    """How many positional arguments *node* needs before defaults kick in."""
    return len(node.args.posonlyargs) + len(node.args.args) - len(node.args.defaults)


def entrypoint_parameter_name(node: ast.FunctionDef) -> str | None:
    """The name of the first required positional parameter, if any."""
    positional = [*node.args.posonlyargs, *node.args.args]
    index = len(positional) - len(node.args.defaults) - 1
    return positional[index].arg if index >= 0 else None


def deploy_entrypoints(tree: ast.Module) -> list[tuple[str, str]]:
    """Deploy-shaped module-level callables, as ``(name, how)`` pairs.

    ``how`` is ``"host"`` for a deploy (or a composed ``deploy`` object) that
    takes a host, ``"snapshot"`` for a factory closing over a fact snapshot,
    and ``"none"`` for a zero-argument factory. ``main`` is never a candidate:
    it drives the network.
    """
    entrypoints = []
    for node in tree.body:
        if isinstance(node, ast.AsyncFunctionDef) or not isinstance(
            node, (ast.FunctionDef, ast.Assign)
        ):
            continue
        if isinstance(node, ast.FunctionDef):
            if not any(is_op_call(inner) for inner in ast.walk(node)):
                continue
            name = node.name
            if name == "main":
                continue
            required = required_parameters(node)
            if required > 1:
                continue
            if required == 0:
                entrypoints.append((name, "none"))
            elif entrypoint_parameter_name(node) == "host":
                entrypoints.append((name, "host"))
            else:
                entrypoints.append((name, "snapshot"))
            continue
        for target in node.targets:
            # ``deploy = compose(...)`` / ``sub_deploy(...)``: a composed deploy
            # is a host-taking callable, so it is worth driving directly.
            if isinstance(target, ast.Name) and target.id == "deploy" and isinstance(
                node.value, ast.Call
            ):
                entrypoints.append((target.id, "host"))
    return entrypoints


def smoke_host(_module):
    """A deterministic stand-in host for offline request building.

    ``Host.from_inventory`` only validates and stores the entry: the asyncssh
    connection is opened lazily on the first command, and building a request
    sends none. This stand-in ignores ``module.INVENTORY`` so no test examines
    or depends on the repository inventory's host entries.
    """
    return Host(name="web1", family="Ubuntu")


def seed_spool_transforms(module, host: Host) -> None:
    """Fill the spool-and-install recipe's per-host transform table.

    Those examples build ``SPOOL_TRANSFORMS`` between their fact snapshot and
    run 1 (in ``main``), so the table is still empty when a deploy is driven
    offline. The seed transform is a plain function -- hashable, and identity-
    stable for one request -- which is all the request needs.
    """
    transforms = getattr(module, "SPOOL_TRANSFORMS", None)
    if isinstance(transforms, dict):
        transforms.setdefault(host.name, lambda current: "seeded")


# Sentinel: this entrypoint takes no argument at all.
_NO_ARG = object()


def drain(stream, *, until_barrier: bool = False) -> list:
    """Pull a deploy stream into a list, optionally stopping at the first barrier.

    Without ``until_barrier`` this is a plain ``list(...)``: the body runs to
    exhaustion. A barrier-bearing deploy -- a wave demonstration, or a role body
    drained offline -- must instead be abandoned at the first barrier it yields.
    Resuming past a barrier sends ``None`` back into the ``yield fact(...)`` /
    ``yield act(...)`` expression where a fact value, an action ``Result``, an
    ``ApplyReport`` or a control return belongs, so the body either crashes on
    the ``None`` or builds a later ``op(...)`` it never yields -- which the
    built-versus-yielded counter reports as a lost request. Stopping at the
    barrier keeps that accounting balanced while still constructing (and so
    hashing) every request the body reached before it (§11.8).
    """
    items = []
    for item in stream:
        items.append(item)
        if until_barrier and isinstance(item, Barrier):
            break
    return items


def build_requests(factory, argument, host: Host, *, until_barrier: bool = False) -> list:
    """Call an entrypoint and flatten whatever generator it produces.

    A factory that returns a deploy (``package_role(*packages)``,
    ``build_kill(snapshot)``) is called again with the host, so both layers get
    exercised. ``until_barrier`` is handed straight to :func:`drain`; it stays
    ``False`` for the barrier-free example corpus and is set by the wave
    demonstrations (§19).
    """
    produced = factory(argument) if argument is not _NO_ARG else factory()
    if callable(produced) and not isinstance(produced, types.GeneratorType):
        produced = produced(host)
    return drain(produced, until_barrier=until_barrier)


def requests_in(items: list) -> list[OperationRequest]:
    """Only the ``OperationRequest`` items of a drained entrypoint.

    A deploy that yields ``sub_deploy`` wrappers or composed sub-streams can
    hand back callables as well, so the drain is filtered rather than assumed.
    """
    return [item for item in items if isinstance(item, OperationRequest)]


def test_drain_stops_at_the_first_barrier():
    """``until_barrier`` abandons the stream the moment it yields a barrier.

    The tail is never reached, so a body that would build-but-not-yield past the
    barrier is not exercised -- exactly the lost-request case the flag guards.
    """
    before = object()
    barrier = CheckpointRequest(name="configure done")
    after = object()

    def stream():
        yield before
        yield barrier
        yield after

    assert drain(stream(), until_barrier=True) == [before, barrier]


def test_drain_without_the_flag_runs_to_exhaustion():
    """The default drain is the plain full pull the barrier-free corpus needs."""
    barrier = CheckpointRequest(name="configure done")
    tail = object()

    def stream():
        yield barrier
        yield tail

    assert drain(stream()) == [barrier, tail]


@pytest.mark.parametrize("path", example_files(), ids=relative)
def test_example_builds_hashable_requests_offline(path: pathlib.Path):
    """Every request an example can build is built here, and hashed.

    Construction is where the hashability rule is enforced, so this is the
    offline proof that no example trips it -- including arguments computed at
    runtime, which the static scan cannot see.
    """
    module = import_example(path)
    entrypoints = deploy_entrypoints(ast.parse(path.read_text()))
    if not entrypoints:
        # A read-only fact script: it builds no requests by design, so the
        # clean import above is the whole check.
        return

    rel = relative(path)
    host = smoke_host(module)
    seed_spool_transforms(module, host)
    built = 0
    for name, how in entrypoints:
        if (rel, name) in DRIVER_ONLY_ENTRYPOINTS:
            continue
        factory = getattr(module, name, None)
        assert callable(factory), f"{rel}: {name} is not callable"
        argument: dict | Host | object
        if how == "host":
            argument = host
        elif how == "snapshot":
            key = (rel, name)
            assert key in SNAPSHOT_ARGS, f"{rel}: {name} needs a snapshot fixture"
            argument = SNAPSHOT_ARGS[key](host.name)
        else:
            argument = _NO_ARG
        items = build_requests(factory, argument, host, until_barrier=True)
        requests = requests_in(items)
        built += len(requests)
        for request in requests:
            # The rule under test: every argument value participates in the
            # deduplication key, so the built request must hash.
            hash(request)

    assert built or all(
        (rel, name) in DRIVER_ONLY_ENTRYPOINTS for name, _how in entrypoints
    ), f"{rel}: no request built by {entrypoints}"


# --- imports: a sibling helper must resolve from the importing script --------


# Every module name an example can be handed by bare name: the stem of some file
# under ``examples/``. Those are the per-directory provisioning helpers.
HELPER_STEMS = frozenset(path.stem for path in example_files())


def bare_helper_imports(tree: ast.Module) -> set[str]:
    """The example-directory module names *tree* imports by bare name.

    An example reaches its sibling helper with ``sys.path.insert(0, ...)`` plus
    ``from provision_npm import provision_npm``, so the import is a path lookup
    rather than a package one, and it resolves only while the helper's directory
    is on the path.
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            root = node.module.split(".")[0]
            if root in HELPER_STEMS:
                names.add(root)
        elif isinstance(node, ast.Import):
            names |= {
                alias.name.split(".")[0]
                for alias in node.names
                if alias.name.split(".")[0] in HELPER_STEMS
            }
    return names


def test_example_helper_imports_resolve_from_the_script_alone():
    """No example may borrow another example's ``sys.path`` bootstrap.

    Running ``uv run python examples/modules/<ns>/<script>.py`` puts that script's
    own directory first on ``sys.path``, so a helper imported from beside it needs
    no bootstrap at all. A helper living in a *different* example directory does,
    and the rest of this suite cannot notice: it imports the whole corpus in one
    process, so an earlier file's insertion is still on the path and the leak
    resolves. It breaks only on the direct run (issue #100 class E, where
    ``provision_pnpm`` imported ``provision_npm`` after adding just its own
    directory).

    So each helper-consuming example is imported again with every ``examples/``
    directory stripped from ``sys.path`` and only its own put back -- the exact
    situation a reader running it by path is in. ``main()`` stays guarded, so the
    re-import still opens no connection.
    """
    examples_dirs = {str(path.parent) for path in example_files()}
    offenders = []
    for path in example_files():
        names = bare_helper_imports(ast.parse(path.read_text()))
        if not names:
            continue
        saved_path = list(sys.path)
        saved_modules = {
            name: sys.modules.pop(name) for name in names if name in sys.modules
        }
        sys.path[:] = [str(path.parent)] + [
            entry for entry in saved_path if entry not in examples_dirs
        ]
        try:
            import_example(path)
        except ModuleNotFoundError as exc:
            offenders.append(f"{relative(path)}: {exc}")
        finally:
            sys.path[:] = saved_path
            # Drop the helper instances imported under the scrubbed path, then
            # put back whatever this process had cached before the test ran.
            for name in names:
                sys.modules.pop(name, None)
            sys.modules.update(saved_modules)

    assert not offenders, (
        "helper imports must resolve from the importing script alone:\n"
        + "\n".join(offenders)
    )


# --- documented run commands go through uv -----------------------------------

# Every example is run from the repository root with ``uv run python <path>``: uv
# resolves the interpreter and the locked dependencies from ``uv.lock``, so the
# reader gets the environment the example was written against. A bare
# ``python <path>`` is the same script against whatever interpreter the reader's
# PATH happens to name -- often one with no ``reemote`` installed at all. So a run
# command counts only when nothing before it on the line says ``uv run``, which
# passes every sanctioned spelling, including
# ``uv run --extra templates python`` for the templating roles.
RUN_COMMAND_RE = re.compile(r"(?<![\w.-])python examples/")


def documented_run_lines(path: pathlib.Path) -> list[str]:
    """Lines in *path* that tell a reader to run an example without uv."""
    offenders = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        match = RUN_COMMAND_RE.search(line)
        if match and "uv run" not in line[: match.start()]:
            offenders.append(f"{relative(path)}:{number}: {line.strip()}")
    return offenders


def uv_gate_files() -> list[pathlib.Path]:
    """Every example script, plus every markdown page that documents a run.

    The example scripts state their own invocation in a module docstring, which
    the docs pages render, and the articles under ``docs/`` repeat it for the
    reader step by step -- both drift the same way, so both are scanned.
    """
    files = example_files()
    files += sorted((REPO_ROOT / "docs").rglob("*.md"))
    files.append(REPO_ROOT / "README.md")
    return files


def test_documented_run_commands_go_through_uv():
    """No documented example run may skip uv.

    Static text, not an import: it catches the docstring literal block and any
    bash fence that spells out the example path, and it names the offending line
    so the fix is the one-token prefix rather than a hunt.
    """
    offenders = []
    for path in uv_gate_files():
        offenders += documented_run_lines(path)

    assert not offenders, "run every example with uv:\n" + "\n".join(offenders)


# --- fenced run commands go through uv ---------------------------------------

# The scan above keys on the ``examples/`` prefix, so two spellings of the same
# instruction slip past it: a command that names the virtualenv's interpreter
# directly, and a bare filename for a script the repository does hold. Both run
# whatever environment the reader's shell resolves instead of the locked one.
# Only shell fences are read; a ``text`` fence carries transcripts and directory
# listings, where a stray ``python`` is output rather than advice.

SHELL_FENCE_LANGS = {"bash", "sh", "shell", "console"}
FENCE_RE = re.compile(r"^\s*```(\w*)\s*$")
INTERPRETER_PATH_RE = re.compile(r"^(?:\S*/)?bin/python\b")
BARE_INTERPRETER_RE = re.compile(r"^python[0-9.]*\b")
SCRIPT_NAME_RE = re.compile(r"([A-Za-z0-9_-]+\.py)")
# A page's own links to its scripts, as used by the articles' example indexes.
REPO_EXAMPLE_RE = re.compile(r"examples/[^\s`)\"']*?/([A-Za-z0-9_-]+\.py)")


def fenced_run_lines(path: pathlib.Path) -> list[str]:
    """Fenced commands in the markdown *path* that tell a reader to skip uv.

    An interpreter path is always wrong: every command the repository documents
    reaches its environment through ``uv run``, which is what selects ``uv.lock``.
    A bare ``python <name>.py`` counts only when the same page also names that
    file under ``examples/``. That separates a repository example from the
    reader's own script -- the quickstart pages say to save ``hello.py`` and run it
    from an activated virtualenv, where a bare ``python`` is the correct advice and
    ``uv run`` would look for a project that is not there.
    """
    text = path.read_text(encoding="utf-8")
    repo_examples = set(REPO_EXAMPLE_RE.findall(text))
    offenders = []
    language = None
    for number, line in enumerate(text.splitlines(), 1):
        fence = FENCE_RE.match(line)
        if fence:
            language = fence.group(1).lower() if language is None else None
            continue
        if language not in SHELL_FENCE_LANGS:
            continue
        command = line.strip()
        named_here = BARE_INTERPRETER_RE.match(command) and (
            set(SCRIPT_NAME_RE.findall(command)) & repo_examples
        )
        if INTERPRETER_PATH_RE.match(command) or named_here:
            offenders.append(f"{relative(path)}:{number}: {command}")
    return offenders


def test_fenced_run_commands_go_through_uv():
    """No shell fence may run a repository example outside uv.

    The filename shape is what the article run steps reach for when they are
    written from memory rather than from the example index, so it needs its own
    scan of the fenced blocks.
    """
    offenders = []
    for path in uv_gate_files():
        if path.suffix == ".md":
            offenders += fenced_run_lines(path)

    assert not offenders, "run every documented example with uv:\n" + "\n".join(offenders)


# --- end to end: the scripts that need no connection -------------------------


@pytest.mark.parametrize("script", OFFLINE_EXAMPLES)
def test_offline_example_runs_end_to_end(script: str, tmp_path: pathlib.Path):
    """Network-free examples run for real, so their whole path is covered.

    ``composed_family_tag_roles`` and ``environment_apt_proxy`` inject the test
    framework's ``SimulatedHost`` via ``run``'s ``host_factory``,
    ``action_in_deploy_guard`` aborts during prepare before any transport
    opens and ``action_wait_for_connection`` overrides ``connect`` on stand-in
    hosts, so none contacts a host. The inventory-reading examples are handed a
    synthetic stand-in roster in a temporary directory, never the repository's
    ``inventory.json``.
    """
    (tmp_path / "inventory.json").write_text(
        json.dumps(OFFLINE_INVENTORY), encoding="utf-8"
    )
    completed = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / script),
            *OFFLINE_EXAMPLE_ARGS.get(script, []),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, (
        f"{script} exited {completed.returncode}\n"
        f"--- stdout ---\n{completed.stdout}\n--- stderr ---\n{completed.stderr}"
    )
    assert completed.stdout, f"{script} produced no output"
    # A guarded failure is printed; an uncaught one dumps a traceback.
    assert "Traceback" not in completed.stdout + completed.stderr


# --- the apt-proxy demo's own roster ----------------------------------------

# The demo reads the inventory file named by ``--inventory`` like every other
# example, so these two shapes are what a reader's file could hold: the same
# first host of each family, with extra servers of every family appended.
APT_PROXY_ROSTERS: dict[str, list[dict]] = {
    "one-each": [
        {"host": "u1", "family": "Ubuntu", "connection": {}},
        {"host": "r1", "family": "RedHat", "connection": {}},
        {"host": "a1", "family": "Alpine", "connection": {}},
    ],
    "three-each": [
        {"host": "u1", "family": "Ubuntu", "connection": {}},
        {"host": "r1", "family": "RedHat", "connection": {}},
        {"host": "a1", "family": "Alpine", "connection": {}},
        {"host": "u2", "family": "Ubuntu", "connection": {}},
        {"host": "r2", "family": "RedHat", "connection": {}},
        {"host": "a2", "family": "Alpine", "connection": {}},
        {"host": "u3", "family": "Ubuntu", "connection": {}},
        {"host": "r3", "family": "RedHat", "connection": {}},
        {"host": "a3", "family": "Alpine", "connection": {}},
    ],
}

# The two lines naming the loaded roster come first; everything from this header
# on is what the run itself produced.
RUN_MARKER = "== Plan (prepare phase, --dry) =="


def run_with_roster(
    script: str, roster: list[dict], directory: pathlib.Path
) -> dict[str, str]:
    """Run *script* with *roster* as the inventory file named by ``--inventory``.

    The working directory holds the file the flag points at, so the project root
    the example derives from ``__file__`` keeps ``SimulatedHost`` importable
    while no demo host is read or contacted. Returns the loaded-roster text and
    the run text separately.
    """
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "inventory.json").write_text(json.dumps(roster), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(REPO_ROOT / script), "--inventory", "inventory.json"],
        cwd=directory,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, (
        f"{script} exited {completed.returncode} in {directory}\n"
        f"--- stdout ---\n{completed.stdout}\n--- stderr ---\n{completed.stderr}"
    )
    assert RUN_MARKER in completed.stdout, completed.stdout
    head, _, run = completed.stdout.partition(RUN_MARKER)
    return {"roster": head, "run": RUN_MARKER + run}


def test_the_apt_proxy_demo_runs_one_host_per_family(tmp_path: pathlib.Path):
    """The demo's asserted counts are its own selection, not the file's size.

    Its in-script assertions pin one Ubuntu host's worth of rendered commands,
    so it narrows the roster it loads to the first host of each family. Hand it
    three servers per family and the plan, the log and the final state have to
    come back identical to the single-host run -- otherwise a reader who adds
    machines to ``inventory.json`` fails the suite over a demonstration that
    never contacts them.
    """
    narrow = run_with_roster(
        APT_PROXY_EXAMPLE, APT_PROXY_ROSTERS["one-each"], tmp_path / "one-each"
    )
    wide = run_with_roster(
        APT_PROXY_EXAMPLE, APT_PROXY_ROSTERS["three-each"], tmp_path / "three-each"
    )

    # The extra hosts are reported as loaded, then dropped from the run: every
    # line there is prefixed with the host it belongs to.
    for extra in ("u2", "u3", "r2", "r3", "a2", "a3"):
        assert extra in wide["roster"], wide["roster"]
        assert f"{extra}:" not in wide["run"], wide["run"]

    assert wide["run"] == narrow["run"], (
        f"--- one host per family ---\n{narrow['run']}\n"
        f"--- three hosts per family ---\n{wide['run']}"
    )
    # The five commands one Ubuntu host contributes: the sources upload, its
    # elevated install, the index refresh, the agent install, the curl install.
    assert narrow["run"].count("\n    $ ") == 5


# --- the family-env demo's per-family dispatch -------------------------------


def test_the_family_env_demo_dispatches_per_family():
    """The install/remove pair is the family's own operation, env on install only.

    The deploy branches on static inventory data, so a drain with a family
    stand-in pins the whole stream: two requests per family -- the install
    carrying ``INSTALL_ENV`` under the family's escalator, the removal carrying
    none -- and an empty stream for a family no branch covers.
    """
    module = import_example(
        EXAMPLES_ROOT / "core" / "environment" / "environment_family_env.py"
    )
    escalators = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}
    operations = {
        "Ubuntu": apt.packages,
        "RedHat": dnf.packages,
        "Alpine": apk.packages,
    }
    for family, func in operations.items():
        requests = requests_in(list(module.deploy(Host(name="h1", family=family))))
        escalator = escalators[family]
        assert [request.name for request in requests] == [
            "Install tree with the demo environment",
            "Remove tree again (no environment)",
        ]
        assert all(request.func is func for request in requests)
        assert requests[0].kwargs == {"packages": ("tree",)}
        assert requests[1].kwargs == {"packages": ("tree",), "present": False}
        # The install carries the demo environment; the removal carries none.
        assert requests[0].env == module.INSTALL_ENV
        assert requests[1].env == ()
        assert getattr(requests[0], escalator).elevates()
        assert getattr(requests[1], escalator).elevates()

    # A family no branch covers plans nothing.
    assert list(module.deploy(Host(name="h1", family="Debian"))) == []


# --- the when-guard demo's cleanup guard -------------------------------------


def test_the_when_guard_cleanup_carries_the_role_level_guard():
    """Cleanup skips an unsupported family before its service arms can match.

    ``is_systemd`` is spelled "not Alpine", so without the role-level
    ``is_supported`` wrapper the cleanup pass would run systemd stop/disable
    against any unknown family the deploy itself skips. Every cleanup request
    must carry the wrapper predicate before its own guards.
    """
    module = import_example(
        EXAMPLES_ROOT / "core" / "composition" / "composed_when_guard.py"
    )
    requests = requests_in(
        list(module.cleanup(Host(name="odd1", family="Debian")))
    )

    assert requests
    assert all(
        request.when and request.when[0] is module.is_supported
        for request in requests
    )
