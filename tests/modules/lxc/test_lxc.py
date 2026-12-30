# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline seam, transport, descriptor and simulation tests for classic LXC.

Fact command strings, parsing and elevation output, and operation plan/no-op
commands, exact ``reason`` strings, body-time ``ValueError``s and op elevation
shells are covered by the native YAML fixture leaves under
``tests/fixtures/modules/lxc/`` (all 7 public facts and 5 public operations).
Remaining pytests cover what the fixture harness cannot express: SimulatedHost
seams/copy semantics and ``send_command`` mutators, ``run_shell_privileged``
flag forwarding and exit-127/privileged error propagation (fact fixtures have no
``exception:`` support), ``command()`` and lazy ``.shell()`` ``ValueError``s,
pure private helpers, descriptor/transfer string contracts, unknown
``**kwargs`` absorption, planning-time missing-tool fallback (the harness fixes
``planning=False``), ``gather_fact``, multi-step ``run``/``dry=True`` convergence
and ``format_log``, and public exports.
"""

import shlex
import subprocess
from collections.abc import Generator
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace

import pytest

import reemote
from reemote import (
    FactCache,
    Host,
    OpContext,
    OperationRequest,
    format_log,
    op,
    run,
)
from reemote.drivers import command_shell, gather_fact, send_command
from reemote.hosts import CommandError, CommandNotFoundError, PrivilegeError
from reemote.modules import lxc
from reemote.modules.lxc.lxc import (
    LxcCommand,
    LxcConfig,
    LxcConfigFile,
    LxcConfigInstallCommand,
    LxcConfigPath,
    LxcConfigUploadCommand,
    LxcContainerInfo,
    LxcContainers,
    LxcSnapshots,
    LxcTemplates,
    _config_spool_path,
    _parse_config,
    _transform_config,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Answer each read from a shell-keyed fixture without connecting."""

    def __init__(self, outputs: dict[str, str]):
        super().__init__(name="canned")
        self.outputs = outputs
        self.shells: list[str] = []
        self.privileged_shells: list[tuple[str, bool, bool, bool]] = []

    async def run_shell(self, shell: str) -> str:
        self.shells.append(shell)
        return self.outputs[shell]

    async def run_shell_privileged(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> str:
        self.privileged_shells.append((shell, sudo, su, doas))
        return self.outputs[shell]


class ShellResultHost(Host):
    """Feed raw exit records to the real ``run_shell``/``run_shell_privileged`` wrappers."""

    def __init__(self, *, exit_status: int, stderr: str = ""):
        super().__init__(name="stub", family="Ubuntu")
        self._exit_status = exit_status
        self._stderr = stderr

    async def _run_shell(self, shell: str) -> SimpleNamespace:
        return SimpleNamespace(exit_status=self._exit_status, stdout="", stderr=self._stderr)


def seeded_host(*, state: str = "RUNNING", content: str | None = None) -> SimulatedHost:
    host = SimulatedHost(name="node")
    host.elevated_lxc_containers["web"] = {
        "state": state, "ipv4": "10.0.3.2", "autostart": "1"
    }
    host.elevated_lxc_container_info["web"] = {"name": "web", "state": state}
    host.elevated_lxc_config_path = "/srv/lxc"
    host.elevated_lxc_config_files["web"] = content
    host.elevated_lxc_configs["web"] = _parse_config(content)
    host.elevated_lxc_snapshots["web"] = ["snap0"]
    return host


async def materialize(host: Host, request: OperationRequest, *, planning: bool = False):
    ctx = OpContext(
        host=host,
        facts=FactCache(host, phase="test"),
        planning=planning,
        sudo=request.sudo.elevates(),
        su=request.su.elevates(),
        doas=request.doas.elevates(),
    )
    commands = [command async for command in request.func(ctx, **request.kwargs)]
    return ctx, commands


# --- Fact transport, privilege routing and error propagation ------------------


def _fact_calls() -> list[tuple[type, tuple, str, str]]:
    marker = "#reemote-lxc-config\n"
    return [
        (LxcContainers, (), "web RUNNING 10.0.3.2 1", LxcContainers.COMMAND),
        (LxcContainerInfo, ("web",), "Name: web\nState: RUNNING\n", LxcContainerInfo.command("web")),
        (LxcTemplates, (), "ubuntu\n", LxcTemplates.COMMAND),
        (LxcConfigPath, (), "/var/lib/lxc\n", LxcConfigPath.COMMAND),
        (LxcConfig, ("web",), "lxc.x = y\n", LxcConfig.command("web")),
        (
            LxcConfigFile,
            ("web", "/srv/lxc"),
            marker + "lxc.x = y\n",
            LxcConfigFile.command("web", "/srv/lxc"),
        ),
        (LxcSnapshots, ("web",), "snap0\n", LxcSnapshots.command("web")),
    ]


@pytest.mark.parametrize(
    "flags", [{}, {"sudo": True}, {"su": True}, {"doas": True}], ids=["plain", "sudo", "su", "doas"]
)
async def test_facts_route_shells_and_privilege_flags_without_seams(flags: dict):
    expected = {
        "sudo": flags.get("sudo", False),
        "su": flags.get("su", False),
        "doas": flags.get("doas", False),
    }
    for fact_cls, args, output, shell in _fact_calls():
        host = CannedShellHost({shell: output})
        await fact_cls.process(host, *args, **flags)
        if expected["sudo"] or expected["su"] or expected["doas"]:
            assert host.shells == [], fact_cls.__name__
            assert host.privileged_shells == [
                (shell, expected["sudo"], expected["su"], expected["doas"])
            ]
        else:
            assert host.shells == [shell], fact_cls.__name__
            assert host.privileged_shells == []


@pytest.mark.parametrize(
    "fact_cls", [LxcContainerInfo, LxcConfig, LxcConfigFile, LxcSnapshots],
    ids=lambda cls: cls.__name__,
)
@pytest.mark.parametrize("bad_name", ["-bad", "bad name", "bad;rm", ""])
def test_fact_commands_reject_invalid_container_names(fact_cls, bad_name):
    with pytest.raises(ValueError, match="invalid LXC container name"):
        fact_cls.command(bad_name)


async def test_unprivileged_facts_raise_command_not_found_on_127():
    host = ShellResultHost(exit_status=127, stderr="lxc-ls: command not found")
    for fact_cls, args, _out, _shell in _fact_calls():
        with pytest.raises(CommandNotFoundError):
            await fact_cls.process(host, *args)


@pytest.mark.parametrize("kind", ["command", "privilege"])
async def test_privileged_facts_propagate_command_and_privilege_errors(kind: str):
    if kind == "command":
        host = ShellResultHost(exit_status=1, stderr="lxc-ls: internal error")
        expected = CommandError
    else:
        host = ShellResultHost(exit_status=1, stderr="sudo: a password is required\n")
        expected = PrivilegeError
    for fact_cls, args, _out, _shell in _fact_calls():
        with pytest.raises(expected):
            await fact_cls.process(host, *args, sudo=True)


def test_config_file_command_self_wraps_compound_for_elevation():
    # sudo/doas exec directly rather than via a shell: only a self-contained
    # ``sh -c`` payload elevates the ``cat`` as well as the ``test -e``.
    shell = LxcConfigFile.command("web", "/srv lxc")
    assert shell.startswith("sh -c ")
    inner = shlex.split(shell)[2]
    assert inner.startswith("test -e '/srv lxc/web/config' && {")
    assert inner.endswith("|| true")
    assert inner.count("'/srv lxc/web/config'") == 2


def test_lxc_config_command_reads_config_via_lxcpath_without_glob():
    # liblxc's lxc-info -c takes literal keys only (no 'lxc.*' glob); LxcConfig
    # must read the config file itself via a self-wrapped sh -c composite so
    # sudo/doas elevate both the lxc.lxcpath lookup and the cat.
    shell = LxcConfig.command("web")
    assert shell.startswith("sh -c ")
    parts = shlex.split(shell)
    assert parts[:2] == ["sh", "-c"] and len(parts) == 3
    inner = parts[2]
    assert "lxc-info" not in inner and "lxc.*" not in inner
    assert "lxc-config lxc.lxcpath" in inner
    assert "${p:-/var/lib/lxc}" in inner
    assert 'f="$p/web/config"' in inner and 'cat -- "$f"' in inner


# --- SimulatedHost seams, descriptors and pure helpers ------------------------


async def test_all_simulated_seams_are_copied_and_elevation_selects_identity():
    host = seeded_host(content="lxc.x = y\n")
    host.lxc_containers["local"] = {"state": "STOPPED", "ipv4": "-", "autostart": "0"}
    host.lxc_configs["web"] = {"lxc.local": "1"}
    host.lxc_templates.append("download")
    host.lxc_config_files["web"] = "local"
    containers = await LxcContainers.process(host, sudo=True)
    containers["web"]["state"] = "STOPPED"
    assert host.elevated_lxc_containers["web"]["state"] == "RUNNING"
    assert (await LxcContainers.process(host))["local"]["state"] == "STOPPED"
    assert await LxcContainerInfo.process(host, "web", sudo=True) == {"name": "web", "state": "RUNNING"}
    assert await LxcContainerInfo.process(host, "absent") is None
    assert await LxcTemplates.process(host, sudo=True) == []
    templates = await LxcTemplates.process(host)
    assert templates == ["download"]
    templates.append("mutated-copy")
    assert host.lxc_templates == ["download"]
    assert await LxcConfigPath.process(host, sudo=True) == "/srv/lxc"
    config = await LxcConfig.process(host, "web")
    assert config == {"lxc.local": "1"}
    config["lxc.local"] = "changed"
    assert host.lxc_configs["web"] == {"lxc.local": "1"}
    assert await LxcConfig.process(host, "web", sudo=True) == {"lxc.x": "y"}
    assert await LxcConfigFile.process(host, "web", sudo=True) == "lxc.x = y\n"
    assert await LxcConfigFile.process(host, "web") == "local"
    snapshots = await LxcSnapshots.process(host, "web", sudo=True)
    assert snapshots == ["snap0"]
    snapshots.append("mutated-copy")
    assert host.elevated_lxc_snapshots["web"] == ["snap0"]
    assert await gather_fact([host], LxcContainers) == {"node": {"local": host.lxc_containers["local"]}}


def test_lxc_command_descriptor_pure_contracts():
    assert LxcCommand("restart", "web").shell() == "lxc-restart -n web"
    cmd = LxcCommand("start", "web")
    assert hash(cmd) == hash(LxcCommand("start", "web"))
    assert len({cmd, LxcCommand("start", "web")}) == 1
    with pytest.raises(FrozenInstanceError):
        cmd.container_name = "other"  # type: ignore[misc]
    # Raised lazily inside .shell() during parse_commands, outside the fixture
    # harness's operation-collection try/except -- keep this in pytest.
    bad = LxcCommand("attach", "web", command="id", as_user="root; bad")
    with pytest.raises(ValueError, match="numeric UID"):
        bad.shell()


class _RecordingUploadHost:
    def __init__(self) -> None:
        self.shells: list[str] = []
        self.uploads: list[tuple[bytes, str]] = []

    async def run_shell(self, shell: str) -> str:
        self.shells.append(shell)
        return ""

    async def upload_file(self, stream, dest: str) -> None:
        self.uploads.append((stream.read(), dest))


async def test_config_upload_command_mkdirs_parent_and_uploads_bytes():
    upload = LxcConfigUploadCommand("lxc.x = y\n", "/tmp/lxc spool/config")
    host = _RecordingUploadHost()
    await upload.transfer(host)  # type: ignore[arg-type]
    assert host.shells == ["mkdir -p '/tmp/lxc spool'"]
    assert host.uploads == [(b"lxc.x = y\n", "/tmp/lxc spool/config")]


def test_spool_upload_rendering_and_deterministic_install():
    dest = "/srv/lxc dir/web/config"
    spool = _config_spool_path(dest)
    assert spool == _config_spool_path(dest)
    assert spool != _config_spool_path("/srv/lxc/db/config")
    assert spool.startswith("/tmp/reemote-lxc-config-")
    upload = LxcConfigUploadCommand("lxc.x = y\n", spool)
    assert str(upload) == f"scp LXC config -> {spool}"
    # Transfers ride the login scp channel and are never sudo/doas wrapped.
    assert command_shell(upload, sudo=True) == str(upload)


def test_config_transform_preserves_comments_order_and_fixpoint():
    current = "# keep\nlxc.net.0.type = veth\n\nlxc.env = old\n"
    pairs = (("lxc.env", "A=B"), ("lxc.net.0.type", "macvlan"))
    transformed = _transform_config(current, pairs, True)
    assert transformed == "# keep\nlxc.net.0.type = macvlan\n\nlxc.env = A=B\n"
    assert _transform_config(transformed, pairs, True) == transformed
    assert _transform_config(current, (("lxc.env", ""),), False) == "# keep\nlxc.net.0.type = veth\n\n"
    assert _transform_config(current, (("lxc.env", ""),), False) != current
    assert _transform_config("lxc.x = one\nlxc.x = two\n", (("lxc.x", "new"),), True) == "lxc.x = new\n"
    assert _transform_config("lxc.x = one\n", (("lxc.x", ""),), False) == ""
    assert _transform_config(None, (("lxc.x", "one"), ("lxc.x", "two")), True) == "lxc.x = two\n"


# --- Unknown **kwargs absorption ----------------------------------------------


@pytest.mark.parametrize(
    "operation, extra_kwargs",
    [
        (lxc.container, {"container_name": "web"}),
        (lxc.state, {"container_name": "web"}),
        (lxc.config, {"container_name": "web", "options": ("lxc.z=1",)}),
        (lxc.attach, {"container_name": "web", "command": "id"}),
        (lxc.snapshot, {"container_name": "web"}),
    ],
    ids=["container", "state", "config", "attach", "snapshot"],
)
async def test_operations_absorb_unknown_kwargs(operation, extra_kwargs):
    host = seeded_host(content="lxc.x = y\n")
    ctx, _commands = await materialize(host, op(operation, **extra_kwargs, future_flag=True, sudo=True))
    assert isinstance(ctx.reason, str) and ctx.reason


# --- Planning-time missing LXC tools (transport-raising hosts) ----------------


class _MissingLxcShellHost(Host):
    """Plain transport host without liblxc installed, for real fact reads."""

    def __init__(self, stderr: str, exit_status: int = 1):
        super().__init__(name="bare", family="Ubuntu")
        self._stderr = stderr
        self._exit_status = exit_status

    async def run_shell(self, shell: str) -> str:
        raise CommandNotFoundError(self.name, shell, 127, "command not found")

    async def run_shell_privileged(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> str:
        raise CommandError(self.name, f"sudo {shell}", self._exit_status, self._stderr)


async def test_container_planning_without_installed_tools_plans_create_config_and_start():
    host = _MissingLxcShellHost("sudo: 'lxc-ls': command not found\n")
    ctx, commands = await materialize(host, op(
        lxc.container, container_name="web", config=("lxc.env=A=B",), sudo=True,
    ), planning=True)
    assert ctx.changed
    assert [type(command) for command in commands] == [
        LxcCommand, LxcConfigUploadCommand, LxcConfigInstallCommand, LxcCommand
    ]
    assert commands[0].shell() == "lxc-create -n web -t download"
    assert commands[2].dest == "/var/lib/lxc/web/config"
    assert commands[-1].shell() == "lxc-start -n web"
    assert "LXC tools not installed yet at plan time" in ctx.reason


async def test_container_planning_unprivileged_127_assumes_no_containers():
    host = _MissingLxcShellHost("lxc-ls: command not found")
    ctx, commands = await materialize(host, op(
        lxc.container, container_name="web", template_args=("-d", "debian"),
    ), planning=True)
    assert ctx.changed
    assert [command.shell() for command in commands] == [
        "lxc-create -n web -t download -- -d debian", "lxc-start -n web"
    ]


async def test_container_missing_tools_still_fail_apply_and_unrelated_plan_errors():
    host = _MissingLxcShellHost("sudo: 'lxc-ls': command not found\n")
    with pytest.raises(CommandError):
        await materialize(host, op(lxc.container, container_name="web", sudo=True))

    denied = _MissingLxcShellHost("sudo: permission denied\n", exit_status=1)
    with pytest.raises(CommandError):
        await materialize(denied, op(lxc.container, container_name="web", sudo=True), planning=True)


class _LsPresentConfigFailsHost(_MissingLxcShellHost):
    """Answer ``lxc-ls`` normally but fail ``lxc-config`` with a given stderr."""

    async def _dispatch(self, shell: str) -> str:
        if "lxc-ls" in shell:
            return "web RUNNING 10.0.3.2 1"
        raise CommandError(self.name, shell, self._exit_status, self._stderr)

    async def run_shell(self, shell: str) -> str:
        return await self._dispatch(shell)

    async def run_shell_privileged(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> str:
        return await self._dispatch(shell)


async def test_container_config_path_command_error_reraises_when_not_missing_tool():
    # Unrelated failure during planning re-raises out of the LxcConfigPath read.
    denied = _LsPresentConfigFailsHost("sudo: permission denied", exit_status=1)
    with pytest.raises(CommandError):
        await materialize(denied, op(
            lxc.container, container_name="web", config=("lxc.env=A=B",),
        ), planning=True)
    # Even a 'command not found' stderr re-raises outside planning mode.
    absent_apply = _LsPresentConfigFailsHost("lxc-config: command not found", exit_status=1)
    with pytest.raises(CommandError):
        await materialize(absent_apply, op(
            lxc.container, container_name="web", config=("lxc.env=A=B",),
        ), planning=False)


# --- Simulation and end-to-end -------------------------------------------------


async def test_simulated_lifecycle_config_and_snapshot_mutations():
    host = SimulatedHost(name="node")
    dest = "/var/lib/lxc/web/config"
    spool = _config_spool_path(dest)

    await send_command(host, LxcCommand("create", "web"), sudo=True, su=False, doas=False)
    assert host.elevated_lxc_containers["web"]["state"] == "STOPPED"
    assert host.lxc_containers == {}  # elevated mutation leaves login store alone

    await send_command(host, LxcCommand("start", "web"), sudo=True, su=False, doas=False)
    assert host.elevated_lxc_containers["web"]["state"] == "RUNNING"

    await send_command(
        host, LxcConfigUploadCommand("lxc.env = A=B\n", spool), sudo=True, su=False, doas=False
    )
    assert host.remote_files[spool] == b"lxc.env = A=B\n"

    await send_command(
        host, LxcConfigInstallCommand(spool, dest), sudo=True, su=False, doas=False
    )
    assert spool not in host.remote_files
    assert host.elevated_lxc_config_files["web"] == "lxc.env = A=B\n"
    assert host.elevated_lxc_configs["web"] == {"lxc.env": "A=B"}

    await send_command(
        host, LxcCommand("snapshot", "web", snapshot_name="ignored-on-create"),
        sudo=True, su=False, doas=False,
    )
    assert host.elevated_lxc_snapshots["web"] == ["snap0"]

    await send_command(
        host, LxcCommand("snapshot", "web", snapshot_name="snap0", present=False),
        sudo=True, su=False, doas=False,
    )
    assert host.elevated_lxc_snapshots["web"] == []

    await send_command(host, LxcCommand("stop", "web"), sudo=True, su=False, doas=False)
    assert host.elevated_lxc_containers["web"]["state"] == "STOPPED"

    await send_command(host, LxcCommand("destroy", "web"), sudo=True, su=False, doas=False)
    assert host.elevated_lxc_containers == {}
    assert host.elevated_lxc_configs == {}
    assert host.elevated_lxc_snapshots == {}


def test_merge_install_command_preserves_template_lines_in_real_shell(tmp_path: Path):
    # Exercises the real ``sh -c`` + ``awk`` command (paths contain spaces) so
    # quoting and merge semantics are proven against /bin/sh, not just a seam.
    root = tmp_path / "lx c root"
    spool_dir = root / "spool dir"
    spool_dir.mkdir(parents=True)
    config_dir = root / "web dir"
    config_dir.mkdir()
    dest = config_dir / "config"
    spool = spool_dir / "config"
    template_text = (
        "# template header\n"
        "lxc.include = /usr/share/lxc/config/common.conf\n"
        "lxc.rootfs.path = dir:/var/lib/lxc/web/rootfs\n"
        "lxc.environment = OLD=1\n"
        "lxc.environment = OLD=2\n"
        "\n"
    )
    dest.write_text(template_text)
    pairs = (
        ("lxc.environment", "REEMOTE_DEMO=A=B"),
        ("lxc.uts.name", "web"),
    )
    upload_text = _transform_config(None, pairs, True)
    spool.write_text(upload_text)
    cmd = LxcConfigInstallCommand(str(spool), str(dest), merge=True)
    expected = _transform_config(template_text, pairs, True)

    subprocess.run(["sh", "-c", cmd.shell()], check=True, capture_output=True, text=True)
    assert dest.read_text() == expected
    assert "lxc.rootfs.path" in dest.read_text()
    assert "lxc.include" in dest.read_text()
    assert not spool_dir.exists()
    assert not Path(f"{dest}.reemote-tmp").exists()

    # Re-running the merge against the merged file reaches the same fixpoint.
    spool_dir.mkdir()
    spool.write_text(upload_text)
    subprocess.run(["sh", "-c", cmd.shell()], check=True, capture_output=True, text=True)
    assert dest.read_text() == expected
    assert not spool_dir.exists()


def test_merge_install_command_refuses_missing_dest(tmp_path: Path):
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    spool = spool_dir / "config"
    spool.write_text("lxc.uts.name = web\n")
    dest = tmp_path / "missing" / "config"
    cmd = LxcConfigInstallCommand(str(spool), str(dest), merge=True)
    result = subprocess.run(
        ["sh", "-c", cmd.shell()], capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert not dest.exists()
    assert not Path(f"{dest}.reemote-tmp").exists()


def test_merge_install_command_empty_spool_preserves_template(tmp_path: Path):
    # Only the first file (the spool) is keyed by FILENAME == ARGV[1]; an empty
    # spool must leave the template untouched instead of consuming it.
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir()
    spool = spool_dir / "config"
    spool.write_text("")
    dest = tmp_path / "config"
    template_text = (
        "# template header\n"
        "lxc.rootfs.path = dir:/var/lib/lxc/web/rootfs\n"
        "plain line without equals\n"
    )
    dest.write_text(template_text)
    cmd = LxcConfigInstallCommand(str(spool), str(dest), merge=True)
    subprocess.run(["sh", "-c", cmd.shell()], check=True, capture_output=True, text=True)
    assert dest.read_text() == template_text
    assert not spool_dir.exists()


async def test_simulated_merge_install_fails_when_config_missing():
    host = SimulatedHost(name="node")
    dest = "/var/lib/lxc/web/config"
    spool = _config_spool_path(dest)
    await send_command(
        host, LxcConfigUploadCommand("lxc.uts.name = web\n", spool),
        sudo=True, su=False, doas=False,
    )
    with pytest.raises(CommandError, match="simulated LXC container config missing"):
        await send_command(
            host, LxcConfigInstallCommand(spool, dest, merge=True),
            sudo=True, su=False, doas=False,
        )
    # The failed test -f leaves both the container config absent and the spool.
    assert "web" not in host.elevated_lxc_config_files
    assert dest not in host.remote_files
    assert host.remote_files[spool] == b"lxc.uts.name = web\n"


async def test_end_to_end_create_configure_then_repeat_is_noop():
    host = SimulatedHost(name="node")

    def deploy(_host: Host) -> Generator[OperationRequest]:
        yield op(
            lxc.container, name="Create web", container_name="web",
            config=("lxc.environment=A=B",), sudo=True,
        )

    inventory = [{"host": "node", "family": "Ubuntu", "connection": {}}]
    plans, report, _ = await run(inventory, deploy, host_factory=lambda entry: host, dry=True)
    assert plans["node"][0].changed
    assert report is None
    assert host.elevated_lxc_containers == {}
    plans, report, _ = await run(inventory, deploy, host_factory=lambda entry: host)
    assert report is not None
    assert host.elevated_lxc_containers["web"]["state"] == "RUNNING"
    # Template-written rootfs/include lines survive create-time config merge.
    assert host.elevated_lxc_configs["web"] == {
        "lxc.rootfs.path": "dir:/var/lib/lxc/web/rootfs",
        "lxc.include": "/usr/share/lxc/config/common.conf",
        "lxc.environment": "A=B",
    }
    assert "$ sudo lxc-start -n web" in format_log(report, show_commands=True)
    assert "scp LXC config ->" in format_log(report, show_commands=True)
    plans, report, _ = await run(inventory, deploy, host_factory=lambda entry: host)
    assert not plans["node"][0].changed
    assert report is not None


async def test_public_exports_are_complete():
    for name in lxc.lxc.__all__:
        assert hasattr(lxc, name)
    for name in ("LxcCommand", "LxcConfigUploadCommand", "LxcConfigInstallCommand", *[
        "LxcContainers", "LxcContainerInfo", "LxcTemplates", "LxcConfig", "LxcConfigPath",
        "LxcConfigFile", "LxcSnapshots", "LxcContainer",
    ]):
        assert name in reemote.__all__ and hasattr(reemote, name)
