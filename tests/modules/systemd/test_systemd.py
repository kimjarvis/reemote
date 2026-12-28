# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Remaining pytest coverage for the systemd module.

Pure parsing, command rendering and option-branch behavior are covered by the
YAML fixtures under ``tests/fixtures/modules/systemd/``; the tests here cover
what the fixture harness cannot model: SimulatedHost seams and their
copy-on-read/mutation semantics, ``gather_fact`` fan-out, private helpers
(``unit_name``, ``_load_root_scan``, ``_timer_unit_name``,
``_SystemdConfFile``, command descriptors and ``_spool_path``), structural
exports, manager-scope rejections routed through ``**kwargs`` (drop-in and
timer global scope), tuple-valued timer schedules, and the end-to-end
plan/apply/dry-run/lockstep/determinism runs. The per-unit/``service`` tests
were relocated from ``tests/modules/server/test_server.py`` alongside the
symbols themselves; ``server.wait_service``'s tests stay there.
"""

import hashlib
from collections.abc import Callable, Generator

import pytest

from reemote.core import FactCache, OpContext, OperationRequest, op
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
from reemote.hosts import Host
from reemote.modules import server, systemd
from reemote.modules.systemd.systemd import (
    SystemctlCommand,
    SystemdDependencies,
    SystemdEnabled,
    SystemdFailedUnits,
    SystemdFileInstallCommand,
    SystemdFileRemoveCommand,
    SystemdFileUploadCommand,
    SystemdNeedDaemonReload,
    SystemdServiceEnabled,
    SystemdServiceState,
    SystemdStatus,
    SystemdSystemState,
    SystemdSysusersCommand,
    SystemdTimers,
    SystemdTmpfilesCommand,
    SystemdUnitFiles,
    SystemdUnitProperties,
    SystemdUnitStatus,
    SystemdVersion,
    _load_root_scan,
    _spool_path,
    _SystemdConfFile,
    _timer_unit_name,
    unit_name,
)
from tests.simulated_host import SimulatedHost

INVENTORY = [
    {"host": "web1", "family": "Ubuntu", "connection": {"key_path": "~/.ssh/id_ed25519"}},
    {"host": "web2", "family": "Ubuntu", "connection": {"key_path": "~/.ssh/id_ed25519"}},
]


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell`` instead of connecting."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.shells: list[str] = []

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        self.shells.append(shell)
        return self._stdout


async def materialize(host: Host, request: OperationRequest):
    """Run an operation against a fresh cache; return ``(ctx, commands)``."""
    ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
    commands = [cmd async for cmd in request.func(ctx, **request.kwargs)]
    return ctx, commands


# --- Unit names and facts ----------------------------------------------------


def test_unit_name_appends_service_to_a_bare_name():
    assert unit_name("httpd") == "httpd.service"


def test_unit_name_keeps_a_known_suffix():
    assert unit_name("httpd.service") == "httpd.service"
    assert unit_name("logrotate.timer") == "logrotate.timer"


async def test_systemd_service_state_reads_the_simulated_seam():
    host = SimulatedHost(name="h", services={"httpd.service": "activating"})
    assert await SystemdServiceState.process(host, "httpd") == "activating"
    assert await SystemdServiceState.process(host, "nginx") is None


async def test_systemd_service_enabled_reads_the_simulated_seam():
    host = SimulatedHost(name="h", enabled_services={"httpd.service"})
    assert await SystemdServiceEnabled.process(host, "httpd")
    assert not await SystemdServiceEnabled.process(host, "nginx")


def load_packaged_unit(host: SimulatedHost, unit: str, root: str = "/usr/lib/systemd/system") -> None:
    """Give the simulated manager a unit file it has already loaded.

    Seeds both halves the ``SystemdNeedDaemonReload`` report reads -- the file
    on the simulated disk and the loaded state -- which is what switches the
    host's permissive staleness marking off, so a later install of an
    override at a higher-precedence root behaves like the real
    ``NeedDaemonReload=no`` answer of issue #75.
    """
    path = f"{root}/{unit}"
    host.remote_files[path] = b"[Unit]\n"
    host.existing_files.add(path)
    host.systemd_loaded_fragments[unit] = path


def test_systemd_need_daemon_reload_scan_walks_the_load_roots():
    # The roots in systemd's precedence order, and the two line markers the
    # parser splits the report on.
    scan = _load_root_scan()
    assert scan.index("/etc/systemd/system") < scan.index("/run/systemd/system") < scan.index(
        "/usr/local/lib/systemd/system"
    ) < scan.index("/usr/lib/systemd/system")
    assert 'printf "unit %s\\n"' in scan
    assert 'printf "dropin %s\\n"' in scan
    assert scan.endswith("done; done; true")
    # A ``--user`` manager has its own search path, and the scan follows it.
    user_scan = _load_root_scan(user_mode=True)
    assert (
        user_scan.index("/etc/systemd/user")
        < user_scan.index("/run/systemd/user")
        < user_scan.index("/usr/local/share/systemd/user")
        < user_scan.index("/usr/share/systemd/user")
        < user_scan.index("/usr/local/lib/systemd/user")
        < user_scan.index("/usr/lib/systemd/user")
    )
    assert "/usr/lib/systemd/system" not in user_scan


@pytest.mark.parametrize(
    ("fact", "args"),
    [
        (SystemdServiceState, ("httpd",)),
        (SystemdNeedDaemonReload, ("httpd",)),
        (SystemdStatus, ()),
        (SystemdEnabled, ()),
        (SystemdUnitProperties, ("httpd",)),
        (SystemdUnitStatus, ("httpd",)),
        (SystemdFailedUnits, ()),
        (SystemdTimers, ()),
        (SystemdSystemState, ()),
        (SystemdDependencies, ("httpd",)),
    ],
)
async def test_manager_facts_reject_global_scope(fact, args):
    with pytest.raises(TypeError):
        fact.command(*args, global_scope=True)
    with pytest.raises(TypeError):
        await fact.process(CannedShellHost(""), *args, global_scope=True)


@pytest.mark.parametrize(
    "manager_scope",
    [
        {"user_mode": True},
        {"machine": "m"},
        {"user_name": "u"},
    ],
)
async def test_global_unit_file_scope_rejects_manager_scope(manager_scope):
    with pytest.raises(ValueError):
        SystemdServiceEnabled.command("httpd", global_scope=True, **manager_scope)
    with pytest.raises(ValueError):
        SystemdUnitFiles.command(global_scope=True, **manager_scope)
    with pytest.raises(ValueError):
        await SystemdServiceEnabled.process(
            SimulatedHost(name="h"), "httpd", global_scope=True, **manager_scope
        )
    with pytest.raises(ValueError):
        await SystemdUnitFiles.process(
            SimulatedHost(name="h"), global_scope=True, **manager_scope
        )


def test_systemd_need_daemon_reload_parses_the_report():
    # Properties are read by key -- ``systemctl`` answers in its own (sorted)
    # order -- ``DropInPaths`` is one whitespace-separated line, and the
    # on-disk lines keep the order the shell printed them.
    assert SystemdNeedDaemonReload.parse(
        [
            "DropInPaths=/etc/systemd/system/httpd.service.d/limits.conf",
            "FragmentPath=/usr/lib/systemd/system/httpd.service",
            "NeedDaemonReload=no",
            "unit /etc/systemd/system/httpd.service",
            "dropin /etc/systemd/system/httpd.service.d/limits.conf",
            "dropin /run/systemd/system/httpd.service.d/extra.conf",
        ]
    ) == {
        "stale": False,
        "fragment": "/usr/lib/systemd/system/httpd.service",
        "loaded_dropins": ["/etc/systemd/system/httpd.service.d/limits.conf"],
        "units": ["/etc/systemd/system/httpd.service"],
        "disk_dropins": [
            "/etc/systemd/system/httpd.service.d/limits.conf",
            "/run/systemd/system/httpd.service.d/extra.conf",
        ],
    }


def test_systemd_need_daemon_reload_parses_an_unloadable_unit():
    # An absent ``systemctl`` prints nothing; a unit systemd cannot load
    # answers the three keys empty. Both read as nothing pending.
    empty = {
        "stale": False,
        "fragment": "",
        "loaded_dropins": [],
        "units": [],
        "disk_dropins": [],
    }
    assert SystemdNeedDaemonReload.parse([]) == empty
    assert SystemdNeedDaemonReload.parse(
        ["DropInPaths=", "FragmentPath=", "NeedDaemonReload=no"]
    ) == empty
    assert not SystemdNeedDaemonReload.pending(empty)


async def test_systemd_need_daemon_reload_reads_the_simulated_seam():
    host = SimulatedHost(name="h", systemd_reload_pending={"httpd.service"})
    assert await SystemdNeedDaemonReload.process(host, "httpd")
    assert not await SystemdNeedDaemonReload.process(host, "nginx")


async def test_systemd_need_daemon_reload_seam_sees_a_shadowing_override():
    # The offline reproduction of issue #75: with the loaded state modelled,
    # installing the override marks no staleness at all -- and the read is
    # still pending, because the library compares it against the disk.
    host = SimulatedHost(name="h", services={"varnish.service": "active"})
    load_packaged_unit(host, "varnish.service")
    assert not await SystemdNeedDaemonReload.process(host, "varnish")

    host.remote_files["/tmp/varnish-spool"] = b"[Service]\n"
    host.install_file("/tmp/varnish-spool", "/etc/systemd/system/varnish.service", 644)
    assert "varnish.service" not in host.systemd_reload_pending
    assert await SystemdNeedDaemonReload.process(host, "varnish")


async def test_systemd_need_daemon_reload_seam_sees_a_new_dropin():
    # A drop-in written beside the loaded one is the same shadow, in the
    # ``.d`` directory; the reload lands it and the next pass converges.
    host = SimulatedHost(
        name="h",
        systemd_loaded_fragments={"nginx.service": "/usr/lib/systemd/system/nginx.service"},
        systemd_loaded_dropins={"nginx.service": ["/etc/systemd/system/nginx.service.d/limits.conf"]},
    )
    for path in (
        "/usr/lib/systemd/system/nginx.service",
        "/etc/systemd/system/nginx.service.d/limits.conf",
    ):
        host.remote_files[path] = b"[Service]\n"
        host.existing_files.add(path)
    assert not await SystemdNeedDaemonReload.process(host, "nginx")

    dropin = "/etc/systemd/system/nginx.service.d/proxy.conf"
    host.remote_files[dropin] = b"[Service]\n"
    host.existing_files.add(dropin)
    assert await SystemdNeedDaemonReload.process(host, "nginx")

    await send_command(host, SystemctlCommand(action="daemon-reload"))
    assert host.systemd_loaded_dropins["nginx.service"] == sorted(
        [dropin, "/etc/systemd/system/nginx.service.d/limits.conf"]
    )
    assert not await SystemdNeedDaemonReload.process(host, "nginx")


# --- service -----------------------------------------------------------------


def test_systemctl_command_shell_rendering():
    assert SystemctlCommand(action="daemon-reload").shell() == "systemctl daemon-reload"
    assert (
        SystemctlCommand(action="start", unit="httpd.service").shell()
        == "systemctl start httpd.service"
    )
    assert command_shell(
        SystemctlCommand(action="enable", unit="httpd.service"), sudo=True
    ) == ("sudo systemctl enable httpd.service")


def test_systemctl_command_renders_global_scope_and_global_options():
    command = SystemctlCommand(
        action="enable",
        unit="httpd.service",
        global_scope=True,
        no_block=True,
        force=True,
    )
    assert command.shell() == (
        "systemctl --global --no-block --force enable httpd.service"
    )
    with pytest.raises(ValueError):
        SystemctlCommand(action="enable", global_scope=True, user_mode=True).shell()
    with pytest.raises(ValueError):
        SystemctlCommand(
            action="enable", unit="httpd.service", global_scope=True, now=True
        ).shell()


@pytest.mark.parametrize(
    "action",
    [
        "daemon-reload",
        "start",
        "stop",
        "restart",
        "reload",
        "reload-or-try-restart",
        "reset-failed",
    ],
)
def test_systemctl_command_rejects_global_runtime_actions(action):
    with pytest.raises(ValueError):
        SystemctlCommand(action=action, unit="httpd.service", global_scope=True).shell()


async def test_service_global_scope_manages_only_the_enable_state():
    host = SimulatedHost(name="h")
    options = {"global_scope": True, "no_block": True, "force": True}
    ctx, commands = await materialize(
        host,
        op(systemd.service, service="httpd", running=None, enabled=True, **options),
    )
    assert ctx.changed
    assert commands == [
        SystemctlCommand(action="enable", unit="httpd.service", **options)
    ]
    assert command_shell(commands[0]) == (
        "systemctl --global --no-block --force enable httpd.service"
    )

    await send_command(host, commands[0])
    ctx, commands = await materialize(
        host,
        op(systemd.service, service="httpd", running=None, enabled=True, **options),
    )
    assert not ctx.changed
    assert commands == []

    ctx, commands = await materialize(
        host,
        op(systemd.service, service="httpd", running=None, enabled=False, **options),
    )
    assert commands == [
        SystemctlCommand(action="disable", unit="httpd.service", **options)
    ]


def test_server_service_is_a_deprecated_alias():
    # The relocation keeps ``server.service`` as the very same function object.
    assert server.service is systemd.service
    assert server.SystemctlCommand is SystemctlCommand
    assert server.SystemdServiceState is SystemdServiceState
    assert server.SystemdServiceEnabled is SystemdServiceEnabled


async def test_service_daemon_reload_then_restart_a_shadowing_override():
    # Issue #75 end to end: the override a ``files.install`` wrote outranks the
    # packaged fragment the manager loaded, and ``NeedDaemonReload`` never
    # says yes to it. The request must still reload before restarting, and the
    # reload must land the override so the next pass converges (criterion 1 of
    # issue #50).
    host = SimulatedHost(name="h", services={"varnish.service": "active"})
    load_packaged_unit(host, "varnish.service")
    host.remote_files["/tmp/varnish-spool"] = b"[Service]\n"
    host.install_file("/tmp/varnish-spool", "/etc/systemd/system/varnish.service", 644)

    request = op(
        systemd.service,
        service="varnish",
        restarted=True,
        daemon_reload=True,
        sudo=True,
    )
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert commands == [
        SystemctlCommand(action="daemon-reload"),
        SystemctlCommand(action="restart", unit="varnish.service"),
    ]
    for cmd in commands:
        await send_command(host, cmd)
    assert host.systemd_loaded_fragments["varnish.service"] == (
        "/etc/systemd/system/varnish.service"
    )

    ctx, commands = await materialize(host, request)
    # ``restarted=True`` is a direction rather than a state, so the restart
    # still runs; what converges is the reload half -- the override is the
    # loaded fragment now, so no second ``daemon-reload`` is planned.
    assert commands == [SystemctlCommand(action="restart", unit="varnish.service")]


async def test_service_commands_mutate_the_simulated_host():
    host = SimulatedHost(name="h", services={"httpd.service": "inactive"})
    for cmd in (
        SystemctlCommand(action="start", unit="httpd.service"),
        SystemctlCommand(action="enable", unit="httpd.service"),
    ):
        await send_command(host, cmd)
    assert host.services == {"httpd.service": "active"}
    assert host.enabled_services == {"httpd.service"}
    await send_command(host, SystemctlCommand(action="stop", unit="httpd.service"))
    await send_command(host, SystemctlCommand(action="disable", unit="httpd.service"))
    assert host.services == {"httpd.service": "inactive"}
    assert host.enabled_services == set()


# --- SystemctlCommand rendering (scope + now) --------------------------------


def test_systemctl_command_renders_scope_and_now():
    # Defaults stay the plain system-scope rendering.
    assert SystemctlCommand(action="start", unit="httpd.service").shell() == (
        "systemctl start httpd.service"
    )
    assert SystemctlCommand(action="daemon-reload").shell() == "systemctl daemon-reload"
    # user / machine / user@machine / user@.host bases (the baseline _make_systemctl_cmd).
    assert SystemctlCommand(action="start", unit="httpd.service", user_mode=True).shell() == (
        "systemctl --user start httpd.service"
    )
    assert SystemctlCommand(
        action="start", unit="httpd.service", machine="testmachine"
    ).shell() == "systemctl --machine=testmachine start httpd.service"
    assert SystemctlCommand(
        action="start", unit="httpd.service", user_name="testuser"
    ).shell() == "systemctl --machine=testuser@.host start httpd.service"
    assert SystemctlCommand(
        action="start",
        unit="httpd.service",
        user_mode=True,
        machine="testmachine",
        user_name="testuser",
    ).shell() == "systemctl --user --machine=testuser@testmachine start httpd.service"
    # --now sits between the action and the unit.
    assert SystemctlCommand(action="enable", unit="httpd.service", now=True).shell() == (
        "systemctl enable --now httpd.service"
    )
    assert SystemctlCommand(action="disable", unit="httpd.service", now=True).shell() == (
        "systemctl disable --now httpd.service"
    )
    # The unit is shell-quoted; the scope base is not (the baseline interpolates it raw).
    assert SystemctlCommand(action="enable", unit="my-service; whoami.service").shell() == (
        "systemctl enable 'my-service; whoami.service'"
    )
    # Elevation prefixes the whole rendering.
    assert command_shell(
        SystemctlCommand(action="enable", unit="httpd.service", now=True), sudo=True
    ) == "sudo systemctl enable --now httpd.service"


def test_systemctl_command_is_hashable_and_value_equal_with_scope():
    a = SystemctlCommand(action="start", unit="httpd.service", user_mode=True, now=True)
    b = SystemctlCommand(action="start", unit="httpd.service", user_mode=True, now=True)
    assert a == b
    assert hash(a) == hash(b)
    assert a != SystemctlCommand(action="start", unit="httpd.service")


async def test_service_state_gather_fact_forwards_the_unit():
    hosts = [
        SimulatedHost(name="web1", services={"httpd.service": "active"}),
        SimulatedHost(name="web2", services={"httpd.service": "inactive"}),
    ]
    assert await gather_fact(hosts, SystemdServiceState, "httpd") == {
        "web1": "active",
        "web2": "inactive",
    }


# --- daemon_reload -----------------------------------------------------------


def test_daemon_reload_command_rendering():
    assert command_shell(SystemctlCommand(action="daemon-reload"), sudo=True) == (
        "sudo systemctl daemon-reload"
    )


async def test_daemon_reload_gated_with_a_unit_yields_for_a_shadowing_override():
    # The gated form reads the same union as ``service``, so a new override of
    # a loaded unit -- property ``no``, disk ahead of the fragment -- plans the
    # reload, and the reload converges.
    host = SimulatedHost(name="h")
    load_packaged_unit(host, "varnish.service")
    host.remote_files["/etc/systemd/system/varnish.service"] = b"[Service]\n"
    host.existing_files.add("/etc/systemd/system/varnish.service")
    ctx, commands = await materialize(host, op(systemd.daemon_reload, unit="varnish"))
    assert ctx.changed
    assert ctx.reason == "varnish.service reload-pending, will daemon-reload"
    assert commands == [SystemctlCommand(action="daemon-reload")]
    await send_command(host, commands[0])
    ctx, commands = await materialize(host, op(systemd.daemon_reload, unit="varnish"))
    assert not ctx.changed
    assert commands == []


# --- seam mutation for the extended actions ----------------------------------


async def test_extended_actions_mutate_the_simulated_host():
    host = SimulatedHost(name="h", services={"httpd.service": "failed"})
    await send_command(host, SystemctlCommand(action="reset-failed", unit="httpd.service"))
    assert host.services == {"httpd.service": "inactive"}
    # reset-failed on a non-failed unit leaves the state alone.
    await send_command(host, SystemctlCommand(action="reset-failed", unit="httpd.service"))
    assert host.services == {"httpd.service": "inactive"}

    await send_command(host, SystemctlCommand(action="reload", unit="httpd.service"))
    assert host.services == {"httpd.service": "active"}
    await send_command(
        host, SystemctlCommand(action="reload-or-try-restart", unit="httpd.service")
    )
    assert host.services == {"httpd.service": "active"}

    # enable --now starts the unit as well as recording the boot setting.
    host = SimulatedHost(name="h", services={"httpd.service": "inactive"})
    await send_command(
        host, SystemctlCommand(action="enable", unit="httpd.service", now=True)
    )
    assert host.enabled_services == {"httpd.service"}
    assert host.services == {"httpd.service": "active"}
    await send_command(
        host, SystemctlCommand(action="disable", unit="httpd.service", now=True)
    )
    assert host.enabled_services == set()
    assert host.services == {"httpd.service": "inactive"}


async def test_unit_file_writes_mark_pending_and_daemon_reload_clears():
    # The simulation seam behind the idempotent reload (issue #50): a unit
    # file installed by ``files.install`` or a drop-in install marks its
    # unit reload-pending; the simulated ``daemon-reload`` clears the state.
    host = SimulatedHost(name="h", remote_files={"/tmp/spool": b"[Unit]\n"})
    host.install_file("/tmp/spool", "/etc/systemd/system/firewall.service", 644)
    assert host.systemd_reload_pending == {"firewall.service"}

    host.remote_files["/tmp/spool2"] = b"[Service]\n"
    await send_command(
        host,
        SystemdFileInstallCommand(
            spool="/tmp/spool2", dest="/etc/systemd/system/httpd.service.d/override.conf"
        ),
    )
    assert host.systemd_reload_pending == {"firewall.service", "httpd.service"}

    # A non-unit path marks nothing.
    host.remote_files["/tmp/spool3"] = b"ignored\n"
    host.install_file("/tmp/spool3", "/etc/motd", 644)
    assert host.systemd_reload_pending == {"firewall.service", "httpd.service"}

    await send_command(host, SystemctlCommand(action="daemon-reload"))
    assert host.systemd_reload_pending == set()


def test_simulated_host_global_scope_selects_user_unit_roots():
    host = SimulatedHost(
        name="h",
        remote_files={
            "/etc/systemd/system/httpd.service": b"[Unit]\n",
            "/etc/systemd/user/httpd.service": b"[Unit]\n",
            "/usr/share/systemd/user/httpd.service": b"[Unit]\n",
            "/usr/local/lib/systemd/user/httpd.service": b"[Unit]\n",
            "/etc/systemd/user/httpd.service.d/override.conf": b"[Service]\n",
        },
    )
    fragments, dropins = host.systemd_unit_disk_files(
        "httpd.service", global_scope=True
    )
    assert fragments == [
        "/etc/systemd/user/httpd.service",
        "/usr/share/systemd/user/httpd.service",
        "/usr/local/lib/systemd/user/httpd.service",
    ]
    assert dropins == ["/etc/systemd/user/httpd.service.d/override.conf"]
    report = host.systemd_reload_report("httpd.service", global_scope=True)
    assert report["units"] == fragments
    assert report["disk_dropins"] == dropins


def test_simulated_host_marks_user_unit_paths_reload_pending():
    host = SimulatedHost(name="h")
    host.mark_systemd_unit_reload_pending(
        "/etc/systemd/user/httpd.service.d/override.conf"
    )
    assert host.systemd_reload_pending == {"httpd.service"}


def test_simulated_host_reload_resolves_pending_user_scope_without_loaded_state():
    host = SimulatedHost(
        name="h",
        remote_files={
            "/etc/systemd/system/httpd.service": b"[Unit]\n",
            "/etc/systemd/user/httpd.service": b"[Unit]\n",
            "/etc/systemd/user/httpd.service.d/override.conf": b"[Service]\n",
        },
    )
    host.mark_systemd_unit_reload_pending(
        "/etc/systemd/user/httpd.service.d/override.conf"
    )
    assert host.systemd_reload_pending == {"httpd.service"}
    assert host.systemd_reload_pending_user_units == {"httpd.service"}

    host.reload_systemd_units()

    assert host.systemd_loaded_fragments["httpd.service"] == (
        "/etc/systemd/user/httpd.service"
    )
    assert host.systemd_loaded_dropins["httpd.service"] == [
        "/etc/systemd/user/httpd.service.d/override.conf"
    ]
    assert host.systemd_reload_pending == set()
    assert host.systemd_reload_pending_user_units == set()


def test_simulated_host_reload_resolves_user_unit_fragments_from_user_roots():
    host = SimulatedHost(
        name="h",
        remote_files={
            "/etc/systemd/system/httpd.service": b"[Unit]\n",
            "/etc/systemd/user/httpd.service": b"[Unit]\n",
            "/etc/systemd/user/httpd.service.d/override.conf": b"[Service]\n",
        },
    )
    host.systemd_loaded_fragments["httpd.service"] = (
        "/usr/share/systemd/user/httpd.service"
    )
    host.systemd_reload_pending.add("httpd.service")
    host.reload_systemd_units()
    assert host.systemd_loaded_fragments["httpd.service"] == (
        "/etc/systemd/user/httpd.service"
    )
    assert host.systemd_loaded_dropins["httpd.service"] == [
        "/etc/systemd/user/httpd.service.d/override.conf"
    ]


# --- service end to end ------------------------------------------------------


def manage_httpd(host: Host) -> Generator[OperationRequest]:
    """The example deploy: start + enable httpd, elevated."""
    yield op(
        systemd.service,
        name="Manage httpd",
        service="httpd",
        running=True,
        enabled=True,
        sudo=True,
    )


def stopped_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts whose httpd is stopped."""
    host = SimulatedHost.from_inventory(entry)
    host.services = {"httpd.service": "inactive"}
    return host


async def test_service_runs_across_hosts_in_lockstep():
    plans, report, hosts = await run(INVENTORY, manage_httpd, host_factory=stopped_factory)
    assert format_plan(plans).splitlines() == [
        "web1: Manage httpd             [changed: httpd.service not running (inactive), will start; httpd.service not enabled, will enable]",
        "web2: Manage httpd             [changed: httpd.service not running (inactive), will start; httpd.service not enabled, will enable]",
    ]
    assert report is not None
    assert [e.name for e in report.log] == ["Manage httpd", "Manage httpd"]
    log = format_log(report, show_commands=True)
    assert log.count("$ sudo systemctl start httpd.service") == 2
    assert log.count("$ sudo systemctl enable httpd.service") == 2
    for host in hosts:
        assert host.services == {"httpd.service": "active"}
        assert host.enabled_services == {"httpd.service"}


async def test_service_sleep_restart_runs_across_hosts_in_lockstep():
    def restart(host: Host) -> Generator[OperationRequest]:
        yield op(
            systemd.service,
            name="Restart httpd",
            service="httpd",
            restarted=True,
            sleep=5,
            sudo=True,
        )

    def running_factory(entry: dict) -> Host:
        host = SimulatedHost.from_inventory(entry)
        host.services = {"httpd.service": "active"}
        return host

    _plans, report, hosts = await run(INVENTORY, restart, host_factory=running_factory)
    assert report is not None
    log = format_log(report, show_commands=True)
    assert log.count("$ sudo systemctl stop httpd.service") == 2
    assert log.count("$ sudo sleep 5") == 2
    assert log.count("$ sudo systemctl start httpd.service") == 2
    # The raw sleep has no simulated effect; the split still converges running.
    for host in hosts:
        assert host.services == {"httpd.service": "active"}


async def test_service_is_idempotent_across_runs():
    host = stopped_factory({"host": "h", "family": "Ubuntu", "connection": {}})
    runtimes, plans = await run_prepare([host], manage_httpd)
    assert [p.changed for p in plans["h"]] == [True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True]
    # A fresh prepare against the now-running, enabled unit plans no change.
    _runtimes, plans = await run_prepare([host], manage_httpd)
    assert [p.changed for p in plans["h"]] == [False]


async def test_service_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, manage_httpd, host_factory=stopped_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.services == {"httpd.service": "inactive"}
        assert host.enabled_services == set()


async def test_service_running_none_e2e_plans_and_applies_no_start_or_stop():
    # The issue #63 acceptance in both phases: a ``running=None`` request
    # plans and applies at most the disable -- the unit keeps running.
    def manage_boot_only(host: Host) -> Generator[OperationRequest]:
        yield op(
            systemd.service,
            name="Take httpd off boot",
            service="httpd",
            running=None,
            enabled=False,
            sudo=True,
        )

    def factory(entry: dict) -> Host:
        host = SimulatedHost.from_inventory(entry)
        host.services = {"httpd.service": "active"}
        host.enabled_services = {"httpd.service"}
        return host

    plans, report, hosts = await run(
        INVENTORY, manage_boot_only, host_factory=factory
    )
    for entries in plans.values():
        for entry in entries:
            assert entry.changed
            assert [cmd.action for cmd in entry.commands] == ["disable"]
    assert report is not None
    log = format_log(report, show_commands=True)
    assert log.count("$ sudo systemctl disable httpd.service") == 2
    assert "systemctl start" not in log
    assert "systemctl stop" not in log
    for host in hosts:
        # The boot setting was disabled; the running state was left alone.
        assert host.services == {"httpd.service": "active"}
        assert host.enabled_services == set()


async def test_service_branching_on_live_state_raises_determinism_error():
    def live_branch(host: Host) -> Generator[OperationRequest]:
        yield op(systemd.service, name="Start httpd", service="httpd", sudo=True)
        # The illegal branch: consult live state the first start mutates.
        if host.services.get("httpd.service") == "active":
            yield op(systemd.service, name="Start nginx", service="nginx", sudo=True)

    host = SimulatedHost(name="h", services={"httpd.service": "inactive"})
    runtimes, plans = await run_prepare([host], live_branch)
    assert [p.request.name for p in plans["h"]] == ["Start httpd"]
    with pytest.raises(DeterminismError):
        await run_apply(runtimes, plans=plans)


def reload_factory(snapshot: dict[str, str]) -> Callable[[Host], Generator[OperationRequest]]:
    """The example factory: close over a frozen ActiveState snapshot.

    Branching only on the snapshot taken before either phase keeps the request
    sequence identical across phases -- the determinism-safe shape.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        if snapshot[host.name] == "active":
            yield op(systemd.service, name="Reload httpd", service="httpd", reloaded=True, sudo=True)

    return deploy


async def test_service_snapshot_factory_runs_deterministically():
    def factory(entry: dict) -> Host:
        host = SimulatedHost.from_inventory(entry)
        host.services = {"httpd.service": "active"}
        return host

    snapshot = await gather_fact([factory(e) for e in INVENTORY], SystemdServiceState, "httpd")
    deploy = reload_factory(snapshot)
    plans, report, hosts = await run(INVENTORY, deploy, host_factory=factory)
    assert report is not None
    assert [p.request.name for p in plans["web1"]] == ["Reload httpd"]
    log = format_log(report, show_commands=True)
    assert log.count("$ sudo systemctl reload httpd.service") == 2
    for host in hosts:
        assert host.services == {"httpd.service": "active"}


# --- SystemdStatus / SystemdEnabled ------------------------------------------


async def test_status_projects_the_services_seam_to_active_bools():
    host = SimulatedHost(
        name="h", services={"httpd.service": "active", "nginx.service": "inactive"}
    )
    assert await SystemdStatus.process(host) == {
        "httpd.service": True,
        "nginx.service": False,
    }


async def test_enabled_projects_membership_over_the_known_units():
    host = SimulatedHost(
        name="h",
        services={"httpd.service": "active", "nginx.service": "inactive"},
        enabled_services={"httpd.service"},
    )
    assert await SystemdEnabled.process(host) == {
        "httpd.service": True,
        "nginx.service": False,
    }


async def test_status_gather_fact_fans_out_across_hosts():
    hosts = [
        SimulatedHost(name="web1", services={"httpd.service": "active"}),
        SimulatedHost(name="web2", services={"httpd.service": "inactive"}),
    ]
    assert await gather_fact(hosts, SystemdStatus) == {
        "web1": {"httpd.service": True},
        "web2": {"httpd.service": False},
    }


# --- SystemdUnitProperties ---------------------------------------------------

_PROPERTIES_FACT = {
    "Id": "httpd.service",
    "Description": "The Apache HTTP Server",
    "LoadState": "loaded",
    "ActiveState": "active",
    "SubState": "running",
    "UnitFileState": "enabled",
    "FragmentPath": "/usr/lib/systemd/system/httpd.service",
    "MainPID": "1234",
}


async def test_unit_properties_seam_read_is_a_copy():
    host = SimulatedHost(name="h", systemd_unit_properties={"httpd.service": _PROPERTIES_FACT})
    result = await SystemdUnitProperties.process(host, "httpd")
    assert result == _PROPERTIES_FACT
    result["ActiveState"] = "inactive"
    assert host.systemd_unit_properties["httpd.service"]["ActiveState"] == "active"
    assert await SystemdUnitProperties.process(host, "nginx") == {}


async def test_unit_properties_gather_fact_forwards_the_unit():
    hosts = [
        SimulatedHost(name="web1", systemd_unit_properties={"httpd.service": _PROPERTIES_FACT}),
        SimulatedHost(name="web2", systemd_unit_properties={}),
    ]
    assert await gather_fact(hosts, SystemdUnitProperties, "httpd") == {
        "web1": _PROPERTIES_FACT,
        "web2": {},
    }


# --- SystemdUnitStatus -------------------------------------------------------


async def test_unit_status_seam_read_is_a_copy_and_gather_fact_forwards_scope():
    status = {"Id": "httpd.service", "Description": "Apache"}
    hosts = [
        SimulatedHost(name="web1", systemd_unit_status={"httpd.service": status}),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, SystemdUnitStatus, "httpd", user_mode=True) == {
        "web1": status,
        "web2": {},
    }
    result = await SystemdUnitStatus.process(hosts[0], "httpd")
    result["Description"] = "changed"
    assert hosts[0].systemd_unit_status["httpd.service"]["Description"] == "Apache"


async def test_unit_status_is_exported_from_namespace_and_top_level():
    import reemote

    assert systemd.SystemdUnitStatus is SystemdUnitStatus
    assert reemote.SystemdUnitStatus is SystemdUnitStatus
    assert "SystemdUnitStatus" in systemd.__all__
    assert "SystemdUnitStatus" in reemote.__all__


# --- SystemdFailedUnits ------------------------------------------------------

_FAILED_FACT = [
    {"unit": "httpd.service", "load": "loaded", "active": "failed", "sub": "failed",
     "description": "The Apache HTTP Server"},
    {"unit": "nginx.service", "load": "loaded", "active": "failed", "sub": "failed",
     "description": "A high performance web server"},
]


async def test_failed_units_seam_read_copies_each_entry():
    host = SimulatedHost(name="h", systemd_failed_units=_FAILED_FACT)
    result = await SystemdFailedUnits.process(host)
    assert result == _FAILED_FACT
    result[0]["active"] = "active"
    assert host.systemd_failed_units[0]["active"] == "failed"


# --- SystemdTimers -----------------------------------------------------------

_TIMERS_FACT = {
    "logrotate.timer": {"active_state": "active", "unit_file_state": "enabled",
                        "next_elapse_usec": 1700000000000000, "last_trigger_usec": 1699990000000000},
    "fstrim.timer": {"active_state": "inactive", "unit_file_state": "enabled",
                     "next_elapse_usec": None, "last_trigger_usec": None},
}


async def test_timers_seam_read_is_a_copy():
    host = SimulatedHost(name="h", systemd_timers=_TIMERS_FACT)
    result = await SystemdTimers.process(host)
    assert result == _TIMERS_FACT
    result["logrotate.timer"]["active_state"] = "inactive"
    assert host.systemd_timers["logrotate.timer"]["active_state"] == "active"


# --- SystemdUnitFiles --------------------------------------------------------

_UNIT_FILES_FACT = {
    "httpd.service": {"state": "enabled", "preset": "enabled"},
    "nginx.service": {"state": "disabled", "preset": "disabled"},
    "getty@.service": {"state": "enabled", "preset": "enabled"},
    "systemd-tmpfiles-clean.timer": {"state": "static", "preset": "-"},
    "foo.service": {"state": "generated", "preset": ""},
}


async def test_unit_files_seam_read_is_a_copy():
    host = SimulatedHost(name="h", systemd_unit_files=_UNIT_FILES_FACT)
    result = await SystemdUnitFiles.process(host)
    assert result == _UNIT_FILES_FACT
    result["httpd.service"]["state"] = "masked"
    assert host.systemd_unit_files["httpd.service"]["state"] == "enabled"


# --- SystemdVersion ----------------------------------------------------------

_VERSION_FACT = {
    "version": 255,
    "release": "255.4-1ubuntu8.6",
    "features": "+PAM +AUDIT +SELINUX +APPARMOR +IMA +SMACK +SECCOMP",
}


def test_version_command_is_global():
    assert SystemdVersion.COMMAND == "systemctl --version"


async def test_version_seam_default_and_seeded():
    assert await SystemdVersion.process(SimulatedHost(name="h")) == {
        "version": None, "release": "", "features": ""
    }
    host = SimulatedHost(name="h", systemd_version=_VERSION_FACT)
    assert await SystemdVersion.process(host) == _VERSION_FACT


# --- SystemdSystemState ------------------------------------------------------


async def test_system_state_seam_default_and_seeded():
    assert await SystemdSystemState.process(SimulatedHost(name="h")) == "unknown"
    host = SimulatedHost(name="h", systemd_system_state="running")
    assert await SystemdSystemState.process(host) == "running"


# --- SystemdDependencies -----------------------------------------------------

_DEPENDENCIES_FACT = {
    "Requires": ["network.target", "remote-fs.target"],
    "Wants": [],
    "After": ["network.target", "remote-fs.target", "basic.target"],
    "Before": ["multi-user.target"],
    "Conflicts": [],
}


async def test_dependencies_seam_read_copies_each_list():
    host = SimulatedHost(name="h", systemd_dependencies={"httpd.service": _DEPENDENCIES_FACT})
    result = await SystemdDependencies.process(host, "httpd")
    assert result == _DEPENDENCIES_FACT
    result["Requires"].append("extra.target")
    assert "extra.target" not in host.systemd_dependencies["httpd.service"]["Requires"]
    assert await SystemdDependencies.process(host, "nginx") == {}


async def test_dependencies_gather_fact_forwards_the_unit():
    hosts = [
        SimulatedHost(name="web1", systemd_dependencies={"httpd.service": _DEPENDENCIES_FACT}),
        SimulatedHost(name="web2", systemd_dependencies={}),
    ]
    assert await gather_fact(hosts, SystemdDependencies, "httpd") == {
        "web1": _DEPENDENCIES_FACT,
        "web2": {},
    }


# --- namespace + top-level exports -------------------------------------------


def test_new_facts_are_exported_from_the_namespace_and_top_level():
    import reemote

    for fact in (
        SystemdStatus, SystemdEnabled, SystemdUnitProperties, SystemdFailedUnits,
        SystemdTimers, SystemdUnitFiles, SystemdVersion, SystemdSystemState,
        SystemdDependencies,
    ):
        assert getattr(systemd, fact.__name__) is fact
        assert getattr(reemote, fact.__name__) is fact
    # The entry TypedDicts are exported too (facts return them).
    for entry in ("SystemdFailedUnit", "SystemdTimer", "SystemdUnitFile", "SystemdVersionInfo"):
        assert entry in systemd.__all__
        assert entry in reemote.__all__


# --- Phase D descriptors: rendering + elevation ------------------------------


def test_systemctl_command_mask_unmask_preset_rendering():
    assert (
        SystemctlCommand(action="mask", unit="httpd.service").shell()
        == "systemctl mask httpd.service"
    )
    assert (
        SystemctlCommand(action="unmask", unit="httpd.service").shell()
        == "systemctl unmask httpd.service"
    )
    assert (
        SystemctlCommand(action="preset", unit="httpd.service").shell()
        == "systemctl preset httpd.service"
    )
    assert SystemctlCommand(action="preset-all").shell() == "systemctl preset-all"
    assert (
        SystemctlCommand(action="mask", unit="httpd.service", user_mode=True).shell()
        == "systemctl --user mask httpd.service"
    )


def test_systemd_file_upload_command_is_an_unprivileged_transfer():
    cmd = SystemdFileUploadCommand(content="[Service]\n", dest=_DROPIN_SPOOL)
    # A transfer has no shell(); command_shell falls back to __str__ and never
    # adds the sudo prefix (transfers ride as the login user).
    assert str(cmd) == f"scp <systemd conf> -> {_DROPIN_SPOOL}"
    assert command_shell(cmd, sudo=True) == f"scp <systemd conf> -> {_DROPIN_SPOOL}"


def test_systemd_file_install_command_renders_the_elevated_sequence():
    cmd = SystemdFileInstallCommand(spool=_DROPIN_SPOOL, dest=_DROPIN_PATH)
    inner = (
        "mkdir -p /etc/systemd/system/httpd.service.d && "
        f"cp {_DROPIN_SPOOL} /etc/systemd/system/httpd.service.d/override.conf && "
        "chmod 0644 /etc/systemd/system/httpd.service.d/override.conf && "
        f"rm -rf {_DROPIN_SPOOL_DIR}"
    )
    assert cmd.shell() == f"sh -c '{inner}'"
    assert command_shell(cmd, sudo=True) == f"sudo sh -c '{inner}'"


def test_spool_path_is_dest_derived_and_lives_in_a_subdir():
    # Same dest -> same spool across both phases; a different dest -> a
    # different spool, so the file operations never clobber one another's
    # upload. The content lands INSIDE a sha1-derived /tmp
    # directory, never at the top level of /tmp.
    assert _spool_path(_DROPIN_PATH) == _DROPIN_SPOOL
    assert _spool_path(_DROPIN_PATH) == _spool_path(_DROPIN_PATH)
    assert _spool_path(_TMPFILES_PATH) != _DROPIN_SPOOL
    digest = hashlib.sha1(_DROPIN_PATH.encode()).hexdigest()[:16]
    assert _DROPIN_SPOOL == f"/tmp/reemote-systemd-{digest}/systemd.conf"


def test_systemd_file_remove_and_apply_commands_render_and_elevate():
    remove = SystemdFileRemoveCommand(path="/etc/tmpfiles.d/myapp.conf")
    assert remove.shell() == "rm -f /etc/tmpfiles.d/myapp.conf"
    assert command_shell(remove, sudo=True) == "sudo rm -f /etc/tmpfiles.d/myapp.conf"
    tmpfiles = SystemdTmpfilesCommand(path="/etc/tmpfiles.d/myapp.conf")
    assert tmpfiles.shell() == "systemd-tmpfiles --create /etc/tmpfiles.d/myapp.conf"
    assert (
        command_shell(tmpfiles, sudo=True)
        == "sudo systemd-tmpfiles --create /etc/tmpfiles.d/myapp.conf"
    )
    sysusers = SystemdSysusersCommand(path="/etc/sysusers.d/myapp.conf")
    assert sysusers.shell() == "systemd-sysusers /etc/sysusers.d/myapp.conf"
    assert (
        command_shell(sysusers, sudo=True)
        == "sudo systemd-sysusers /etc/sysusers.d/myapp.conf"
    )


# --- _SystemdConfFile: the private content fact ------------------------------


def test_systemd_conf_file_command_guards_with_a_marker():
    assert _SystemdConfFile.command("/etc/tmpfiles.d/myapp.conf") == (
        "test -e /etc/tmpfiles.d/myapp.conf && "
        "{ printf '#reemote-systemd-conf\\n'; cat -- /etc/tmpfiles.d/myapp.conf; }"
    )


async def test_systemd_conf_file_parses_content_absent_and_empty():
    # Present with content: the marker prefix is stripped.
    host = CannedShellHost("#reemote-systemd-conf\nd /run/myapp 0755\n")
    assert await _SystemdConfFile.process(host, "/x") == "d /run/myapp 0755\n"
    # Present but empty: marker only -> "" (distinguishable from absent).
    assert await _SystemdConfFile.process(CannedShellHost("#reemote-systemd-conf\n"), "/x") == ""
    # Absent: no marker -> None.
    assert await _SystemdConfFile.process(CannedShellHost(""), "/x") is None


async def test_systemd_conf_file_reads_the_remote_files_seam():
    host = SimulatedHost(name="h", remote_files={"/etc/tmpfiles.d/myapp.conf": b"d /run/x\n"})
    assert await _SystemdConfFile.process(host, "/etc/tmpfiles.d/myapp.conf") == "d /run/x\n"
    assert await _SystemdConfFile.process(host, "/etc/tmpfiles.d/absent.conf") is None


# --- mask --------------------------------------------------------------------


async def test_mask_mutates_both_unit_file_stores():
    host = SimulatedHost(
        name="h", systemd_unit_properties={"httpd.service": {"UnitFileState": "disabled"}}
    )
    host.execute_command(SystemctlCommand(action="mask", unit="httpd.service"))
    assert host.systemd_unit_properties["httpd.service"]["UnitFileState"] == "masked"
    assert host.systemd_unit_files["httpd.service"]["state"] == "masked"
    # A second mask is now a no-op (the idempotence read sees the mutation).
    ctx, commands = await materialize(host, op(systemd.mask, unit="httpd"))
    assert not ctx.changed
    assert commands == []
    host.execute_command(SystemctlCommand(action="unmask", unit="httpd.service"))
    assert host.systemd_unit_files["httpd.service"]["state"] == "disabled"


# --- reset_failed ------------------------------------------------------------


async def test_reset_failed_mutates_the_services_seam():
    host = SimulatedHost(name="h", services={"httpd.service": "failed"})
    host.execute_command(SystemctlCommand(action="reset-failed", unit="httpd.service"))
    assert host.services["httpd.service"] == "inactive"
    ctx, commands = await materialize(host, op(systemd.reset_failed, unit="httpd"))
    assert not ctx.changed
    assert commands == []


# --- dropin / tmpfiles / sysusers --------------------------------------------
# (``timer`` has its own section below.)

_DROPIN_CONTENT = "[Service]\nEnvironment=FOO=bar\n"
_DROPIN_PATH = "/etc/systemd/system/httpd.service.d/override.conf"
_TMPFILES_CONTENT = "d /run/myapp 0755 root root -\n"
_TMPFILES_PATH = "/etc/tmpfiles.d/myapp.conf"
# The dest-derived spool (and its sha1-derived parent directory) the file
# operations upload to -- inside a /tmp subdirectory rather than at the top
# level of /tmp.
_DROPIN_SPOOL = _spool_path(_DROPIN_PATH)
_DROPIN_SPOOL_DIR = _DROPIN_SPOOL.rsplit("/", 1)[0]


async def test_dropin_mutates_remote_files_and_is_idempotent():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host,
        op(systemd.dropin, unit="httpd", filename="override", content=_DROPIN_CONTENT),
    )
    for cmd in commands:
        host.execute_command(cmd)
    assert host.remote_files[_DROPIN_PATH] == _DROPIN_CONTENT.encode()
    assert _DROPIN_SPOOL not in host.remote_files  # the install removed the spool
    assert _DROPIN_PATH in host.existing_files
    # A fresh materialization now reads the written content and plans no change.
    ctx, commands = await materialize(
        host,
        op(systemd.dropin, unit="httpd", filename="override", content=_DROPIN_CONTENT),
    )
    assert not ctx.changed
    assert commands == []


async def test_dropin_global_scope_uses_user_unit_tree_without_manager_commands():
    host = SimulatedHost(name="h")
    path = "/etc/systemd/user/httpd.service.d/override.conf"
    spool = _spool_path(path)
    ctx, commands = await materialize(
        host,
        op(
            systemd.dropin,
            unit="httpd",
            filename="override",
            content=_DROPIN_CONTENT,
            global_scope=True,
        ),
    )
    assert ctx.changed
    assert commands == [
        SystemdFileUploadCommand(content=_DROPIN_CONTENT, dest=spool),
        SystemdFileInstallCommand(spool=spool, dest=path),
    ]

    for command in commands:
        host.execute_command(command)
    ctx, commands = await materialize(
        host,
        op(
            systemd.dropin,
            unit="httpd",
            filename="override",
            content=_DROPIN_CONTENT,
            global_scope=True,
        ),
    )
    assert not ctx.changed
    assert commands == []

    ctx, commands = await materialize(
        host,
        op(
            systemd.dropin,
            unit="httpd",
            filename="override",
            content="",
            present=False,
            global_scope=True,
        ),
    )
    assert ctx.changed
    assert commands == [SystemdFileRemoveCommand(path=path)]


@pytest.mark.parametrize(
    "manager_scope",
    [
        {"user_mode": True},
        {"machine": "vm"},
        {"user_name": "alice"},
    ],
)
async def test_dropin_global_scope_rejects_manager_scope(manager_scope):
    host = SimulatedHost(name="h")
    with pytest.raises(ValueError, match="global_scope cannot be combined"):
        await materialize(
            host,
            op(
                systemd.dropin,
                unit="httpd",
                filename="override",
                content=_DROPIN_CONTENT,
                global_scope=True,
                **manager_scope,
            ),
        )


# --- timer -------------------------------------------------------------------

_TIMER_CONTENT = (
    "[Unit]\n"
    "Description=Nightly backup\n"
    "\n"
    "[Timer]\n"
    "OnCalendar=*-*-* 02:00:00\n"
    "Persistent=true\n"
    "\n"
    "[Install]\n"
    "WantedBy=timers.target\n"
)
_TIMER_PATH = "/etc/systemd/system/backup.timer"
_TIMER_SPOOL = _spool_path(_TIMER_PATH)
_TIMER_MULTI_CONTENT = (
    "[Timer]\n"
    "OnCalendar=Mon..Fri *-*-* 06:00:00\n"
    "OnCalendar=Sat,Sun *-*-* 12:00:00\n"
    "Persistent=false\n"
    "\n"
    "[Install]\n"
    "WantedBy=timers.target\n"
)
_TIMER_DAILY_CONTENT = (
    "[Timer]\n"
    "OnCalendar=daily\n"
    "Persistent=false\n"
    "\n"
    "[Install]\n"
    "WantedBy=timers.target\n"
)
_TIMER_DAILY_PERSISTENT_CONTENT = (
    "[Timer]\n"
    "OnCalendar=daily\n"
    "Persistent=true\n"
    "\n"
    "[Install]\n"
    "WantedBy=timers.target\n"
)


def test_timer_unit_name_normalizes_and_validates():
    assert _timer_unit_name("backup") == "backup.timer"
    assert _timer_unit_name("backup.timer") == "backup.timer"
    assert _timer_unit_name("backup@daily.timer") == "backup@daily.timer"
    for bad in (
        "",
        "backup.service",
        "dir/backup.timer",
        "bad name.timer",
        ".timer",
    ):
        with pytest.raises(ValueError):
            _timer_unit_name(bad)


async def test_timer_tuple_on_calendar_lines_and_persistent_false():
    host = SimulatedHost(name="h")
    path = "/etc/systemd/system/cache.timer"
    spool = _spool_path(path)
    ctx, commands = await materialize(
        host,
        op(
            systemd.timer,
            unit="cache.timer",
            on_calendar=("Mon..Fri *-*-* 06:00:00", "Sat,Sun *-*-* 12:00:00"),
            persistent=False,
        ),
    )
    assert ctx.changed
    assert commands == [
        SystemdFileUploadCommand(content=_TIMER_MULTI_CONTENT, dest=spool),
        SystemdFileInstallCommand(spool=spool, dest=path),
        SystemctlCommand(action="daemon-reload"),
    ]


async def test_timer_mutates_remote_files_and_is_idempotent():
    host = SimulatedHost(name="h")
    request = op(
        systemd.timer,
        unit="backup",
        on_calendar="*-*-* 02:00:00",
        persistent=True,
        description="Nightly backup",
    )
    _ctx, commands = await materialize(host, request)
    for command in commands:
        host.execute_command(command)
    assert host.remote_files[_TIMER_PATH] == _TIMER_CONTENT.encode()
    assert _TIMER_SPOOL not in host.remote_files
    assert _TIMER_PATH in host.existing_files

    ctx, commands = await materialize(host, request)
    assert not ctx.changed
    assert commands == []

    _ctx, commands = await materialize(
        host, op(systemd.timer, unit="backup", present=False)
    )
    for command in commands:
        host.execute_command(command)
    assert _TIMER_PATH not in host.remote_files


async def test_timer_global_scope_uses_user_unit_tree_without_manager_commands():
    host = SimulatedHost(name="h")
    path = "/etc/systemd/user/backup.timer"
    spool = _spool_path(path)
    request = op(
        systemd.timer,
        unit="backup",
        on_calendar="daily",
        global_scope=True,
    )
    ctx, commands = await materialize(host, request)
    assert ctx.changed
    assert commands == [
        SystemdFileUploadCommand(content=_TIMER_DAILY_CONTENT, dest=spool),
        SystemdFileInstallCommand(spool=spool, dest=path),
    ]

    for command in commands:
        host.execute_command(command)
    ctx, commands = await materialize(host, request)
    assert not ctx.changed
    assert commands == []

    ctx, commands = await materialize(
        host,
        op(systemd.timer, unit="backup", present=False, global_scope=True),
    )
    assert ctx.changed
    assert commands == [SystemdFileRemoveCommand(path=path)]


@pytest.mark.parametrize(
    "manager_scope",
    [
        {"user_mode": True},
        {"machine": "vm"},
        {"user_name": "alice"},
    ],
)
async def test_timer_global_scope_rejects_manager_scope(manager_scope):
    host = SimulatedHost(name="h")
    with pytest.raises(ValueError, match="global_scope cannot be combined"):
        await materialize(
            host,
            op(
                systemd.timer,
                unit="backup",
                on_calendar="daily",
                global_scope=True,
                **manager_scope,
            ),
        )


# Only the tuple-valued schedules stay a pytest: YAML encodes lists, not
# tuples, and the fixture harness rejects a list as a non-scalar on_calendar.
@pytest.mark.parametrize(
    "options",
    [
        {"on_calendar": ("daily", "")},
        {"on_calendar": ()},
    ],
)
async def test_timer_rejects_invalid_field_values(options):
    host = SimulatedHost(name="h")
    kwargs = {"unit": "backup", **options}
    with pytest.raises(ValueError):
        await materialize(host, op(systemd.timer, **kwargs))


@pytest.mark.parametrize(
    "options",
    [
        {"on_calendar": (1,)},
    ],
)
async def test_timer_rejects_invalid_field_types(options):
    host = SimulatedHost(name="h")
    kwargs = {"unit": "backup", **options}
    with pytest.raises(TypeError):
        await materialize(host, op(systemd.timer, **kwargs))


# --- preset ------------------------------------------------------------------


async def test_preset_mutates_the_unit_file_stores_and_enable_set():
    host = SimulatedHost(
        name="h", systemd_unit_files={"httpd.service": {"state": "disabled", "preset": "enabled"}}
    )
    host.execute_command(SystemctlCommand(action="preset", unit="httpd.service"))
    assert host.systemd_unit_files["httpd.service"]["state"] == "enabled"
    assert host.systemd_unit_properties["httpd.service"]["UnitFileState"] == "enabled"
    assert "httpd.service" in host.enabled_services
    ctx, commands = await materialize(host, op(systemd.preset, unit="httpd"))
    assert not ctx.changed
    assert commands == []


async def test_preset_all_applies_every_units_policy():
    host = SimulatedHost(
        name="h",
        systemd_unit_files={
            "httpd.service": {"state": "disabled", "preset": "enabled"},
            "nginx.service": {"state": "enabled", "preset": "disabled"},
        },
    )
    host.execute_command(SystemctlCommand(action="preset-all"))
    assert host.systemd_unit_files["httpd.service"]["state"] == "enabled"
    assert host.systemd_unit_files["nginx.service"]["state"] == "disabled"
    assert host.enabled_services == {"httpd.service"}


# --- Phase D end-to-end: plan / apply / dry / lockstep / determinism ---------


def install_dropin(host: Host) -> Generator[OperationRequest]:
    """The example deploy: write an httpd drop-in, elevated."""
    yield op(
        systemd.dropin,
        name="Override httpd",
        unit="httpd",
        filename="override",
        content=_DROPIN_CONTENT,
        sudo=True,
    )


def empty_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts with no config files yet."""
    return SimulatedHost.from_inventory(entry)


async def test_dropin_runs_across_hosts_in_lockstep():
    plans, report, hosts = await run(INVENTORY, install_dropin, host_factory=empty_factory)
    assert [p.changed for p in plans["web1"]] == [True]
    assert [p.changed for p in plans["web2"]] == [True]
    assert report is not None
    assert [e.name for e in report.log] == ["Override httpd", "Override httpd"]
    log = format_log(report, show_commands=True)
    # The transfer is unprivileged (no sudo); the install + reload are elevated.
    assert log.count(f"scp <systemd conf> -> {_DROPIN_SPOOL}") == 2
    assert log.count("$ sudo sh -c 'mkdir -p /etc/systemd/system/httpd.service.d") == 2
    assert log.count("$ sudo systemctl daemon-reload") == 2
    for host in hosts:
        assert host.remote_files[_DROPIN_PATH] == _DROPIN_CONTENT.encode()
        assert _DROPIN_SPOOL not in host.remote_files
    # A fresh prepare against the now-written drop-in plans no change.
    for host in hosts:
        _runtimes, plans2 = await run_prepare([host], install_dropin)
        assert [p.changed for p in plans2[host.name]] == [False]


async def test_dropin_dry_run_sends_nothing():
    _plans, report, hosts = await run(
        INVENTORY, install_dropin, host_factory=empty_factory, dry=True
    )
    assert report is None
    for host in hosts:
        assert host.remote_files == {}


async def test_dropin_branching_on_live_state_raises_determinism_error():
    def live_branch(host: Host) -> Generator[OperationRequest]:
        yield op(
            systemd.dropin, name="Override", unit="httpd", filename="override",
            content=_DROPIN_CONTENT, sudo=True,
        )
        # The illegal branch: consult live state the first write mutates.
        if _DROPIN_PATH in host.remote_files:
            yield op(
                systemd.tmpfiles, name="Extra", filename="extra",
                content=_TMPFILES_CONTENT, sudo=True,
            )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], live_branch)
    assert [p.request.name for p in plans["h"]] == ["Override"]
    with pytest.raises(DeterminismError):
        await run_apply(runtimes, plans=plans)


def install_timer(host: Host) -> Generator[OperationRequest]:
    """The timer deploy: write a daily backup timer, elevated."""
    yield op(
        systemd.timer,
        name="Install backup timer",
        unit="backup",
        on_calendar="daily",
        persistent=True,
        sudo=True,
    )


async def test_timer_runs_across_hosts_in_lockstep():
    plans, report, hosts = await run(INVENTORY, install_timer, host_factory=empty_factory)
    assert [p.changed for p in plans["web1"]] == [True]
    assert [p.changed for p in plans["web2"]] == [True]
    assert report is not None
    assert [e.name for e in report.log] == [
        "Install backup timer",
        "Install backup timer",
    ]
    log = format_log(report, show_commands=True)
    assert log.count(f"scp <systemd conf> -> {_TIMER_SPOOL}") == 2
    assert log.count("$ sudo sh -c 'mkdir -p /etc/systemd/system") == 2
    assert log.count("$ sudo systemctl daemon-reload") == 2
    for host in hosts:
        assert host.remote_files[_TIMER_PATH] == (
            _TIMER_DAILY_PERSISTENT_CONTENT.encode()
        )
        assert _TIMER_SPOOL not in host.remote_files
    for host in hosts:
        _runtimes, plans2 = await run_prepare([host], install_timer)
        assert [p.changed for p in plans2[host.name]] == [False]


def mask_httpd(host: Host) -> Generator[OperationRequest]:
    """The example deploy: mask httpd, elevated."""
    yield op(systemd.mask, name="Mask httpd", unit="httpd", sudo=True)


async def test_mask_runs_elevated_in_lockstep():
    def factory(entry: dict) -> Host:
        host = SimulatedHost.from_inventory(entry)
        host.systemd_unit_properties = {"httpd.service": {"UnitFileState": "disabled"}}
        return host

    _plans, report, hosts = await run(INVENTORY, mask_httpd, host_factory=factory)
    assert report is not None
    log = format_log(report, show_commands=True)
    assert log.count("$ sudo systemctl mask httpd.service") == 2
    for host in hosts:
        assert host.systemd_unit_files["httpd.service"]["state"] == "masked"


# --- Phase D exports ---------------------------------------------------------


def test_phase_d_descriptors_and_operations_exports():
    import reemote

    # Descriptors are exported from the namespace and the top level.
    for descriptor in (
        SystemdFileUploadCommand, SystemdFileInstallCommand, SystemdFileRemoveCommand,
        SystemdTmpfilesCommand, SystemdSysusersCommand,
    ):
        assert getattr(systemd, descriptor.__name__) is descriptor
        assert getattr(reemote, descriptor.__name__) is descriptor
    # Operations stay namespace-only (never re-exported at the top level).
    for operation in (
        "mask", "reset_failed", "dropin", "tmpfiles", "sysusers", "preset", "timer"
    ):
        assert operation in systemd.__all__
        assert hasattr(systemd, operation)
        assert operation not in reemote.__all__
    # The private content fact is an internal helper, not part of the surface.
    assert "_SystemdConfFile" not in systemd.__all__
    assert not hasattr(reemote, "_SystemdConfFile")


# --- UnitFileState ``indirect`` (socket-activated units) ------------------------


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("enabled\n", True),
        ("static\n", True),
        ("indirect\n", True),
        ("disabled\n", False),
        ("masked\n", False),
        ("", False),
    ],
)
async def test_systemd_service_enabled_unit_file_states(state, expected):
    assert await SystemdServiceEnabled.process(CannedShellHost(state), "incus") is expected


class _UnitPropertyShellHost(CannedShellHost):
    """Answers ``ActiveState`` and ``UnitFileState`` property reads."""

    def __init__(self, active_state: str, unit_file_state: str):
        super().__init__("")
        self.active_state = active_state
        self.unit_file_state = unit_file_state

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        self.shells.append(shell)
        if "ActiveState" in shell:
            return f"{self.active_state}\n"
        if "UnitFileState" in shell:
            return f"{self.unit_file_state}\n"
        raise AssertionError(f"unexpected shell: {shell}")


async def test_service_indirect_unit_converges_enabled():
    # incus.service has [Install] Also=... and no WantedBy=, so its UnitFileState
    # is ``indirect`` while incus.socket is enabled; `systemctl enable` cannot
    # move it off ``indirect``, so planning enable every run never converges.
    host = _UnitPropertyShellHost("active", "indirect")
    request = op(systemd.service, service="incus", running=True, enabled=True, sudo=True)
    ctx, commands = await materialize(host, request)
    assert not ctx.changed
    assert ctx.reason == "incus.service already running; incus.service already enabled"
    assert commands == []

    # enabled=False is still a change: ``systemctl disable`` removes the Also=
    # symlinks that made the unit indirect.
    ctx, commands = await materialize(
        host, op(systemd.service, service="incus", running=True, enabled=False, sudo=True)
    )
    assert ctx.changed
    assert commands == [SystemctlCommand(action="disable", unit="incus.service")]
