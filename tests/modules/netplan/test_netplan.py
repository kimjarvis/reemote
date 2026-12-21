# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the netplan module: facts, descriptors and operations.

Covers ``reemote.modules.netplan.netplan``: the private helpers
(`_netplan_text`'s empty-view mapping, ``_dedent``/``_yaml_node``'s dotted-path
projection of merged YAML); the four facts (``NetplanConfig`` whole/keyed reads,
``NetplanRenderer``, ``NetplanFiles``, ``NetplanFile``) across their seam reads,
their command rendering and their two-tier elevated real reads -- including the
denied probe, the missing binary and the host with no escalation tool at all;
the five typed descriptors (every ``sh -c`` chain shape, the non-shell
transfer's ``__str__``); the ``config``/``absent``/``apply`` operations
(idempotence against the seams, every option branch, each argument validation,
seam mutation and the end-to-end plan/apply/dry/lockstep and determinism
guards); and the exports.
"""

import dataclasses
import shlex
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


async def drain(generator) -> list:
    """Collect an async generator's yields (for a direct-call validation test)."""
    return [item async for item in generator]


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


def test_netplan_config_command_quotes_the_key():
    assert NetplanConfig.command() == "netplan get || sudo -n netplan get"
    assert NetplanConfig.command("network.renderer") == (
        "netplan get network.renderer || sudo -n netplan get network.renderer"
    )
    # A metacharacter-bearing key stays a literal lookup, never executed.
    assert NetplanConfig.command("a;rm -rf /") == (
        "netplan get 'a;rm -rf /' || sudo -n netplan get 'a;rm -rf /'"
    )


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


async def test_netplan_config_real_transport_reads_the_probe_tier():
    host = ProbeHost(stdout="network:\n  version: 2\n")
    assert await NetplanConfig.process(host) == "network:\n  version: 2"
    assert host.probed == ["netplan get || sudo -n netplan get"]
    assert host.privileged == []


async def test_netplan_config_denied_probe_falls_back_to_privileged_read():
    host = ProbeHost(
        exit_status=1,
        stderr="Error: open /etc/netplan/01-netcfg.yaml: Permission denied\n",
        privileged_stdout="network:\n  version: 2\n",
    )
    assert await NetplanConfig.process(host) == "network:\n  version: 2"
    assert host.privileged == ["netplan get"]


async def test_netplan_config_missing_binary_raises():
    host = ProbeHost(exit_status=127, stderr="sh: netplan: not found\n")
    with pytest.raises(CommandNotFoundError):
        await NetplanConfig.process(host)


async def test_netplan_config_without_any_privilege_tool_reads_none():
    # The fallback is unobservable rather than refused: None, not a sentinel.
    host = ProbeHost(exit_status=1, stderr="a password is required")
    host.no_privilege_tool = True
    assert await NetplanConfig.process(host) is None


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


async def test_netplan_renderer_command_targets_the_dotted_key():
    assert NetplanRenderer.COMMAND == (
        "netplan get network.renderer || sudo -n netplan get network.renderer"
    )


async def test_netplan_renderer_real_transport_falls_back_elevated():
    host = ProbeHost(exit_status=1, stderr="Permission denied")
    host.privileged_stdout = "- NetworkManager\n"
    assert await NetplanRenderer.process(host) == "NetworkManager"
    assert host.privileged == ["netplan get network.renderer"]


# --- NetplanFiles --------------------------------------------------------------


def test_netplan_files_command_lists_one_level():
    assert NetplanFiles.command() == (
        r"find /etc/netplan -maxdepth 1 -type f \( -name '*.yaml' -o -name '*.yml' \)"
        r" 2>/dev/null | sort"
    )
    assert NetplanFiles.command("/run/netplan").startswith("find /run/netplan ")
    assert NetplanFiles.command("/tmp/a b").startswith("find '/tmp/a b' ")


def test_netplan_files_parse_drops_blank_rows():
    assert NetplanFiles.parse(["/etc/netplan/50-a.yaml", "", "  "]) == [
        "/etc/netplan/50-a.yaml"
    ]
    assert NetplanFiles.parse([]) == []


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


async def test_netplan_files_real_transport_sorts_the_rows():
    host = CannedShellHost("/etc/netplan/70-b.yaml\n/etc/netplan/10-a.yaml\n")
    assert await NetplanFiles.process(host) == [
        "/etc/netplan/70-b.yaml",
        "/etc/netplan/10-a.yaml",
    ]
    assert len(host.shells) == 1


# --- NetplanFile ---------------------------------------------------------------


def test_netplan_file_command_self_wraps_for_elevation():
    command = NetplanFile.command(_PATH)
    # The whole read is one simple command: sudo/doas exec their argument
    # directly, so an unwrapped ``test -e ... && cat`` would elevate only the
    # leading test and read the 0600 file as the login user.
    assert command.startswith("sh -c ")
    inner = shlex.split(command)[2]
    assert inner == (
        f'test -e {_PATH} && {{ printf "{NetplanFile.MARKER}\\n"; '
        f'cat -- {_PATH} || printf "{NetplanFile.UNREADABLE}\\n"; }} || true'
    )
    # A path needing quotes stays quoted *inside* the wrapper.
    assert "'/etc/netplan/a b.yaml'" in NetplanFile.command("/etc/netplan/a b.yaml")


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


async def test_netplan_file_real_transport_marker_tiers():
    host = CannedShellHost(f"{NetplanFile.MARKER}\n{_CONTENT}")
    assert await NetplanFile.process(host, _PATH) == _CONTENT
    # No marker at all: the file is absent.
    absent = CannedShellHost("")
    assert await NetplanFile.process(absent, _PATH) is None

    unreadable = CannedShellHost(f"{NetplanFile.MARKER}\n{NetplanFile.UNREADABLE}\n")

    async def elevated(shell: str) -> str:
        elevated.calls.append(shell)
        return f"{NetplanFile.MARKER}\n{_CONTENT}"

    elevated.calls = []
    unreadable.run_shell_privileged_auto = elevated
    assert await NetplanFile.process(unreadable, _PATH) == _CONTENT
    assert elevated.calls == [NetplanFile.command(_PATH)]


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


def test_install_command_renders_the_whole_elevated_chain():
    shell = command_shell(
        NetplanFileInstallCommand(spool=_SPOOL, dest=_PATH, mode=600)
    )
    assert shell.startswith("sh -c ")
    inner = shell[len("sh -c ") :].strip("'")
    assert inner.split(" && ") == [
        "mkdir -p /etc/netplan",
        f"cp {_SPOOL} {_PATH}",
        "chmod 600 /etc/netplan/60-eth0.yaml",
        f"rm -rf {_SPOOL_DIR}",
    ]


def test_install_command_owner_steps_mirror_files_install():
    both = command_shell(
        NetplanFileInstallCommand(
            spool=_SPOOL, dest=_PATH, mode=600, user="root", group="netdev"
        )
    )
    assert "chown root:netdev" in both
    user_only = command_shell(
        NetplanFileInstallCommand(spool=_SPOOL, dest=_PATH, mode=600, user="root")
    )
    assert "chown root " in user_only and "chgrp" not in user_only
    group_only = command_shell(
        NetplanFileInstallCommand(spool=_SPOOL, dest=_PATH, mode=600, group="netdev")
    )
    assert "chgrp netdev" in group_only and "chown" not in group_only
    # chown precedes chmod, so a setuid bit requested in mode survives it.
    assert group_only.index("chmod") > group_only.index("cp")


def test_remove_generate_and_apply_shells():
    assert command_shell(NetplanFileRemoveCommand(path=_PATH)) == f"rm -f {_PATH}"
    assert command_shell(NetplanFileRemoveCommand(path="/etc/netplan/a b.yaml")) == (
        "rm -f '/etc/netplan/a b.yaml'"
    )
    assert command_shell(NetplanGenerateCommand()) == "netplan generate"
    assert command_shell(NetplanApplyCommand()) == "netplan apply"
    assert command_shell(NetplanApplyCommand(use_try=True, timeout=90)) == (
        "netplan try --timeout 90"
    )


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


async def test_config_installs_an_absent_file_and_validates():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, op(netplan.config, path=_PATH, content=_CONTENT, sudo=True)
    )
    assert ctx.changed
    assert ctx.reason == (
        f"netplan config {_PATH} is absent, will install, "
        "will validate with netplan generate"
    )
    assert commands == [
        NetplanFileUploadCommand(content=_CONTENT, dest=_SPOOL),
        NetplanFileInstallCommand(spool=_SPOOL, dest=_PATH, mode=600),
        NetplanGenerateCommand(),
    ]


async def test_config_no_ops_when_the_file_already_holds_the_content():
    # The whole-file idempotence model: the content is the state, and an
    # unchanged file yields nothing at all -- not even ``netplan generate``,
    # which is itself a (harmless) state change under /run.
    host = SimulatedHost(name="h", remote_files={_PATH: _CONTENT.encode()})
    ctx, commands = await materialize(
        host, op(netplan.config, path=_PATH, content=_CONTENT, sudo=True)
    )
    assert not ctx.changed
    assert ctx.reason == f"netplan config already up to date ({_PATH})"
    assert commands == []


async def test_config_rewrites_drifted_content_wholesale():
    host = SimulatedHost(
        name="h", remote_files={_PATH: b"network: {version: 3}\n"}
    )
    ctx, commands = await materialize(
        host, op(netplan.config, path=_PATH, content=_CONTENT)
    )
    assert ctx.changed
    assert ctx.reason.startswith(f"netplan config {_PATH} differs, will install")
    assert commands[0] == NetplanFileUploadCommand(content=_CONTENT, dest=_SPOOL)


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


async def test_config_validate_false_skips_the_generate_step():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host, op(netplan.config, path=_PATH, content=_CONTENT, validate=False)
    )
    assert [type(cmd) for cmd in commands] == [
        NetplanFileUploadCommand,
        NetplanFileInstallCommand,
    ]


async def test_config_carries_mode_and_owner_onto_the_install():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host,
        op(
            netplan.config,
            path=_PATH,
            content=_CONTENT,
            mode="0640",
            user="root",
            group="netdev",
            validate=False,
        ),
    )
    assert commands[1] == NetplanFileInstallCommand(
        spool=_SPOOL, dest=_PATH, mode=640, user="root", group="netdev"
    )


async def test_config_rejects_a_dict_content():
    # The proposal's ``data: dict`` shape is refused with a pointed message,
    # not silently dumped or hashed.
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
    with pytest.raises(TypeError, match="content: str"):
        await drain(netplan.config(ctx, path=_PATH, content={"network": {"version": 2}}))


def test_op_rejects_an_unhashable_content_argument():
    with pytest.raises(UnhashableArgumentError):
        op(netplan.config, path=_PATH, content={"network": 2})


async def test_config_rejects_a_non_octal_mode():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
    for bad in ("", "077x", "u+rw", "600.0"):
        with pytest.raises(ValueError, match="octal"):
            await drain(netplan.config(ctx, path=_PATH, content=_CONTENT, mode=bad))


async def test_config_refuses_a_path_netplan_would_never_read():
    # The generator globs ``*.yaml`` only, so a ``.yml`` (or extension-less)
    # target would stage a file that never takes effect.
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
    for path in (
        "/etc/netplan/60-eth0.yml",
        "/etc/netplan/60-eth0",
        "/etc/netplan/x.yaml.bak",
    ):
        with pytest.raises(ValueError, match=r"\*\.yaml"):
            await drain(netplan.config(ctx, path=path, content=_CONTENT))


async def test_config_kwargs_absorb_an_unknown_argument():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, op(netplan.config, path=_PATH, content=_CONTENT, extra_global="ignored")
    )
    assert ctx.changed
    assert len(commands) == 3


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


async def test_absent_removes_a_managed_file():
    host = SimulatedHost(name="h", remote_files={_PATH: _CONTENT.encode()})
    ctx, commands = await materialize(host, op(netplan.absent, path=_PATH, sudo=True))
    assert ctx.changed
    assert ctx.reason == f"netplan config {_PATH} present, will remove"
    assert commands == [NetplanFileRemoveCommand(path=_PATH)]


async def test_absent_is_a_no_op_for_a_missing_file():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, op(netplan.absent, path=_PATH, sudo=True))
    assert not ctx.changed
    assert ctx.reason == f"netplan config already absent ({_PATH})"
    assert commands == []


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


# --- apply -------------------------------------------------------------------


async def test_apply_always_yields_the_plain_apply():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, op(netplan.apply, sudo=True))
    assert ctx.changed
    assert ctx.reason == "netplan apply"
    assert commands == [NetplanApplyCommand()]
    # Stateless: a second run asks again, which is the point of a re-apply.
    _ctx2, commands2 = await materialize(host, op(netplan.apply, sudo=True))
    assert commands2 == commands


async def test_apply_try_variant_carries_the_timeout():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, op(netplan.apply, use_try=True, timeout=90, sudo=True)
    )
    assert ctx.reason == "netplan try (rollback after 90s)"
    assert command_shell(commands[0]) == "netplan try --timeout 90"


async def test_apply_rejects_a_non_positive_timeout():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
    for timeout in (0, -1):
        with pytest.raises(ValueError, match="positive"):
            await drain(netplan.apply(ctx, use_try=True, timeout=timeout))


async def test_apply_transfer_defaults_to_the_untried_form():
    # A deploy that does not ask for the rollback window gets the direct apply,
    # matching netplan's own default behaviour.
    assert command_shell(NetplanApplyCommand(use_try=False, timeout=1)) == "netplan apply"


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
