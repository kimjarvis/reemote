# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline parser, operation, descriptor and simulated-transport tests for LXC."""

import shlex
from collections.abc import Generator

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
from reemote.modules import lxc
from reemote.modules.lxc.lxc import (
    LxcCommand,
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


async def materialize(host: Host, request: OperationRequest):
    ctx = OpContext(
        host=host,
        facts=FactCache(host, phase="test"),
        sudo=request.sudo.elevates(),
        su=request.su.elevates(),
        doas=request.doas.elevates(),
    )
    commands = [command async for command in request.func(ctx, **request.kwargs)]
    return ctx, commands


# --- Facts -------------------------------------------------------------------


def test_container_listing_parser_handles_headers_blank_and_multiple_addresses():
    output = """NAME STATE IPV4 AUTOSTART
web RUNNING 10.0.3.2 1

db STOPPED - 0
"""
    assert LxcContainers.parse(output.splitlines()) == {
        "web": {"state": "RUNNING", "ipv4": "10.0.3.2", "autostart": "1"},
        "db": {"state": "STOPPED", "ipv4": "-", "autostart": "0"},
    }
    assert LxcContainers.parse([]) == {}


async def test_container_listing_real_transport_uses_verified_one_line_flag():
    shell = LxcContainers.COMMAND
    host = CannedShellHost({shell: "web RUNNING 10.0.3.2 1\n"})
    assert await LxcContainers.process(host) == {
        "web": {"state": "RUNNING", "ipv4": "10.0.3.2", "autostart": "1"}
    }
    assert "--line-break" not in host.shells[0]


def test_container_info_parser_and_absent_container():
    assert LxcContainerInfo.parse(["Name: web", "State: RUNNING", "PID: 42", "IPV4: 10.0.3.2"]) == {
        "name": "web", "state": "RUNNING", "pid": "42", "ipv4": "10.0.3.2"
    }
    assert LxcContainerInfo.parse([]) is None


async def test_container_info_quotes_name_and_supports_elevated_reads():
    shell = "lxc-info -n web"
    host = CannedShellHost({shell: "Name: web\nState: RUNNING\n"})
    assert (await LxcContainerInfo.process(host, "web", sudo=True))["state"] == "RUNNING"
    assert host.privileged_shells == [(shell, True, False, False)]
    with pytest.raises(ValueError):
        LxcContainerInfo.command("-bad")


async def test_templates_parse_sorted_unique_and_missing_directory_is_empty():
    assert LxcTemplates.parse(["ubuntu\n", "download\n", "ubuntu\n", "\n"]) == [
        "download", "ubuntu"
    ]
    assert LxcTemplates.parse([]) == []
    host = CannedShellHost({LxcTemplates.COMMAND: ""})
    assert await LxcTemplates.process(host) == []


def test_config_path_falls_back_to_lib_lxc_default():
    assert LxcConfigPath.parse(["/home/user/share/lxc\n"]) == "/home/user/share/lxc"
    assert LxcConfigPath.parse([]) == "/var/lib/lxc"


def test_config_parser_preserves_values_and_ignores_comments():
    assert _parse_config("# comment\nlxc.net.0.type = veth\nlxc.env = A=B\n") == {
        "lxc.net.0.type": "veth", "lxc.env": "A=B"
    }


async def test_config_real_transport_uses_lxc_info_not_hardcoded_path():
    shell = "lxc-info -n web -c 'lxc.*'"
    host = CannedShellHost({shell: "lxc.net.0.type = veth\n"})
    assert await lxc.LxcConfig.process(host, "web") == {"lxc.net.0.type": "veth"}
    assert host.shells == [shell]


async def test_config_file_marker_distinguishes_absent_from_empty_and_keeps_newline():
    marker = "#reemote-lxc-config\n"
    assert LxcConfigFile.parse([marker]) == ""
    assert LxcConfigFile.parse([marker + "lxc.x = y\n"]) == "lxc.x = y\n"
    assert LxcConfigFile.parse([""]) is None
    shell = LxcConfigFile.command("web", "/srv/lxc")
    host = CannedShellHost({shell: marker + "lxc.x = y\n"})
    assert await LxcConfigFile.process(host, "web", "/srv/lxc") == "lxc.x = y\n"


async def test_config_file_read_wraps_the_compound_so_sudo_elevates_the_cat():
    # ``sudo`` and ``doas`` exec their command directly rather than through a
    # shell, so a bare ``test -e ... && { ...; }`` elevates only the leading
    # ``test`` and runs the ``cat`` -- the entire point of reading a ``0770``
    # root-owned container directory -- as the login user. The fact therefore
    # ships one ``sh -c`` composite, ending in ``|| true`` so a missing config
    # still reads as absence on the elevated tier.
    shell = LxcConfigFile.command("web", "/srv lxc")
    assert shell.startswith("sh -c ")
    inner = shlex.split(shell)[2]
    assert inner.startswith("test -e '/srv lxc/web/config' && {")
    assert inner.endswith("|| true")
    assert inner.count("/srv lxc/web/config") == 2
    marker = "#reemote-lxc-config\n"
    host = CannedShellHost({shell: marker + "lxc.x = y\n"})
    result = await LxcConfigFile.process(host, "web", "/srv lxc", sudo=True)
    assert result == "lxc.x = y\n"
    assert host.privileged_shells == [(shell, True, False, False)]


def test_snapshots_parser_skips_headers_blank_lines_and_the_no_snapshots_sentinel():
    assert LxcSnapshots.parse(["SNAP NAME\n", "snap0\n", "snap1\n", "\n"]) == ["snap0", "snap1"]
    # The real ``-L`` row is ``<name> (<path>) <timestamp>``, and an empty container
    # prints the literal ``No snapshots`` on stdout with exit status 0 -- reading it
    # back as a snapshot named ``No`` would make a teardown loop destroy a snapshot
    # that cannot exist.
    assert LxcSnapshots.parse(
        ["snap0 (/var/lib/lxc/web-01/snaps) 2026:12:05 16:22:11\n"]
    ) == ["snap0"]
    assert LxcSnapshots.parse(["No snapshots\n"]) == []


async def test_all_simulated_seams_are_copied_and_elevation_selects_identity():
    host = seeded_host(content="lxc.x = y\n")
    host.lxc_containers["local"] = {"state": "STOPPED", "ipv4": "-", "autostart": "0"}
    host.lxc_templates.append("download")
    host.lxc_config_files["web"] = "local"
    containers = await LxcContainers.process(host, sudo=True)
    containers["web"]["state"] = "STOPPED"
    assert host.elevated_lxc_containers["web"]["state"] == "RUNNING"
    assert (await LxcContainers.process(host))["local"]["state"] == "STOPPED"
    assert await LxcContainerInfo.process(host, "web", sudo=True) == {"name": "web", "state": "RUNNING"}
    assert await LxcContainerInfo.process(host, "absent") is None
    assert await LxcTemplates.process(host, sudo=True) == []
    assert await LxcTemplates.process(host) == ["download"]
    assert await LxcConfigPath.process(host, sudo=True) == "/srv/lxc"
    assert await LxcConfigFile.process(host, "web", sudo=True) == "lxc.x = y\n"
    assert await LxcConfigFile.process(host, "web") == "local"
    assert await LxcSnapshots.process(host, "web", sudo=True) == ["snap0"]
    assert await gather_fact([host], LxcContainers) == {"node": {"local": host.lxc_containers["local"]}}


# --- Descriptors and transforms ---------------------------------------------


def test_lifecycle_and_create_descriptor_rendering():
    assert LxcCommand("start", "web").shell() == "lxc-start -n web"
    assert LxcCommand("stop", "web").shell() == "lxc-stop -n web"
    assert LxcCommand("destroy", "web").shell() == "lxc-destroy -n web"
    create = LxcCommand("create", "web", "download", ("-d", "debian", "-r", "bookworm"))
    assert shlex.split(create.shell()) == [
        "lxc-create", "-n", "web", "-t", "download", "--", "-d", "debian", "-r", "bookworm"
    ]
    assert command_shell(LxcCommand("start", "web"), sudo=True) == "sudo lxc-start -n web"


def test_attach_descriptor_passes_command_verbatim_and_numeric_uid():
    command = LxcCommand("attach", "web", command="id && cat /etc/os-release", as_user="1000")
    assert command.shell() == "lxc-attach -n web -u 1000 -- id && cat /etc/os-release"
    with pytest.raises(ValueError):
        LxcCommand("attach", "web", command="id", as_user="root; bad").shell()


def test_snapshot_descriptor_rendering():
    assert LxcCommand("snapshot", "web").shell() == "lxc-snapshot -n web"
    assert LxcCommand(
        "snapshot", "web", snapshot_name="snap0", present=False
    ).shell() == "lxc-snapshot -n web -d snap0"
    assert LxcCommand(
        "snapshot", "web", snapshot_name="ignored-on-create"
    ).shell() == "lxc-snapshot -n web"


def test_spool_upload_rendering_and_deterministic_install():
    dest = "/srv/lxc dir/web/config"
    spool = _config_spool_path(dest)
    assert spool == _config_spool_path(dest)
    assert spool != _config_spool_path("/srv/lxc/db/config")
    assert spool.startswith("/tmp/reemote-lxc-config-")
    upload = LxcConfigUploadCommand("lxc.x = y\n", spool)
    assert str(upload) == f"scp LXC config -> {spool}"
    assert command_shell(upload, sudo=True) == str(upload)
    install = LxcConfigInstallCommand(spool, dest)
    inner = shlex.split(install.shell())[2]
    assert "cp" in inner and "chmod 0644" in inner and "rm -rf" in inner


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


# --- Operations --------------------------------------------------------------


async def test_container_create_with_config_and_start():
    host = SimulatedHost(name="node")
    host.elevated_lxc_config_path = "/srv/lxc"
    ctx, commands = await materialize(host, op(
        lxc.container, container_name="web", template="download",
        template_args=("-d", "debian"), config=("lxc.env=A=B",), sudo=True,
    ))
    assert ctx.changed
    assert [type(command) for command in commands] == [
        LxcCommand, LxcConfigUploadCommand, LxcConfigInstallCommand, LxcCommand
    ]
    assert commands[0].shell() == "lxc-create -n web -t download -- -d debian"
    assert commands[2].dest == "/srv/lxc/web/config"
    assert commands[-1].shell() == "lxc-start -n web"


async def test_container_existing_noop_absent_noop_and_destroy_running():
    host = seeded_host(content="lxc.env = A=B\n")
    ctx, commands = await materialize(host, op(
        lxc.container, container_name="web", config=("lxc.env=A=B",), sudo=True,
    ))
    assert not ctx.changed and commands == []
    ctx, commands = await materialize(host, op(lxc.container, container_name="db", present=False, sudo=True))
    assert not ctx.changed and commands == []
    ctx, commands = await materialize(host, op(lxc.container, container_name="web", present=False, sudo=True))
    assert ctx.changed
    assert [command.shell() for command in commands] == ["lxc-stop -n web", "lxc-destroy -n web"]


async def test_container_stop_and_config_drift_custom_lxcpath():
    host = seeded_host(content="lxc.env = old\n")
    ctx, commands = await materialize(host, op(
        lxc.container, container_name="web", running=False,
        config=("lxc.env=new",), sudo=True,
    ))
    assert ctx.changed
    assert commands[-1].shell() == "lxc-stop -n web"
    assert commands[-2].dest == "/srv/lxc/web/config"


async def test_container_unknown_kwargs_are_absorbed_and_bad_config_rejected():
    host = seeded_host()
    ctx, _ = await materialize(host, op(lxc.state, container_name="web", ignored=True, sudo=True))
    assert not ctx.changed
    with pytest.raises(ValueError, match="invalid LXC config"):
        await materialize(host, op(lxc.container, container_name="web", config=("bad=x",), sudo=True))


async def test_state_start_stop_restart_and_missing_container():
    host = seeded_host(state="STOPPED")
    ctx, commands = await materialize(host, op(lxc.state, container_name="web", sudo=True))
    assert ctx.changed and [c.shell() for c in commands] == ["lxc-start -n web"]
    ctx, commands = await materialize(host, op(lxc.state, container_name="web", running=False, sudo=True))
    assert not ctx.changed and commands == []
    host.elevated_lxc_containers["web"]["state"] = "RUNNING"
    ctx, commands = await materialize(host, op(lxc.state, container_name="web", restart=True, sudo=True))
    assert [c.shell() for c in commands] == ["lxc-stop -n web", "lxc-start -n web"]
    with pytest.raises(ValueError, match="does not exist"):
        await materialize(host, op(lxc.state, container_name="missing", sudo=True))


async def test_config_update_remove_restart_and_noops():
    host = seeded_host(content="# keep\nlxc.env = old\nlxc.x = y\n")
    ctx, commands = await materialize(host, op(
        lxc.config, container_name="web", options=("lxc.env=new",), sudo=True,
    ))
    assert ctx.changed and isinstance(commands[0], LxcConfigUploadCommand)
    assert commands[0].content == "# keep\nlxc.env = new\nlxc.x = y\n"
    host.elevated_lxc_config_files["web"] = "# keep\nlxc.env = new\nlxc.x = y\n"
    ctx, commands = await materialize(host, op(
        lxc.config, container_name="web", options=("lxc.env=new",), sudo=True,
    ))
    assert not ctx.changed and commands == []
    ctx, commands = await materialize(host, op(
        lxc.config, container_name="web", options=("lxc.x=",), present=False, restart=True, sudo=True,
    ))
    assert ctx.changed and len(commands) == 4
    assert commands[-1].shell() == "lxc-start -n web"
    with pytest.raises(ValueError, match="does not exist"):
        await materialize(host, op(lxc.config, container_name="missing", options=("lxc.x=y",), sudo=True))


async def test_attach_is_stateless_and_validates_uid():
    host = SimulatedHost(name="node")
    ctx, commands = await materialize(host, op(
        lxc.attach, container_name="web", command="id", as_user="1000", sudo=True,
    ))
    assert ctx.changed and len(commands) == 1
    assert commands[0].shell() == "lxc-attach -n web -u 1000 -- id"
    with pytest.raises(ValueError, match="numeric UID"):
        await materialize(host, op(lxc.attach, container_name="web", command="id", as_user="root"))


async def test_snapshot_auto_create_idempotent_remove_and_validation():
    host = seeded_host()
    ctx, commands = await materialize(host, op(lxc.snapshot, container_name="web", sudo=True))
    assert ctx.changed and commands[0].shell() == "lxc-snapshot -n web"
    ctx, commands = await materialize(host, op(
        lxc.snapshot, container_name="web", snapshot_name="snap0", present=False, sudo=True,
    ))
    assert ctx.changed and commands[0].shell() == "lxc-snapshot -n web -d snap0"
    host.elevated_lxc_snapshots["web"] = []
    ctx, commands = await materialize(host, op(
        lxc.snapshot, container_name="web", snapshot_name="snap0", present=False, sudo=True,
    ))
    assert not ctx.changed and commands == []
    with pytest.raises(ValueError, match="required"):
        await materialize(host, op(lxc.snapshot, container_name="web", present=False, sudo=True))


# --- Simulation and end-to-end -------------------------------------------------


async def test_simulated_lifecycle_config_and_snapshot_mutations():
    host = SimulatedHost(name="node")
    for command in (
        LxcCommand("create", "web"),
        LxcCommand("start", "web"),
        LxcConfigUploadCommand("lxc.env = A=B\n", _config_spool_path("/var/lib/lxc/web/config")),
        LxcConfigInstallCommand(_config_spool_path("/var/lib/lxc/web/config"), "/var/lib/lxc/web/config"),
        LxcCommand("snapshot", "web", snapshot_name="ignored-on-create"),
        LxcCommand("snapshot", "web", snapshot_name="snap0", present=False),
        LxcCommand("stop", "web"),
        LxcCommand("destroy", "web"),
    ):
        await send_command(host, command, sudo=True, su=False, doas=False)
    assert host.elevated_lxc_containers == {}
    assert host.elevated_lxc_configs == {}
    assert host.elevated_lxc_snapshots == {}


async def test_end_to_end_create_configure_then_repeat_is_noop():
    host = SimulatedHost(name="node")

    def deploy(_host: Host) -> Generator[OperationRequest]:
        yield op(lxc.container, name="Create web", container_name="web", config=("lxc.env=A=B",), sudo=True)

    inventory = [{"host": "node", "family": "Ubuntu", "connection": {}}]
    plans, report, _ = await run(inventory, deploy, host_factory=lambda entry: host, dry=True)
    assert plans["node"][0].changed
    assert report is None
    assert host.elevated_lxc_containers == {}
    plans, report, _ = await run(inventory, deploy, host_factory=lambda entry: host)
    assert report is not None
    assert host.elevated_lxc_containers["web"]["state"] == "RUNNING"
    assert host.elevated_lxc_configs["web"] == {"lxc.env": "A=B"}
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
