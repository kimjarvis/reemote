# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the pip module: the ``PipPackages`` fact and ``pip.packages``.

Covers ``reemote.modules.pip.pip.PipPackages`` -- the installed pip
packages as ``PipPackageInfo`` entries, PEP 503-normalized names included --
both over the real-transport path (a ``CannedShellHost`` returning canned
``pip freeze --all`` output, with the pyinfra fact's own ``PIP_REGEX`` row
shapes: pinned rows, ``-e`` editables and direct references skipped) and
through the ``SimulatedHost`` seam, plus the ``pip`` executable argument
threading and the ``gather_fact`` fan-out.

The ``pip.packages`` operation -- a pyinfra port reading ``PipPackages`` --
is exercised over its five command descriptors (``PipInstallCommand`` /
``PipUpgradeCommand`` / ``PipForceReinstallCommand`` /
``PipRemoveCommand`` / ``PipRequirementsCommand``),
their rendering (pyinfra's own command builders verbatim: ``pip install``,
``pip install ... --upgrade``, ``pip uninstall --yes``, ``... -r <file>``),
elevation and shell quoting, the PEP 440-aware idempotence (exact and
wildcard ``==`` pins, compound ranges, exclusions, compatible releases and
PEP 503-normalized comparison), malformed named-requirement rejection, the
``latest`` upgrade path, the stateless
``forcereinstall`` direction (Ansible's ``state=forcereinstall``: always
yielded, never fact-gated), the stateless
``requirements`` direction yielded before any package command, the
dropped ``virtualenv``/``virtualenv_kwargs`` absorbed by ``**kwargs``, the
``SimulatedHost`` seam dispatch (including the requirements file read from
the shared ``remote_files`` store), and end-to-end through
``run_prepare`` + ``run_apply`` (sudo elevation, per-step fresh-cache
no-ops, and a dry run).

The virtualenv half -- ``pip.virtualenv``/``pip.venv``, pyinfra's two
operations over one shared reconciliation -- is exercised over its two
descriptors (``PipVenvCreateCommand`` / ``PipVenvRemoveCommand``), the
private ``_VirtualenvPython`` probe (its guarded command, None-on-absence
reads, simulated seam), the stdlib and tool command shapes with every
option, the interpreter-aware idempotence beyond pyinfra (existence is
convergence when no ``python=`` was requested; a major.minor mismatch
recreates, a micro bump does not), the ``present=False`` removal, the
seam dispatch, and end-to-end create-then-noop, recreate and dry runs.

``asyncio_mode = "auto"`` lets the async tests run without decorators.
"""

import shlex

import pytest

from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    command_shell,
    format_log,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import Host
from reemote.modules import pip
from reemote.modules.pip.pip import (
    PipForceReinstallCommand,
    PipInstallCommand,
    PipPackageInfo,
    PipPackages,
    PipRemoveCommand,
    PipRequirementsCommand,
    PipUpgradeCommand,
    PipVenvCreateCommand,
    PipVenvRemoveCommand,
    _normalize_name,
    _parse_requirement,
    _requirement_name,
    _requirement_satisfied_by,
    _split_pin,
    _VirtualenvPython,
)
from reemote.modules.server.server import PythonVersion
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell``, recording the shell it was
    given so the command parity checks can assert on it."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.last_shell: str | None = None

    async def run_shell(self, shell: str) -> str:
        self.last_shell = shell
        return self._stdout


def _entry(name: str, version: str) -> PipPackageInfo:
    """One installed ``PipPackageInfo`` entry, spelled once per test."""
    return {"name": name, "version": version}


def _version(major: int, minor: int, micro: int) -> dict:
    """One ``PythonVersionInfo`` entry, spelled once per test."""
    return {"major": major, "minor": minor, "micro": micro}


# --- Fact: command parity -----------------------------------------------------


def test_pip_packages_command_is_pip_freeze_all():
    """The baseline fact command, ``--all`` kept so pip, setuptools and wheel
    stay visible to an operation managing those names."""
    assert PipPackages.command() == "pip freeze --all"
    assert PipPackages.command(pip="pip3") == "pip3 freeze --all"
    # A plain virtualenv path needs no quoting and rides verbatim.
    assert (
        PipPackages.command(pip="/opt/venv/bin/pip") == "/opt/venv/bin/pip freeze --all"
    )


def test_pip_packages_command_shell_quotes_the_executable():
    """A metacharacter in the pip executable is quoted, so it never reaches
    the remote command unescaped."""
    hostile = "pip;rm -rf /"
    assert PipPackages.command(pip=hostile) == f"{shlex.quote(hostile)} freeze --all"


# --- Fact: real-transport parsing (the baseline's PIP_REGEX shapes) -----------

# A realistic ``pip freeze --all`` block: pinned rows (``name==version``, the
# baseline's ``PIP_REGEX`` shape), the distro-shipped tools ``--all`` brings
# into view, and a mixed-case dotted name the normalization must fold.
FREEZE_OUTPUT = """\
blinker==1.7.0
pip==24.0
requests==2.31.0
setuptools==68.1.2
Zope.Interface==6.1
"""

# The same rows in reemote's entry shape: sorted by name, the mixed-case
# dotted name normalized to its PEP 503 form.
FREEZE_FACT = [
    _entry("blinker", "1.7.0"),
    _entry("pip", "24.0"),
    _entry("requests", "2.31.0"),
    _entry("setuptools", "68.1.2"),
    _entry("zope-interface", "6.1"),
]


async def test_pip_packages_parses_freeze_rows():
    """Over the real-transport path every ``name==version`` row becomes one
    sorted entry, and the gathered command is the fact's own."""
    host = CannedShellHost(FREEZE_OUTPUT)
    assert await PipPackages.process(host) == FREEZE_FACT
    assert host.last_shell == PipPackages.command()


async def test_pip_packages_skips_unparsable_rows():
    """Editables (``-e ...``), direct references (``name @ url``), names the
    baseline regex rejects (a ``;`` is not a name character) and blank lines
    contribute nothing -- the rows pyinfra's ``PIP_REGEX`` skips are skipped
    here too."""
    output = """\
-e git+https://github.com/example/thing.git#egg=thing
thing @ file:///dist/thing.whl
bad;name==1.0
PySide6==21.0-Omega

"""
    assert await PipPackages.process(CannedShellHost(output)) == []


async def test_pip_packages_keeps_post_local_and_punctuation_versions():
    """The narrowed version group keeps ``.post`` suffixes, local-build
    ``+...``-free dashes and dotted numeric dates whole; the name group keeps
    ``_``, ``+`` and digits (``lib2to3``, ``zope_events``)."""
    output = """\
foo==1.0.0.post1
bar==2024.03.01
baz==1.2.3-2
lib2to3==3.0
zope_events==5.0
typing_extensions==4.9.0
"""
    assert await PipPackages.process(CannedShellHost(output)) == [
        _entry("bar", "2024.03.01"),
        _entry("baz", "1.2.3-2"),
        _entry("foo", "1.0.0.post1"),
        _entry("lib2to3", "3.0"),
        _entry("typing-extensions", "4.9.0"),
        _entry("zope-events", "5.0"),
    ]


async def test_pip_packages_normalizes_and_dedups_names():
    """PEP 503 declares ``-``, ``_`` and ``.`` equivalent and the name
    case-insensitive, so the three spellings of one package collapse into
    the single normalized entry seen last."""
    output = """\
Zope.Interface==5.0
zope_interface==5.1
ZOPE-INTERFACE==6.1
"""
    assert await PipPackages.process(CannedShellHost(output)) == [
        _entry("zope-interface", "6.1")
    ]


# --- Fact: SimulatedHost seam -------------------------------------------------


async def test_pip_packages_reads_the_simulated_seam():
    """A SimulatedHost answers from its normalized ``pip_packages`` store,
    bypassing the shell; the default empty store reads as ``[]``, like the
    baseline's ``default = dict`` for a bare environment."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    assert await PipPackages.process(host) == [_entry("six", "1.16.0")]
    assert await PipPackages.process(SimulatedHost(name="h")) == []


async def test_pip_packages_seam_returns_copies():
    """Mutating a returned entry never touches the simulated state, so the
    seam hands back freshly built dicts in sorted order."""
    host = SimulatedHost(name="h", pip_packages={"a": "1", "b": "2"})
    entries = await PipPackages.process(host)
    entries[0]["version"] = "tampered"
    assert await PipPackages.process(host) == [_entry("a", "1"), _entry("b", "2")]


async def test_pip_packages_threads_the_pip_argument_over_the_real_path():
    """The operation's ``pip`` option reaches the fact's command, so the
    freeze always reports the environment the commands mutate."""
    host = CannedShellHost("")
    await PipPackages.process(host, pip="/venv/bin/pip3")
    assert host.last_shell == "/venv/bin/pip3 freeze --all"


async def test_gather_fact_pip_packages_fans_out():
    """Across a simulated fleet each host answers from its own seam store,
    keyed by host name."""
    host1 = SimulatedHost(name="web1", pip_packages={"six": "1.16.0"})
    host2 = SimulatedHost(name="web2")
    answers = await gather_fact([host1, host2], PipPackages)
    assert answers == {
        "web1": [_entry("six", "1.16.0")],
        "web2": [],
    }


# --- Operation: command descriptors --------------------------------------------


def test_pip_install_command_renders_pip_install():
    """pyinfra's install command builder verbatim: ``pip install`` plus the
    package tokens, ``==`` pins included."""
    cmd = PipInstallCommand(pip="pip", packages=("six==1.16.0", "requests"))
    assert cmd.shell() == "pip install six==1.16.0 requests"


def test_pip_install_command_inserts_extra_args_after_the_verb():
    """``extra_install_args`` rides between ``install`` and the names --
    pyinfra's token order -- appended unquoted (the dnf ``extra_args``
    convention: a raw shell fragment the caller keeps safe)."""
    cmd = PipInstallCommand(
        pip="pip3",
        packages=("six",),
        extra_args="--index-url https://example/simple",
    )
    assert cmd.shell() == "pip3 install --index-url https://example/simple six"


def test_pip_upgrade_command_renders_install_with_upgrade():
    """pyinfra builds the upgrade command as the install command plus
    ``--upgrade`` -- so the flag lands after any extra install arguments."""
    cmd = PipUpgradeCommand(pip="pip", packages=("six",))
    assert cmd.shell() == "pip install --upgrade six"
    extra = PipUpgradeCommand(pip="pip3", packages=("six",), extra_args="--user")
    assert extra.shell() == "pip3 install --user --upgrade six"


def test_pip_force_reinstall_command_renders_install_with_force_reinstall():
    """Ansible's ``state=forcereinstall`` shape: the install command plus
    ``--force-reinstall``, the flag after any extra install arguments (the
    ``PipUpgradeCommand`` token order)."""
    cmd = PipForceReinstallCommand(pip="pip", packages=("six==1.16.0",))
    assert cmd.shell() == "pip install --force-reinstall six==1.16.0"
    extra = PipForceReinstallCommand(pip="pip3", packages=("six",), extra_args="--user")
    assert extra.shell() == "pip3 install --user --force-reinstall six"
    hostile = "six;rm"
    assert (
        PipForceReinstallCommand(pip="pip", packages=(hostile,)).shell()
        == f"pip install --force-reinstall {shlex.quote(hostile)}"
    )


def test_pip_remove_command_renders_uninstall_yes():
    """The ``--yes`` flag answers pip's confirmation prompt, the baseline's
    uninstall builder."""
    cmd = PipRemoveCommand(pip="pip", packages=("six", "requests"))
    assert cmd.shell() == "pip uninstall --yes six requests"


def test_pip_requirements_command_renders_both_directions():
    """``-r <file>`` on the install side (with ``--upgrade`` when ``latest``),
    on the uninstall side otherwise -- pyinfra's requirements commands."""
    install = PipRequirementsCommand(pip="pip", path="/tmp/reqs.txt")
    assert install.shell() == "pip install -r /tmp/reqs.txt"
    latest = PipRequirementsCommand(
        pip="pip", path="/tmp/reqs.txt", latest=True, extra_args="--user"
    )
    assert latest.shell() == "pip install --user --upgrade -r /tmp/reqs.txt"
    remove = PipRequirementsCommand(pip="pip3", path="/tmp/reqs.txt", present=False)
    assert remove.shell() == "pip3 uninstall --yes -r /tmp/reqs.txt"


def test_pip_package_commands_are_elevated_by_sudo():
    """Installing into system site-packages needs root, so the request's
    ``sudo=True`` prefixes the rendered shell (the run-as user comes from
    the inventory ``privilege``, never the operation)."""
    cmd = PipInstallCommand(pip="pip", packages=("six",))
    assert command_shell(cmd) == "pip install six"
    assert command_shell(cmd, sudo=True) == "sudo pip install six"
    remove = PipRemoveCommand(pip="pip", packages=("six",))
    assert command_shell(remove, su=True) == f"su -c {shlex.quote(remove.shell())}"


def test_pip_package_commands_shell_quote_the_names():
    """Package names, the requirements path and the pip executable are
    shell-quoted, so a metacharacter can never reach the remote shell
    unescaped."""
    package = "six;touch /tmp/pwned"
    quoted = shlex.quote(package)
    assert quoted != package
    assert (
        PipInstallCommand(pip="pip", packages=(package,)).shell()
        == f"pip install {quoted}"
    )
    assert (
        PipRemoveCommand(pip="pip", packages=(package,)).shell()
        == f"pip uninstall --yes {quoted}"
    )
    path = "/tmp/re qs;rm"
    assert (
        PipRequirementsCommand(pip="pip", path=path).shell()
        == f"pip install -r {shlex.quote(path)}"
    )
    assert PipInstallCommand(pip="pip x", packages=()).shell() == "'pip x' install"


# --- Operation: idempotence -----------------------------------------------------


async def test_pip_packages_installs_missing_packages():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.packages(ctx, packages=("pyinfra", "six"))]
    assert ctx.changed
    assert ctx.reason == "2 package(s) to install"
    assert commands == [PipInstallCommand(pip="pip", packages=("pyinfra", "six"))]


async def test_pip_packages_no_change_when_present():
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.packages(ctx, packages=("six",))]
    assert not ctx.changed
    assert ctx.reason == "all packages present"  # recorded even when unchanged
    assert commands == []


async def test_pip_packages_accepts_a_bare_string():
    """pyinfra accepts ``packages="pyinfra"`` as shorthand for a one-item list."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.packages(ctx, packages="pyinfra")]
    assert commands == [PipInstallCommand(pip="pip", packages=("pyinfra",))]


async def test_pip_packages_none_is_a_noop():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.packages(ctx)]
    assert not ctx.changed
    assert ctx.reason == "no packages requested"
    assert commands == []


# --- Operation: version pins ----------------------------------------------------


async def test_pip_packages_version_pin_present_when_installed_version_matches():
    """A pinned ``<pkg>==<version>`` is present when the installed version
    satisfies the PEP 440 specifier."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.packages(ctx, packages=("six==1.16.0",))]
    assert not ctx.changed
    assert ctx.reason == "all packages present"
    assert commands == []


async def test_pip_packages_version_pin_installs_when_version_differs():
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.packages(ctx, packages=("six==1.17.0",))]
    assert ctx.changed
    assert commands == [PipInstallCommand(pip="pip", packages=("six==1.17.0",))]
    # The pin token rides through to the shell verbatim (pip's own spelling).
    assert commands[0].shell() == "pip install six==1.17.0"


def test_pip_split_pin_keeps_the_equals_remainder_whole():
    """The legacy splitter primitive keeps a pin's remainder whole."""
    assert _split_pin("foo==1=2") == ("foo", "1=2")
    assert _split_pin("foo") == ("foo", None)


@pytest.mark.parametrize(
    "spec",
    [
        "demo>=not-a-version",
        "demo<3.*",
        "demo~=1",
        "demo[extra>=1",
        "demo==1=2",
        "demo:garbage",
        "mailto:demo",
        "demo:garbage/path",
        "demo>=1/2",
        "ssh://example.com/demo.whl",
        "git+lp://example.com/demo",
        "hg+git://example.com/demo",
        "demo @ demo:garbage",
        "demo @ ssh://example.com/demo.whl",
    ],
)
def test_pip_parse_requirement_rejects_malformed_named_requirements(spec: str):
    """Malformed named requirements must not degrade to name-only presence."""
    with pytest.raises(ValueError, match="invalid PEP 508 requirement"):
        _parse_requirement(spec)


@pytest.mark.parametrize(
    "spec",
    [
        "git+https://github.com/example/thing.git#egg=thing",
        "git+ssh://git@example.com/thing.git",
        "hg+static-http://example.com/demo",
        "https://example.com/demo.whl",
        "file:///dist/demo.whl",
        "file:/tmp/demo.whl",
        "/tmp/demo.whl",
        "./demo",
        "dist/demo",
        "src/demo",
        "dist/demo-1.0-py3-none-any.whl",
        "dist/demo==1.0.tar.gz",
        "dist/demo[dev].whl",
        "dist/demo@home.whl",
        "dist/demo;1.whl",
        r"C:\tmp\demo.whl",
        "C:demo.whl",
        "-e git+https://example.com/demo.git",
        "demo @ file:///dist/demo.whl",
        "demo @ https://example.com/demo.whl",
        "demo @ git+https://github.com/example/demo.git",
    ],
)
def test_pip_parse_requirement_preserves_non_requirement_pip_inputs(spec: str):
    """URLs, paths, options and direct references keep the legacy fallback."""
    assert _parse_requirement(spec) is None


@pytest.mark.parametrize(
    "spec",
    [
        "demo>=not-a-version",
        "demo<3.*",
        "demo~=1",
        "demo==1=2",
        "demo:garbage",
        "mailto:demo",
        "demo:garbage/path",
        "demo>=1/2",
        "ssh://example.com/demo.whl",
        "git+lp://example.com/demo",
        "hg+git://example.com/demo",
        "demo @ demo:garbage",
        "demo @ ssh://example.com/demo.whl",
    ],
)
@pytest.mark.parametrize(
    "kwargs",
    [{}, {"present": False}, {"latest": True}],
    ids=["install", "remove", "latest"],
)
async def test_pip_packages_rejects_malformed_named_requirement(
    spec: str, kwargs: dict[str, bool]
):
    """An installed base package cannot make a malformed requirement converge."""
    host = SimulatedHost(name="h", pip_packages={"demo": "1.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    with pytest.raises(ValueError, match="invalid PEP 508 requirement"):
        [c async for c in pip.packages(ctx, packages=(spec,), **kwargs)]
    assert not ctx.changed


@pytest.mark.parametrize(
    "spec",
    [
        "dist/demo",
        "src/demo",
        "dist/demo-1.0-py3-none-any.whl",
        "dist/demo==1.0.tar.gz",
        "dist/demo[dev].whl",
        "dist/demo@home.whl",
        "dist/demo;1.whl",
        "C:demo.whl",
        "https://example.com/demo.whl",
        "git+https://github.com/example/demo.git",
        "hg+static-http://example.com/demo",
        "file:///dist/demo.whl",
        "demo @ file:///dist/demo.whl",
    ],
)
async def test_pip_packages_passes_non_requirement_inputs_to_pip(spec: str):
    """Pip resolves paths and URLs without matching an installed name fragment."""
    host = SimulatedHost(
        name="h",
        pip_packages={
            "dist": "1.0",
            "src": "1.0",
            "c": "1.0",
            "https": "1.0",
            "git+https": "1.0",
            "hg+static-http": "1.0",
            "file": "1.0",
            "demo": "1.0",
        },
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.packages(ctx, packages=(spec,))]
    assert ctx.changed
    assert ctx.reason == "1 package(s) to install"
    assert commands == [PipInstallCommand(pip="pip", packages=(spec,))]
    assert commands[0].shell() == f"pip install {shlex.quote(spec)}"


async def test_pip_packages_compares_at_pep503_normalized_names():
    """Requests and fact entries meet at the normalized name, so
    ``Zope_Interface==5.0`` is present as the freeze's ``Zope.Interface``
    (pyinfra lowercases only -- a ``_``/``.`` spelling would miss it)."""
    host = SimulatedHost(name="h", pip_packages={"zope-interface": "5.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.packages(ctx, packages=("Zope_Interface==5.0",))]
    assert not ctx.changed
    assert ctx.reason == "all packages present"
    assert commands == []


async def test_pip_packages_range_present_when_version_satisfies():
    """A compound PEP 508 range converges when the installed version is inside it."""
    host = SimulatedHost(name="h", pip_packages={"requests": "2.31.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.packages(ctx, packages=("requests>=2.28,<3",))]
    assert not ctx.changed
    assert ctx.reason == "all packages present"
    assert commands == []


@pytest.mark.parametrize(
    ("spec", "installed"),
    [
        ("requests>=2.32,<3", "2.31.0"),
        ("requests>=2.28,<2.31", "2.31.0"),
        ("requests~=2.30.0", "2.31.0"),
        ("django!=4.2", "4.2"),
        ("six>1.16.0", "1.16.0"),
        ("six<=1.15.9", "1.16.0"),
    ],
)
async def test_pip_packages_range_installs_when_version_does_not_satisfy(
    spec: str, installed: str
):
    """An out-of-range version is not satisfied by mere package presence."""
    name = _requirement_name(spec)
    host = SimulatedHost(name="h", pip_packages={_normalize_name(name): installed})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.packages(ctx, packages=(spec,))]
    assert ctx.changed
    assert ctx.reason == "1 package(s) to install"
    assert commands == [PipInstallCommand(pip="pip", packages=(spec,))]
    assert commands[0].shell() == f"pip install {shlex.quote(spec)}"


async def test_pip_packages_compound_constraints_all_apply():
    """Both the range and exclusion participate in the satisfaction decision."""
    host = SimulatedHost(name="h", pip_packages={"django": "4.2.1"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in pip.packages(ctx, packages=("django>=4.1,<5,!=4.2.*",))
    ]
    assert ctx.changed
    assert commands == [
        PipInstallCommand(pip="pip", packages=("django>=4.1,<5,!=4.2.*",))
    ]


async def test_pip_packages_range_respects_pep440_version_ordering():
    """PEP 440 compares release numbers, not strings (2.10 is newer than 2.9)."""
    host = SimulatedHost(name="h", pip_packages={"demo": "2.10.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.packages(ctx, packages=("demo>=2.9,<3",))]
    assert not ctx.changed
    assert commands == []


async def test_pip_packages_invalid_installed_version_does_not_satisfy_range():
    """A malformed version cannot silently satisfy a constrained requirement."""
    host = SimulatedHost(name="h", pip_packages={"demo": "not-a-version"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.packages(ctx, packages=("demo>=1",))]
    assert ctx.changed
    assert commands == [PipInstallCommand(pip="pip", packages=("demo>=1",))]


async def test_pip_packages_range_removal_is_version_aware():
    """Removal uses the same constraint matcher but emits the bare name."""
    host = SimulatedHost(name="h", pip_packages={"django": "4.2"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in pip.packages(ctx, packages=("django!=4.2",), present=False)
    ]
    assert not ctx.changed
    assert commands == []

    host.pip_packages["django"] = "4.1"
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in pip.packages(ctx, packages=("django!=4.2",), present=False)
    ]
    assert ctx.changed
    assert commands == [PipRemoveCommand(pip="pip", packages=("django",))]


async def test_pip_packages_latest_does_not_upgrade_a_range():
    """Any version constraint excludes a package from the ``latest`` set."""
    host = SimulatedHost(name="h", pip_packages={"django": "4.1", "requests": "2.31.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.packages(
            ctx, packages=("django>=4.1,<5", "requests"), latest=True
        )
    ]
    assert commands == [PipUpgradeCommand(pip="pip", packages=("requests",))]


# --- Operation: wildcard version pins (issue #81) ---------------------------------


async def test_pip_packages_glob_pin_matches_an_installed_version():
    """Issue #81: ``six==1.16.*`` is satisfied by an installed ``1.16.0`` -- the
    gate evaluates the PEP 440 prefix specifier, so the request converges
    instead of reinstalling every run."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in pip.packages(ctx, packages=("six==1.16.*",), sudo=True)
    ]
    assert not ctx.changed
    assert ctx.reason == "all packages present"
    assert commands == []


async def test_pip_packages_glob_pin_installs_when_no_version_matches():
    """The same request on an environment at another line -- or without the
    package -- is a change, and the token needs no translation: ``==1.16.*`` is
    PEP 440's own prefix spelling, so it rides through to the shell quoted and
    pip resolves it."""
    host = SimulatedHost(name="h", pip_packages={"six": "2.0.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.packages(ctx, packages=("six==1.16.*",))]
    assert ctx.changed
    assert ctx.reason == "1 package(s) to install"
    assert commands == [PipInstallCommand(pip="pip", packages=("six==1.16.*",))]
    assert commands[0].shell() == "pip install 'six==1.16.*'"

    absent = SimulatedHost(name="h")
    ctx2 = OpContext(host=absent, facts=FactCache(absent, phase="prepare"))
    commands2 = [c async for c in pip.packages(ctx2, packages=("six==1.16.*",))]
    assert ctx2.changed
    assert commands2 == [PipInstallCommand(pip="pip", packages=("six==1.16.*",))]


async def test_pip_packages_literal_pin_uses_pep440_equivalence():
    """PEP 440 treats ``1.16`` and ``1.16.0`` as the same release."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.packages(ctx, packages=("six==1.16",))]
    assert not ctx.changed
    assert commands == []


def test_pip_requirement_version_matching_helpers():
    """PEP 440 equality, prefix wildcards and compound specifiers."""
    assert _requirement_satisfied_by("six==1.16", "1.16.0")
    assert _requirement_satisfied_by("six==1.16.*", "1.16.0")
    assert _requirement_satisfied_by("six==1.16.*", "1.16")
    assert not _requirement_satisfied_by("six==1.16.*", "2.0.0")
    assert _requirement_satisfied_by("demo>=2.9,<3,!=2.10", "2.11")
    assert not _requirement_satisfied_by("demo>=2.9,<3,!=2.10", "2.10")
    assert not _requirement_satisfied_by("demo>=1", "invalid")
    assert _requirement_name("Zope_Interface[test]>=6") == "Zope_Interface"


async def test_pip_packages_glob_pin_compares_at_normalized_names():
    """The wildcard rides the normalized-name comparison unchanged, so
    ``Zope_Interface==6.*`` is present as the freeze's ``Zope.Interface`` at
    ``6.1``."""
    host = SimulatedHost(name="h", pip_packages={"zope-interface": "6.1"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in pip.packages(ctx, packages=("Zope_Interface==6.*",))
    ]
    assert not ctx.changed
    assert ctx.reason == "all packages present"
    assert commands == []


async def test_pip_packages_removal_matches_a_glob_pin():
    """The removal gate shares the pin comparison, so ``six==1.16.*`` removes an
    environment holding a matching 1.16.x -- fed to pip as the bare name, as a
    literal pin is -- and leaves one holding only another line alone."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.packages(ctx, packages=("six==1.16.*",), present=False)
    ]
    assert ctx.changed
    assert ctx.reason == "1 package(s) to remove"
    assert commands == [PipRemoveCommand(pip="pip", packages=("six",))]
    assert commands[0].shell() == "pip uninstall --yes six"

    other = SimulatedHost(name="h", pip_packages={"six": "2.0.0"})
    ctx2 = OpContext(host=other, facts=FactCache(other, phase="prepare"))
    commands2 = [
        c
        async for c in pip.packages(ctx2, packages=("six==1.16.*",), present=False)
    ]
    assert not ctx2.changed
    assert ctx2.reason == "no packages to remove"
    assert commands2 == []


async def test_pip_packages_latest_skips_a_glob_pinned_name():
    """A wildcard pin still declares a version, so the package is *pinned* and
    never joins the ``latest`` upgrade set -- even though the presence gate now
    matches its installed 1.16.x."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in pip.packages(ctx, packages=("six==1.16.*",), latest=True)
    ]
    assert not ctx.changed
    assert ctx.reason == "all packages present"
    assert commands == []


async def test_pip_packages_forcereinstall_stays_stateless_with_a_glob_pin():
    """Issue #79's stateless direction is untouched by the gate fix: a wildcard
    pin already satisfied still force-reinstalls, the token quoted intact."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.packages(
            ctx, packages=("six==1.16.*",), forcereinstall=True
        )
    ]
    assert ctx.changed
    assert commands == [
        PipForceReinstallCommand(pip="pip", packages=("six==1.16.*",))
    ]
    assert commands[0].shell() == "pip install --force-reinstall 'six==1.16.*'"


async def test_pip_install_seam_glob_pin_resolves_a_matching_version():
    """Issue #81's seam: a wildcard install records the already-recorded version
    when the pattern matches it (what real pip resolves the prefix to) and a
    concrete synthetic matching version otherwise."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    await send_command(host, PipInstallCommand(pip="pip", packages=("six==1.16.*",)))
    assert host.pip_packages == {"six": "1.16.0"}
    await send_command(host, PipInstallCommand(pip="pip", packages=("six==2.*",)))
    assert host.pip_packages == {"six": "2.0"}


async def test_pip_remove_seam_glob_pin_drops_a_matching_version():
    """A pinned removal token -- which only a requirements line or a direct
    caller brings here -- drops the entry only when the recorded version
    satisfies the pin, wildcard included (issue #81)."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    await send_command(host, PipRemoveCommand(pip="pip", packages=("six==1.17.*",)))
    assert host.pip_packages == {"six": "1.16.0"}
    await send_command(host, PipRemoveCommand(pip="pip", packages=("six==1.16.*",)))
    assert host.pip_packages == {}


async def test_pip_packages_glob_pin_end_to_end_converges():
    """Issue #81's acceptance, end to end: a wildcard pin on a host already at a
    matching 1.16.x is a no-op from the first pass, and on a host at another
    line the install lands once and the next prepare converges."""

    def glob_deploy(host):
        yield op(
            pip.packages,
            name="Install any six 1.16.x",
            packages=("six==1.16.*",),
            sudo=True,
        )

    satisfied = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    _runtimes, plans = await run_prepare([satisfied], glob_deploy)
    assert not plans["h"][0].changed
    assert plans["h"][0].reason == "all packages present"

    other = SimulatedHost(name="h", pip_packages={"six": "2.0.0"})
    runtimes2, plans2 = await run_prepare([other], glob_deploy)
    assert plans2["h"][0].changed
    report = await run_apply(runtimes2, plans=plans2)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (PipInstallCommand(pip="pip", packages=("six==1.16.*",)),)
    assert "$ sudo pip install 'six==1.16.*'" in format_log(report, show_commands=True)
    assert other.pip_packages == {"six": "1.16.0"}
    _runtimes, plans3 = await run_prepare([other], glob_deploy)
    assert not plans3["h"][0].changed
    assert plans3["h"][0].reason == "all packages present"


# --- Operation: latest ------------------------------------------------------------


async def test_pip_packages_latest_upgrades_installed_unpinned_packages():
    """``latest`` upgrades present, unpinned packages with
    ``pip install --upgrade``; missing ones still install (the install
    command comes first) -- the baseline's legacy dict-format behavior."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in pip.packages(ctx, packages=("six", "pyinfra"), latest=True)
    ]
    assert commands == [
        PipInstallCommand(pip="pip", packages=("pyinfra",)),
        PipUpgradeCommand(pip="pip", packages=("six",)),
    ]
    assert commands[1].shell() == "pip install --upgrade six"
    assert ctx.reason == "1 package(s) to install; 1 package(s) to upgrade"


async def test_pip_packages_latest_skips_version_pins():
    """A pinned ``<pkg>==<version>`` is never an upgrade candidate."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in pip.packages(ctx, packages=("six==1.16.0",), latest=True)
    ]
    assert not ctx.changed
    assert ctx.reason == "all packages present"
    assert commands == []


# --- Operation: forcereinstall (Ansible state=forcereinstall parity) -------------


async def test_pip_packages_forcereinstall_yields_even_when_installed():
    """The presence gate is bypassed: the exact pin being installed does not
    no-op the request -- pip re-runs, changed, exactly as the Ansible
    module."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.packages(
            ctx, packages=("six==1.16.0",), forcereinstall=True
        )
    ]
    assert ctx.changed
    assert ctx.reason == "1 package(s) to force-reinstall"
    assert commands == [
        PipForceReinstallCommand(pip="pip", packages=("six==1.16.0",))
    ]
    assert commands[0].shell() == "pip install --force-reinstall six==1.16.0"


async def test_pip_packages_forcereinstall_reads_no_facts():
    """The direction is stateless even beyond ``requirements``: no
    ``pip freeze`` read happens at all."""
    host = CannedShellHost("six==1.16.0\n")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in pip.packages(ctx, packages=("six",), forcereinstall=True)
    ]
    assert commands == [PipForceReinstallCommand(pip="pip", packages=("six",))]
    assert host.last_shell is None


async def test_pip_packages_forcereinstall_supersedes_latest():
    """A forced reinstall leaves nothing to upgrade: the one force command
    covers installed and missing names alike."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.packages(
            ctx, packages=("six", "pyinfra"), latest=True, forcereinstall=True
        )
    ]
    assert commands == [
        PipForceReinstallCommand(pip="pip", packages=("six", "pyinfra"))
    ]
    assert ctx.reason == "2 package(s) to force-reinstall"


async def test_pip_packages_forcereinstall_ignored_on_removal():
    """Ansible's ``state`` is one value: ``present=False`` still removes and
    never force-reinstalls."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.packages(
            ctx, packages=("six",), present=False, forcereinstall=True
        )
    ]
    assert commands == [PipRemoveCommand(pip="pip", packages=("six",))]
    assert ctx.reason == "1 package(s) to remove"


async def test_pip_packages_forcereinstall_does_not_touch_requirements():
    """The ``requirements`` command keeps its baseline shape: the file
    direction renders no ``--force-reinstall``."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.packages(
            ctx, requirements="/tmp/reqs.txt", forcereinstall=True
        )
    ]
    assert commands == [
        PipRequirementsCommand(pip="pip", path="/tmp/reqs.txt", present=True)
    ]
    assert commands[0].shell() == "pip install -r /tmp/reqs.txt"


# --- Operation: removal -------------------------------------------------------------


async def test_pip_packages_removes_installed_packages_as_bare_names():
    """The removal feeds pip *bare names* -- ``pip uninstall`` rejects
    ``==`` requirement tokens -- while the pinned request stays
    version-aware for the presence test."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.packages(
            ctx, packages=("six==1.16.0", "pyinfra"), present=False
        )
    ]
    assert ctx.changed
    assert ctx.reason == "1 package(s) to remove"
    assert commands == [PipRemoveCommand(pip="pip", packages=("six",))]
    assert commands[0].shell() == "pip uninstall --yes six"


async def test_pip_packages_remove_is_version_aware():
    """A pin naming a version that is not the installed one leaves the
    package alone -- pyinfra's ``match_any`` noop on the wrong version."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in pip.packages(ctx, packages=("six==2.0.0",), present=False)
    ]
    assert not ctx.changed
    assert ctx.reason == "no packages to remove"
    assert commands == []


async def test_pip_packages_remove_noop_when_absent():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in pip.packages(ctx, packages=("six",), present=False)
    ]
    assert not ctx.changed
    assert ctx.reason == "no packages to remove"
    assert commands == []


# --- Operation: requirements (stateless) -----------------------------------------


async def test_pip_packages_requirements_always_yields():
    """The baseline's requirements direction is stateless: the command is
    yielded on every run, whatever the environment holds."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in pip.packages(ctx, requirements="/tmp/reqs.txt")
    ]
    assert ctx.changed
    assert ctx.reason == "requirements file /tmp/reqs.txt to install"
    assert commands == [
        PipRequirementsCommand(pip="pip", path="/tmp/reqs.txt", present=True)
    ]
    assert commands[0].shell() == "pip install -r /tmp/reqs.txt"


async def test_pip_packages_requirements_latest_adds_upgrade():
    """``latest`` makes the requirements install pyinfra's
    ``upgrade_command ... -r`` form."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.packages(
            ctx, requirements="/tmp/reqs.txt", latest=True
        )
    ]
    assert commands[0].shell() == "pip install --upgrade -r /tmp/reqs.txt"


async def test_pip_packages_requirements_removal_direction():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.packages(
            ctx, requirements="/tmp/reqs.txt", present=False
        )
    ]
    assert ctx.changed
    assert ctx.reason == "requirements file /tmp/reqs.txt to remove"
    assert commands[0].shell() == "pip uninstall --yes -r /tmp/reqs.txt"


async def test_pip_packages_requirements_yielded_before_package_commands():
    """pyinfra emits the requirements command first, then the package
    diff; both directions share one reason line."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.packages(
            ctx, packages=("six",), requirements="/tmp/reqs.txt"
        )
    ]
    assert commands == [
        PipRequirementsCommand(pip="pip", path="/tmp/reqs.txt", present=True),
        PipInstallCommand(pip="pip", packages=("six",)),
    ]
    assert ctx.reason == (
        "requirements file /tmp/reqs.txt to install; 1 package(s) to install"
    )


# --- Operation: options threading and kwargs ---------------------------------------


async def test_pip_packages_threads_pip_and_extra_args_into_every_command():
    """``pip`` selects the executable for every command; the extra install
    arguments reach the install, upgrade and requirements commands."""
    host = CannedShellHost("six==1.16.0\n")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.packages(
            ctx,
            packages=("six", "pyinfra"),
            requirements="/tmp/reqs.txt",
            latest=True,
            pip="/venv/bin/pip",
            extra_install_args="--index-url https://example/simple",
        )
    ]
    assert commands[0].shell() == (
        "/venv/bin/pip install --index-url https://example/simple --upgrade "
        "-r /tmp/reqs.txt"
    )
    assert commands[1].shell() == (
        "/venv/bin/pip install --index-url https://example/simple pyinfra"
    )
    assert commands[2].shell() == (
        "/venv/bin/pip install --index-url https://example/simple --upgrade six"
    )
    # The fact read rode the same executable.
    assert host.last_shell == "/venv/bin/pip freeze --all"


async def test_pip_packages_absorbs_the_dropped_virtualenv_options():
    """pyinfra's ``virtualenv``/``virtualenv_kwargs`` are deliberately
    dropped -- a dict would break the hashable-request rule at ``op()``, and
    venv creation belongs to the sibling ``pip.virtualenv``/``pip.venv``
    operations; a venv is targeted here via ``pip=<venv>/bin/pip`` instead.
    Both keywords are absorbed by ``**kwargs`` with no effect, like the rest
    of the baseline globals."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.packages(
            ctx,
            packages=("six",),
            future_flag=True,
            clean=False,
        )
    ]
    assert commands == [PipInstallCommand(pip="pip", packages=("six",))]


# --- Operation: SimulatedHost seam dispatch ----------------------------------------


async def test_pip_install_seam_records_versions():
    """``send_command`` maps ``PipInstallCommand`` onto ``pip_packages``: a
    pin records exactly that version -- OVERWRITING an older one, pip's
    re-pin behavior -- and an unpinned new name gets the ``""``
    placeholder while an installed name keeps its version."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    await send_command(
        host, PipInstallCommand(pip="pip", packages=("six==2.0.0", "pyinfra"))
    )
    assert host.pip_packages == {"six": "2.0.0", "pyinfra": ""}
    await send_command(host, PipInstallCommand(pip="pip", packages=("pyinfra",)))
    assert host.pip_packages == {"six": "2.0.0", "pyinfra": ""}


async def test_pip_install_seam_normalizes_the_name():
    """The store is keyed at the PEP 503 form, as the fact keys its answer,
    so a dotted request lands on the normalized entry."""
    host = SimulatedHost(name="h")
    await send_command(
        host, PipInstallCommand(pip="pip", packages=("Zope.Interface==6.1",))
    )
    assert host.pip_packages == {"zope-interface": "6.1"}


async def test_pip_upgrade_seam_leaves_versions():
    """The ``latest``-upgrade path has no index metadata to resolve newer
    versions against, so the simulated upgrade leaves versions untouched."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    await send_command(host, PipUpgradeCommand(pip="pip", packages=("six",)))
    assert host.pip_packages == {"six": "1.16.0"}


async def test_pip_force_reinstall_seam_records_versions():
    """``send_command`` maps ``PipForceReinstallCommand`` onto the install
    mutation: a pin records exactly that version (overwriting an older
    one), an unpinned new name the ``""`` placeholder."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.15.0"})
    await send_command(
        host,
        PipForceReinstallCommand(pip="pip", packages=("six==1.16.0", "pyinfra")),
    )
    assert host.pip_packages == {"six": "1.16.0", "pyinfra": ""}


async def test_pip_remove_seam_drops_the_name():
    """Removal pops the normalized entry so ``PipPackages`` no longer
    reports it; an absent name is tolerated."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    await send_command(host, PipRemoveCommand(pip="pip", packages=("SIX",)))
    assert host.pip_packages == {}
    await send_command(host, PipRemoveCommand(pip="pip", packages=("absent",)))


async def test_pip_requirements_seam_applies_the_file():
    """The requirements descriptor reads the file's text from the shared
    ``remote_files`` store -- pins record versions, bare names the
    placeholder, comments and blank lines skip -- and an unseeded path
    applies nothing."""
    host = SimulatedHost(name="h")
    host.remote_files["/tmp/reqs.txt"] = (
        b"six==1.16.0  # pinned\npyinfra\n\n# a comment\n"
    )
    await send_command(
        host, PipRequirementsCommand(pip="pip", path="/tmp/reqs.txt")
    )
    assert host.pip_packages == {"six": "1.16.0", "pyinfra": ""}
    host.remote_files["/tmp/gone.txt"] = b""  # absent-style empty
    await send_command(
        host, PipRequirementsCommand(pip="pip", path="/tmp/missing.txt")
    )
    assert host.pip_packages == {"six": "1.16.0", "pyinfra": ""}


async def test_pip_requirements_seam_removal_direction():
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    host.remote_files["/tmp/reqs.txt"] = b"six==1.16.0\n"
    await send_command(
        host, PipRequirementsCommand(pip="pip", path="/tmp/reqs.txt", present=False)
    )
    assert host.pip_packages == {}


# --- Operation: end to end -----------------------------------------------------------


async def test_pip_packages_end_to_end_install_then_noop():
    """Through run_prepare/run_apply: the pinned install executes under sudo
    and renders in the log; a second prepare sees the version installed and
    plans no change (the fresh per-step fact cache observes the mutation)."""

    def install_deploy(host):
        yield op(
            pip.packages,
            name="Install six",
            packages=("six==1.16.0",),
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], install_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        PipInstallCommand(pip="pip", packages=("six==1.16.0",)),
    )
    assert "$ sudo pip install six==1.16.0" in format_log(report, show_commands=True)
    assert host.pip_packages == {"six": "1.16.0"}
    _runtimes, plans2 = await run_prepare([host], install_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"


async def test_pip_packages_end_to_end_install_then_remove_cycle():
    """One deploy installs then removes: the apply log shows both shells,
    and the second request -- a fresh step with its own fact cache -- sees
    the install's mutation and finds the package to remove."""

    def cycle_deploy(host):
        yield op(pip.packages, name="Install six", packages=("six==1.16.0",))
        yield op(
            pip.packages,
            name="Remove six",
            packages=("six==1.16.0",),
            present=False,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], cycle_deploy)
    # Prepare reads pre-deployment state only: the install is planned as a
    # change, but the removal sees the still-empty environment and plans
    # nothing -- pyinfra's sequential- facts would have seen the install.
    assert plans["h"][0].changed
    assert not plans["h"][1].changed
    assert plans["h"][1].reason == "no packages to remove"
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ pip install six==1.16.0" in log
    # The removal re-materializes against the mutated state and does run.
    assert "$ pip uninstall --yes six" in log
    assert host.pip_packages == {}


async def test_pip_packages_forcereinstall_end_to_end_always_changes():
    """Through run_prepare/run_apply: the force command runs and renders,
    and a rerun against the still-exact pin plans a change again -- the
    stateless direction never converges, by design (Ansible parity)."""

    def force_deploy(host):
        yield op(
            pip.packages,
            name="Force-reinstall six",
            packages=("six==1.16.0",),
            forcereinstall=True,
        )

    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    runtimes, plans = await run_prepare([host], force_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    assert "$ pip install --force-reinstall six==1.16.0" in format_log(report, show_commands=True)
    assert host.pip_packages == {"six": "1.16.0"}
    _runtimes, plans2 = await run_prepare([host], force_deploy)
    assert plans2["h"][0].changed
    assert plans2["h"][0].reason == "1 package(s) to force-reinstall"


async def test_pip_packages_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the install is planned as a change
    but there is no apply report, so nothing runs on the host."""

    def install_deploy(host):
        yield op(pip.packages, name="Install six", packages=("six",), sudo=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        install_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.commands == (PipInstallCommand(pip="pip", packages=("six",)),)
    # Nothing ran: the dry run sent no command.
    assert host.pip_packages == {}


# --- Fact: _VirtualenvPython probe ----------------------------------------------


def test_virtualenv_python_probe_command_is_guarded():
    """One brace group whose failure ``|| true`` swallows: the probe always
    exits 0 and answers only when a runnable ``bin/python`` is there."""
    probe = _VirtualenvPython.command("/tmp/venv")
    interpreter = "/tmp/venv/bin/python"
    assert probe == (
        f"{{ test -x {interpreter} && {interpreter} "
        f"-c {shlex.quote(PythonVersion.VERSION_SNIPPET)} ; }} || true"
    )


def test_virtualenv_python_probe_quotes_the_path():
    probe = _VirtualenvPython.command("/tmp/my venv;rm")
    assert "'/tmp/my venv;rm'/bin/python" in probe


async def test_virtualenv_python_reads_the_printed_triple():
    host = CannedShellHost("3.12.1\n")
    assert await _VirtualenvPython.process(host, "/tmp/venv") == {
        "major": 3,
        "minor": 12,
        "micro": 1,
    }
    assert host.last_shell == _VirtualenvPython.command("/tmp/venv")


async def test_virtualenv_python_is_none_on_no_answer():
    """Empty output (the guard swallowed a failed ``test -x``) and garbage
    both read as no working virtualenv -- never an exception, which is what
    separates this probe from the strict ``server.PythonVersion``."""
    assert await _VirtualenvPython.process(CannedShellHost(""), "/tmp/venv") is None
    assert (
        await _VirtualenvPython.process(CannedShellHost("not a version\n"), "/tmp/v")
        is None
    )


async def test_virtualenv_python_reads_the_simulated_seam():
    entry = {"major": 3, "minor": 12, "micro": 1}
    host = SimulatedHost(name="h", virtualenv_python_versions={"/tmp/venv": entry})
    assert await _VirtualenvPython.process(host, "/tmp/venv") == entry
    # An unlisted path is simply no virtualenv there; the returned entry is
    # a copy, so mutating it never touches simulated state.
    assert await _VirtualenvPython.process(host, "/tmp/other") is None
    answer = await _VirtualenvPython.process(host, "/tmp/venv")
    answer["micro"] = 99
    assert host.virtualenv_python_versions["/tmp/venv"] == entry


# --- Operation: virtualenv command descriptors ------------------------------------


def test_pip_venv_create_command_renders_the_stdlib_branch():
    """pyinfra's venv builder: ``<python or "python"> -m venv`` plus
    ``--system-site-packages``/``--copies``, the path last."""
    assert PipVenvCreateCommand(path="/tmp/v").shell() == "python -m venv /tmp/v"
    assert (
        PipVenvCreateCommand(path="/tmp/v", python="python3.12").shell()
        == "python3.12 -m venv /tmp/v"
    )
    assert (
        PipVenvCreateCommand(path="/tmp/v", site_packages=True).shell()
        == "python -m venv --system-site-packages /tmp/v"
    )
    assert (
        PipVenvCreateCommand(path="/tmp/v", always_copy=True).shell()
        == "python -m venv --copies /tmp/v"
    )


def test_pip_venv_create_command_renders_the_tool_branch():
    """pyinfra's virtualenv builder: bare ``virtualenv``, the interpreter as
    ``-p`` only when one was given, ``always_copy`` as ``--always-copy``."""
    assert (
        PipVenvCreateCommand(path="/tmp/v", venv=False).shell() == "virtualenv /tmp/v"
    )
    assert (
        PipVenvCreateCommand(path="/tmp/v", python="python3.9", venv=False).shell()
        == "virtualenv -p python3.9 /tmp/v"
    )
    assert (
        PipVenvCreateCommand(
            path="/tmp/v",
            python="python3.9",
            venv=False,
            site_packages=True,
            always_copy=True,
        ).shell()
        == "virtualenv -p python3.9 --system-site-packages --always-copy /tmp/v"
    )


def test_pip_venv_create_command_shell_quotes_path_and_interpreter():
    cmd = PipVenvCreateCommand(path="/tmp/v;rm", python="py;rm", venv=False)
    assert cmd.shell() == f"virtualenv -p {shlex.quote('py;rm')} {shlex.quote('/tmp/v;rm')}"
    stdlib = PipVenvCreateCommand(path="/tmp/v rm")
    assert stdlib.shell() == f"python -m venv {shlex.quote('/tmp/v rm')}"


def test_pip_venv_remove_command_renders_rm_rf():
    """The whole-tree removal pyinfra performs through
    ``files.directory(present=False)``, pip-local here."""
    cmd = PipVenvRemoveCommand(path="/tmp/v")
    assert cmd.shell() == "rm -rf /tmp/v"
    hostile = PipVenvRemoveCommand(path="/tmp/v;rm")
    assert hostile.shell() == f"rm -rf {shlex.quote('/tmp/v;rm')}"


def test_pip_venv_commands_elevate_like_every_shell():
    create = PipVenvCreateCommand(path="/tmp/v", python="python3.12")
    assert command_shell(create, sudo=True) == f"sudo {create.shell()}"
    remove = PipVenvRemoveCommand(path="/tmp/v")
    assert command_shell(remove, su=True) == f"su -c {shlex.quote(remove.shell())}"


# --- Operation: venv idempotence -----------------------------------------------------


async def test_pip_venv_creates_a_missing_virtualenv():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.venv(ctx, "/tmp/v")]
    assert ctx.changed
    assert ctx.reason == "virtualenv /tmp/v missing, will create"
    assert commands == [PipVenvCreateCommand(path="/tmp/v")]


async def test_pip_venv_existing_is_noop_without_requested_python():
    """With no ``python=`` to reconcile against, a runnable ``bin/python``
    is convergence itself -- the tool's implicit default is not a state
    reemote can compare."""
    host = SimulatedHost(
        name="h", virtualenv_python_versions={"/tmp/v": _version(3, 12, 1)}
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.venv(ctx, "/tmp/v")]
    assert not ctx.changed
    assert ctx.reason == "virtualenv /tmp/v already exists"
    assert commands == []


async def test_pip_venv_requested_python_match_is_noop_even_on_micro():
    """Only major.minor is compared, so a micro/patch bump of the base
    interpreter never recreates the tree."""
    host = SimulatedHost(
        name="h",
        virtualenv_python_versions={"/tmp/v": _version(3, 12, 0)},
        python_versions={"python3.12": _version(3, 12, 1)},
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.venv(ctx, "/tmp/v", python="python3.12")]
    assert not ctx.changed
    assert ctx.reason == "virtualenv /tmp/v already exists on python python3.12"
    assert commands == []


async def test_pip_venv_interpreter_mismatch_recreates():
    """Beyond pyinfra's existence-only check (upstream bug #2028): a venv
    on 3.11 requested as 3.12 yields remove-then-create, losing whatever
    packages live inside -- the chosen always-recreate policy."""
    host = SimulatedHost(
        name="h",
        virtualenv_python_versions={"/tmp/v": _version(3, 11, 2)},
        python_versions={"python3.12": _version(3, 12, 1)},
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.venv(ctx, "/tmp/v", python="python3.12")]
    assert ctx.changed
    assert ctx.reason == (
        "virtualenv /tmp/v runs python 3.11, requested python 3.12, will recreate"
    )
    assert commands == [
        PipVenvRemoveCommand(path="/tmp/v"),
        PipVenvCreateCommand(path="/tmp/v", python="python3.12"),
    ]


async def test_pip_venv_missing_venv_never_reads_the_requested_python():
    """Creation does not resolve ``python=`` through ``server.PythonVersion``
    -- the tree is built and converged on the next read, and an absent
    base interpreter must not raise at this point."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.venv(ctx, "/tmp/v", python="python3.12")]
    assert commands == [PipVenvCreateCommand(path="/tmp/v", python="python3.12")]
    assert commands[0].shell() == "python3.12 -m venv /tmp/v"


async def test_pip_virtualenv_interpreter_mismatch_recreates_in_tool_shape():
    host = SimulatedHost(
        name="h",
        virtualenv_python_versions={"/tmp/v": _version(3, 10, 12)},
        python_versions={"python3.12": _version(3, 12, 1)},
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.virtualenv(ctx, "/tmp/v", python="python3.12")]
    assert ctx.changed
    assert commands == [
        PipVenvRemoveCommand(path="/tmp/v"),
        PipVenvCreateCommand(path="/tmp/v", python="python3.12", venv=False),
    ]
    assert commands[1].shell() == "virtualenv -p python3.12 /tmp/v"


async def test_pip_virtualenv_threads_the_tool_options():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.virtualenv(
            ctx,
            "/tmp/v",
            python="python3.9",
            site_packages=True,
            always_copy=True,
        )
    ]
    assert commands == [
        PipVenvCreateCommand(
            path="/tmp/v",
            python="python3.9",
            venv=False,
            site_packages=True,
            always_copy=True,
        )
    ]


# --- Operation: venv removal ------------------------------------------------------------


async def test_pip_venv_removal_yields_rm_rf():
    host = SimulatedHost(
        name="h", virtualenv_python_versions={"/tmp/v": _version(3, 12, 1)}
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.venv(ctx, "/tmp/v", present=False)]
    assert ctx.changed
    assert ctx.reason == "virtualenv /tmp/v present, will remove"
    assert commands == [PipVenvRemoveCommand(path="/tmp/v")]


async def test_pip_venv_absent_removal_is_noop():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in pip.virtualenv(
            ctx, "/tmp/v", python="python3.12", present=False
        )
    ]
    assert not ctx.changed
    assert ctx.reason == "virtualenv /tmp/v does not exist"
    assert commands == []


async def test_pip_venv_absorbs_unknown_kwargs():
    """``**kwargs`` swallows the baseline globals (``op()`` already strips
    ``name``/``sudo``/``su``); the request stays a plain create."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.venv(ctx, "/tmp/v", ignore_me=True)]
    assert commands == [PipVenvCreateCommand(path="/tmp/v")]


# --- Operation: virtualenv SimulatedHost seam dispatch --------------------------


async def test_pip_venv_create_seam_records_the_base_version():
    """A created virtualenv reports its base interpreter's version, copied
    out of the strict ``python_versions`` store into the tolerant
    ``virtualenv_python_versions`` one -- so the next read converges."""
    host = SimulatedHost(name="h", python_versions={"python3.12": _version(3, 12, 1)})
    await send_command(
        host, PipVenvCreateCommand(path="/tmp/v", python="python3.12")
    )
    assert host.virtualenv_python_versions == {"/tmp/v": _version(3, 12, 1)}


async def test_pip_venv_create_seam_stands_in_an_unseeded_base():
    """An unseeded base interpreter gets the ``3.12.1`` placeholder (the
    empty-version placeholder precedent); creating over an existing path
    replaces its entry, and the shared single-environment ``pip_packages``
    store is left untouched."""
    host = SimulatedHost(name="h", pip_packages={"six": "1.16.0"})
    host.virtualenv_python_versions["/tmp/v"] = _version(3, 11, 2)
    await send_command(host, PipVenvCreateCommand(path="/tmp/v"))
    assert host.virtualenv_python_versions == {"/tmp/v": _version(3, 12, 1)}
    assert host.pip_packages == {"six": "1.16.0"}


async def test_pip_venv_remove_seam_drops_the_tree():
    host = SimulatedHost(
        name="h", virtualenv_python_versions={"/tmp/v": _version(3, 12, 1)}
    )
    await send_command(host, PipVenvRemoveCommand(path="/tmp/v"))
    assert host.virtualenv_python_versions == {}
    # An absent path is tolerated, as ``rm -rf`` exits 0 either way.
    await send_command(host, PipVenvRemoveCommand(path="/tmp/gone"))


# --- Operation: virtualenv end to end --------------------------------------------


async def test_pip_venv_end_to_end_create_then_noop():
    """Through run_prepare/run_apply: the create runs under sudo and
    renders in the log; a second prepare sees the created tree (the fresh
    per-step fact cache observes the mutation) and plans no change."""

    def create_deploy(host):
        yield op(
            pip.venv,
            name="Create venv",
            path="/tmp/venv",
            python="python3.12",
            sudo=True,
        )

    host = SimulatedHost(name="h", python_versions={"python3.12": _version(3, 12, 1)})
    runtimes, plans = await run_prepare([host], create_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        PipVenvCreateCommand(path="/tmp/venv", python="python3.12"),
    )
    assert "$ sudo python3.12 -m venv /tmp/venv" in format_log(report, show_commands=True)
    assert host.virtualenv_python_versions == {"/tmp/venv": _version(3, 12, 1)}
    _runtimes, plans2 = await run_prepare([host], create_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "virtualenv /tmp/venv already exists on python python3.12"


async def test_pip_venv_end_to_end_mismatch_recreate_cycle():
    """One deploy creates a fresh tree and then re-requests it on another
    interpreter: apply re-materializes the second request against the
    first's mutation, so it logs the remove-plus-create pair and the tree
    ends up on the requested version."""

    def cycle_deploy(host):
        yield op(pip.venv, name="Fresh venv", path="/tmp/venv")
        yield op(
            pip.venv, name="Rebase on 3.12", path="/tmp/venv", python="python3.12"
        )

    host = SimulatedHost(
        name="h",
        python_versions={"python": _version(3, 11, 2), "python3.12": _version(3, 12, 1)},
    )
    runtimes, plans = await run_prepare([host], cycle_deploy)
    # Prepare reads pre-deployment state only: the create is planned, the
    # rebase sees no tree yet and plans the same create.
    assert plans["h"][0].changed
    assert plans["h"][1].commands == (
        PipVenvCreateCommand(path="/tmp/venv", python="python3.12"),
    )
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ python -m venv /tmp/venv" in log
    # The rebase re-materializes against the tree step 1 created -- on the
    # 3.11 base its own interpreter reports -- finds the 3.12 request a
    # mismatch and recreates in both shells.
    assert "$ rm -rf /tmp/venv" in log
    assert "$ python3.12 -m venv /tmp/venv" in log
    assert host.virtualenv_python_versions == {"/tmp/venv": _version(3, 12, 1)}


async def test_pip_venv_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the create is planned as a change
    but nothing runs, so the seam store stays empty."""

    def create_deploy(host):
        yield op(pip.virtualenv, name="Create venv", path="/tmp/venv", sudo=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        create_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.commands == (PipVenvCreateCommand(path="/tmp/venv", venv=False),)
    assert host.virtualenv_python_versions == {}
