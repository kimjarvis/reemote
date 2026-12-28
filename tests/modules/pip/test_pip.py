# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the pip module: seams, probes and end-to-end run cycles.

The fixture corpus under ``tests/fixtures/modules/pip`` covers the
``PipPackages`` fact (freeze parsing, normalization, quoting and argv
threading), the ``pip.packages`` operation (command rendering, PEP 440-aware
idempotence, ``latest``/``forcereinstall``/``requirements`` directions,
elevation, shell quoting, malformed-requirement exceptions and non-requirement
pass-through), the ``pip.venv``/``pip.virtualenv`` operations and the
``pip.PythonVersion`` fact (an alias of ``server.PythonVersion``).

These pytests keep what the fixture harness cannot express: the
``SimulatedHost`` seams and their copy semantics, the requirements file
store, the ``send_command`` mutators, the private ``_VirtualenvPython`` probe
(no public fact leaf), pure private requirement helpers, unknown ``**kwargs``
absorption, and ``run_prepare``/``run_apply``/dry-run convergence.

``asyncio_mode = "auto"`` lets the async tests run without decorators.
"""

import shlex

import pytest

from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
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


# --- Operation: pure helpers --------------------------------------------------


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


@pytest.mark.parametrize(
    "kwargs",
    [{}, {"present": False}, {"latest": True}],
    ids=["install", "remove", "latest"],
)
async def test_pip_packages_malformed_requirement_leaves_context_unchanged(
    kwargs: dict[str, bool],
):
    """An installed base package cannot make a malformed requirement converge;
    the harness cannot inspect the context after the exception, so the
    ``not ctx.changed`` invariant stays here for each direction."""
    host = SimulatedHost(name="h", pip_packages={"demo": "1.0"})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    with pytest.raises(ValueError, match="invalid PEP 508 requirement"):
        [
            c
            async for c in pip.packages(
                ctx, packages=("demo>=not-a-version",), **kwargs
            )
        ]
    assert not ctx.changed


# --- Operation: unknown kwargs -------------------------------------------------


async def test_pip_packages_absorbs_unknown_kwargs():
    """Unknown keywords are absorbed by ``**kwargs`` with no effect on the
    request -- pyinfra's dropped ``virtualenv``/``virtualenv_kwargs`` live in
    this default, and a venv is targeted via ``pip=<venv>/bin/pip``."""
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


async def test_pip_venv_absorbs_unknown_kwargs():
    """``**kwargs`` swallows the baseline globals (``op()`` already strips
    ``name``/``sudo``/``su``); the request stays a plain create."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in pip.venv(ctx, "/tmp/v", ignore_me=True)]
    assert commands == [PipVenvCreateCommand(path="/tmp/v")]


# --- Operation: SimulatedHost seam dispatch -----------------------------------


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


# --- Operation: end to end -----------------------------------------------------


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


# --- Fact: _VirtualenvPython probe ---------------------------------------------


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


# --- Operation: virtualenv SimulatedHost seam dispatch -------------------------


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


# --- Operation: virtualenv end to end ------------------------------------------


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
