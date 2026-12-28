# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Pytest-only coverage for netplan beyond the YAML fixture leaves.

Comprehensive fact and operation behaviour lives in native fixture leaves under
``tests/fixtures/modules/netplan/`` (``NetplanConfig``, ``NetplanRenderer``,
``NetplanFiles``, ``NetplanFile``, ``config``, ``absent`` and ``apply``), which
pin exact commands, command quoting, stubbed ``NetplanFile`` reads, ``ctx.reason``
strings, body-time validation exceptions, elevation wrappers and op fact reads.

This file keeps only what the fixture harness does not model: pure private
helpers and ``parse`` edge contracts, ``SimulatedHost`` seams and permission
modelling, privilege-unavailable and exit-127 ``CommandNotFoundError`` fact
outcomes, structural descriptor contracts, ``op()`` unhashable-argument and
unknown ``**kwargs`` guards, ``gather_fact`` fan-out, ``send_command`` seam
mutators, end-to-end ``run``/``run_prepare``/``run_apply``/``dry=True`` driver
integration and determinism guards, and public exports.
"""

import dataclasses
from collections.abc import Generator
from types import SimpleNamespace

import pytest

from reemote.core import (
    FactCache,
    OpContext,
    OperationRequest,
    UnhashableArgumentError,
    op,
)
from reemote.drivers import (
    DeterminismError,
    command_shell,
    format_log,
    format_plan,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import (
    CommandNotFoundError,
    Host,
    PrivilegeUnavailableError,
)
from reemote.modules import netplan
from reemote.modules.netplan.netplan import (
    NetplanApplyCommand,
    NetplanConfig,
    NetplanFile,
    NetplanFileInstallCommand,
    NetplanFileRemoveCommand,
    NetplanFiles,
    NetplanFileUploadCommand,
    NetplanGenerateCommand,
    NetplanRenderer,
    _dedent,
    _netplan_text,
    _spool_path,
    _yaml_node,
)
from tests.simulated_host import SimulatedHost

INVENTORY = [
    {"host": "web1", "family": "Ubuntu", "connection": {"key_path": "~/.ssh/id_ed25519"}},
    {"host": "web2", "family": "Ubuntu", "connection": {"key_path": "~/.ssh/id_ed25519"}},
]

_PATH = "/etc/netplan/60-eth0.yaml"
_OTHER = "/etc/netplan/50-cloud-init.yaml"
# The dest-derived spool (and its sha1-derived parent directory) ``config``
# uploads to -- one per managed file, always inside a /tmp subdirectory rather
# than at the top level of /tmp.
_SPOOL = _spool_path(_PATH)
_SPOOL_DIR = _SPOOL.rsplit("/", 1)[0]

_CONTENT = (
    "network:\n"
    "  version: 2\n"
    "  renderer: networkd\n"
    "  ethernets:\n"
    "    eth0:\n"
    "      dhcp4: false\n"
    "      addresses:\n"
    "      - 10.20.0.15/24\n"
)

# The merged document ``netplan get`` prints for that file -- the shape the
# seam holds: block style, mapping keys sorted, one item per sequence line.
_MERGED = (
    "network:\n"
    "  ethernets:\n"
    "    eth0:\n"
    "      addresses:\n"
    "      - 10.20.0.15/24\n"
    "      dhcp4: false\n"
    "  renderer: networkd\n"
    "  version: 2\n"
)


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell`` instead of connecting."""

    def __init__(self, stdout: str = ""):
        super().__init__(name="canned")
        self._stdout = stdout
        self.shells: list[str] = []

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        self.shells.append(shell)
        return self._stdout


class ProbeHost(Host):
    """Answers the two-tier read without a transport.

    ``run_shell_result`` (the cheap ``cmd || sudo -n cmd`` probe tier) returns
    the scripted record; ``run_shell_privileged_auto`` (the fallback tier)
    either returns its own canned stdout or raises, so a test can pin which of
    the three elevated outcomes -- content, refusal, no tool at all -- the read
    sees. Both record the shell they were handed.
    """

    def __init__(
        self,
        *,
        exit_status: int = 0,
        stdout: str = "",
        stderr: str = "",
        privileged_stdout: str | None = None,
        no_privilege_tool: bool = False,
    ):
        super().__init__(name="probe")
        self.probe = SimpleNamespace(exit_status=exit_status, stdout=stdout, stderr=stderr)
        self.privileged_stdout = privileged_stdout
        self.no_privilege_tool = no_privilege_tool
        self.probed: list[str] = []
        self.privileged: list[str] = []

    async def _run_shell(self, shell: str) -> SimpleNamespace:
        self.probed.append(shell)
        return self.probe

    async def run_shell_result(self, shell: str) -> SimpleNamespace:
        self.probed.append(shell)
        return self.probe

    async def run_shell_privileged_auto(self, shell: str) -> str:
        self.privileged.append(shell)
        if self.no_privilege_tool:
            raise PrivilegeUnavailableError(self.name, shell)
        return self.privileged_stdout or ""


async def materialize(host: Host, request: OperationRequest):
    """Run an operation against a fresh cache; return ``(ctx, commands)``."""
    ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
    commands = [cmd async for cmd in request.func(ctx, **request.kwargs)]
    return ctx, commands


# --- Helpers -------------------------------------------------------------------


def test_netplan_text_maps_every_empty_view_to_none():
    assert _netplan_text(["network:", "  version: 2"]) == "network:\n  version: 2"
    # An empty document -- no files, or nothing the generator would read.
    for empty in ("", "{}", "[]", "null", "  \n"):
        assert _netplan_text(empty.splitlines()) is None


def test_dedent_strips_the_common_indent_and_keeps_blank_rows():
    assert _dedent(["  a: 1", "    b: 2"]) == ["a: 1", "  b: 2"]
    assert _dedent(["- one", "- two"]) == ["- one", "- two"]
    assert _dedent([]) == []


def test_yaml_node_reads_scalars_through_a_dotted_path():
    assert _yaml_node(_MERGED, "network.renderer") == "networkd"
    assert _yaml_node(_MERGED, "network.version") == "2"
    # A quoted scalar loses its quotes, exactly as ``netplan get`` prints it bare.
    assert _yaml_node('a:\n  b: "x y"\n', "a.b") == "x y"


def test_yaml_node_returns_a_nested_block_dedented():
    # A mapping node re-indents at zero; the sequence netplan's own dump emits
    # (a dash at the key's own indentation) travels with it.
    assert _yaml_node(_MERGED, "network.ethernets") == (
        "eth0:\n  addresses:\n  - 10.20.0.15/24\n  dhcp4: false"
    )
    assert _yaml_node(_MERGED, "network.ethernets.eth0.addresses") == "- 10.20.0.15/24"


def test_yaml_node_absent_paths_read_as_none():
    assert _yaml_node(_MERGED, "network.wifi") is None
    assert _yaml_node(_MERGED, "ethernets.eth0") is None
    assert _yaml_node(_MERGED, "network.renderer.eth0") is None
    assert _yaml_node("", "network") is None


def test_yaml_node_skips_comments_and_blank_rows():
    text = "# cloud-init\n\nnetwork:\n  # renderer below\n  renderer: NetworkManager\n"
    assert _yaml_node(text, "network.renderer") == "NetworkManager"


# --- NetplanConfig -------------------------------------------------------------


async def test_netplan_config_seam_reads_the_merged_text():
    host = SimulatedHost(name="h", netplan_config=_MERGED)
    assert await NetplanConfig.process(host) == _MERGED.strip()


async def test_netplan_config_seam_empty_document_reads_as_none():
    # The unseeded default is the empty string -- no netplan configuration.
    host = SimulatedHost(name="h")
    assert await NetplanConfig.process(host) is None
    assert await NetplanConfig.process(host, "network.renderer") is None


async def test_netplan_config_seam_projects_a_keyed_read():
    host = SimulatedHost(name="h", netplan_config=_MERGED)
    assert await NetplanConfig.process(host, "network.renderer") == "networkd"
    assert await NetplanConfig.process(host, "network.ethernets.eth0") == (
        "addresses:\n- 10.20.0.15/24\ndhcp4: false"
    )
    assert await NetplanConfig.process(host, "network.missing") is None


# --- NetplanRenderer -----------------------------------------------------------


def test_netplan_renderer_parse_reduces_every_scalar_shape():
    assert NetplanRenderer.parse(["networkd"]) == "networkd"
    assert NetplanRenderer.parse(["- networkd"]) == "networkd"
    assert NetplanRenderer.parse(["'NetworkManager'"]) == "NetworkManager"
    # Only the first content row answers; an empty view answers None.
    assert NetplanRenderer.parse(["networkd", "extra"]) == "networkd"
    assert NetplanRenderer.parse([]) is None
    assert NetplanRenderer.parse(["{}"]) is None
    assert NetplanRenderer.parse(["", "  ", "# comment"]) is None


async def test_netplan_renderer_reads_through_the_config_seam():
    host = SimulatedHost(name="h", netplan_config=_MERGED)
    assert await NetplanRenderer.process(host) == "networkd"
    # A host whose config sets no renderer (netplan then defaults to networkd
    # on its own) reads as None -- the fact reports configuration, not guesses.
    bare = SimulatedHost(name="h", netplan_config="network:\n  version: 2\n")
    assert await NetplanRenderer.process(bare) is None


# --- NetplanFiles --------------------------------------------------------------


async def test_netplan_files_seam_projects_remote_files():
    host = SimulatedHost(
        name="h",
        remote_files={
            "/etc/netplan/50-cloud-init.yaml": b"network: {}\n",
            "/etc/netplan/60-eth0.yml": b"network: {}\n",
            # A nested tree and a non-YAML neighbour stay invisible, like
            # ``-maxdepth 1`` and the name filter keep them invisible to the shell.
            "/etc/netplan/sub/70-deep.yaml": b"network: {}\n",
            "/etc/netplan/README": b"no\n",
            "/etc/sysctl.conf": b"vm.swappiness = 10\n",
        },
    )
    assert await NetplanFiles.process(host) == [
        "/etc/netplan/50-cloud-init.yaml",
        "/etc/netplan/60-eth0.yml",
    ]
    assert await NetplanFiles.process(host, "/etc/sysctl.d") == []
    empty = SimulatedHost(name="h")
    assert await NetplanFiles.process(empty) == []


# --- NetplanFile ---------------------------------------------------------------


async def test_netplan_file_seam_reads_remote_files():
    host = SimulatedHost(name="h", remote_files={_PATH: _CONTENT.encode()})
    assert await NetplanFile.process(host, _PATH) == _CONTENT
    assert await NetplanFile.process(host, _OTHER) is None


async def test_netplan_file_unreadable_seam_re_reads_elevated():
    # A 0600 root-owned file (netplan's own permission) is invisible to a
    # non-root login user: the seam answers the same unreadable sentinel the real
    # transport's failed cat prints, so the elevated tier reads the store.
    host = SimulatedHost(
        name="h",
        connection={"username": "ubuntu"},
        remote_files={_PATH: _CONTENT.encode()},
        file_stats={
            _PATH: {"user": "root", "group": "root", "mode": 600, "size": len(_CONTENT)}
        },
    )
    assert host.login_can_read(_PATH) is False
    assert await NetplanFile.process(host, _PATH) == _CONTENT


async def test_netplan_file_without_any_privilege_tool_reads_absent():
    host = CannedShellHost(f"{NetplanFile.MARKER}\n{NetplanFile.UNREADABLE}\n")

    async def refused(shell: str) -> str:
        raise PrivilegeUnavailableError(host.name, shell)

    host.run_shell_privileged_auto = refused
    assert await NetplanFile.process(host, _PATH) is None


# --- Descriptors ---------------------------------------------------------------


def test_upload_command_is_a_non_shell_transfer():
    command = NetplanFileUploadCommand(content=_CONTENT, dest=_SPOOL)
    assert str(command) == f"scp <netplan conf> -> {_SPOOL}"
    assert not hasattr(command, "shell")


def test_descriptors_are_hashable_and_freeze():
    command = NetplanApplyCommand(use_try=True, timeout=30)
    assert hash(command) == hash(NetplanApplyCommand(use_try=True, timeout=30))
    with pytest.raises(dataclasses.FrozenInstanceError):
        command.timeout = 60  # type: ignore[misc]


# --- Facts through the driver --------------------------------------------------


async def test_gather_fact_fans_out_across_hosts():
    hosts = [
        SimulatedHost(name="web1", netplan_config=_MERGED),
        SimulatedHost(name="web2", netplan_config="network:\n  version: 2\n"),
    ]
    assert await gather_fact(hosts, NetplanRenderer) == {
        "web1": "networkd",
        "web2": None,
    }
    assert await gather_fact(hosts, NetplanConfig, "network.version") == {
        "web1": "2",
        "web2": "2",
    }


async def test_netplan_file_and_files_share_the_remote_files_store():
    host = SimulatedHost(name="h", remote_files={_PATH: _CONTENT.encode()})
    (path,) = await NetplanFiles.process(host)
    assert path == _PATH
    assert await NetplanFile.process(host, path) == _CONTENT


# --- config ------------------------------------------------------------------


async def test_config_reads_a_root_only_file_through_the_elevated_tier():
    # The convergence case that needs the two-tier read: a 0600 file the login
    # user cannot open still compares equal, so the re-run is a no-op.
    host = SimulatedHost(
        name="h",
        connection={"username": "ubuntu"},
        remote_files={_PATH: _CONTENT.encode()},
        file_stats={
            _PATH: {"user": "root", "group": "root", "mode": 600, "size": len(_CONTENT)}
        },
    )
    ctx, commands = await materialize(
        host, op(netplan.config, path=_PATH, content=_CONTENT, sudo=True)
    )
    assert not ctx.changed
    assert commands == []


def test_op_rejects_an_unhashable_content_argument():
    with pytest.raises(UnhashableArgumentError):
        op(netplan.config, path=_PATH, content={"network": 2})


async def test_config_installs_and_converges_through_the_seams():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host, op(netplan.config, path=_PATH, content=_CONTENT, sudo=True)
    )
    for cmd in commands:
        await send_command(host, cmd)
    assert host.remote_files[_PATH] == _CONTENT.encode()
    assert _SPOOL not in host.remote_files
    assert _SPOOL_DIR not in host.existing_files
    assert host.existing_files and _PATH in host.existing_files
    assert host.file_stats[_PATH]["mode"] == 600
    assert host.file_stats[_PATH]["user"] == "root"
    # Both file facts see the install, so the same request now plans no change.
    assert await NetplanFiles.process(host) == [_PATH]
    assert await NetplanFile.process(host, _PATH) == _CONTENT
    ctx, commands = await materialize(
        host, op(netplan.config, path=_PATH, content=_CONTENT, sudo=True)
    )
    assert not ctx.changed
    assert commands == []


# --- absent ------------------------------------------------------------------


async def test_absent_command_mutates_every_file_store():
    host = SimulatedHost(
        name="h",
        remote_files={_PATH: _CONTENT.encode(), _OTHER: b"network: {}\n"},
        existing_files={_PATH, _OTHER},
    )
    await send_command(host, NetplanFileRemoveCommand(path=_PATH))
    assert await NetplanFiles.process(host) == [_OTHER]
    assert await NetplanFile.process(host, _PATH) is None


async def test_absent_spares_a_file_it_cannot_read():
    # An unreadable-but-present file is what the elevated tier exists for: the
    # login user sees nothing, root sees the content, so removal is issued.
    host = SimulatedHost(
        name="h",
        connection={"username": "ubuntu"},
        remote_files={_PATH: _CONTENT.encode()},
        file_stats={
            _PATH: {"user": "root", "group": "root", "mode": 600, "size": len(_CONTENT)}
        },
    )
    ctx, commands = await materialize(host, op(netplan.absent, path=_PATH, sudo=True))
    assert ctx.changed
    assert commands == [NetplanFileRemoveCommand(path=_PATH)]


# --- Seam arms ---------------------------------------------------------------


async def test_unknown_descriptor_still_raises_in_the_simulation():
    host = SimulatedHost(name="h")
    with pytest.raises(TypeError):
        await send_command(host, NetplanConfig())  # a fact, not a command


# --- End-to-end: plan / apply / dry / lockstep / determinism -------------------------


def stage_and_apply(host: Host) -> Generator[OperationRequest]:
    """The example deploy: write one drop-in, then activate the stack."""
    yield op(
        netplan.config,
        name="Configure static IPv4",
        path=_PATH,
        content=_CONTENT,
        sudo=True,
    )
    yield op(netplan.apply, name="Apply netplan", sudo=True)


def empty_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts with no netplan state yet."""
    return SimulatedHost.from_inventory(entry)


async def test_deploy_runs_across_hosts_in_lockstep():
    plans, report, hosts = await run(
        INVENTORY, stage_and_apply, host_factory=empty_factory
    )
    assert [p.changed for p in plans["web1"]] == [True, True]
    assert "Configure static IPv4" in format_plan(plans)
    assert report is not None
    # Lockstep: both hosts run request 1 before either runs request 2.
    assert [e.name for e in report.log] == [
        "Configure static IPv4",
        "Configure static IPv4",
        "Apply netplan",
        "Apply netplan",
    ]
    log = format_log(report, show_commands=True)
    # The transfer is unprivileged (no sudo); install/generate/apply elevate.
    assert log.count(f"scp <netplan conf> -> {_SPOOL}") == 2
    assert log.count(f"$ sudo sh -c 'mkdir -p /etc/netplan && cp {_SPOOL}") == 2
    assert log.count("$ sudo netplan generate") == 2
    assert log.count("$ sudo netplan apply") == 2
    for host in hosts:
        assert host.remote_files[_PATH] == _CONTENT.encode()
        assert _SPOOL not in host.remote_files


async def test_second_deploy_pass_converges_the_write_but_still_applies():
    _plans, _report, hosts = await run(
        INVENTORY, stage_and_apply, host_factory=empty_factory
    )
    for host in hosts:
        _runtimes, plans2 = await run_prepare([host], stage_and_apply)
        # ``config`` is idempotent, ``apply`` is deliberately not.
        assert [p.changed for p in plans2[host.name]] == [False, True]


async def test_deploy_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, stage_and_apply, host_factory=empty_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.remote_files == {}


async def test_apply_try_window_reaches_the_transport():
    # The rollback variant is the one a risky change needs, so pin the exact
    # shell the deploy sends -- through the driver, not just the descriptor.
    def try_window(host: Host) -> Generator[OperationRequest]:
        yield op(
            netplan.apply, name="Apply carefully", use_try=True, timeout=45, sudo=True
        )

    inventory = [INVENTORY[0]]
    plans, report, _hosts = await run(inventory, try_window, host_factory=empty_factory)
    (planned,) = plans["web1"]
    assert command_shell(planned.commands[0]) == "netplan try --timeout 45"
    assert "$ sudo netplan try --timeout 45" in format_log(report, show_commands=True)


async def test_config_branching_on_live_state_raises_determinism_error():
    def live_branch(host: Host) -> Generator[OperationRequest]:
        yield op(
            netplan.config,
            name="Write",
            path=_PATH,
            content=_CONTENT,
            sudo=True,
            validate=False,
        )
        # The illegal branch: consult state the first write mutates.
        if _PATH in host.remote_files:
            yield op(netplan.apply, name="Apply", sudo=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], live_branch)
    assert [p.request.name for p in plans["h"]] == ["Write"]
    with pytest.raises(DeterminismError):
        await run_apply(runtimes, plans=plans)


# --- Exports ------------------------------------------------------------------------


def test_netplan_exports():
    import reemote
    from reemote.modules import netplan as namespace

    for symbol in (
        NetplanConfig,
        NetplanRenderer,
        NetplanFiles,
        NetplanFile,
        NetplanFileUploadCommand,
        NetplanFileInstallCommand,
        NetplanFileRemoveCommand,
        NetplanGenerateCommand,
        NetplanApplyCommand,
    ):
        assert getattr(namespace, symbol.__name__) is symbol
        assert getattr(reemote, symbol.__name__) is symbol
        assert symbol.__name__ in reemote.__all__
    # Operations stay namespace-only (never re-exported at the top level).
    for operation in ("config", "absent", "apply"):
        assert operation in namespace.__all__
        assert hasattr(namespace, operation)
        assert operation not in reemote.__all__
    assert "netplan" in reemote.__all__
    assert reemote.netplan is namespace


# --- Fixture-harness gap coverage -------------------------------------------


@pytest.mark.parametrize(
    ("fact_cls", "args"),
    [
        (NetplanConfig, ()),
        (NetplanRenderer, ()),
        (NetplanFiles, ()),
        (NetplanFile, (_PATH,)),
    ],
)
async def test_exit_127_missing_binary_raises_command_not_found(fact_cls, args):
    # Fact fixtures have no exception: support; pin exit-127 behaviour per fact.
    host = ProbeHost(exit_status=127, stderr="sh: netplan: not found")
    with pytest.raises(CommandNotFoundError):
        await fact_cls.process(host, *args)


@pytest.mark.parametrize("fact_cls", [NetplanConfig, NetplanRenderer])
async def test_config_facts_without_any_privilege_tool_read_none(fact_cls):
    # A host with no escalation tool answers None (unobservable), not a sentinel.
    host = ProbeHost(
        exit_status=1, stderr="Permission denied", no_privilege_tool=True
    )
    assert await fact_cls.process(host) is None


@pytest.mark.parametrize(
    ("func", "remote_files", "op_kwargs", "expected_commands"),
    [
        (netplan.config, {}, {"path": _PATH, "content": _CONTENT}, 3),
        (netplan.absent, {_PATH: _CONTENT.encode()}, {"path": _PATH}, 1),
        (netplan.apply, {}, {}, 1),
    ],
)
async def test_kwargs_absorb_an_unknown_argument(
    func, remote_files, op_kwargs, expected_commands
):
    host = SimulatedHost(name="h", remote_files=remote_files)
    ctx, commands = await materialize(
        host, op(func, **op_kwargs, extra_global="ignored")
    )
    assert ctx.changed
    assert len(commands) == expected_commands


# --- Edge-case regressions -----------------------------------------------------


@pytest.mark.parametrize(
    ("fact_cls", "expected"),
    [(NetplanConfig, "network:\n  version: 2"), (NetplanRenderer, "networkd")],
)
async def test_non_denial_stderr_trailing_newline_skips_privileged_fallback(
    fact_cls, expected
):
    # A trailing newline on stderr must not make `target != combined` fire.
    host = ProbeHost(
        exit_status=2,
        stdout=f"{expected}\n",
        stderr="warning: partial read\n",
        privileged_stdout="wrong fallback answer",
    )
    assert await fact_cls.process(host) == expected
    assert host.privileged == []


async def test_renderer_process_reduces_multiline_real_output_to_first_content_row():
    host = ProbeHost(stdout="# default renderer\n\n- 'NetworkManager'\n- networkd\n")
    assert await NetplanRenderer.process(host) == "NetworkManager"
    assert host.privileged == []
