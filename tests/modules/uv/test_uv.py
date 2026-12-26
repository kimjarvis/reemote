# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remaining non-fixture tests for the ``uv`` module.

Fact and operation contracts (command strings, parse shapes, idempotence,
pins and globs, reasons, elevation, validation errors and lazy fact reads)
live in the YAML fixtures under ``tests/fixtures/modules/uv/`` and run through
``tests/fixtures/modules/test_facts.py`` and ``test_operations.py``.

What stays here is what the fixture harness does not model: ``SimulatedHost``
seam reads, copy semantics and ``send_command`` seam mutators, ``gather_fact``
fan-out, public exports, private probe and login-shell helper contracts,
descriptor field absence, unknown ``**kwargs`` absorption, and multi-step
``run`` / ``run_prepare`` + ``run_apply`` / dry-run convergence.

``asyncio_mode = "auto"`` lets the async tests run without decorators."""


from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    format_log,
    format_plan,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.modules import uv
from reemote.modules.uv.uv import (
    _CONFIGURABLE_SHELLS,
    AvailablePythonInfo,
    AvailablePythons,
    Info,
    InstallInfo,
    PackageInfo,
    Packages,
    PythonInfo,
    Pythons,
    ToolInfo,
    Tools,
    UvPipInstallCommand,
    UvPipRemoveCommand,
    UvPipRequirementsCommand,
    UvPipUpgradeCommand,
    UvPythonInstallCommand,
    UvPythonRemoveCommand,
    UvToolInstallCommand,
    UvToolRemoveCommand,
    UvToolUpdateShellCommand,
    UvToolUpgradeAllCommand,
    UvToolUpgradeCommand,
    UvVenvCreateCommand,
    UvVenvRemoveCommand,
    _is_version_glob,
    _pin_satisfied_by,
    _shell_is_configurable,
    _ToolDirConfigured,
    _VenvExists,
)
from tests.simulated_host import SimulatedHost


def _entry(name: str, version: str) -> PackageInfo:
    """One ``PackageInfo`` entry, spelled as the fact returns it."""
    return {"name": name, "version": version}


def _tool(name: str, version: str | None, entrypoints: list[str]) -> ToolInfo:
    """One ``ToolInfo`` entry, spelled as the fact returns it."""
    return {"name": name, "version": version, "entrypoints": entrypoints}


def _python(
    key: str,
    version: str,
    path: str,
    managed: bool = False,
    implementation: str = "cpython",
) -> PythonInfo:
    """One ``PythonInfo`` entry, spelled as the fact returns it."""
    return {
        "key": key,
        "implementation": implementation,
        "version": version,
        "path": path,
        "managed": managed,
    }


def _available(version: str, implementation: str = "cpython") -> AvailablePythonInfo:
    """One ``AvailablePythonInfo`` entry with uv's conventional key shape."""
    return {
        "key": f"{implementation}-{version}-linux-x86_64-gnu",
        "implementation": implementation,
        "version": version,
    }


def _absent_record() -> InstallInfo:
    """The record of a chain that printed nothing -- every field ``None``."""
    return {field: None for field in Info.FIELDS}


def _managed(version: str, path: str) -> PythonInfo:
    """A ``uv_pythons`` store record for a uv-managed interpreter."""
    return {
        "key": f"cpython-{version}",
        "implementation": "cpython",
        "version": version,
        "path": path,
        "managed": True,
    }


def _prepare_ctx(host: SimulatedHost) -> OpContext:
    """A prepare-phase context reading the host's simulated facts."""
    return OpContext(host=host, facts=FactCache(host, phase="prepare"))


# --- Fact: SimulatedHost seam -----------------------------------------------------


async def test_uv_packages_reads_the_simulated_seam():
    """A SimulatedHost answers from its ``uv_packages`` store, bypassing the
    shell; the default empty store reads as ``[]``, like the baseline's
    ``default = dict`` for a bare environment."""
    host = SimulatedHost(name="h", uv_packages={"pydash": "3.48"})
    assert await Packages.process(host) == [_entry("pydash", "3.48")]
    assert await Packages.process(SimulatedHost(name="h")) == []


async def test_uv_packages_seam_sorts_and_returns_copies():
    """Seam entries come out sorted by name, and mutating a returned entry
    never touches the simulated state."""
    host = SimulatedHost(name="h", uv_packages={"b": "2", "a": "1"})
    entries = await Packages.process(host)
    assert entries == [_entry("a", "1"), _entry("b", "2")]
    entries[0]["version"] = "tampered"
    assert await Packages.process(host) == [_entry("a", "1"), _entry("b", "2")]


async def test_gather_fact_uv_packages_fans_out():
    """Across a simulated fleet each host answers from its own seam store,
    keyed by host name."""
    host1 = SimulatedHost(name="web1", uv_packages={"pydash": "3.48"})
    host2 = SimulatedHost(name="web2")
    answers = await gather_fact([host1, host2], Packages)
    assert answers == {
        "web1": [_entry("pydash", "3.48")],
        "web2": [],
    }


# --- Fact: Info ---------------------------------------------------------------


async def test_uv_info_reads_the_simulated_seam():
    """A SimulatedHost answers from its ``uv_install`` store without touching
    the shell, and an unseeded field reads ``None`` like an unparsed line."""
    host = SimulatedHost(
        name="h",
        uv_install={"version": "0.9.22", "cache_dir": "/root/.cache/uv"},
    )
    assert await Info.process(host) == {
        **_absent_record(),
        "version": "0.9.22",
        "cache_dir": "/root/.cache/uv",
    }
    assert await Info.process(SimulatedHost(name="h")) == _absent_record()


async def test_uv_info_seam_returns_a_copy():
    """The returned record is the fact's own dict, never the simulated store."""
    host = SimulatedHost(name="h", uv_install={"version": "0.9.22"})
    record = await Info.process(host)
    record["version"] = "tampered"
    assert await Info.process(host) == {**_absent_record(), "version": "0.9.22"}


# --- Fact: Tools -------------------------------------------------------------


async def test_uv_tools_reads_the_simulated_seam():
    """A SimulatedHost answers from its ``uv_tools`` store, keyed by the printed
    name; the empty default reads ``[]``."""
    host = SimulatedHost(
        name="h",
        uv_tools={"ruff": {"version": "0.8.4", "entrypoints": ["ruff"]}},
    )
    assert await Tools.process(host) == [_tool("ruff", "0.8.4", ["ruff"])]
    assert await Tools.process(SimulatedHost(name="h")) == []


async def test_uv_tools_seam_fills_a_partial_record():
    """A seeded record without a version or bullets stays well-typed: ``None``
    and the empty list, exactly what the parser reports for them."""
    host = SimulatedHost(name="h", uv_tools={"localtool": {}})
    assert await Tools.process(host) == [_tool("localtool", None, [])]


async def test_uv_tools_seam_sorts_and_returns_copies():
    """Seam entries come out sorted by name with sorted entrypoints, and
    mutating a returned list never touches the simulated state."""
    host = SimulatedHost(
        name="h",
        uv_tools={
            "b": {"version": "2", "entrypoints": ["z", "a"]},
            "a": {"version": "1", "entrypoints": []},
        },
    )
    assert await Tools.process(host) == [
        _tool("a", "1", []),
        _tool("b", "2", ["a", "z"]),
    ]
    entries = await Tools.process(host)
    entries[1]["entrypoints"].append("tampered")
    assert await Tools.process(host) == [
        _tool("a", "1", []),
        _tool("b", "2", ["a", "z"]),
    ]


async def test_gather_fact_uv_tools_fans_out():
    """Across a simulated fleet each host answers from its own seam store."""
    host1 = SimulatedHost(
        name="web1",
        uv_tools={"ruff": {"version": "0.8.4", "entrypoints": ["ruff"]}},
    )
    host2 = SimulatedHost(name="web2")
    assert await gather_fact([host1, host2], Tools) == {
        "web1": [_tool("ruff", "0.8.4", ["ruff"])],
        "web2": [],
    }


# --- Fact: Pythons -----------------------------------------------------------


async def test_uv_pythons_reads_the_simulated_seam():
    """A SimulatedHost answers from its ``uv_pythons`` store, keyed by
    interpreter path; the empty default reads ``[]``."""
    host = SimulatedHost(
        name="h",
        uv_pythons={
            "/usr/bin/python3.13": {
                "key": "cpython-3.13.5-linux-x86_64-gnu",
                "implementation": "cpython",
                "version": "3.13.5",
                "managed": False,
            }
        },
    )
    assert await Pythons.process(host) == [
        _python("cpython-3.13.5-linux-x86_64-gnu", "3.13.5", "/usr/bin/python3.13")
    ]
    assert await Pythons.process(SimulatedHost(name="h")) == []


async def test_uv_pythons_seam_fills_a_partial_record():
    """A record seeded with only its key keeps the path it is stored under and
    answers the empty defaults for everything else."""
    host = SimulatedHost(name="h", uv_pythons={"/usr/bin/python3": {"key": "cpython-3"}})
    assert await Pythons.process(host) == [
        _python("cpython-3", "", "/usr/bin/python3", implementation="")
    ]


async def test_gather_fact_uv_pythons_fans_out():
    """Across a simulated fleet each host answers from its own seam store."""
    host1 = SimulatedHost(
        name="web1",
        uv_pythons={"/usr/bin/python3": {"key": "cpython-3", "managed": False}},
    )
    host2 = SimulatedHost(name="web2")
    answers = await gather_fact([host1, host2], Pythons)
    assert answers == {
        "web1": [_python("cpython-3", "", "/usr/bin/python3", implementation="")],
        "web2": [],
    }


async def test_gather_fact_uv_info_fans_out():
    """The record fact fans out too: a seeded host answers its own store, an
    unseeded one the all-None record."""
    host1 = SimulatedHost(name="web1", uv_install={"version": "0.9.22"})
    host2 = SimulatedHost(name="web2")
    answers = await gather_fact([host1, host2], Info)
    assert answers == {
        "web1": {**_absent_record(), "version": "0.9.22"},
        "web2": _absent_record(),
    }


# --- Fact: AvailablePythons --------------------------------------------------


async def test_uv_available_pythons_reads_and_copies_the_simulated_seam():
    """The seam bypasses the shell, fills partial records and returns copies."""
    assert await AvailablePythons.process(SimulatedHost(name="h")) == []
    host = SimulatedHost(
        name="h", uv_available_pythons={"cpython-3.13.10": {"version": "3.13.10"}}
    )
    entries = await AvailablePythons.process(host)
    assert entries == [
        {
            "key": "cpython-3.13.10",
            "implementation": "",
            "version": "3.13.10",
        }
    ]
    entries[0]["version"] = "tampered"
    assert (await AvailablePythons.process(host))[0]["version"] == "3.13.10"


async def test_gather_fact_uv_available_pythons_fans_out():
    """Each simulated host answers from its own downloadable catalogue."""
    entry = _available("3.13.10")
    host1 = SimulatedHost(
        name="web1", uv_available_pythons={entry["key"]: entry}
    )
    host2 = SimulatedHost(name="web2")
    assert await gather_fact([host1, host2], AvailablePythons) == {
        "web1": [entry],
        "web2": [],
    }


# --- Exports -----------------------------------------------------------------------


def test_uv_module_exports():
    """The package re-exports the five facts and their entry types, the six
    operations and the thirteen descriptors, so ``uv.Tools``, ``uv.packages``
    and ``uv.UvPipInstallCommand`` resolve; the top-level package makes
    ``from reemote import Info, Packages, Pythons, Tools`` and the descriptors
    work, exposes the ``uv`` namespace, but keeps the operation functions
    namespace-only (no top-level ``packages``)."""
    assert uv.Packages is Packages
    assert uv.PackageInfo is PackageInfo
    assert uv.uv.Packages is Packages
    for name, value in (
        ("AvailablePythonInfo", AvailablePythonInfo),
        ("AvailablePythons", AvailablePythons),
        ("Info", Info),
        ("InstallInfo", InstallInfo),
        ("PythonInfo", PythonInfo),
        ("Pythons", Pythons),
        ("ToolInfo", ToolInfo),
        ("Tools", Tools),
        ("packages", uv.packages),
        ("pythons", uv.pythons),
        ("tools", uv.tools),
        ("tools_upgrade_all", uv.tools_upgrade_all),
        ("tools_update_shell", uv.tools_update_shell),
        ("venv", uv.venv),
        ("UvPipInstallCommand", UvPipInstallCommand),
        ("UvPipUpgradeCommand", UvPipUpgradeCommand),
        ("UvPipRemoveCommand", UvPipRemoveCommand),
        ("UvPipRequirementsCommand", UvPipRequirementsCommand),
        ("UvPythonInstallCommand", UvPythonInstallCommand),
        ("UvPythonRemoveCommand", UvPythonRemoveCommand),
        ("UvToolInstallCommand", UvToolInstallCommand),
        ("UvToolUpgradeCommand", UvToolUpgradeCommand),
        ("UvToolRemoveCommand", UvToolRemoveCommand),
        ("UvToolUpgradeAllCommand", UvToolUpgradeAllCommand),
        ("UvToolUpdateShellCommand", UvToolUpdateShellCommand),
        ("UvVenvCreateCommand", UvVenvCreateCommand),
        ("UvVenvRemoveCommand", UvVenvRemoveCommand),
    ):
        assert getattr(uv, name) is value
        assert getattr(uv.uv, name) is value
    import reemote

    assert reemote.uv is uv
    for name in (
        "AvailablePythonInfo",
        "AvailablePythons",
        "Info",
        "InstallInfo",
        "PackageInfo",
        "Packages",
        "PythonInfo",
        "Pythons",
        "ToolInfo",
        "Tools",
        "uv",
        "UvPipInstallCommand",
        "UvToolUpdateShellCommand",
        "UvVenvCreateCommand",
    ):
        assert name in reemote.__all__
        assert getattr(reemote, name) is not None
    # Operations are reached through the namespace, never the top level.
    for name in ("packages", "pythons", "tools", "venv"):
        assert name not in reemote.__all__


# --- Operation: tool descriptors ------------------------------------------------


def test_uv_tool_remove_command_takes_no_environment_flags():
    """Neither ``--python`` nor ``--with`` exists on ``uv tool uninstall``, so the
    removal descriptor keeps no such field at all (command rendering is
    covered by the fixture harness)."""
    assert "python" not in UvToolRemoveCommand.__dataclass_fields__
    assert "with_packages" not in UvToolRemoveCommand.__dataclass_fields__


# --- Operation: venv descriptors and the private probe -------------------------


def test_venv_exists_probe_command_is_guarded():
    """One ``|| true`` group: the probe always exits 0 and prints ``yes``
    only when ``<path>/bin/activate`` is there; the path is shell-quoted."""
    assert _VenvExists.command("/srv/app/.venv") == (
        "test -e /srv/app/.venv/bin/activate && echo yes || true"
    )
    assert "'/srv/my venv'/bin/activate" in _VenvExists.command("/srv/my venv")


def test_venv_exists_parse_reads_the_yes_token():
    assert _VenvExists.parse(["yes"]) is True
    assert _VenvExists.parse(["  yes  "]) is True
    assert _VenvExists.parse([""]) is False
    assert _VenvExists.parse([]) is False
    assert _VenvExists.parse(["nope"]) is False


async def test_venv_exists_reads_the_simulated_seam():
    """A SimulatedHost answers membership of its ``uv_venvs`` set; an absent
    path is simply no venv, not an error."""
    host = SimulatedHost(name="h", uv_venvs={"/srv/app/.venv"})
    assert await _VenvExists.process(host, "/srv/app/.venv") is True
    assert await _VenvExists.process(host, "/srv/other") is False


def test_tool_dir_configured_probe_command_is_guarded():
    """One ``|| true`` group over two greps: the probe always exits 0 and
    prints ``yes`` only when BOTH ``$HOME/.profile`` and ``$HOME/.bashrc`` --
    the files uv itself writes -- carry the directory."""
    assert _ToolDirConfigured.command("/home/u/.local/bin") == (
        'grep -Fqs -- /home/u/.local/bin "$HOME/.profile"'
        ' && grep -Fqs -- /home/u/.local/bin "$HOME/.bashrc"'
        " && echo yes || true"
    )
    assert "'/home/my bin'" in _ToolDirConfigured.command("/home/my bin")


def test_tool_dir_configured_parse_reads_the_yes_token():
    assert _ToolDirConfigured.parse(["yes"]) is True
    assert _ToolDirConfigured.parse(["  yes  "]) is True
    assert _ToolDirConfigured.parse([""]) is False
    assert _ToolDirConfigured.parse([]) is False
    assert _ToolDirConfigured.parse(["nope"]) is False


async def test_tool_dir_configured_reads_the_simulated_seam():
    """A SimulatedHost answers its one ``uv_shell_configured`` bool; the
    default False is a shell uv never configured, not an error."""
    host = SimulatedHost(name="h", uv_shell_configured=True)
    assert await _ToolDirConfigured.process(host, "/home/u/.local/bin") is True
    assert await _ToolDirConfigured.process(SimulatedHost(name="h"), "/x") is False


# --- Operation: packages kwargs ------------------------------------------------


async def test_uv_packages_absorbs_unknown_kwargs():
    """pyinfra's global arguments (and any option reemote drops) ride into
    ``**kwargs`` with no effect -- ``op()`` already strips
    ``name``/``sudo``/``su``."""
    host = SimulatedHost(name="h")
    ctx = _prepare_ctx(host)
    commands = [
        c
        async for c in uv.packages(
            ctx, packages=("six",), virtualenv="/tmp/v", env={}
        )
    ]
    assert commands == [UvPipInstallCommand(packages=("six",))]


# --- Private helpers: login-shell gate -----------------------------------------


def test_uv_configurable_shells_are_uvs_own_names():
    """``crates/uv-shell``'s ``parse_shell_from_path`` table, minus PowerShell
    (whose update uv refuses outright): the basename uv will write into."""
    assert _CONFIGURABLE_SHELLS == ("bash", "csh", "fish", "ksh", "zsh")


def test_uv_shell_is_configurable_matches_the_basename():
    """Any path whose stem is a recognised shell configures -- the directory is
    irrelevant -- and an unrecognised stem does not."""
    for name in _CONFIGURABLE_SHELLS:
        assert _shell_is_configurable(f"/usr/bin/{name}")
        assert _shell_is_configurable(name)
    assert _shell_is_configurable("/opt/fish-3.7/bin/fish")
    for other in ("/bin/sh", "/bin/ash", "/bin/busybox", "/bin/dash"):
        assert not _shell_is_configurable(other)
    # ``tcsh`` is not one of uv's names (only ``csh`` is), and an odd stem is
    # whatever the user installed there, not a shell uv knows.
    assert not _shell_is_configurable("/usr/bin/tcsh")
    assert not _shell_is_configurable("/usr/local/bin/my_shell")


def test_uv_shell_is_configurable_passes_an_unset_shell():
    """An empty ``$SHELL`` answers True: uv falls back to its own parent-process
    detection there, which reemote has not read, so the operation sends rather
    than skipping on a missing signal."""
    assert _shell_is_configurable("") is True


async def test_uv_tools_update_shell_end_to_end_skips_an_unconfigurable_shell():
    """The Alpine-shaped host, end to end: the gate plans no change, so the
    apply phase sends nothing (uv's exit 2 never reaches the deploy) and the
    host's PATH and config flags stay exactly as found."""

    def shell_deploy(host):
        yield op(uv.tools_update_shell, name="Expose uv tools")

    host = SimulatedHost(
        name="h",
        uv_install={"tool_bin_dir": "/home/u/.local/bin"},
        os_env={"PATH": "/bin", "SHELL": "/bin/sh"},
    )
    runtimes, plans = await run_prepare([host], shell_deploy)
    assert not plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    assert "$ uv tool update-shell" not in format_log(report, show_commands=True)
    assert host.os_env["PATH"] == "/bin"
    assert host.uv_shell_configured is False
    _runtimes, plans2 = await run_prepare([host], shell_deploy)
    assert plans2["h"][0].reason == (
        "/home/u/.local/bin is not on the PATH, "
        "but uv cannot configure the login shell"
    )


# --- Operation: SimulatedHost seam dispatch ------------------------------------


async def test_uv_pip_install_seam_records_versions():
    """``send_command`` maps ``UvPipInstallCommand`` onto ``uv_packages``: a
    pin records exactly that version (overwriting an older one), an unpinned
    new name gets the empty-string placeholder, an installed name keeps its
    version, and names are stored verbatim (no PEP 503 fold)."""
    host = SimulatedHost(name="h", uv_packages={"six": "1.16.0"})
    await send_command(host, UvPipInstallCommand(packages=("six==2.0.0", "Zope.Interface")))
    assert host.uv_packages == {"six": "2.0.0", "Zope.Interface": ""}
    await send_command(host, UvPipInstallCommand(packages=("Zope.Interface",)))
    assert host.uv_packages == {"six": "2.0.0", "Zope.Interface": ""}


async def test_uv_pip_upgrade_seam_leaves_versions():
    """The ``latest``-upgrade path has no index metadata to resolve newer
    versions against, so the simulated upgrade leaves versions untouched."""
    host = SimulatedHost(name="h", uv_packages={"six": "1.16.0"})
    await send_command(host, UvPipUpgradeCommand(packages=("six",)))
    assert host.uv_packages == {"six": "1.16.0"}


async def test_uv_pip_remove_seam_drops_case_insensitively():
    """Removal pops the entry case-insensitively -- the shared rule with
    ``uv.packages``, which lowercases both sides; an absent name is tolerated."""
    host = SimulatedHost(name="h", uv_packages={"PyYAML": "6.0.2"})
    await send_command(host, UvPipRemoveCommand(packages=("pyyaml",)))
    assert host.uv_packages == {}
    await send_command(host, UvPipRemoveCommand(packages=("absent",)))


async def test_uv_pip_requirements_seam_applies_the_file():
    """The requirements descriptor reads the file from the shared
    ``remote_files`` store -- pins record versions, bare names the
    placeholder, comments and blank lines skip -- an unseeded path nothing."""
    host = SimulatedHost(name="h")
    host.remote_files["/tmp/reqs.txt"] = b"six==1.16.0  # pinned\npyinfra\n\n# c\n"
    await send_command(host, UvPipRequirementsCommand(path="/tmp/reqs.txt"))
    assert host.uv_packages == {"six": "1.16.0", "pyinfra": ""}
    await send_command(
        host, UvPipRequirementsCommand(path="/tmp/missing.txt", present=False)
    )
    assert host.uv_packages == {"six": "1.16.0", "pyinfra": ""}


async def test_uv_pip_requirements_seam_removal_direction():
    host = SimulatedHost(name="h", uv_packages={"six": "1.16.0"})
    host.remote_files["/tmp/reqs.txt"] = b"six==1.16.0\n"
    await send_command(
        host, UvPipRequirementsCommand(path="/tmp/reqs.txt", present=False)
    )
    assert host.uv_packages == {}


async def test_uv_pip_seam_mutates_the_one_flat_store_whatever_the_venv():
    """The seam binds ``packages`` only, so a venv-scoped install lands in the
    single store the ``Packages`` fact serves -- whatever ``venv`` the read
    names. Two environments differing only by path are out of scope here."""
    host = SimulatedHost(name="h")
    await send_command(
        host, UvPipInstallCommand(packages=("six==1.16.0",), venv="/srv/app/.venv")
    )
    assert host.uv_packages == {"six": "1.16.0"}
    assert await Packages.process(host, "/srv/app/.venv") == [_entry("six", "1.16.0")]
    assert await Packages.process(host) == [_entry("six", "1.16.0")]


async def test_uv_python_install_seam_adds_a_managed_interpreter():
    """The install mutator lands a ``managed=True`` record so the ``Pythons``
    fact flags it and ``uv.pythons`` counts it installed by default."""
    host = SimulatedHost(name="h")
    await send_command(host, UvPythonInstallCommand(version="3.13"))
    entries = await Pythons.process(host)
    assert any(e["version"] == "3.13" and e["managed"] for e in entries)


async def test_uv_python_remove_seam_drops_matching_versions():
    """A partial request drops every interpreter it satisfies through the
    operation's own dotted-component rule."""
    host = SimulatedHost(
        name="h",
        uv_pythons={
            "/p/a": _managed("3.13.4", "/p/a"),
            "/p/b": _managed("3.13.5", "/p/b"),
            "/p/c": _managed("3.12.8", "/p/c"),
        },
    )
    await send_command(host, UvPythonRemoveCommand(version="3.13"))
    assert await Pythons.process(host) == [_python("cpython-3.12.8", "3.12.8", "/p/c", managed=True)]


async def test_uv_tool_install_and_remove_seam():
    """The install mutator records the tool (pin records a version, bare name
    ``None``), removal drops it case-insensitively."""
    host = SimulatedHost(name="h")
    await send_command(host, UvToolInstallCommand(tool="ruff==0.8.4"))
    assert host.uv_tools["ruff"]["version"] == "0.8.4"
    await send_command(host, UvToolInstallCommand(tool="LocalTool"))
    assert host.uv_tools["LocalTool"]["version"] is None
    await send_command(host, UvToolRemoveCommand(name="RUFF"))
    assert "ruff" not in host.uv_tools
    assert "LocalTool" in host.uv_tools


async def test_uv_tool_seam_records_presence_not_the_environment():
    """``--python``/``--with`` describe the tool environment, which the seam does
    not model: the mutator still just records the tool at its pinned version."""
    host = SimulatedHost(name="h")
    await send_command(
        host,
        UvToolInstallCommand(
            tool="pyinfra==3.5.1", python="3.12", with_packages=("ansible-core",)
        ),
    )
    assert host.uv_tools["pyinfra"]["version"] == "3.5.1"
    assert [entry["name"] for entry in await Tools.process(host)] == ["pyinfra"]


async def test_uv_tool_upgrade_seams_leave_state():
    """Upgrade has no newer-version metadata to apply, so both the per-tool
    upgrade and the upgrade-all no-op leave the tools store untouched."""
    host = SimulatedHost(name="h", uv_tools={"ruff": {"version": "0.8.4"}})
    await send_command(host, UvToolUpgradeCommand(tool="ruff"))
    await send_command(host, UvToolUpgradeAllCommand())
    assert host.uv_tools == {"ruff": {"version": "0.8.4"}}


async def test_uv_tool_update_shell_seam_extends_path():
    """The update-shell mutator appends the resolved ``tool_bin_dir`` to the
    login ``PATH`` (no duplicate) so ``uv.tools_update_shell`` converges."""
    host = SimulatedHost(
        name="h",
        uv_install={"tool_bin_dir": "/home/u/.local/bin"},
        os_env={"PATH": "/usr/bin:/bin"},
    )
    await send_command(host, UvToolUpdateShellCommand())
    assert host.os_env["PATH"] == "/usr/bin:/bin:/home/u/.local/bin"
    assert host.uv_shell_configured is True
    await send_command(host, UvToolUpdateShellCommand())
    assert host.os_env["PATH"].count("/home/u/.local/bin") == 1


async def test_uv_venv_seam_adds_and_removes_path():
    """``send_command`` maintains the ``uv_venvs`` set the ``_VenvExists``
    probe reads, so a repeat ``uv.venv`` is a no-op."""
    host = SimulatedHost(name="h")
    await send_command(host, UvVenvCreateCommand(path="/srv/app/.venv"))
    assert host.uv_venvs == {"/srv/app/.venv"}
    await send_command(host, UvVenvRemoveCommand(path="/srv/app/.venv"))
    assert host.uv_venvs == set()
    await send_command(host, UvVenvRemoveCommand(path="/srv/gone"))


# --- Operation: wildcard version pins (issue #82) ------------------------------


def test_uv_version_glob_pin_helpers():
    """The uv gate's own matcher: a glob pin matches by ``fnmatch``, a literal
    pin only verbatim, with PEP 440's two accepted mismatches."""
    assert _is_version_glob("1.16.*")
    assert _is_version_glob("1.16.?")
    assert _is_version_glob("1.16.[0-9]")
    assert not _is_version_glob("1.16.0")
    assert not _is_version_glob("1.0.0.post1")
    assert _pin_satisfied_by("1.16.*", "1.16.0")
    assert not _pin_satisfied_by("1.16.*", "2.0.0")
    assert _pin_satisfied_by("1.16.?", "1.16.0")
    assert _pin_satisfied_by("6.[0-9]", "6.1")
    # A literal pin compares verbatim; fnmatch's ``1.16.*`` needs the dot plus
    # one character where PEP 440's ``==1.16.*`` would also take a bare ``1.16``.
    assert _pin_satisfied_by("1.16.0", "1.16.0")
    assert not _pin_satisfied_by("1.16", "1.16.0")
    assert not _pin_satisfied_by("1.16.*", "1.16")


async def test_uv_pip_install_seam_glob_pin_resolves_a_matching_version():
    """Issue #82's seam: a wildcard install keeps an already-recorded version the
    pattern matches, else records the pattern verbatim (which self-matches)."""
    host = SimulatedHost(name="h", uv_packages={"six": "1.16.0"})
    await send_command(host, UvPipInstallCommand(packages=("six==1.16.*",)))
    assert host.uv_packages == {"six": "1.16.0"}
    host2 = SimulatedHost(name="h")
    await send_command(host2, UvPipInstallCommand(packages=("six==1.16.*",)))
    assert host2.uv_packages == {"six": "1.16.*"}


async def test_uv_pip_remove_seam_glob_pin_drops_a_matching_version():
    """The removal seam shares the matcher: a pinned token drops the name only
    when the recorded version satisfies the pin, wildcard included."""
    host = SimulatedHost(name="h", uv_packages={"six": "1.16.0"})
    await send_command(host, UvPipRemoveCommand(packages=("six==1.16.*",)))
    assert host.uv_packages == {}
    host2 = SimulatedHost(name="h", uv_packages={"six": "2.0.0"})
    await send_command(host2, UvPipRemoveCommand(packages=("six==1.16.*",)))
    assert host2.uv_packages == {"six": "2.0.0"}


async def test_uv_tool_seam_glob_pin_resolves_a_matching_version():
    """The tools seam resolves a wildcard against a recorded version it matches,
    else stores the pattern verbatim."""
    host = SimulatedHost(name="h", uv_tools={"ruff": {"version": "0.8.4"}})
    await send_command(host, UvToolInstallCommand(tool="ruff==0.*"))
    assert host.uv_tools["ruff"]["version"] == "0.8.4"
    host2 = SimulatedHost(name="h")
    await send_command(host2, UvToolInstallCommand(tool="ruff==0.*"))
    assert host2.uv_tools["ruff"]["version"] == "0.*"


async def test_uv_packages_glob_pin_end_to_end_converges():
    """Issue #82's acceptance, end to end: a wildcard pin on a host already at a
    matching version plans no change; on a bare host the install lands once and
    the next prepare converges."""

    def glob_deploy(host):
        yield op(
            uv.packages,
            name="Install six",
            packages=("six==1.16.*",),
            sudo=True,
        )

    satisfied = SimulatedHost(name="h", uv_packages={"six": "1.16.0"})
    _runtimes, plans = await run_prepare([satisfied], glob_deploy)
    assert not plans["h"][0].changed
    other = SimulatedHost(name="h")
    runtimes2, plans2 = await run_prepare([other], glob_deploy)
    assert plans2["h"][0].changed
    report = await run_apply(runtimes2, plans=plans2)
    (entry,) = report.log
    assert entry.commands == (UvPipInstallCommand(packages=("six==1.16.*",)),)
    assert "$ sudo uv pip install --no-progress 'six==1.16.*'" in format_log(report, show_commands=True)
    assert other.uv_packages == {"six": "1.16.*"}
    _runtimes, plans3 = await run_prepare([other], glob_deploy)
    assert not plans3["h"][0].changed


# --- Operation: end to end -----------------------------------------------------


async def test_uv_packages_end_to_end_install_then_noop():
    """Through run_prepare/run_apply: the pinned install runs under sudo and
    renders in the log; a second prepare sees it installed and plans no
    change."""

    def install_deploy(host):
        yield op(
            uv.packages,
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
    assert entry.commands == (UvPipInstallCommand(packages=("six==1.16.0",)),)
    assert "$ sudo uv pip install --no-progress six==1.16.0" in format_log(report, show_commands=True)
    assert host.uv_packages == {"six": "1.16.0"}
    _runtimes, plans2 = await run_prepare([host], install_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"


async def test_uv_packages_end_to_end_install_then_remove_cycle():
    """One deploy installs then removes: the removal re-materializes against
    the mutated state and runs, emptying the store."""

    def cycle_deploy(host):
        yield op(uv.packages, name="Install six", packages=("six==1.16.0",))
        yield op(
            uv.packages,
            name="Remove six",
            packages=("six==1.16.0",),
            present=False,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], cycle_deploy)
    assert plans["h"][0].changed
    assert not plans["h"][1].changed  # prepare reads pre-deployment state
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ uv pip install --no-progress six==1.16.0" in log
    assert "$ uv pip uninstall --no-progress six" in log
    assert host.uv_packages == {}


async def test_uv_venv_end_to_end_create_then_noop():
    """A venv is created on apply and a second prepare observes it via the
    ``_VenvExists`` seam and plans no change."""

    def venv_deploy(host):
        yield op(uv.venv, name="App venv", path="/srv/app/.venv")

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], venv_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    assert "$ uv venv /srv/app/.venv" in format_log(report, show_commands=True)
    assert host.uv_venvs == {"/srv/app/.venv"}
    _runtimes, plans2 = await run_prepare([host], venv_deploy)
    assert not plans2["h"][0].changed


async def test_uv_tools_update_shell_end_to_end_converges():
    """After the apply runs update-shell, the seam has put the bin dir on the
    PATH, so a second prepare is a no-op -- the operation converges."""

    def shell_deploy(host):
        yield op(uv.tools_update_shell, name="Expose uv tools")

    host = SimulatedHost(
        name="h",
        uv_install={"tool_bin_dir": "/home/u/.local/bin"},
        os_env={"PATH": "/usr/bin:/bin"},
    )
    runtimes, plans = await run_prepare([host], shell_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    assert "$ uv tool update-shell" in format_log(report, show_commands=True)
    _runtimes, plans2 = await run_prepare([host], shell_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "/home/u/.local/bin is already on the PATH"


async def test_uv_tools_end_to_end_install_then_remove_cycle():
    """A per-tool install/remove cycle leaves no tool behind, and the tools
    log shows one ``uv tool`` shell per request."""

    def cycle_deploy(host):
        yield op(uv.tools, name="Install ruff", tools=("ruff",))
        yield op(uv.tools, name="Remove ruff", tools=("ruff",), present=False)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], cycle_deploy)
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ uv tool install --no-progress ruff" in log
    assert "$ uv tool uninstall --no-progress ruff" in log
    assert host.uv_tools == {}


async def test_uv_pythons_latest_end_to_end_converges():
    """Apply installs the resolved patch; the repeat and next prepare are no-ops."""
    entry = _available("3.13.10")
    host = SimulatedHost(
        name="h",
        uv_available_pythons={entry["key"]: entry},
        uv_pythons={"/p/python3": _managed("3.13.9", "/p/python3")},
    )

    def latest_deploy(host):
        yield op(uv.pythons, name="Latest 3.13", versions=("3.13",), latest=True)
        yield op(uv.pythons, name="Repeat latest", versions=("3.13",), latest=True)

    runtimes, plans = await run_prepare([host], latest_deploy)
    assert plans["h"][0].commands == (UvPythonInstallCommand(version="3.13.10"),)
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == "python 3.13 already latest at 3.13.10"
    assert any(
        record["version"] == "3.13.10" for record in host.uv_pythons.values()
    )
    _runtimes, plans2 = await run_prepare([host], latest_deploy)
    assert not plans2["h"][0].changed


async def test_uv_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the plan renders but nothing runs,
    so the host's simulated state stays untouched."""

    def install_deploy(host):
        yield op(uv.packages, name="Install six", packages=("six",))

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
    # The plan renders the request name and reason, not the shell; the
    # command descriptor carries the byte-exact shell.
    assert "Install six" in format_plan(plans)
    assert planned.commands == (UvPipInstallCommand(packages=("six",)),)
    assert planned.commands[0].shell() == "uv pip install --no-progress six"
    assert host.uv_packages == {}


async def test_uv_packages_end_to_end_scopes_to_a_named_venv():
    """The environment names the planned shell and the applied log, and the run
    converges: the apply mutates the store the second prepare reads back through
    the same ``--python``."""

    def scoped_deploy(host):
        yield op(
            uv.packages,
            name="Install six in the app venv",
            packages=("six==1.16.0",),
            venv="/srv/app/.venv",
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], scoped_deploy)
    assert plans["h"][0].commands == (
        UvPipInstallCommand(packages=("six==1.16.0",), venv="/srv/app/.venv"),
    )
    report = await run_apply(runtimes, plans=plans)
    assert (
        "$ uv pip install --no-progress --python /srv/app/.venv six==1.16.0"
        in format_log(report, show_commands=True)
    )
    _runtimes, plans2 = await run_prepare([host], scoped_deploy)
    assert not plans2["h"][0].changed


async def test_uv_tools_end_to_end_declare_an_isolated_environment():
    """A tool's interpreter and extra requirements reach the log, so the run
    states which environment it built for the tool."""

    def isolated_deploy(host):
        yield op(
            uv.tools,
            name="Install pyinfra",
            tools=("pyinfra==3.5.1",),
            python="3.12",
            with_packages=("ansible-core",),
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], isolated_deploy)
    report = await run_apply(runtimes, plans=plans)
    assert (
        "$ uv tool install --no-progress --python 3.12 --with ansible-core "
        "pyinfra==3.5.1" in format_log(report, show_commands=True)
    )
    assert host.uv_tools["pyinfra"]["version"] == "3.5.1"
