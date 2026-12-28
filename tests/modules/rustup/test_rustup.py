# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Pytest-only seams, helpers and integration tests for the rustup module.

Shell-level fact parsing, command strings and return shapes for
``RustupToolchains``, ``RustupDefaultToolchain``, ``RustupTargets`` and
``RustupComponents`` -- and fact-gated command planning, no-op branches,
exact ``reason`` strings, ``ValueError`` guards and ``rustup_home``/``toolchain``
scoping for ``rustup.toolchains``, ``rustup.targets`` and ``rustup.components``
-- are covered by the native YAML fixtures under
``tests/fixtures/modules/rustup/`` (7 enabled leaves).

What remains here is what the fixture harness does not model: pure private
grammar helpers, ``exit 127`` ``CommandNotFoundError`` raises, the single-shell
composition contract, ``SimulatedHost`` seams/copy semantics and
``send_command`` store mutators, ``gather_fact`` fan-out, unknown ``**kwargs``
absorption, multi-step ``run`` dry/apply convergence and public exports.
"""

import shlex
from types import SimpleNamespace

import pytest

from reemote.core import FactCache, OpContext, op
from reemote.drivers import format_log, gather_fact, run, send_command
from reemote.hosts import CommandNotFoundError, Host
from reemote.modules import rustup
from reemote.modules.rustup.rustup import (
    RustupComponentAddCommand,
    RustupComponentRemoveCommand,
    RustupComponents,
    RustupDefaultCommand,
    RustupDefaultToolchain,
    RustupTargetAddCommand,
    RustupTargetRemoveCommand,
    RustupTargets,
    RustupToolchainInfo,
    RustupToolchainInstallCommand,
    RustupToolchainRemoveCommand,
    RustupToolchains,
    _rustup_shell,
    _toolchain_channel,
    _toolchain_matches,
)
from tests.simulated_host import SimulatedHost

# --- Host doubles -----------------------------------------------------------------


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell``, recording the shell it was given."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.last_shell: str | None = None

    async def run_shell(self, shell: str) -> str:
        self.last_shell = shell
        return self._stdout


class CountingShellHost(CannedShellHost):
    """Like ``CannedShellHost`` but records every shell, so a composing fact
    can be shown to issue exactly one."""

    def __init__(self, stdout: str):
        super().__init__(stdout)
        self.shells: list[str] = []

    async def run_shell(self, shell: str) -> str:
        self.shells.append(shell)
        return self._stdout


class FakeShellHost(Host):
    """Drives real ``Host.run_shell`` over a canned transport exit status."""

    def __init__(self, exit_status: int, stderr: str = ""):
        super().__init__(name="fake-shell")
        self.exit_status = exit_status
        self.stderr = stderr

    async def _run_shell(self, shell: str) -> SimpleNamespace:
        return SimpleNamespace(stdout="", stderr=self.stderr, exit_status=self.exit_status)


def _ctx(host: SimulatedHost) -> OpContext:
    """A prepare-phase context over a simulated host."""
    return OpContext(host=host, facts=FactCache(host, phase="prepare"))


# --- Pure private grammar helpers -------------------------------------------------


def test_toolchain_channel_requires_a_whole_leading_field():
    """The three named channels classify from the bare name or the
    ``<channel>-`` field prefix; a custom name that merely *starts* with the
    word stays ``custom`` (the tightened version of the design's bare
    ``startswith``), and versioned installs are ``custom`` too."""
    assert _toolchain_channel("stable") == "stable"
    assert _toolchain_channel("beta-x86_64-unknown-linux-gnu") == "beta"
    assert (
        _toolchain_channel("nightly-2026-05-01-x86_64-unknown-linux-gnu")
        == "nightly"
    )
    # ``nightly-builder`` continues the ``nightly-`` field, which is how
    # rustup itself would resolve the ambiguous name.
    assert _toolchain_channel("nightly-builder") == "nightly"
    assert _toolchain_channel("nightlyish") == "custom"
    assert _toolchain_channel("1.83.0-x86_64-unknown-linux-gnu") == "custom"
    assert _toolchain_channel("my-toolchain") == "custom"


def test_rustup_shell_prefixes_a_quoted_rustup_home():
    """The env-assignment prefix is ``shlex``-quoted, so a home carrying
    shell metacharacters names a directory rather than executing anything;
    without it the command stays bare."""
    assert _rustup_shell("rustup toolchain list") == "rustup toolchain list"
    assert (
        _rustup_shell("rustup toolchain list", rustup_home="/srv/rust")
        == "RUSTUP_HOME=/srv/rust rustup toolchain list"
    )
    hostile = "/srv/$(rm -rf /)"
    assert _rustup_shell("rustup", rustup_home=hostile) == (
        f"RUSTUP_HOME={shlex.quote(hostile)} rustup"
    )


def test_toolchain_matches_resolves_host_triple_boundary():
    """Short aliases match exact or triple-qualified names, never dated or
    partial-version lookalikes."""
    assert _toolchain_matches("stable", "stable")
    assert _toolchain_matches("stable", "stable-x86_64-unknown-linux-gnu")
    assert _toolchain_matches(
        "nightly-2026-05-01", "nightly-2026-05-01-x86_64-unknown-linux-gnu"
    )
    assert not _toolchain_matches(
        "nightly", "nightly-2026-05-01-x86_64-unknown-linux-gnu"
    )
    assert not _toolchain_matches("1.83", "1.83.0-x86_64-unknown-linux-gnu")
    assert not _toolchain_matches("beta", "nightly-x86_64-unknown-linux-gnu")


# --- Fact transport error surface and composition ---------------------------------


RUSTUP_OUTPUT = (
    "1.83.0-x86_64-unknown-linux-gnu\n"
    "nightly-x86_64-unknown-linux-gnu (active)\n"
    "stable-x86_64-unknown-linux-gnu (default)\n"
)


@pytest.mark.parametrize(
    ("fact_cls", "kwargs"),
    [
        (RustupToolchains, {}),
        (RustupDefaultToolchain, {}),
        (RustupTargets, {"toolchain": "nightly"}),
        (RustupComponents, {}),
    ],
)
async def test_facts_exit_127_raises_command_not_found(fact_cls, kwargs):
    """The bare ``rustup`` command exiting 127 raises ``CommandNotFoundError``
    (no ``requires_command`` gate; fact YAML cases cover non-127 tolerance)."""
    host = FakeShellHost(127, stderr="sh: rustup: command not found")
    with pytest.raises(CommandNotFoundError):
        await fact_cls.process(host, **kwargs)


async def test_rustup_default_toolchain_issues_one_listing():
    """The convenience fact composes ``RustupToolchains`` -- exactly one
    shell on the real transport, the project's ``ShortFactBase`` equivalent
    with no command of its own."""
    assert not hasattr(RustupDefaultToolchain, "COMMAND")
    host = CountingShellHost(RUSTUP_OUTPUT)
    assert await RustupDefaultToolchain.process(host) == (
        "stable-x86_64-unknown-linux-gnu"
    )
    assert host.shells == ["rustup toolchain list"]


# --- SimulatedHost fact seams -----------------------------------------------------


async def test_rustup_toolchains_reads_the_simulated_seam():
    """A SimulatedHost answers from its ``rustup_toolchains`` name ->
    is-default store, deriving the channel from the name so the store
    cannot contradict it; the default empty store reads ``{}``."""
    host = SimulatedHost(
        name="h",
        rustup_toolchains={"stable": True, "1.83.0-x86_64-unknown-linux-gnu": False},
    )
    assert await RustupToolchains.process(host) == {
        "1.83.0-x86_64-unknown-linux-gnu": {
            "default": False,
            "channel": "custom",
        },
        "stable": {"default": True, "channel": "stable"},
    }
    assert await RustupToolchains.process(SimulatedHost(name="h")) == {}


async def test_rustup_toolchains_seam_returns_copies():
    """Mutating a returned entry never touches the simulated state, so the
    seam hands back freshly built dicts; ``rustup_home`` cannot narrow a
    store that models the whole host (the ``GoInstalledSDKs`` rule)."""
    host = SimulatedHost(name="h", rustup_toolchains={"stable": True})
    toolchains = await RustupToolchains.process(host, rustup_home="/ignored")
    toolchains["stable"]["default"] = False
    toolchains["bogus"] = {"default": False, "channel": "custom"}
    assert await RustupToolchains.process(host) == {
        "stable": {"default": True, "channel": "stable"}
    }
    assert host.rustup_toolchains == {"stable": True}


async def test_rustup_default_toolchain_projects_the_seam():
    """On a SimulatedHost the answer is projected from the same
    ``rustup_toolchains`` store the sibling fact reads, so the two can
    never disagree; an unseeded host has no default."""
    host = SimulatedHost(
        name="h",
        rustup_toolchains={"nightly": False, "stable": True},
    )
    assert await RustupDefaultToolchain.process(host) == "stable"
    assert await RustupDefaultToolchain.process(SimulatedHost(name="h")) is None


async def test_rustup_targets_reads_the_simulated_seam():
    """The store is keyed by toolchain name, the empty string holding the
    *active* toolchain's targets -- what a request without ``toolchain``
    asks for; an unseeded toolchain reads ``[]``."""
    host = SimulatedHost(
        name="h",
        rustup_targets={
            "": ["wasm32-unknown-unknown"],
            "nightly": ["wasm32-unknown-unknown", "x86_64-unknown-linux-gnu"],
        },
    )
    assert await RustupTargets.process(host) == ["wasm32-unknown-unknown"]
    assert await RustupTargets.process(host, toolchain="nightly") == [
        "wasm32-unknown-unknown",
        "x86_64-unknown-linux-gnu",
    ]
    assert await RustupTargets.process(host, toolchain="beta") == []


async def test_rustup_targets_seam_returns_copies():
    """Mutating the returned list never touches the simulated store;
    ``rustup_home`` cannot narrow it (the ``GoInstalledSDKs`` rule)."""
    host = SimulatedHost(name="h", rustup_targets={"": ["x86_64-unknown-linux-gnu"]})
    targets = await RustupTargets.process(host, rustup_home="/ignored")
    targets.append("tampered")
    assert await RustupTargets.process(host) == ["x86_64-unknown-linux-gnu"]
    assert host.rustup_targets == {"": ["x86_64-unknown-linux-gnu"]}


async def test_rustup_components_reads_the_simulated_seam():
    """The ``rustup_targets`` keying, one store level down: toolchain name
    (empty string = active) -> installed component names; unseeded reads
    ``[]`` and the returned list is a copy."""
    host = SimulatedHost(
        name="h",
        rustup_components={"": ["clippy", "rustfmt"], "beta": ["llvm-tools-preview"]},
    )
    assert await RustupComponents.process(host) == ["clippy", "rustfmt"]
    assert await RustupComponents.process(host, toolchain="beta") == [
        "llvm-tools-preview"
    ]
    assert await RustupComponents.process(host, toolchain="nightly") == []
    components = await RustupComponents.process(host)
    components.append("tampered")
    assert await RustupComponents.process(host) == ["clippy", "rustfmt"]
    assert host.rustup_components == {"": ["clippy", "rustfmt"], "beta": ["llvm-tools-preview"]}


# --- gather_fact fan-out ------------------------------------------------------------


async def test_gather_fact_rustup_toolchains_fans_out():
    """Across a simulated fleet each host answers from its own seam store,
    keyed by host name."""
    host1 = SimulatedHost(name="web1", rustup_toolchains={"stable": True})
    host2 = SimulatedHost(name="web2")
    answers = await gather_fact([host1, host2], RustupToolchains)
    assert answers == {
        "web1": {"stable": {"default": True, "channel": "stable"}},
        "web2": {},
    }


async def test_gather_fact_default_toolchain_fans_out():
    """The composing fact fans out the same way, projecting each host's own
    default (or ``None``)."""
    host1 = SimulatedHost(name="web1", rustup_toolchains={"nightly": False, "stable": True})
    host2 = SimulatedHost(name="web2", rustup_toolchains={"1.83.0": True})
    answers = await gather_fact([host1, host2], RustupDefaultToolchain)
    assert answers == {"web1": "stable", "web2": "1.83.0"}


async def test_gather_fact_rustup_targets_forwards_arguments():
    """``gather_fact`` passes the ``toolchain`` through to every host's
    ``process``, the ``FactCache.get`` forwarding rule."""
    host1 = SimulatedHost(name="web1", rustup_targets={"nightly": ["wasm32-unknown-unknown"]})
    host2 = SimulatedHost(name="web2", rustup_targets={"nightly": ["wasm32-unknown-unknown"]})
    answers = await gather_fact([host1, host2], RustupTargets, "nightly")
    assert answers == {
        "web1": ["wasm32-unknown-unknown"],
        "web2": ["wasm32-unknown-unknown"],
    }


# --- Operation SimulatedHost seam dispatch and kwargs absorption ---------------------


async def test_rustup_seam_mutates_the_stores():
    """Each descriptor maps onto its store through ``send_command``: an
    install adds a non-default entry, ``rustup default`` moves the flag,
    target/component add seed the toolchain's row."""
    host = SimulatedHost(
        name="h", rustup_toolchains={"stable-x86_64-unknown-linux-gnu": True}
    )
    await send_command(
        host, RustupToolchainInstallCommand(toolchains=("nightly",))
    )
    assert host.rustup_toolchains == {
        "stable-x86_64-unknown-linux-gnu": True,
        "nightly-x86_64-unknown-linux-gnu": False,
    }
    await send_command(host, RustupDefaultCommand(toolchain="nightly"))
    assert host.rustup_toolchains == {
        "stable-x86_64-unknown-linux-gnu": False,
        "nightly-x86_64-unknown-linux-gnu": True,
    }
    await send_command(
        host, RustupTargetAddCommand(targets=("wasm32-unknown-unknown",), toolchain="nightly")
    )
    assert host.rustup_targets == {"nightly": ["wasm32-unknown-unknown"]}
    await send_command(host, RustupComponentAddCommand(components=("clippy",)))
    assert host.rustup_components == {"": ["clippy"]}


async def test_rustup_removal_seam_reconciles_stores():
    """Uninstalling a toolchain drops its targets and components rows too;
    a target/component remove shrinks just the named entry."""
    host = SimulatedHost(
        name="h",
        rustup_toolchains={"nightly-x86_64-unknown-linux-gnu": False},
        rustup_targets={"nightly": ["wasm32-unknown-unknown"]},
        rustup_components={"nightly": ["rustfmt"]},
    )
    await send_command(
        host, RustupTargetRemoveCommand(targets=("wasm32-unknown-unknown",), toolchain="nightly")
    )
    assert host.rustup_targets["nightly"] == []
    await send_command(
        host, RustupComponentRemoveCommand(components=("rustfmt",), toolchain="nightly")
    )
    assert host.rustup_components["nightly"] == []
    await send_command(
        host, RustupToolchainRemoveCommand(toolchains=("nightly",))
    )
    assert "nightly-x86_64-unknown-linux-gnu" not in host.rustup_toolchains
    assert "nightly" not in host.rustup_targets
    assert "nightly" not in host.rustup_components


@pytest.mark.parametrize(
    ("op_func", "call_kwargs"),
    [
        (rustup.toolchains, {"toolchains": "stable"}),
        (rustup.targets, {"targets": "wasm32-unknown-unknown"}),
        (rustup.components, {"components": "clippy"}),
    ],
)
async def test_rustup_operations_absorb_unknown_kwargs(op_func, call_kwargs):
    """``**kwargs`` absorbs pyinfra-style globals on all three operations."""
    host = SimulatedHost(name="h")
    ctx = _ctx(host)
    commands = [
        c async for c in op_func(ctx, **call_kwargs, ignore=True, quote=False)
    ]
    assert len(commands) == 1


# --- End-to-end run convergence and exports -----------------------------------------


INVENTORY = [
    {"host": "h", "family": "Ubuntu", "connection": {"address": "127.0.0.1", "username": "u"}}
]


def toolchains_deploy(host):
    yield op(
        rustup.toolchains,
        name="Install toolchains",
        toolchains=("stable", "nightly"),
        profile="minimal",
        default="stable",
    )


async def test_rustup_toolchains_end_to_end_converges():
    """The dry run plans without sending, the applied run installs and marks
    the default, and the second pass reports no change."""
    host = SimulatedHost(name="h")

    def factory(entry: dict) -> SimulatedHost:
        return host

    plans, dry_report, _hosts = await run(
        INVENTORY, toolchains_deploy, host_factory=factory, dry=True
    )
    assert dry_report is None
    assert plans["h"][0].changed
    assert host.rustup_toolchains == {}  # a dry run sends nothing

    _plans, report, _hosts = await run(
        INVENTORY, toolchains_deploy, host_factory=factory
    )
    log = format_log(report, show_commands=True)
    assert "$ rustup toolchain install stable nightly --profile=minimal" in log
    assert "$ rustup default stable" in log
    assert host.rustup_toolchains == {
        "stable-x86_64-unknown-linux-gnu": True,
        "nightly-x86_64-unknown-linux-gnu": False,
    }

    plans2, _report2, _hosts = await run(
        INVENTORY, toolchains_deploy, host_factory=factory
    )
    assert not plans2["h"][0].changed


def test_rustup_module_exports():
    """The package re-exports the facts, the three operations and their
    descriptors, so ``rustup.RustupToolchains`` and ``rustup.toolchains``
    resolve; the top-level package makes ``from reemote import
    RustupToolchains`` and the descriptor names work and keeps the
    ``rustup`` namespace importable, but no operation function leaks to the
    top level."""
    assert rustup.RustupToolchains is RustupToolchains
    assert rustup.RustupToolchainInfo is RustupToolchainInfo
    assert rustup.RustupDefaultToolchain is RustupDefaultToolchain
    assert rustup.RustupTargets is RustupTargets
    assert rustup.RustupComponents is RustupComponents
    assert rustup.toolchains.__name__ == "toolchains"
    assert rustup.targets.__name__ == "targets"
    assert rustup.components.__name__ == "components"
    assert rustup.RustupToolchainInstallCommand is RustupToolchainInstallCommand
    assert rustup.RustupDefaultCommand is RustupDefaultCommand
    assert rustup.rustup.RustupToolchains is RustupToolchains
    import reemote

    assert reemote.rustup is rustup
    for name in (
        "RustupComponentAddCommand",
        "RustupComponentRemoveCommand",
        "RustupComponents",
        "RustupDefaultCommand",
        "RustupDefaultToolchain",
        "RustupTargetAddCommand",
        "RustupTargetRemoveCommand",
        "RustupTargets",
        "RustupToolchainInfo",
        "RustupToolchainInstallCommand",
        "RustupToolchainRemoveCommand",
        "RustupToolchains",
        "rustup",
    ):
        assert name in reemote.__all__
        assert getattr(reemote, name) is not None
    # The operation functions are reached through their namespace only.
    for name in ("toolchains", "targets", "components"):
        assert name not in reemote.__all__
