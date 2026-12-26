# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Non-fixture tests for the cargo module's facts and operations.

Fixture-expressible behavior lives in ``tests/fixtures/modules/cargo/``
(``CargoPackages``, ``CargoAvailableVersion``, ``CargoConfig`` facts and
``packages``, ``cache_clean`` operations): command strings, shell quoting,
TOML/list parsing, pin and glob-pin gates, idempotent ``latest`` registry
comparison and its ``OperationError``, git/CI/root/``cargo_home`` command
rendering, ref-selector ``ValueError`` validation, version-aware removal,
no-op reasons and ``sudo``/``su``/``doas`` elevation.

Kept here are the contracts the fixture harness does not model: the
``SimulatedHost`` fact seams and copy semantics, ``gather_fact`` fan-out,
``CargoAvailableVersion`` non-zero-exit ``CommandError`` (fact fixtures have
no ``exception`` support), pure pin/spec/glob helpers, bare-empty descriptor
shells, unknown ``**kwargs`` absorption, ``cargo.packages`` over a real
``FactCache`` with real transport shells, ``send_command`` seam mutators,
multi-step ``run``/``run_prepare``+``run_apply``/dry-run convergence and
public exports.
"""

from types import SimpleNamespace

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
from reemote.hosts import CommandError, Host
from reemote.modules import cargo
from reemote.modules.cargo.cargo import (
    CargoAvailableVersion,
    CargoCacheRemoveCommand,
    CargoCleanCommand,
    CargoConfig,
    CargoInstallCommand,
    CargoPackageInfo,
    CargoPackages,
    CargoRemoveCommand,
    _cargo_package_spec,
    _cargo_split_spec,
    _is_version_glob,
    _pin_satisfied_by,
    _pin_satisfied_by_any,
    _split_version,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell``, recording the shell it was
    given so the command parity check can assert on it."""

    def __init__(self, stdout: str, *, exit_status: int = 0, stderr: str = ""):
        super().__init__(name="canned")
        self._stdout = stdout
        self._exit_status = exit_status
        self._stderr = stderr
        self.last_shell: str | None = None

    async def _run_shell(self, shell: str) -> SimpleNamespace:
        self.last_shell = shell
        return SimpleNamespace(
            exit_status=self._exit_status,
            stdout=self._stdout,
            stderr=self._stderr,
        )


def _entry(name: str, version: str) -> CargoPackageInfo:
    """One installed ``CargoPackageInfo`` entry, spelled once per test."""
    return {"name": name, "version": version}


async def test_cargo_packages_reads_the_simulated_seam():
    """A SimulatedHost answers from its ``cargo_packages`` store, bypassing
    the shell; the default empty store reads as ``[]``."""
    host = SimulatedHost(name="h", cargo_packages={"cargo-edit": ["0.11.6"]})
    assert await CargoPackages.process(host) == [_entry("cargo-edit", "0.11.6")]
    assert await CargoPackages.process(SimulatedHost(name="h")) == []


async def test_cargo_packages_seam_reports_every_version():
    """One crate installed at several versions projects one entry per
    version, sorted and de-duplicated."""
    host = SimulatedHost(
        name="h",
        cargo_packages={"ripgrep": ["14.1.0", "13.0.0", "14.1.0"]},
    )
    assert await CargoPackages.process(host) == [
        _entry("ripgrep", "13.0.0"),
        _entry("ripgrep", "14.1.0"),
    ]


async def test_cargo_packages_seam_returns_copies():
    """Mutating a returned entry (or the list) never touches the simulated
    state, so the seam hands back freshly built dicts."""
    host = SimulatedHost(
        name="h",
        cargo_packages={"a-crate": ["1.0.0"], "b-crate": ["2.0.0"]},
    )
    entries = await CargoPackages.process(host)
    entries[0]["version"] = "tampered"
    entries.append(_entry("tampered", "0"))
    assert await CargoPackages.process(host) == [
        _entry("a-crate", "1.0.0"),
        _entry("b-crate", "2.0.0"),
    ]
    assert host.cargo_packages == {"a-crate": ["1.0.0"], "b-crate": ["2.0.0"]}


async def test_gather_fact_cargo_packages_fans_out():
    """Across a simulated fleet each host answers from its own seam store,
    keyed by host name."""
    host1 = SimulatedHost(name="web1", cargo_packages={"ripgrep": ["14.1.0"]})
    host2 = SimulatedHost(name="web2")
    answers = await gather_fact([host1, host2], CargoPackages)
    assert answers == {
        "web1": [_entry("ripgrep", "14.1.0")],
        "web2": [],
    }


async def test_cargo_available_version_registry_failure_is_not_not_found():
    """A registry failure must not be misreported as an absent crate."""
    host = CannedShellHost("", exit_status=101, stderr="error: registry unavailable")
    with pytest.raises(CommandError, match="registry unavailable") as excinfo:
        await CargoAvailableVersion.process(host, "ripgrep")
    assert excinfo.value.exit_status == 101
    assert host.last_shell == "cargo search ripgrep --limit 100"


async def test_cargo_available_version_reads_the_simulated_registry():
    """A SimulatedHost answers from its registry seam without running a shell."""
    host = SimulatedHost(name="h", cargo_available_versions={"ripgrep": "14.2.0"})
    assert (
        await CargoAvailableVersion.process(host, "ripgrep", cargo_home="/ignored")
        == "14.2.0"
    )
    assert await CargoAvailableVersion.process(host, "missing") is None


async def test_gather_fact_cargo_available_version_fans_out():
    """The fact's required crate-name argument reaches every host's seam."""
    host1 = SimulatedHost(name="web1", cargo_available_versions={"ripgrep": "14.2.0"})
    host2 = SimulatedHost(name="web2")
    assert await gather_fact([host1, host2], CargoAvailableVersion, "ripgrep") == {
        "web1": "14.2.0",
        "web2": None,
    }


async def test_cargo_config_reads_the_simulated_seam():
    """A SimulatedHost answers from its ``cargo_config`` store, bypassing
    the shell; the default empty store is the fact's own absent-file
    answer, and ``cargo_home`` cannot narrow a store that models the one
    config file (the ``GoInstalledSDKs`` rule)."""
    host = SimulatedHost(name="h", cargo_config={"build": {"jobs": 8}})
    assert await CargoConfig.process(host, cargo_home="/ignored") == {
        "build": {"jobs": 8}
    }
    assert await CargoConfig.process(SimulatedHost(name="h")) == {}


async def test_cargo_config_seam_returns_a_copy():
    """Mutating the returned dict never touches the simulated state."""
    host = SimulatedHost(name="h", cargo_config={"build": {"jobs": 8}})
    config = await CargoConfig.process(host)
    config["install"] = {"force": True}
    assert await CargoConfig.process(host) == {"build": {"jobs": 8}}
    assert host.cargo_config == {"build": {"jobs": 8}}


async def test_gather_fact_cargo_config_fans_out():
    """Across a simulated fleet each host answers from its own store, keyed
    by host name."""
    host1 = SimulatedHost(name="web1", cargo_config={"net": {"offline": True}})
    host2 = SimulatedHost(name="web2")
    answers = await gather_fact([host1, host2], CargoConfig)
    assert answers == {
        "web1": {"net": {"offline": True}},
        "web2": {},
    }


def test_split_version_splits_at_the_last_equals():
    """reemote's one user-facing pin spelling, shared with apt/dnf/apk/npm/
    gem: the split is at the *last* ``=``, so a version carrying one stays
    whole."""
    assert _split_version("cargo-edit") == ("cargo-edit", None)
    assert _split_version("cargo-edit=0.11.6") == ("cargo-edit", "0.11.6")
    assert _split_version("odd=1=2") == ("odd=1", "2")


def test_cargo_package_spec_translates_the_pin_to_cargo_grammar():
    """The request's ``=`` becomes cargo's ``@``; an unpinned name and the
    special ``latest`` pin both render as the bare name -- unlike go, plain
    ``cargo install <crate>`` works and resolves the registry's newest."""
    assert _cargo_package_spec("cargo-edit=0.11.6") == "cargo-edit@0.11.6"
    assert _cargo_package_spec("ripgrep") == "ripgrep"
    assert _cargo_package_spec("ripgrep=latest") == "ripgrep"


def test_cargo_split_spec_inverts_the_translation():
    """The seam's reader splits at the *first* ``@`` -- pyinfra's
    ``partition("@")`` rule -- because a crate name carries no ``@``;
    a bare name yields no version."""
    assert _cargo_split_spec("cargo-edit@0.11.6") == ("cargo-edit", "0.11.6")
    assert _cargo_split_spec("ripgrep") == ("ripgrep", None)


def test_cargo_install_command_omits_empty_lists():
    """A command with no tokens stays bare, so no trailing space reaches the
    log."""
    assert CargoInstallCommand(packages=()).shell() == "cargo install"


def test_cargo_remove_command_omits_empty_lists():
    """With no tokens the command still stands bare, never with a dangling
    space."""
    assert CargoRemoveCommand(packages=()).shell() == "cargo uninstall"


def _ctx(host: SimulatedHost) -> OpContext:
    """A prepare-phase context over a simulated host."""
    return OpContext(host=host, facts=FactCache(host, phase="prepare"))


def test_cargo_version_glob_pin_helpers():
    """The pure comparison behind the gate: only ``*``, ``?`` and ``[`` mark a
    pattern (none can occur in a version ``cargo install --list`` printed), the
    match is a case-sensitive ``fnmatch`` of the whole string, and a pattern is
    tested against every recorded version."""
    assert _is_version_glob("14.1.*")
    assert _is_version_glob("14.1.?")
    assert _is_version_glob("14.[0-9].0")
    assert not _is_version_glob("14.1.0")
    assert not _is_version_glob("1.0.0-beta.2")
    assert _pin_satisfied_by("14.1.*", "14.1.0")
    assert not _pin_satisfied_by("14.1.*", "15.0.0")
    assert _pin_satisfied_by("14.1.?", "14.1.0")
    assert _pin_satisfied_by("1.0.0-[0-9]", "1.0.0-1")
    assert _pin_satisfied_by("14.1.0", "14.1.0")
    assert not _pin_satisfied_by("14.1", "14.1.0")
    assert not _pin_satisfied_by("14.1.*", "14.1")
    assert _pin_satisfied_by_any("14.1.*", ["13.0.0", "14.1.0"])
    assert not _pin_satisfied_by_any("14.1.*", ["13.0.0", "15.0.0"])
    assert not _pin_satisfied_by_any("14.1.*", [])


async def test_cargo_install_seam_glob_pin_resolves_a_matching_version():
    """Issue #81's seam: a wildcard install records the already-recorded version
    when the pattern matches it (what real cargo resolves the glob to) and the
    pattern itself otherwise -- which satisfies its own pin on the next pass."""
    host = SimulatedHost(name="h", cargo_packages={"ripgrep": ["14.1.0"]})
    await send_command(host, CargoInstallCommand(packages=("ripgrep@14.1.*",)))
    assert host.cargo_packages == {"ripgrep": ["14.1.0"]}
    await send_command(host, CargoInstallCommand(packages=("ripgrep@15.*",)))
    assert host.cargo_packages == {"ripgrep": ["15.*"]}


async def test_cargo_remove_seam_glob_pin_drops_a_matching_version():
    """A pinned removal token drops every version the pin satisfies, wildcard
    included (issue #81) -- the same comparison the operation's gate makes."""
    host = SimulatedHost(
        name="h",
        cargo_packages={"ripgrep": ["14.1.0", "14.1.1", "13.0.0"]},
    )
    await send_command(host, CargoRemoveCommand(packages=("ripgrep@14.2.*",)))
    assert host.cargo_packages == {"ripgrep": ["14.1.0", "14.1.1", "13.0.0"]}
    await send_command(host, CargoRemoveCommand(packages=("ripgrep@14.1.*",)))
    assert host.cargo_packages == {"ripgrep": ["13.0.0"]}


async def test_cargo_packages_glob_pin_end_to_end_converges():
    """Issue #81's acceptance, end to end: a wildcard pin on a host already at a
    matching 14.1.x is a no-op from the first pass, and on a host at another
    line the install lands once and the next prepare converges."""

    def glob_deploy(host):
        yield op(
            cargo.packages,
            name="Install any ripgrep 14.1.x",
            packages=("ripgrep=14.1.*",),
        )

    satisfied = SimulatedHost(name="h", cargo_packages={"ripgrep": ["14.1.0"]})
    _runtimes, plans = await run_prepare([satisfied], glob_deploy)
    assert not plans["h"][0].changed
    assert plans["h"][0].reason == "all packages present"

    other = SimulatedHost(name="h", cargo_packages={"ripgrep": ["13.0.0"]})
    runtimes2, plans2 = await run_prepare([other], glob_deploy)
    assert plans2["h"][0].changed
    report = await run_apply(runtimes2, plans=plans2)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        CargoInstallCommand(packages=("ripgrep@14.1.*",), force=True),
    )
    assert other.cargo_packages == {"ripgrep": ["14.1.*"]}
    _runtimes, plans3 = await run_prepare([other], glob_deploy)
    assert not plans3["h"][0].changed
    assert plans3["h"][0].reason == "all packages present"


async def test_cargo_packages_latest_scopes_fact_reads_and_upgrade():
    """The request's cargo home reaches both governing facts and the emitted
    upgrade command, so comparison and mutation address one registry."""

    class ScopedHost(Host):
        def __init__(self) -> None:
            super().__init__(name="scoped")
            self.shells: list[str] = []

        async def run_shell(self, shell: str, *, check: bool = False) -> str:
            assert check is (" cargo search " in shell)
            self.shells.append(shell)
            if shell == CargoPackages.command("/opt/cargo"):
                return "ripgrep v14.1.0:\n    /opt/cargo/bin/rg\n"
            if shell == CargoAvailableVersion.command("ripgrep", "/opt/cargo"):
                return 'ripgrep = "14.2.0" # search tool\n'
            raise AssertionError(f"unexpected shell: {shell}")

    host = ScopedHost()
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in cargo.packages(
            ctx,
            packages=("ripgrep",),
            latest=True,
            cargo_home="/opt/cargo",
        )
    ]
    assert host.shells == [
        "CARGO_HOME=/opt/cargo cargo install --list",
        "CARGO_HOME=/opt/cargo cargo search ripgrep --limit 100",
    ]
    assert commands == [
        CargoInstallCommand(packages=("ripgrep",), force=True, cargo_home="/opt/cargo")
    ]


async def test_cargo_packages_absorbs_the_pyinfra_globals():
    """``**kwargs`` takes pyinfra's global arguments and any unknown keyword
    with no effect, like every sibling module."""
    host = SimulatedHost(name="h")
    ctx = _ctx(host)
    commands = [
        c
        async for c in cargo.packages(
            ctx, packages=("ripgrep",), untar=False, clean=False, quote=True
        )
    ]
    assert commands == [CargoInstallCommand(packages=("ripgrep",))]


async def test_cargo_install_seam_records_versions():
    """``send_command`` maps ``CargoInstallCommand`` onto the store: a pin
    records exactly that version (replacing any older one, as cargo re-links
    the crate) and a bare name gets the ``[""]`` placeholder."""
    host = SimulatedHost(name="h", cargo_packages={"ripgrep": ["14.1.0"]})
    await send_command(
        host,
        CargoInstallCommand(packages=("ripgrep@15.0.0", "cargo-edit")),
    )
    assert host.cargo_packages == {"ripgrep": ["15.0.0"], "cargo-edit": [""]}


async def test_cargo_install_seam_bare_keeps_recorded_version_without_registry():
    """Without a seeded registry answer, a bare re-install keeps the recorded
    version because the simulation has no newer version to resolve."""
    host = SimulatedHost(name="h", cargo_packages={"ripgrep": ["14.1.0"]})
    await send_command(host, CargoInstallCommand(packages=("ripgrep",)))
    assert host.cargo_packages == {"ripgrep": ["14.1.0"]}


async def test_cargo_install_seam_bare_uses_the_available_version():
    """A bare install resolves to the seeded registry version, allowing a
    fact-gated latest upgrade to converge on the next pass."""
    host = SimulatedHost(
        name="h",
        cargo_packages={"ripgrep": ["14.1.0"]},
        cargo_available_versions={"ripgrep": "14.2.0"},
    )
    await send_command(host, CargoInstallCommand(packages=("ripgrep",)))
    assert host.cargo_packages == {"ripgrep": ["14.2.0"]}


async def test_cargo_install_seam_git_ignores_the_available_version():
    """A git install has no registry version to resolve: an installed crate
    keeps its recorded version and an absent crate gets the placeholder, even
    when the simulated registry seam is seeded."""
    host = SimulatedHost(
        name="h",
        cargo_packages={"ripgrep": ["14.1.0"]},
        cargo_available_versions={
            "ripgrep": "14.2.0",
            "cargo-edit": "0.12.0",
        },
    )
    await send_command(
        host,
        CargoInstallCommand(
            packages=("ripgrep", "cargo-edit"),
            git="https://example.test/rust-crates.git",
            force=True,
        ),
    )
    assert host.cargo_packages == {
        "ripgrep": ["14.1.0"],
        "cargo-edit": [""],
    }


async def test_cargo_remove_seam_is_version_aware():
    """A bare name pops the whole entry; a ``<crate>@<version>`` token drops
    only that version, keeping the crate's other installed versions (the
    counterpart of the version-aware removal gate); an absent token is
    tolerated."""
    host = SimulatedHost(
        name="h",
        cargo_packages={"ripgrep": ["14.1.0", "13.0.0"], "zee": ["0.4.0"]},
    )
    await send_command(host, CargoRemoveCommand(packages=("ripgrep@13.0.0",)))
    assert host.cargo_packages == {"ripgrep": ["14.1.0"], "zee": ["0.4.0"]}
    await send_command(host, CargoRemoveCommand(packages=("zee",)))
    assert host.cargo_packages == {"ripgrep": ["14.1.0"]}
    await send_command(host, CargoRemoveCommand(packages=("absent", "gone@1")))
    assert host.cargo_packages == {"ripgrep": ["14.1.0"]}


INVENTORY = [
    {
        "host": "h",
        "family": "Ubuntu",
        "connection": {"address": "127.0.0.1", "username": "u"},
    }
]


def install_deploy(host):
    yield op(
        cargo.packages,
        name="Install cargo crates",
        packages=("ripgrep=14.1.0", "cargo-edit"),
    )


async def test_cargo_packages_end_to_end_install_then_noop():
    """The dry run plans the batched install and sends nothing, the applied
    run converges the host, and the second pass reports no change."""
    host = SimulatedHost(name="h")

    def factory(entry: dict) -> SimulatedHost:
        return host

    plans, dry_report, _hosts = await run(
        INVENTORY, install_deploy, host_factory=factory, dry=True
    )
    assert dry_report is None
    assert plans["h"][0].changed
    assert plans["h"][0].reason == "2 package(s) to install"
    assert host.cargo_packages == {}  # a dry run sends nothing

    _plans, report, _hosts = await run(INVENTORY, install_deploy, host_factory=factory)
    log = format_log(report, show_commands=True)
    assert "$ cargo install ripgrep@14.1.0 cargo-edit" in log
    assert host.cargo_packages == {"ripgrep": ["14.1.0"], "cargo-edit": [""]}

    plans2, report2, _hosts = await run(INVENTORY, install_deploy, host_factory=factory)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"
    log2 = format_log(report2, show_commands=True)
    assert "[no change: all packages present]" in log2
    assert "$ " not in log2


async def test_cargo_packages_end_to_end_removal_cycle():
    """One deploy installs then removes: the apply log shows both shells and
    the removal -- a fresh step with its own fact cache -- sees the install's
    mutation."""

    def cycle_deploy(host):
        yield op(cargo.packages, name="Install tool", packages=("ripgrep",))
        yield op(
            cargo.packages,
            name="Remove tool",
            packages=("ripgrep",),
            present=False,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], cycle_deploy)
    assert plans["h"][0].changed
    # Prepare reads pre-deployment state only: the still-empty store has
    # nothing to remove.
    assert not plans["h"][1].changed
    assert plans["h"][1].reason == "no packages to remove"
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ cargo install ripgrep" in log
    assert "$ cargo uninstall ripgrep" in log
    assert host.cargo_packages == {}


async def test_cargo_packages_latest_converges_across_runs():
    """Through the driver, an outdated crate changes once and the next run is
    a no-op after the simulated install records the available version."""

    def update_deploy(host):
        yield op(
            cargo.packages,
            name="Update crates",
            packages=("ripgrep",),
            latest=True,
        )

    host = SimulatedHost(
        name="h",
        cargo_packages={"ripgrep": ["14.1.0"]},
        cargo_available_versions={"ripgrep": "14.2.0"},
    )

    def factory(entry: dict) -> SimulatedHost:
        return host

    plans1, report1, _hosts = await run(INVENTORY, update_deploy, host_factory=factory)
    assert plans1["h"][0].changed
    assert "cargo install --force ripgrep" in format_log(report1, show_commands=True)
    assert host.cargo_packages == {"ripgrep": ["14.2.0"]}

    plans2, report2, _hosts = await run(INVENTORY, update_deploy, host_factory=factory)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"
    assert "[no change: all packages present]" in format_log(
        report2, show_commands=True
    )
    assert "$ " not in format_log(report2, show_commands=True)


async def test_cargo_cache_clean_seam_is_a_noop():
    """The simulation models no cache contents, so both clean descriptors
    dispatch without touching any store (like ``GoCleanCommand``)."""
    host = SimulatedHost(name="h", cargo_packages={"ripgrep": ["14.1.0"]})
    await send_command(host, CargoCleanCommand(path="/srv/app"))
    await send_command(host, CargoCacheRemoveCommand())
    assert host.cargo_packages == {"ripgrep": ["14.1.0"]}


def test_cargo_module_exports():
    """The package re-exports the fact, its entry type, the operation and
    both descriptors, so ``cargo.CargoPackages`` and ``cargo.packages``
    resolve, and the top-level package makes ``from reemote import
    CargoPackages`` work, exports the descriptors and keeps the ``cargo``
    namespace importable."""
    assert cargo.CargoPackages is CargoPackages
    assert cargo.CargoAvailableVersion is CargoAvailableVersion
    assert cargo.CargoPackageInfo is CargoPackageInfo
    assert cargo.CargoConfig is CargoConfig
    assert cargo.packages.__name__ == "packages"
    assert cargo.CargoInstallCommand is CargoInstallCommand
    assert cargo.CargoRemoveCommand is CargoRemoveCommand
    assert cargo.cache_clean.__name__ == "cache_clean"
    assert cargo.CargoCleanCommand is CargoCleanCommand
    assert cargo.CargoCacheRemoveCommand is CargoCacheRemoveCommand
    assert cargo.cargo.CargoPackages is CargoPackages
    import reemote

    assert reemote.CargoPackages is CargoPackages
    assert reemote.CargoAvailableVersion is CargoAvailableVersion
    assert reemote.CargoPackageInfo is CargoPackageInfo
    assert reemote.CargoConfig is CargoConfig
    assert reemote.CargoInstallCommand is CargoInstallCommand
    assert reemote.CargoRemoveCommand is CargoRemoveCommand
    assert reemote.CargoCleanCommand is CargoCleanCommand
    assert reemote.CargoCacheRemoveCommand is CargoCacheRemoveCommand
    assert reemote.cargo is cargo
    for name in (
        "CargoAvailableVersion",
        "CargoCacheRemoveCommand",
        "CargoCleanCommand",
        "CargoConfig",
        "CargoInstallCommand",
        "CargoPackageInfo",
        "CargoPackages",
        "CargoRemoveCommand",
        "cargo",
    ):
        assert name in reemote.__all__
    # The operation functions are reached through their namespace, never the
    # top level (the dnf.packages rule).
    assert "packages" not in reemote.__all__
    assert "cache_clean" not in reemote.__all__


async def test_cargo_packages_seam_ignores_scope_arguments():
    """On ``SimulatedHost`` the single ``cargo_packages`` store models the
    host's one install tree, so ``cargo_home`` and ``root`` do not narrow it."""
    host = SimulatedHost(name="h", cargo_packages={"ripgrep": ["14.1.0"]})
    assert await CargoPackages.process(
        host, cargo_home="/other/home", root="/usr/local"
    ) == [_entry("ripgrep", "14.1.0")]
