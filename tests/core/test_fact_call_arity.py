# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Static arity checks for every fact call site in the repository.

A fact is read three ways, and all three forward their extra arguments
verbatim into ``Fact.process(host, ...)``: ``gather_fact`` fans the call out
over hosts (``reemote.drivers``), ``FactCache.get`` memoizes it and awaits it
(``reemote.core``), and the ``fact`` barrier builds the request a driver runs
later (``reemote.stages``). None of them reshapes the argument list, so a call
that unpacks a tuple where the fact wants one iterable -- or that omits a
required parameter, or names a keyword the fact never declared -- fails with a
``TypeError`` at the moment the fact is really read, on the far side of a live
connection.

The rest of the suite cannot see that. Examples are never executed against a
host: ``tests/core/test_examples.py`` imports them and drains their deploys
offline, and stops at the first barrier. Role tests read facts through
``SimulatedHost`` seams, and a role's own fact calls are only reached for the
seeds that test models. That is how
``gather_fact(hosts, RpmProvides, *CAPABILITIES)`` shipped in an example:
``RpmProvides.process`` takes one ``capabilities: Iterable[str]``, so the star
forwarded three arguments where one was wanted.

So this check is static. Every ``gather_fact(...)``, ``facts.get(...)`` and
``fact(...)`` call in ``src``, ``examples``, ``tests``, ``scripts`` and the
published pages under ``docs`` is parsed; its fact class is resolved -- through
the file's own imports, through an attribute on an imported module, through a
class defined in the same file, or through both arms of a conditional binding;
and the forwarded arguments are matched against the ``process`` signature.
A fact that cannot be resolved is skipped rather than guessed at, and the
spread backstop is what stops that skipping from hiding the shape this rule
exists to catch: a positional ``*NAME`` unpack with no AST proof behind it.
"""

import ast
import dataclasses
import importlib
import inspect
import pathlib
import pkgutil
import re

import pytest

import reemote

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
SRC_ROOT = REPO_ROOT / "src"

SCANNED_DIRS = (
    SRC_ROOT,
    REPO_ROOT / "examples",
    REPO_ROOT / "tests",
    REPO_ROOT / "scripts",
    REPO_ROOT / "docs",
)

# ``stages.fact`` owns these two labels: they name and scope the barrier, and
# never reach ``process``.
BARRIER_OWN_KWARGS = frozenset({"name", "scope"})

# A forwarding signature spelled out in prose is not a call site. The docs and
# design notes write the rule as ``gather_fact(hosts, fact_cls, *args,
# **kwargs)``, and the backstop must not read those parameters as unpacked
# arguments.
SIGNATURE_STARS = frozenset({"args", "kwargs", "kwds", "kw", "a", "k"})

# A fact call with a positional unpack anywhere in its argument list, tolerating
# one level of nested parentheses.
SPREAD_SITE_RE = re.compile(
    r"(?:gather_fact|facts\.get|(?<![\w.])fact)\s*\("
    r"(?:[^()]|\([^()]*\))*?,\s*\*(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
)

# Fenced blocks the docs pages publish as runnable Python.
FENCE_RE = re.compile(r"^[ \t]*```(?P<lang>python|py)[ \t]*$", re.IGNORECASE)

INFINITY = float("inf")

# Measured across the current tree: the scan reads 755 forwarding call sites.
# A scan whose resolvers quietly stopped working would report no offenders at
# all, so the number of sites it reads is pinned too, well below the measurement.
MINIMUM_CHECKED_CALLS = 600


def scanned_files() -> list[pathlib.Path]:
    """Every source and docs page the rule must hold across, stably ordered."""
    files: list[pathlib.Path] = []
    for root in SCANNED_DIRS:
        if not root.is_dir():
            continue
        files += sorted(
            path
            for path in root.rglob("*")
            if path.suffix in (".py", ".md") and "__pycache__" not in path.parts
        )
    files += sorted(REPO_ROOT.glob("*.py"))
    return [path for path in files if path.name != pathlib.Path(__file__).name]


def relative(path: pathlib.Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def package_of(path: pathlib.Path) -> str | None:
    """The dotted package a module sits in, so relative imports resolve."""
    if not path.is_relative_to(SRC_ROOT):
        return None
    parts = list(path.relative_to(SRC_ROOT).parts)
    parts[-1] = pathlib.Path(parts[-1]).stem
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts[:-1])


# --- the shape of one fact's ``process`` -------------------------------------


@dataclasses.dataclass(frozen=True)
class Signature:
    """What one fact's ``process`` accepts after its host argument."""

    label: str
    required: int = 0
    capacity: float = 0
    names: tuple[str, ...] = ()
    keywords: frozenset[str] = frozenset()
    required_keywords: frozenset[str] = frozenset()
    var_positional: bool = False
    var_keyword: bool = False

    @property
    def spelled(self) -> str:
        return f"process(host, {', '.join(self.names)})"


def signature_from_class(cls: type) -> Signature | None:
    """The live signature of *cls*'s ``process``, with ``cls`` and ``host`` off."""
    cached = _CLASS_SIGNATURES.get(cls)
    if cached is not None or cls in _CLASS_SIGNATURES:
        return cached
    signature = _read_class(cls)
    _CLASS_SIGNATURES[cls] = signature
    return signature


_CLASS_SIGNATURES: dict[type, Signature | None] = {}


def _read_class(cls: type) -> Signature | None:
    process = getattr(cls, "process", None)
    if process is None or not callable(process):
        return None
    try:
        params = list(inspect.signature(process).parameters.values())
    except (TypeError, ValueError):
        return None
    positional = [p for p in params if p.kind == p.POSITIONAL_OR_KEYWORD]
    if positional and positional[0].name in ("cls", "self"):
        positional = positional[1:]
    if not positional or positional[0].name != "host":
        return None  # not a fact-shaped process
    forwarded = positional[1:]
    keywords = frozenset(p.name for p in forwarded) | frozenset(
        p.name for p in params if p.kind == p.KEYWORD_ONLY
    )
    module = cls.__module__.rsplit(".", 1)[-1]
    return Signature(
        label=f"{module}.{cls.__name__}",
        required=sum(1 for p in forwarded if p.default is p.empty),
        capacity=INFINITY if any(p.kind == p.VAR_POSITIONAL for p in params)
        else len(forwarded),
        names=tuple(p.name for p in forwarded),
        keywords=keywords,
        required_keywords=frozenset(
            p.name for p in params if p.kind == p.KEYWORD_ONLY and p.default is p.empty
        ),
        var_positional=any(p.kind == p.VAR_POSITIONAL for p in params),
        var_keyword=any(p.kind == p.VAR_KEYWORD for p in params),
    )


def signature_from_definition(node: ast.ClassDef) -> Signature | None:
    """The signature of a fact defined inside the scanned file itself.

    Tests and tutorials carry their own facts (``SlowFact``,
    ``Certificates``, a tutorial's ``Certificates`` reader); they bind to the
    same forwarding rule and are not importable, so their ``process`` is read
    off the AST.
    """
    for statement in node.body:
        if not isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if statement.name != "process":
            continue
        arguments = statement.args
        positional = [*arguments.posonlyargs, *arguments.args]
        if positional and positional[0].arg in ("cls", "self"):
            positional = positional[1:]
        if not positional or positional[0].arg != "host":
            return None
        forwarded = positional[1:]
        return Signature(
            label=node.name,
            required=max(0, len(forwarded) - len(arguments.defaults)),
            capacity=INFINITY if arguments.vararg else len(forwarded),
            names=tuple(p.arg for p in forwarded),
            keywords=frozenset(p.arg for p in forwarded)
            | frozenset(p.arg for p in arguments.kwonlyargs),
            required_keywords=frozenset(
                p.arg
                for p, default in zip(arguments.kwonlyargs, arguments.kw_defaults)
                if default is None
            ),
            var_positional=arguments.vararg is not None,
            var_keyword=arguments.kwarg is not None,
        )
    return None


# --- what one file brings into scope ----------------------------------------


@dataclasses.dataclass
class Context:
    """Names the scanned file can use to name a fact, plus its constants."""

    objects: dict[str, object] = dataclasses.field(default_factory=dict)
    signatures: dict[str, Signature] = dataclasses.field(default_factory=dict)
    bound: dict[str, ast.expr] = dataclasses.field(default_factory=dict)


def load_imports(tree: ast.Module, package: str | None, ctx: Context) -> None:
    """Record every reemote module and fact class the file imports.

    Names from anywhere else are left alone: a call whose fact class cannot be
    resolved is skipped, not guessed at.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if not alias.name.startswith("reemote"):
                    continue
                module = _import(alias.name)
                if module is not None:
                    ctx.objects[alias.asname or alias.name.split(".")[0]] = module
            continue
        if not isinstance(node, ast.ImportFrom):
            continue
        if node.level == 0 and not (node.module or "").startswith("reemote"):
            continue
        module = _import(f"{'.' * node.level}{node.module}", package=package)
        if module is None:
            continue
        for alias in node.names:
            if alias.name == "*":
                continue
            value = _attribute(module, alias.name)
            if value is None:
                value = _import(f"{module.__name__}.{alias.name}")
            if value is not None:
                ctx.objects[alias.asname or alias.name] = value


def _import(name: str, package: str | None = None):
    try:
        return importlib.import_module(name, package=package)
    except (ImportError, TypeError, ValueError):
        # Not every scanned name is importable here (a docs snippet may cite a
        # module the library does not ship); the call is skipped, not guessed.
        return None


def _attribute(owner: object, name: str):
    try:
        return getattr(owner, name)
    except AttributeError:
        return None


def load_bindings(tree: ast.Module, ctx: Context) -> None:
    """Record local fact classes and every ``NAME = value`` the file assigns."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            signature = signature_from_definition(node)
            if signature is not None:
                ctx.signatures.setdefault(node.name, signature)
            continue
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Name):
                ctx.bound.setdefault(target.id, node.value)


def resolve_signatures(
    node: ast.expr, ctx: Context, seen: frozenset[str] = frozenset()
) -> list[Signature]:
    """Every fact signature *node* could name -- a conditional names two.

    A name is followed through the file's own binding when it is not an import,
    which is how ``cls = Hostname if fresh else FileExists`` and
    ``FACT = RpmProvides`` reach their fact classes.
    """
    if isinstance(node, ast.IfExp):
        return resolve_signatures(node.body, ctx, seen) + resolve_signatures(
            node.orelse, ctx, seen
        )
    if isinstance(node, ast.BoolOp):
        return [
            found
            for value in node.values
            for found in resolve_signatures(value, ctx, seen)
        ]
    if isinstance(node, ast.Attribute):
        owner = ctx.objects.get(_root_name(node))
        if inspect.ismodule(owner):
            return _signatures_of(_attribute(owner, node.attr))
        return []
    if isinstance(node, ast.Name):
        signature = ctx.signatures.get(node.id)
        if signature is not None:
            return [signature]
        found = _signatures_of(ctx.objects.get(node.id))
        if found:
            return found
        bound = ctx.bound.get(node.id)
        if bound is not None and node.id not in seen:
            return resolve_signatures(bound, ctx, seen | {node.id})
    return []


def _signatures_of(found: object) -> list[Signature]:
    if isinstance(found, type):
        signature = signature_from_class(found)
        return [signature] if signature else []
    return []


def _root_name(node: ast.expr) -> str:
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else ""


# --- one call site ----------------------------------------------------------


def forwarder(node: ast.Call) -> tuple[ast.expr, list[ast.expr], bool] | None:
    """The fact class, the forwarded arguments and whether this is a barrier."""
    func = node.func
    if (isinstance(func, ast.Name) and func.id == "gather_fact") or (
        isinstance(func, ast.Attribute) and func.attr == "gather_fact"
    ):
        if len(node.args) < 2:
            return None
        return node.args[1], node.args[2:], False
    if isinstance(func, ast.Attribute) and func.attr == "get":
        if not node.args or "facts" not in ast.dump(func.value):
            return None
        return node.args[0], node.args[1:], False
    if isinstance(func, ast.Name) and func.id == "fact":
        if not node.args:
            return None
        return node.args[0], node.args[1:], True
    return None


def spread_size(node: ast.expr, ctx: Context) -> float | None:
    """How many values ``*node`` forwards, or ``None`` when that is not static.

    ``INFINITY`` stands for an iterable of unknown length: a call that already
    forwards too much is still reportable, one that might be missing an
    argument is not.
    """
    target = ctx.bound.get(node.id, node) if isinstance(node, ast.Name) else node
    if isinstance(target, (ast.Tuple, ast.List, ast.Set)):
        return len(target.elts)
    if isinstance(target, ast.Constant) and isinstance(target.value, (str, bytes)):
        return len(target.value)
    if (
        isinstance(target, ast.Call)
        and isinstance(target.func, ast.Name)
        and target.func.id in ("tuple", "list", "set", "frozenset")
    ):
        if not target.args:
            return 0
        inner = spread_size(target.args[0], ctx)
        return inner if inner is not None else INFINITY
    return None


def spread_keys(node: ast.expr, ctx: Context) -> frozenset[str] | None:
    """The keyword names ``**node`` forwards, or ``None`` when they are not static."""
    target = ctx.bound.get(node.id, node) if isinstance(node, ast.Name) else node
    if isinstance(target, ast.Dict):
        return frozenset(
            key.value for key in target.keys if isinstance(key, ast.Constant)
        )
    return None


def check_call(
    fact_node: ast.expr,
    forwarded: list[ast.expr],
    keywords_seen: list[ast.keyword],
    barrier: bool,
    ctx: Context,
    rel: str,
    line: int,
    notes: list[str],
    spreads: set[tuple[str, int]],
) -> None:
    signatures = resolve_signatures(fact_node, ctx)
    if not signatures:
        return

    supplied, unknown, unpacked = 0, False, []
    for argument in forwarded:
        if not isinstance(argument, ast.Starred):
            supplied += 1
            continue
        size = spread_size(argument.value, ctx)
        if size is None:
            unknown = True
        else:
            supplied += size
        unpacked.append(f"*{getattr(argument.value, 'id', '?')}")
        spreads.add((rel, line))

    keywords = {k.arg for k in keywords_seen if k.arg}
    dynamic_keywords = False
    for keyword in keywords_seen:
        if keyword.arg is not None:
            continue
        keys = spread_keys(keyword.value, ctx)
        if keys is None:
            dynamic_keywords = True
        else:
            keywords |= keys
            unpacked.append(f"**{getattr(keyword.value, 'id', '?')}")
    if barrier:
        keywords -= BARRIER_OWN_KWARGS

    for signature in signatures:
        where = f"{rel}:{line} {signature.label}"
        missing = signature.required_keywords - keywords
        if missing and not (unknown or dynamic_keywords):
            notes.append(f"{where}: {signature.spelled} needs keyword-only {sorted(missing)}")
        extra = keywords - signature.keywords
        if extra and not signature.var_keyword and not dynamic_keywords:
            notes.append(f"{where}: {signature.spelled} accepts no keyword {sorted(extra)}")
        if signature.var_positional:
            continue
        # A keyword argument fills the required positional it is named for.
        filled = supplied + sum(
            1 for name in signature.names[supplied : signature.required]
            if name in keywords
        )
        if supplied > signature.capacity:
            note = (
                f"{where}: {signature.spelled} takes "
                f"{int(signature.capacity)}; call forwards {supplied}"
            )
            if unpacked:
                note += " via " + ", ".join(unpacked)
            notes.append(note)
        elif filled < signature.required and not unknown:
            notes.append(
                f"{where}: {signature.spelled} needs "
                f"{signature.required}; call forwards {supplied}"
            )


# --- one file ---------------------------------------------------------------


def python_units(path: pathlib.Path) -> list[tuple[str, int]]:
    """``(code, line offset)`` blocks to analyse for one file.

    A ``.py`` file is a single unit at offset 0. A docs page contributes each of
    its fenced Python blocks, offset so its lines land where the reader sees
    them; a block that is not valid Python is illustrative pseudo-code, and is
    left to the spread backstop.
    """
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix != ".md":
        return [(text, 0)]
    lines = text.splitlines()
    units: list[tuple[str, int]] = []
    index = 0
    while index < len(lines):
        if FENCE_RE.match(lines[index]) is None:
            index += 1
            continue
        start = index + 1
        end = start
        while end < len(lines) and not lines[end].lstrip().startswith("```"):
            end += 1
        body = "\n".join(lines[start:end])
        try:
            ast.parse(body)
        except SyntaxError:
            pass
        else:
            units.append((body, start))
        index = end + 1
    return units


def analyse_units(
    units: list[tuple[str, int]], rel: str, package: str | None
) -> tuple[list[str], set[tuple[str, int]], int]:
    """Findings, AST-proven spread sites and checked-call count for one file."""
    notes: list[str] = []
    spreads: set[tuple[str, int]] = set()
    checked = 0
    trees = []
    for code, offset in units:
        try:
            trees.append((ast.parse(code), offset))
        except SyntaxError:
            continue
    ctx = Context()
    for tree, _ in trees:
        load_imports(tree, package, ctx)
    for tree, _ in trees:
        load_bindings(tree, ctx)
    for tree, offset in trees:
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            call = forwarder(node)
            if call is None:
                continue
            fact_node, forwarded, barrier = call
            checked += 1
            check_call(
                fact_node,
                forwarded,
                node.keywords,
                barrier,
                ctx,
                rel,
                node.lineno + offset,
                notes,
                spreads,
            )
    return notes, spreads, checked


def spread_hits(rel: str, text: str, excused: set[tuple[str, int]]) -> list[str]:
    """Positional unpacks in fact calls that no AST proof covers.

    Every unpack the arity check above resolved and judged is excused by its
    ``(file, line)``. What is left is an unpack sitting in a block the parser
    refused -- pseudo-code on a docs page -- and it is reported rather than
    assumed harmless, because an unpacked sequence is exactly the shape this
    rule exists to catch.
    """
    hits = []
    for number, line in enumerate(text.splitlines(), 1):
        match = SPREAD_SITE_RE.search(line)
        if match is None or match.group("name") in SIGNATURE_STARS:
            continue
        if (rel, number) in excused:
            continue
        hits.append(f"{rel}:{number} unpacks *{match.group('name')} here: {line.strip()}")
    return hits


def notes_for(path: pathlib.Path) -> tuple[list[str], set[tuple[str, int]], int]:
    rel = relative(path)
    notes, spreads, checked = analyse_units(
        python_units(path), rel, package_of(path)
    )
    notes += spread_hits(rel, path.read_text(encoding="utf-8", errors="replace"), spreads)
    return notes, spreads, checked


FILES = scanned_files()


def test_every_fact_call_site_matches_the_fact_signature():
    """No ``gather_fact``/``facts.get``/``fact`` call forwards the wrong arguments.

    All three entrypoints hand their extra arguments straight to
    ``Fact.process(host, ...)``, so an example, a role module and a snippet on
    a docs page are bound by the same contract -- and this holds it without
    opening a connection.
    """
    notes: list[str] = []
    excused: set[tuple[str, int]] = set()
    checked = 0
    for path in FILES:
        found, spreads, count = notes_for(path)
        notes += found
        excused |= spreads
        checked += count

    assert checked > MINIMUM_CHECKED_CALLS, (
        f"the scan resolved only {checked} fact call sites across "
        f"{len(FILES)} files; its resolvers have stopped working"
    )
    assert not notes, "fact call arguments must match process():\n" + "\n".join(notes)


# --- the scan bites both directions -----------------------------------------

# A scan is only worth having if it really bites, so both directions are pinned
# against planted sources: each broken call must be named, and the legal
# spellings -- including the ones the resolvers above exist to allow -- must
# stay quiet.
PLANTED_OFFENDERS = {
    "a tuple unpacked into one iterable parameter": (
        "from reemote.modules.dnf import RpmProvides\n"
        "CAPABILITIES = ('clamav-update', 'clamav-scanner-systemd', 'clamav')\n"
        "async def read(hosts):\n"
        "    return await gather_fact(hosts, RpmProvides, *CAPABILITIES)\n"
    ),
    "a required parameter left out": (
        "from reemote.modules.files import FileExists\n"
        "async def read(hosts):\n"
        "    return await gather_fact(hosts, FileExists)\n"
    ),
    "one argument too many": (
        "from reemote.modules.files import FileExists\n"
        "async def read(hosts):\n"
        '    return await gather_fact(hosts, FileExists, "/etc/motd", "/etc/hosts")\n'
    ),
    "a keyword the fact does not accept": (
        "from reemote.modules.files import FileExists\n"
        "async def read(hosts):\n"
        '    return await gather_fact(hosts, FileExists, path="/x", nope=True)\n'
    ),
    "a barrier built without its argument": (
        "from reemote.modules.files import FileExists\n"
        "def deploy(host):\n"
        "    yield fact(FileExists)\n"
    ),
    "the wrong arm of a conditional fact binding": (
        "from reemote.modules.files import FileExists\n"
        "from reemote.modules.server import Hostname\n"
        "def deploy(host):\n"
        "    cls = Hostname if fresh else FileExists\n"
        '    yield fact(cls, path="/etc/motd")\n'
    ),
    "a locally defined fact missing its argument": (
        "class NeedsName:\n"
        "    @classmethod\n"
        "    async def process(cls, host, name):\n"
        "        return name\n"
        "async def read(hosts):\n"
        "    return await gather_fact(hosts, NeedsName)\n"
    ),
    "a cache read that unpacks past one iterable": (
        "from reemote.modules.dnf import RpmProvides\n"
        "CAPS = ('a', 'b')\n"
        "async def read(ctx):\n"
        "    return await ctx.facts.get(RpmProvides, *CAPS)\n"
    ),
}

LEGAL_SPELLINGS = {
    "one iterable passed as one argument": (
        "from reemote.modules.dnf import RpmProvides\n"
        "CAPABILITIES = ('clamav-update', 'clamav-scanner-systemd', 'clamav')\n"
        "async def read(hosts):\n"
        "    return await gather_fact(hosts, RpmProvides, CAPABILITIES)\n"
    ),
    "an unpack that matches two parameters": (
        "from reemote.modules.files import SameFile\n"
        'UNRELATED = ("/etc/hosts", "/etc/hostname")\n'
        "async def read(hosts):\n"
        "    return await gather_fact(hosts, SameFile, *UNRELATED)\n"
    ),
    "the required parameter passed by keyword": (
        "from reemote.modules.files import FileExists\n"
        "async def read(hosts):\n"
        '    return await gather_fact(hosts, FileExists, path="/etc/motd")\n'
    ),
    "a fact that takes no argument at all": (
        "from reemote.modules.server import Hostname\n"
        "async def read(hosts):\n"
        "    return await gather_fact(hosts, Hostname)\n"
    ),
    "a keyword spread from a literal mapping": (
        "from reemote.modules.systemd import SystemdServiceState\n"
        'scope = {"user_mode": False, "machine": None, "user_name": None}\n'
        "async def read(ctx, unit):\n"
        "    return await ctx.facts.get(SystemdServiceState, unit, **scope)\n"
    ),
    "the barrier's own labels": (
        "from reemote.modules.files import FileExists\n"
        "def deploy(host):\n"
        '    yield fact(FileExists, "/x", name="probe", scope=("apache",))\n'
    ),
    "an unpack of unknown length": (
        "from reemote.modules.dnf import RpmProvides\n"
        "async def read(hosts, capabilities):\n"
        "    return await gather_fact(hosts, RpmProvides, tuple(capabilities))\n"
    ),
    "a zero-argument local fact": (
        "class SlowFact:\n"
        "    @classmethod\n"
        "    async def process(cls, host):\n"
        "        return host.name\n"
        "async def read(hosts):\n"
        "    return await gather_fact(hosts, SlowFact)\n"
    ),
    "a forwarding signature written out in prose": (
        "async def gather_fact(hosts, fact_cls, *args, **kwargs):\n"
        "    return fact_cls\n"
    ),
}


def scan_source(source: str) -> list[str]:
    """Findings for one snippet, as ``planted.py`` would report them."""
    notes, _spreads, _checked = analyse_units([(source, 0)], "planted.py", None)
    return notes


@pytest.mark.parametrize("kind", sorted(PLANTED_OFFENDERS))
def test_the_scan_flags_a_planted_mismatch(kind: str):
    assert scan_source(PLANTED_OFFENDERS[kind]), f"the scan missed {kind}"


@pytest.mark.parametrize("spelling", sorted(LEGAL_SPELLINGS))
def test_the_scan_accepts_a_legal_spelling(spelling: str):
    assert not scan_source(LEGAL_SPELLINGS[spelling]), f"the scan misjudged {spelling}"


def test_the_backstop_excuses_only_an_ast_proven_unpack():
    source = (
        "from reemote.modules.files import SameFile\n"
        'UNRELATED = ("/etc/hosts", "/etc/hostname")\n'
        "async def read(hosts):\n"
        "    return await gather_fact(hosts, SameFile, *UNRELATED)\n"
    )
    _notes, spreads, checked = analyse_units([(source, 0)], "planted.py", None)

    assert checked == 1
    assert ("planted.py", 4) in spreads
    assert not spread_hits("planted.py", source, spreads)
    # The same line without that proof behind it is still a finding.
    assert spread_hits("planted.py", source, set())


def test_the_backstop_reads_a_block_the_parser_refused():
    pseudo = "    await gather_fact(hosts, RpmProvides, *CAPABILITIES)\n"

    notes, spreads, checked = analyse_units([(pseudo, 0)], "planted.md", None)

    assert (notes, spreads, checked) == ([], set(), 0)
    assert spread_hits("planted.md", pseudo, spreads)


def test_the_backstop_ignores_a_forwarding_signature():
    prose = "async def gather_fact(hosts, fact_cls, *args, **kwargs) -> dict:\n"

    assert not spread_hits("planted.md", prose, set())


def test_the_scan_reads_a_docs_fence_at_its_own_line_numbers():
    source = (
        "# Page\n"
        "\n"
        "```python\n"
        "from reemote.modules.dnf import RpmProvides\n"
        "CAPS = ('a', 'b')\n"
        "value = await gather_fact(hosts, RpmProvides, *CAPS)\n"
        "```\n"
    )
    path = REPO_ROOT / "planted_doc_page.md"
    path.write_text(source)
    try:
        notes, spreads, checked = notes_for(path)
    finally:
        path.unlink()

    assert checked == 1
    assert ("planted_doc_page.md", 6) in spreads
    assert any(note.startswith("planted_doc_page.md:6 dnf.RpmProvides") for note in notes)


def library_fact_classes() -> list[type]:
    """Every class the shipped package exposes as a fact (it has ``process``)."""
    found: dict[int, type] = {}
    for info in pkgutil.walk_packages(reemote.__path__, "reemote."):
        module = _import(info.name)
        if module is None:
            continue
        for value in list(vars(module).values()):
            if (
                isinstance(value, type)
                and callable(getattr(value, "process", None))
                and value.__module__.startswith("reemote")
            ):
                found.setdefault(id(value), value)
    return list(found.values())


def test_every_library_fact_exposes_a_host_first_process():
    """The scan can read every shipped fact, so its coverage cannot shrink silently.

    ``signature_from_class`` recognizes a fact by its host-first ``process``
    signature -- the library's convention for facts. A fact that stopped
    matching it would be skipped at every call site, and the arity scan would
    go quiet about it without saying so, so the convention is pinned here.
    """
    facts = library_fact_classes()
    unread = [cls.__qualname__ for cls in facts if signature_from_class(cls) is None]

    assert len(facts) > 200, f"the package exposed only {len(facts)} facts"
    assert not unread, "facts the scan cannot resolve: " + ", ".join(unread)


def test_every_scanned_python_file_parses():
    """A scanned ``.py`` file is analysable, so no call site hides behind a parse error.

    The scan skips what it cannot parse; this pins that the skip never fires on
    the modules and tests it is supposed to cover.
    """
    unparseable = []
    for path in FILES:
        if path.suffix != ".py":
            continue
        try:
            ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError as error:
            unparseable.append(f"{relative(path)}: {error}")

    assert not unparseable, "scanned modules must parse:\n" + "\n".join(unparseable)
