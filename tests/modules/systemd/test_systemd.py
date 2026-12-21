# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the systemd module: facts, descriptors and operations.

Covers ``reemote.modules.systemd.systemd``: the ``unit_name`` normalization
helper; the per-unit ``SystemdServiceState``/``SystemdServiceEnabled``/
``SystemdNeedDaemonReload`` probes and the ``service``/``daemon_reload``
operations (idempotence against the
seams, seam mutation, the baseline operation-fixture parity, the Ansible
``sleep`` restart split, the ``running``/``enabled`` opt-out sentinels, the
reload-pending report -- the ``NeedDaemonReload`` property unioned with the
load-root scan (issue #75) -- and the backward-compatible ``server.service``
alias); the fleet-wide
``SystemdStatus``/``SystemdEnabled`` ports (the baseline fact-fixture parity over
canned shell output, plus the seam projections); and the eight reemote
originals -- ``SystemdUnitProperties``, ``SystemdUnitStatus``, ``SystemdFailedUnits``,
``SystemdTimers``, ``SystemdUnitFiles``, ``SystemdVersion``,
``SystemdSystemState`` and ``SystemdDependencies`` (command rendering, pure
parse over canned realistic output, copy-on-read seam reads and
``gather_fact`` argument forwarding); and the seven original operations --
``mask``, ``reset_failed``, ``dropin``, ``tmpfiles``, ``sysusers``, ``preset``
and ``timer`` (descriptor rendering + elevation, idempotence against the seams,
option branches, seam mutation and the end-to-end plan/apply/dry/lockstep and
determinism guards), with the private ``_SystemdConfFile`` content fact the
file operations read. The per-unit/``service`` tests were
relocated from ``tests/modules/server/test_server.py`` alongside the symbols
themselves; ``server.wait_service``'s tests stay there.
"""

import hashlib
from collections.abc import Callable, Generator

import pytest

from reemote.commands import StringCommand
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


async def test_systemd_service_state_parses_systemctl_show():
    host = CannedShellHost("active\n")
    assert await SystemdServiceState.process(host, "httpd") == "active"
    assert host.shells == ["systemctl show -p ActiveState --value httpd.service"]


async def test_systemd_service_state_is_none_on_empty_output():
    assert await SystemdServiceState.process(CannedShellHost(""), "httpd") is None


async def test_systemd_service_state_reads_the_simulated_seam():
    host = SimulatedHost(name="h", services={"httpd.service": "activating"})
    assert await SystemdServiceState.process(host, "httpd") == "activating"
    assert await SystemdServiceState.process(host, "nginx") is None


async def test_systemd_service_enabled_parses_unit_file_state():
    assert await SystemdServiceEnabled.process(CannedShellHost("enabled\n"), "httpd")
    assert await SystemdServiceEnabled.process(CannedShellHost("static\n"), "httpd")
    assert not await SystemdServiceEnabled.process(
        CannedShellHost("disabled\n"), "httpd"
    )
    assert not await SystemdServiceEnabled.process(CannedShellHost(""), "httpd")


async def test_systemd_service_enabled_reads_the_simulated_seam():
    host = SimulatedHost(name="h", enabled_services={"httpd.service"})
    assert await SystemdServiceEnabled.process(host, "httpd")
    assert not await SystemdServiceEnabled.process(host, "nginx")


# The property half of the read, as the fact renders it. ``systemctl show``
# is asked for the three keys without ``--value`` because the verdict needs
# the ``DropInPaths`` list, which ``--value`` would flatten.
_PROPERTY_READ = 'show "$u" -p NeedDaemonReload -p FragmentPath -p DropInPaths'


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


def test_systemd_need_daemon_reload_renders_the_combined_read():
    # One unprivileged shell carries both halves; the unit name is assigned to
    # ``$u`` once so the scan and the property read share it.
    assert SystemdNeedDaemonReload.command("httpd") == (
        f"u=httpd.service; systemctl {_PROPERTY_READ}; {_load_root_scan()}"
    )
    # A bare name is normalized, and a name with a metacharacter stays data.
    assert SystemdNeedDaemonReload.command("logrotate.timer").startswith(
        "u=logrotate.timer; "
    )
    assert SystemdNeedDaemonReload.command("my-service; whoami").startswith(
        "u='my-service; whoami.service'; "
    )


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
    ("fact", "args", "expected"),
    [
        (
            SystemdServiceEnabled,
            ("httpd",),
            "systemctl --global is-enabled httpd.service",
        ),
        (
            SystemdUnitFiles,
            (),
            "systemctl --global list-unit-files --no-legend --no-pager",
        ),
    ],
)
def test_unit_file_facts_render_global_scope(fact, args, expected):
    assert fact.command(*args, global_scope=True) == expected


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
    ("fact", "args", "stdout"),
    [
        (SystemdServiceEnabled, ("httpd",), "enabled\n"),
        (SystemdUnitFiles, (), ""),
    ],
)
async def test_unit_file_fact_process_forwards_global_scope(fact, args, stdout):
    host = CannedShellHost(stdout)
    await fact.process(host, *args, global_scope=True)
    assert host.shells == [fact.command(*args, global_scope=True)]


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


def test_systemd_need_daemon_reload_scoped_read_drops_the_scan():
    # The scan would stat the wrong filesystem, so a machine/session scope
    # reads only the property.
    for kwargs, base in (
        ({"machine": "testmachine"}, "systemctl --machine=testmachine"),
        ({"user_name": "testuser"}, "systemctl --machine=testuser@.host"),
        (
            {"user_mode": True, "machine": "testmachine", "user_name": "testuser"},
            "systemctl --user --machine=testuser@testmachine",
        ),
    ):
        command = SystemdNeedDaemonReload.command("httpd", **kwargs)
        assert command == f"u=httpd.service; {base} {_PROPERTY_READ}"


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


def _reload_report(**overrides) -> dict:
    """A converged report -- loaded from the packaged root, nothing else there."""
    report = {
        "stale": False,
        "fragment": "/usr/lib/systemd/system/httpd.service",
        "loaded_dropins": [],
        "units": ["/usr/lib/systemd/system/httpd.service"],
        "disk_dropins": [],
    }
    report.update(overrides)
    return report


@pytest.mark.parametrize(
    ("overrides", "pending"),
    [
        # The staleness half: the loaded fragment changed on disk.
        ({"stale": True}, True),
        ({"stale": True, "fragment": ""}, True),
        # The converged state: the loaded fragment is top of the search path.
        ({}, False),
        # A new override ahead of the loaded fragment (issue #75) -- the case
        # the property alone answers ``no`` for.
        (
            {
                "units": [
                    "/etc/systemd/system/httpd.service",
                    "/usr/lib/systemd/system/httpd.service",
                ]
            },
            True,
        ),
        # A drop-in the manager never loaded.
        (
            {"disk_dropins": ["/etc/systemd/system/httpd.service.d/override.conf"]},
            True,
        ),
        # Every drop-in on disk is already loaded -- nothing to reload.
        (
            {
                "loaded_dropins": ["/etc/systemd/system/httpd.service.d/override.conf"],
                "disk_dropins": ["/etc/systemd/system/httpd.service.d/override.conf"],
            },
            False,
        ),
        # A unit the manager has never loaded starts lazily; the reload would
        # be noise.
        ({"fragment": "", "units": ["/etc/systemd/system/httpd.service"]}, False),
        # A unit loaded from a root outside the scan (transient or generated)
        # cannot be outranked, so the read declines rather than guessing.
        (
            {
                "fragment": "/run/systemd/generator/httpd.service",
                "units": ["/etc/systemd/system/httpd.service"],
            },
            False,
        ),
    ],
)
def test_systemd_need_daemon_reload_verdicts(overrides: dict, pending: bool):
    assert SystemdNeedDaemonReload.pending(_reload_report(**overrides)) is pending


async def test_systemd_need_daemon_reload_reads_a_shadowing_override():
    # The live bug: the property says ``no`` while an ``/etc`` override now
    # outranks the packaged fragment the manager loaded.
    host = CannedShellHost(
        "NeedDaemonReload=no\n"
        "FragmentPath=/usr/lib/systemd/system/cron.service\n"
        "DropInPaths=\n"
        "unit /etc/systemd/system/cron.service\n"
        "unit /usr/lib/systemd/system/cron.service\n"
    )
    assert await SystemdNeedDaemonReload.process(host, "cron")
    # Both halves ride the one shell.
    assert len(host.shells) == 1


async def test_systemd_need_daemon_reload_parses_the_property():
    host = CannedShellHost(
        "NeedDaemonReload=yes\n"
        "FragmentPath=/usr/lib/systemd/system/httpd.service\n"
        "DropInPaths=\n"
        "unit /usr/lib/systemd/system/httpd.service\n"
    )
    assert await SystemdNeedDaemonReload.process(host, "httpd")
    assert host.shells == [SystemdNeedDaemonReload.command("httpd")]
    # The converged answer of the same unit after the reload.
    assert not await SystemdNeedDaemonReload.process(
        CannedShellHost(host.shells[0].replace("NeedDaemonReload=yes", "NeedDaemonReload=no")),
        "httpd",
    )
    # An empty answer (a missing ``systemctl``, a failed read) is not pending.
    assert not await SystemdNeedDaemonReload.process(CannedShellHost(""), "httpd")


async def test_systemd_need_daemon_reload_scoped_read_uses_the_property_only():
    host = CannedShellHost(
        "NeedDaemonReload=no\n"
        "FragmentPath=/usr/lib/systemd/system/httpd.service\n"
        "DropInPaths=\n"
    )
    assert not await SystemdNeedDaemonReload.process(host, "httpd", machine="testmachine")
    assert host.shells == [
        f'u=httpd.service; systemctl --machine=testmachine {_PROPERTY_READ}'
    ]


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


async def test_service_forwards_global_options_to_every_systemctl_command():
    host = SimulatedHost(
        name="h",
        services={"httpd.service": "failed"},
        systemd_reload_pending={"httpd.service"},
    )
    options = {"no_block": True, "force": True}
    _ctx, commands = await materialize(
        host,
        op(
            systemd.service,
            service="httpd",
            daemon_reload=True,
            reset_failed=True,
            enabled=True,
            **options,
        ),
    )
    assert commands == [
        SystemctlCommand(action="daemon-reload", **options),
        SystemctlCommand(action="reset-failed", unit="httpd.service", **options),
        SystemctlCommand(action="start", unit="httpd.service", **options),
        SystemctlCommand(action="enable", unit="httpd.service", **options),
    ]


async def test_service_restart_sleep_and_reload_forward_global_options():
    host = SimulatedHost(name="h", services={"httpd.service": "active"})
    options = {"no_block": True, "force": True}
    _ctx, commands = await materialize(
        host,
        op(systemd.service, service="httpd", restarted=True, sleep=2, reloaded=True, **options),
    )
    assert commands == [
        SystemctlCommand(action="stop", unit="httpd.service", **options),
        StringCommand("sleep 2"),
        SystemctlCommand(action="start", unit="httpd.service", **options),
        SystemctlCommand(action="reload", unit="httpd.service", **options),
    ]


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


@pytest.mark.parametrize(
    "runtime_options",
    [
        {"running": True},
        {"running": False},
        {"restarted": True},
        {"reloaded": True},
        {"daemon_reload": True},
        {"reset_failed": True},
        {"soft_reload": True},
        {"now": True},
        {"sleep": 1},
    ],
)
async def test_service_global_scope_rejects_runtime_options(runtime_options):
    host = SimulatedHost(name="h")
    kwargs = {"running": None, **runtime_options}
    with pytest.raises(ValueError):
        await materialize(
            host, op(systemd.service, service="httpd", global_scope=True, **kwargs)
        )


async def test_daemon_reload_rejects_global_scope():
    host = SimulatedHost(name="h")
    with pytest.raises(ValueError):
        await materialize(host, op(systemd.daemon_reload, global_scope=True))


def test_server_service_is_a_deprecated_alias():
    # The relocation keeps ``server.service`` as the very same function object.
    assert server.service is systemd.service
    assert server.SystemctlCommand is SystemctlCommand
    assert server.SystemdServiceState is SystemdServiceState
    assert server.SystemdServiceEnabled is SystemdServiceEnabled


async def test_service_starts_an_inactive_unit():
    host = SimulatedHost(name="h", services={"httpd.service": "inactive"})
    ctx, commands = await materialize(host, op(systemd.service, service="httpd"))
    assert ctx.changed
    assert "will start" in ctx.reason
    assert commands == [SystemctlCommand(action="start", unit="httpd.service")]


async def test_service_treats_activating_as_not_running():
    host = SimulatedHost(name="h", services={"httpd.service": "activating"})
    _ctx, commands = await materialize(host, op(systemd.service, service="httpd"))
    assert commands == [SystemctlCommand(action="start", unit="httpd.service")]


async def test_service_no_change_when_already_running():
    host = SimulatedHost(name="h", services={"httpd.service": "active"})
    ctx, commands = await materialize(host, op(systemd.service, service="httpd"))
    assert not ctx.changed
    assert ctx.reason == "httpd.service already running"
    assert commands == []


async def test_service_stops_a_running_unit():
    host = SimulatedHost(name="h", services={"httpd.service": "active"})
    ctx, commands = await materialize(
        host, op(systemd.service, service="httpd", running=False)
    )
    assert ctx.changed
    assert commands == [SystemctlCommand(action="stop", unit="httpd.service")]


async def test_service_restart_only_when_running():
    running = SimulatedHost(name="h", services={"httpd.service": "active"})
    ctx, commands = await materialize(
        running, op(systemd.service, service="httpd", restarted=True)
    )
    assert ctx.changed
    assert commands == [SystemctlCommand(action="restart", unit="httpd.service")]

    stopped = SimulatedHost(name="h", services={"httpd.service": "inactive"})
    _, commands = await materialize(
        stopped, op(systemd.service, service="httpd", restarted=True)
    )
    # A stopped unit is started, not restarted (the baseline's handle_service_control).
    assert commands == [SystemctlCommand(action="start", unit="httpd.service")]


async def test_service_enables_and_disables_on_boot():
    host = SimulatedHost(name="h", services={"httpd.service": "active"})
    ctx, commands = await materialize(
        host, op(systemd.service, service="httpd", enabled=True)
    )
    assert ctx.changed
    assert commands == [SystemctlCommand(action="enable", unit="httpd.service")]

    host.enabled_services.add("httpd.service")
    ctx, commands = await materialize(
        host, op(systemd.service, service="httpd", enabled=True)
    )
    assert not ctx.changed
    assert commands == []

    ctx, commands = await materialize(
        host, op(systemd.service, service="httpd", enabled=False)
    )
    assert commands == [SystemctlCommand(action="disable", unit="httpd.service")]


async def test_service_enabled_none_leaves_boot_setting_alone():
    host = SimulatedHost(name="h", services={"httpd.service": "active"})
    ctx, commands = await materialize(host, op(systemd.service, service="httpd"))
    assert commands == []
    assert "enabled" not in ctx.reason


async def test_service_running_none_leaves_active_state_alone():
    # The issue #63 sentinel (Ansible's ``state: omit``): ``running=None``
    # never yields a start or stop, whatever the unit's state.
    for state in ("active", "inactive", "activating", "failed"):
        host = SimulatedHost(name="h", services={"httpd.service": state})
        ctx, commands = await materialize(
            host, op(systemd.service, service="httpd", running=None)
        )
        assert not ctx.changed
        assert commands == []
        assert ctx.reason == "httpd.service active state left alone"


async def test_service_running_none_with_enabled_yields_only_disable():
    # The acceptance shape: ``state: omit`` + ``enabled:`` maps to exactly one
    # request yielding at most the boot command, never a start/stop.
    host = SimulatedHost(
        name="h",
        services={"httpd.service": "active"},
        enabled_services={"httpd.service"},
    )
    ctx, commands = await materialize(
        host, op(systemd.service, service="httpd", running=None, enabled=False)
    )
    assert ctx.changed
    assert commands == [SystemctlCommand(action="disable", unit="httpd.service")]
    assert ctx.reason == (
        "httpd.service active state left alone; httpd.service enabled, will disable"
    )


async def test_service_left_alone_reason_differs_from_converged_states():
    # The no-op reason distinguishes "left alone" from the fixed
    # "already running/stopped" wordings.
    active = SimulatedHost(name="h", services={"httpd.service": "active"})
    ctx, _commands = await materialize(active, op(systemd.service, service="httpd"))
    assert ctx.reason == "httpd.service already running"
    inactive = SimulatedHost(name="h", services={"httpd.service": "inactive"})
    ctx, _commands = await materialize(
        inactive, op(systemd.service, service="httpd", running=False)
    )
    assert ctx.reason == "httpd.service already stopped"
    ctx, _commands = await materialize(
        active, op(systemd.service, service="httpd", running=None)
    )
    assert ctx.reason == "httpd.service active state left alone"


async def test_service_running_none_still_gates_restart_on_real_state():
    # The sentinel only suppresses the start/stop direction; restarted stays
    # gated on the real state -- an active unit is restarted, an inactive one
    # is neither started nor restarted.
    running = SimulatedHost(name="h", services={"httpd.service": "active"})
    ctx, commands = await materialize(
        running, op(systemd.service, service="httpd", running=None, restarted=True)
    )
    assert ctx.changed
    assert commands == [SystemctlCommand(action="restart", unit="httpd.service")]

    stopped = SimulatedHost(name="h", services={"httpd.service": "inactive"})
    ctx, commands = await materialize(
        stopped, op(systemd.service, service="httpd", running=None, restarted=True)
    )
    assert not ctx.changed
    assert commands == []


async def test_service_daemon_reload_yields_first_when_the_unit_is_pending():
    # The state-gated reload (issue #50): a pending unit -- what a
    # ``files.install`` of the unit file leaves behind -- yields the reload
    # before anything else.
    host = SimulatedHost(
        name="h",
        services={"httpd.service": "inactive"},
        enabled_services=set(),
        systemd_reload_pending={"httpd.service"},
    )
    ctx, commands = await materialize(
        host,
        op(systemd.service, service="httpd", enabled=True, daemon_reload=True),
    )
    assert ctx.changed
    assert commands == [
        SystemctlCommand(action="daemon-reload"),
        SystemctlCommand(action="start", unit="httpd.service"),
        SystemctlCommand(action="enable", unit="httpd.service"),
    ]


async def test_service_daemon_reload_skips_a_converged_unit():
    # The next pass with the unit unchanged: NeedDaemonReload=no, so the same
    # request plans nothing -- the convergence the stateless flag destroyed.
    host = SimulatedHost(
        name="h",
        services={"httpd.service": "active"},
        enabled_services={"httpd.service"},
    )
    ctx, commands = await materialize(
        host,
        op(systemd.service, service="httpd", enabled=True, daemon_reload=True),
    )
    assert not ctx.changed
    assert commands == []


async def test_service_daemon_reload_then_restart_pending_unit():
    # The handler request shape of issue #50: daemon-reload, then restart.
    host = SimulatedHost(
        name="h",
        services={"firewall.service": "active"},
        systemd_reload_pending={"firewall.service"},
    )
    ctx, commands = await materialize(
        host,
        op(
            systemd.service,
            service="firewall",
            daemon_reload=True,
            restarted=True,
        ),
    )
    assert ctx.changed
    assert commands == [
        SystemctlCommand(action="daemon-reload"),
        SystemctlCommand(action="restart", unit="firewall.service"),
    ]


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


# --- service: baseline operation fixture parity -------------------------------


@pytest.mark.parametrize(
    ("service", "kwargs", "state", "enabled_units", "expected", "changed"),
    [
        # The baseline's own operation fixtures (tests/operations/systemd.service/),
        # replayed over the SimulatedHost seams. SystemdStatus's running bool
        # maps to the ActiveState string the seam stores (true -> "active",
        # false -> "inactive"); SystemdEnabled's bool maps to membership in
        # enabled_services. The expected strings are the baseline's verbatim.
        ("redis-server.service", {}, "inactive", [], ["systemctl start redis-server.service"], True),
        ("redis-server.service", {"running": False}, "inactive", [], [], False),
        ("redis-server.service", {}, "active", [], [], False),
        ("some-timer.timer", {}, "inactive", [], ["systemctl start some-timer.timer"], True),
        ("logrotate.timer", {}, "inactive", [], ["systemctl start logrotate.timer"], True),
        ("redis-server", {}, "inactive", [], ["systemctl start redis-server.service"], True),
        ("redis-server.service", {"daemon_reload": True}, "active", [], ["systemctl daemon-reload"], True),
        ("redis-server.service", {"user_mode": True}, "inactive", [], ["systemctl --user start redis-server.service"], True),
        ("redis-server.service", {"machine": "testmachine"}, "inactive", [], ["systemctl --machine=testmachine start redis-server.service"], True),
        ("redis-server.service", {"user_mode": True, "machine": "testmachine", "user_name": "testuser"}, "inactive", [], ["systemctl --user --machine=testuser@testmachine start redis-server.service"], True),
        ("redis-server.service", {"daemon_reload": True, "user_mode": True}, "active", [], ["systemctl --user daemon-reload"], True),
        ("redis-server.service", {"daemon_reload": True, "machine": "testmachine"}, "active", [], ["systemctl --machine=testmachine daemon-reload"], True),
        ("redis-server.service", {"daemon_reload": True, "user_mode": True, "machine": "testmachine", "user_name": "testuser"}, "active", [], ["systemctl --user --machine=testuser@testmachine daemon-reload"], True),
        ("redis-server.service", {"enabled": True}, "active", [], ["systemctl enable redis-server.service"], True),
        ("redis-server.service", {"enabled": False}, "active", ["redis-server.service"], ["systemctl disable redis-server.service"], True),
        ("my-service; whoami", {"enabled": True}, "active", [], ["systemctl enable 'my-service; whoami.service'"], True),
        ("redis-server.service", {"enabled": True, "user_mode": True}, "active", [], ["systemctl --user enable redis-server.service"], True),
        ("redis-server.service", {"enabled": True, "user_mode": True, "machine": "testmachine", "user_name": "testuser"}, "active", [], ["systemctl --user --machine=testuser@testmachine enable redis-server.service"], True),
        ("redis-server.service", {"enabled": True, "machine": "testmachine"}, "active", [], ["systemctl --machine=testmachine enable redis-server.service"], True),
        ("redis-server.service", {"enabled": False, "user_mode": True}, "active", ["redis-server.service"], ["systemctl --user disable redis-server.service"], True),
        ("redis-server.service", {"enabled": False, "user_mode": True, "machine": "testmachine", "user_name": "testuser"}, "active", ["redis-server.service"], ["systemctl --user --machine=testuser@testmachine disable redis-server.service"], True),
        ("redis-server.service", {"enabled": False, "machine": "testmachine"}, "active", ["redis-server.service"], ["systemctl --machine=testmachine disable redis-server.service"], True),
        ("my-service; whoami", {"enabled": False}, "active", ["my-service; whoami.service"], ["systemctl disable 'my-service; whoami.service'"], True),
    ],
)
async def test_service_matches_baseline_operation_fixtures(
    service, kwargs: dict, state: str, enabled_units: list, expected: list, changed: bool
):
    host = SimulatedHost(
        name="h",
        services={unit_name(service): state},
        enabled_services=set(enabled_units),
        # The gated ``daemon_reload`` flag (issue #50) reads
        # ``SystemdNeedDaemonReload``; seed the pending seam so the baseline
        # fixtures' ``daemon-reload`` rows answer "yes", as they do after a
        # real unit-file write.
        systemd_reload_pending=(
            {unit_name(service)} if kwargs.get("daemon_reload") else set()
        ),
    )
    ctx, commands = await materialize(host, op(systemd.service, service=service, **kwargs))
    assert ctx.changed is changed
    assert [command_shell(cmd) for cmd in commands] == expected


# --- service: reemote option extensions -------------------------------------


async def test_service_reloaded_only_when_running():
    running = SimulatedHost(name="h", services={"httpd.service": "active"})
    ctx, commands = await materialize(
        running, op(systemd.service, service="httpd", reloaded=True)
    )
    assert ctx.changed
    assert commands == [SystemctlCommand(action="reload", unit="httpd.service")]
    assert "will reload" in ctx.reason

    stopped = SimulatedHost(name="h", services={"httpd.service": "inactive"})
    _, commands = await materialize(
        stopped, op(systemd.service, service="httpd", reloaded=True)
    )
    # A stopped unit is started, not reloaded.
    assert commands == [SystemctlCommand(action="start", unit="httpd.service")]


async def test_service_soft_reload_uses_reload_or_try_restart():
    host = SimulatedHost(name="h", services={"httpd.service": "active"})
    ctx, commands = await materialize(
        host, op(systemd.service, service="httpd", reloaded=True, soft_reload=True)
    )
    assert ctx.changed
    assert commands == [
        SystemctlCommand(action="reload-or-try-restart", unit="httpd.service")
    ]


async def test_service_reset_failed_clears_a_failed_unit_before_start():
    host = SimulatedHost(name="h", services={"httpd.service": "failed"})
    ctx, commands = await materialize(
        host, op(systemd.service, service="httpd", reset_failed=True)
    )
    assert ctx.changed
    assert commands == [
        SystemctlCommand(action="reset-failed", unit="httpd.service"),
        SystemctlCommand(action="start", unit="httpd.service"),
    ]
    assert "will reset-failed" in ctx.reason


async def test_service_reset_failed_is_a_noop_when_not_failed():
    host = SimulatedHost(name="h", services={"httpd.service": "active"})
    ctx, commands = await materialize(
        host, op(systemd.service, service="httpd", reset_failed=True)
    )
    assert not ctx.changed
    assert commands == []


async def test_service_now_starts_and_stops_with_the_boot_setting():
    host = SimulatedHost(name="h", services={"httpd.service": "inactive"})
    ctx, commands = await materialize(
        host, op(systemd.service, service="httpd", enabled=True, now=True)
    )
    assert ctx.changed
    # running=True (default) starts it, then enable --now is yielded too.
    assert commands == [
        SystemctlCommand(action="start", unit="httpd.service"),
        SystemctlCommand(action="enable", unit="httpd.service", now=True),
    ]

    host = SimulatedHost(
        name="h", services={"httpd.service": "active"}, enabled_services={"httpd.service"}
    )
    _, commands = await materialize(
        host, op(systemd.service, service="httpd", running=False, enabled=False, now=True)
    )
    assert commands == [
        SystemctlCommand(action="stop", unit="httpd.service"),
        SystemctlCommand(action="disable", unit="httpd.service", now=True),
    ]


async def test_service_now_without_enabled_change_has_no_effect():
    host = SimulatedHost(name="h", services={"httpd.service": "active"})
    ctx, commands = await materialize(host, op(systemd.service, service="httpd", now=True))
    assert not ctx.changed
    assert commands == []


async def test_service_sleep_splits_the_restart_into_stop_sleep_start():
    # Ansible's ``sleep:`` parity (issue #44): the restart becomes three
    # commands, the pause a raw ``sleep`` riding the request's elevation.
    host = SimulatedHost(name="h", services={"httpd.service": "active"})
    ctx, commands = await materialize(
        host, op(systemd.service, service="httpd", restarted=True, sleep=5)
    )
    assert ctx.changed
    assert ctx.reason == (
        "httpd.service already running; "
        "httpd.service will restart (stop, sleep 5s, start)"
    )
    assert commands == [
        SystemctlCommand(action="stop", unit="httpd.service"),
        StringCommand("sleep 5"),
        SystemctlCommand(action="start", unit="httpd.service"),
    ]
    assert [command_shell(cmd, sudo=True) for cmd in commands] == [
        "sudo systemctl stop httpd.service",
        "sudo sleep 5",
        "sudo systemctl start httpd.service",
    ]


async def test_service_sleep_none_keeps_the_single_restart():
    # The default path is byte-identical to the pre-``sleep`` operation.
    host = SimulatedHost(name="h", services={"httpd.service": "active"})
    ctx, commands = await materialize(
        host, op(systemd.service, service="httpd", restarted=True, sleep=None)
    )
    assert ctx.reason == "httpd.service already running; httpd.service will restart"
    assert commands == [SystemctlCommand(action="restart", unit="httpd.service")]


async def test_service_sleep_zero_still_splits_the_restart():
    # ``sleep=0`` is a request for the split, not an absent sleep.
    host = SimulatedHost(name="h", services={"httpd.service": "active"})
    _ctx, commands = await materialize(
        host, op(systemd.service, service="httpd", restarted=True, sleep=0)
    )
    assert commands == [
        SystemctlCommand(action="stop", unit="httpd.service"),
        StringCommand("sleep 0"),
        SystemctlCommand(action="start", unit="httpd.service"),
    ]


async def test_service_sleep_is_inert_on_the_other_paths():
    # A stopped unit is started rather than restarted, so there is no stop to
    # pause after.
    stopped = SimulatedHost(name="h", services={"httpd.service": "inactive"})
    _ctx, commands = await materialize(
        stopped, op(systemd.service, service="httpd", restarted=True, sleep=5)
    )
    assert commands == [SystemctlCommand(action="start", unit="httpd.service")]

    # Reload and the plain running/enabling verbs are unaffected.
    host = SimulatedHost(name="h", services={"httpd.service": "active"})
    _ctx, commands = await materialize(
        host, op(systemd.service, service="httpd", reloaded=True, sleep=5)
    )
    assert commands == [SystemctlCommand(action="reload", unit="httpd.service")]

    ctx, commands = await materialize(host, op(systemd.service, service="httpd", sleep=5))
    assert not ctx.changed
    assert commands == []


async def test_service_scope_is_forwarded_to_the_descriptors():
    host = SimulatedHost(name="h", services={"httpd.service": "inactive"})
    _ctx, commands = await materialize(
        host,
        op(
            systemd.service,
            service="httpd",
            user_mode=True,
            machine="testmachine",
            user_name="testuser",
        ),
    )
    assert commands == [
        SystemctlCommand(
            action="start",
            unit="httpd.service",
            user_mode=True,
            machine="testmachine",
            user_name="testuser",
        )
    ]


# --- facts: scope command rendering + forwarding -----------------------------


def test_fact_command_renders_scope():
    assert SystemdServiceState.command("httpd") == (
        "systemctl show -p ActiveState --value httpd.service"
    )
    assert SystemdServiceState.command("httpd", user_mode=True) == (
        "systemctl --user show -p ActiveState --value httpd.service"
    )
    assert SystemdServiceState.command("httpd", machine="m", user_name="u") == (
        "systemctl --machine=u@m show -p ActiveState --value httpd.service"
    )
    assert SystemdServiceEnabled.command("httpd", user_name="u") == (
        "systemctl --machine=u@.host show -p UnitFileState --value httpd.service"
    )


async def test_fact_process_forwards_scope_to_the_shell():
    host = CannedShellHost("active\n")
    assert await SystemdServiceState.process(host, "httpd", user_mode=True) == "active"
    assert host.shells == ["systemctl --user show -p ActiveState --value httpd.service"]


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


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({}, "systemctl daemon-reload"),
        ({"user_mode": True}, "systemctl --user daemon-reload"),
        ({"machine": "testmachine"}, "systemctl --machine=testmachine daemon-reload"),
        (
            {"user_mode": True, "machine": "testmachine", "user_name": "testuser"},
            "systemctl --user --machine=testuser@testmachine daemon-reload",
        ),
    ],
)
async def test_daemon_reload_always_yields_with_scope(kwargs: dict, expected: str):
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, op(systemd.daemon_reload, **kwargs))
    # The no-unit form stays stateless and non-idempotent (issue #50 keeps
    # the baseline contract for callers who want the unconditional reload).
    assert ctx.changed
    assert ctx.reason == "daemon-reload"
    assert [command_shell(cmd) for cmd in commands] == [expected]


async def test_daemon_reload_gated_with_a_unit_yields_while_pending():
    host = SimulatedHost(name="h", systemd_reload_pending={"firewall.service"})
    ctx, commands = await materialize(host, op(systemd.daemon_reload, unit="firewall"))
    assert ctx.changed
    assert ctx.reason == "firewall.service reload-pending, will daemon-reload"
    assert commands == [SystemctlCommand(action="daemon-reload")]


async def test_daemon_reload_gated_with_a_unit_converges_to_no_change():
    # The next pass with the unit file unchanged: nothing pending, so the
    # same request plans no command and reports no change.
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, op(systemd.daemon_reload, unit="firewall"))
    assert not ctx.changed
    assert ctx.reason == "firewall.service not reload-pending, nothing to do"
    assert commands == []


async def test_daemon_reload_gated_forwards_the_scope():
    host = SimulatedHost(name="h", systemd_reload_pending={"httpd.service"})
    _ctx, commands = await materialize(
        host, op(systemd.daemon_reload, unit="httpd", user_mode=True)
    )
    assert commands == [SystemctlCommand(action="daemon-reload", user_mode=True)]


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


# --- SystemdStatus / SystemdEnabled: the baseline fact-fixture parity -------------

# The baseline's own fact fixtures (tests/facts/systemd.SystemdStatus/ and
# systemd.SystemdEnabled/), replayed verbatim through CannedShellHost. The
# four-unit output is shared by the user/machine scope fixtures; the
# eight-unit output and the invalid-line output are SystemdStatus-only.
_STATUS_OUTPUT_4 = (
    "Id=lvm2-activation.service\nSubState=dead\n\n"
    "Id=lvm2-lvmetad.service\nSubState=running\n\n"
    "Id=lvm2-lvmpolld.service\nSubState=dead\n\n"
    "Id=ebtables.timer\nSubState=exited"
)
_STATUS_FACT_4 = {
    "lvm2-activation.service": False,
    "lvm2-lvmetad.service": True,
    "lvm2-lvmpolld.service": False,
    "ebtables.timer": True,
}
_STATUS_OUTPUT_8 = (
    _STATUS_OUTPUT_4 + "\n\n"
    "Id=mnt-foo.mount\nSubState=mounted\n\n"
    "Id=multi-user.target\nSubState=active\n\n"
    "Id=system.slice\nSubState=active\n\n"
    "Id=dev-sda1.device\nSubState=plugged"
)
_STATUS_FACT_8 = {
    **_STATUS_FACT_4,
    "mnt-foo.mount": True,
    "multi-user.target": True,
    "system.slice": True,
    "dev-sda1.device": True,
}
_STATUS_OUTPUT_INVALID = (
    "Id=lvm2-activation.service\nSubState=dead\nnoblanklineinserthere\n"
    "Id=lvm2-lvmetad.service\nSubState=running\n\n\n\n"
    "Id=lvm2-lvmpolld.service\nSubState=dead\n-invalid-line==,yes\n"
    "Id=ebtables.timer\nSubState=exited"
)
_ENABLED_OUTPUT = (
    "Id=vboxadd.service\nUnitFileState=enabled\n\n"
    "Id=vgauth.timer\nUnitFileState=enabled\n\n"
    "Id=x11-common.service\nUnitFileState=masked"
)
_ENABLED_FACT = {
    "vboxadd.service": True,
    "vgauth.timer": True,
    "x11-common.service": False,
}


@pytest.mark.parametrize(
    ("fact_cls", "kwargs", "output", "expected_command", "expected_fact"),
    [
        # SystemdStatus: default, user, machine, user@machine, root@machine.
        (SystemdStatus, {}, _STATUS_OUTPUT_8,
         "systemctl show --all --property Id --property SubState '*'", _STATUS_FACT_8),
        (SystemdStatus, {"user_mode": True}, _STATUS_OUTPUT_4,
         "( systemctl --user show --all --property Id --property SubState '*' 2>/dev/null || true )",
         _STATUS_FACT_4),
        (SystemdStatus, {"machine": "testmachine", "user_name": "testuser"}, _STATUS_OUTPUT_4,
         "systemctl --machine=testuser@testmachine show --all --property Id --property SubState '*'",
         _STATUS_FACT_4),
        (SystemdStatus, {"machine": "testmachine"}, _STATUS_OUTPUT_4,
         "systemctl --machine=testmachine show --all --property Id --property SubState '*'",
         _STATUS_FACT_4),
        (SystemdStatus, {"user_mode": True, "machine": "testmachine", "user_name": "testuser"},
         _STATUS_OUTPUT_4,
         "( systemctl --user --machine=testuser@testmachine show --all --property Id --property SubState '*' 2>/dev/null || true )",
         _STATUS_FACT_4),
        # The invalid-line fixture: a no-'=' line resets the current unit, a
        # stray '-invalid-line==,yes' is ignored, blank lines never mispair.
        (SystemdStatus, {}, _STATUS_OUTPUT_INVALID,
         "systemctl show --all --property Id --property SubState '*'", _STATUS_FACT_4),
        # SystemdEnabled: the same scope matrix on UnitFileState.
        (SystemdEnabled, {}, _ENABLED_OUTPUT,
         "systemctl show --all --property Id --property UnitFileState '*'", _ENABLED_FACT),
        (SystemdEnabled, {"user_mode": True}, _ENABLED_OUTPUT,
         "( systemctl --user show --all --property Id --property UnitFileState '*' 2>/dev/null || true )",
         _ENABLED_FACT),
        (SystemdEnabled, {"machine": "testmachine", "user_name": "testuser"}, _ENABLED_OUTPUT,
         "systemctl --machine=testuser@testmachine show --all --property Id --property UnitFileState '*'",
         _ENABLED_FACT),
        (SystemdEnabled, {"machine": "testmachine"}, _ENABLED_OUTPUT,
         "systemctl --machine=testmachine show --all --property Id --property UnitFileState '*'",
         _ENABLED_FACT),
        (SystemdEnabled, {"user_mode": True, "machine": "testmachine", "user_name": "testuser"},
         _ENABLED_OUTPUT,
         "( systemctl --user --machine=testuser@testmachine show --all --property Id --property UnitFileState '*' 2>/dev/null || true )",
         _ENABLED_FACT),
    ],
)
async def test_status_enabled_match_baseline_fact_fixtures(
    fact_cls, kwargs: dict, output: str, expected_command: str, expected_fact: dict
):
    host = CannedShellHost(output)
    assert await fact_cls.process(host, **kwargs) == expected_fact
    assert host.shells == [expected_command]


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

_PROPERTIES_OUTPUT = (
    "Id=httpd.service\n"
    "Description=The Apache HTTP Server\n"
    "LoadState=loaded\n"
    "ActiveState=active\n"
    "SubState=running\n"
    "UnitFileState=enabled\n"
    "FragmentPath=/usr/lib/systemd/system/httpd.service\n"
    "MainPID=1234\n"
)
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


def test_unit_properties_command_rendering():
    props = "Id,Description,LoadState,ActiveState,SubState,UnitFileState,FragmentPath,MainPID"
    assert SystemdUnitProperties.command("httpd") == (
        f"systemctl show httpd.service --property={props}"
    )
    assert SystemdUnitProperties.command("httpd", user_mode=True) == (
        f"systemctl --user show httpd.service --property={props}"
    )
    assert SystemdUnitProperties.command("logrotate.timer", machine="m", user_name="u") == (
        f"systemctl --machine=u@m show logrotate.timer --property={props}"
    )


async def test_unit_properties_parses_raw_strings():
    host = CannedShellHost(_PROPERTIES_OUTPUT)
    assert await SystemdUnitProperties.process(host, "httpd") == _PROPERTIES_FACT


async def test_unit_properties_empty_output_is_empty_dict():
    assert await SystemdUnitProperties.process(CannedShellHost(""), "httpd") == {}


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


_STATUS_OUTPUT = (
    "Id=httpd.service\n"
    "Description=The Apache HTTP Server\n"
    "ActiveState=active\n"
    "ExecStart={ path=/usr/sbin/httpd ; argv[]=/usr/sbin/httpd -DFOREGROUND ;\n"
    "    ; ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; \n"
    "    code=(null) ; status=0/0 }\n"
    "ExecReload={ path=/usr/sbin/apache2ctl ; argv[]=/usr/sbin/apache2ctl graceful ; }\n"
    "MainPID=1234\n"
)


def test_unit_status_command_rendering():
    assert SystemdUnitStatus.command("httpd") == "systemctl show httpd.service"
    with pytest.raises(TypeError):
        SystemdUnitStatus.command("httpd", global_scope=True)
    assert SystemdUnitStatus.command("logrotate.timer", user_mode=True, machine="m") == (
        "systemctl --user --machine=m show logrotate.timer"
    )


async def test_unit_status_parses_full_output_and_multiline_exec_properties():
    host = CannedShellHost(_STATUS_OUTPUT)
    result = await SystemdUnitStatus.process(host, "httpd")
    assert host.shells == ["systemctl show httpd.service"]
    assert result["Id"] == "httpd.service"
    assert result["MainPID"] == "1234"
    assert "\n" in result["ExecStart"]
    assert result["ExecStart"].startswith("{ path=/usr/sbin/httpd")
    assert result["ExecStart"].endswith("code=(null) ; status=0/0 }")
    assert result["ExecReload"] == (
        "{ path=/usr/sbin/apache2ctl ; argv[]=/usr/sbin/apache2ctl graceful ; }"
    )


async def test_unit_status_does_not_treat_a_braced_description_as_multiline():
    output = (
        "Description={not an Exec property}\n"
        "Id=httpd.service\n"
        "ActiveState=active\n"
    )
    assert await SystemdUnitStatus.process(CannedShellHost(output), "httpd") == {
        "Description": "{not an Exec property}",
        "Id": "httpd.service",
        "ActiveState": "active",
    }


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

_FAILED_OUTPUT = (
    "\u25cf httpd.service loaded failed failed The Apache HTTP Server\n"
    "nginx.service loaded failed failed A high performance web server\n"
)
_FAILED_FACT = [
    {"unit": "httpd.service", "load": "loaded", "active": "failed", "sub": "failed",
     "description": "The Apache HTTP Server"},
    {"unit": "nginx.service", "load": "loaded", "active": "failed", "sub": "failed",
     "description": "A high performance web server"},
]


def test_failed_units_command_rendering():
    assert SystemdFailedUnits.command() == "systemctl --failed --no-legend --no-pager"
    assert SystemdFailedUnits.command(user_mode=True) == (
        "systemctl --user --failed --no-legend --no-pager"
    )


async def test_failed_units_parses_rows_and_strips_the_bullet():
    assert await SystemdFailedUnits.process(CannedShellHost(_FAILED_OUTPUT)) == _FAILED_FACT


async def test_failed_units_empty_and_short_rows():
    assert await SystemdFailedUnits.process(CannedShellHost("")) == []
    # A row with fewer than four columns is skipped; a description-less row
    # keeps an empty description.
    output = "foo.service loaded failed\nbar.service loaded failed failed\n"
    assert await SystemdFailedUnits.process(CannedShellHost(output)) == [
        {"unit": "bar.service", "load": "loaded", "active": "failed", "sub": "failed",
         "description": ""},
    ]


async def test_failed_units_seam_read_copies_each_entry():
    host = SimulatedHost(name="h", systemd_failed_units=_FAILED_FACT)
    result = await SystemdFailedUnits.process(host)
    assert result == _FAILED_FACT
    result[0]["active"] = "active"
    assert host.systemd_failed_units[0]["active"] == "failed"


# --- SystemdTimers -----------------------------------------------------------

_TIMERS_OUTPUT = (
    "Id=logrotate.timer\nActiveState=active\nUnitFileState=enabled\n"
    "NextElapseUSecRealtime=1700000000000000\nLastTriggerUSec=1699990000000000\n\n"
    "Id=fstrim.timer\nActiveState=inactive\nUnitFileState=enabled\n"
    "NextElapseUSecRealtime=0\nLastTriggerUSec=0\n"
)
_TIMERS_FACT = {
    "logrotate.timer": {"active_state": "active", "unit_file_state": "enabled",
                        "next_elapse_usec": 1700000000000000, "last_trigger_usec": 1699990000000000},
    "fstrim.timer": {"active_state": "inactive", "unit_file_state": "enabled",
                     "next_elapse_usec": None, "last_trigger_usec": None},
}


def test_timers_command_rendering():
    props = "Id,ActiveState,UnitFileState,NextElapseUSecRealtime,LastTriggerUSec"
    assert SystemdTimers.command() == f"systemctl show '*.timer' --property={props}"
    assert SystemdTimers.command(machine="m") == (
        f"systemctl --machine=m show '*.timer' --property={props}"
    )


async def test_timers_parses_blocks_and_maps_zero_to_none():
    assert await SystemdTimers.process(CannedShellHost(_TIMERS_OUTPUT)) == _TIMERS_FACT


async def test_timers_maps_a_formatted_timestamp_string_to_none():
    # Some systemd versions render LastTriggerUSec/NextElapseUSecRealtime as a
    # locale-formatted date string rather than the raw microsecond integer;
    # the parser must map that non-machine-readable form to None, not raise
    # ValueError (regression: a live `systemctl show '*.timer'` crashed int()).
    output = (
        "Id=logrotate.timer\nActiveState=active\nUnitFileState=enabled\n"
        "NextElapseUSecRealtime=Sun 2026-11-08 00:00:00 CET\n"
        "LastTriggerUSec=Sat 2026-11-07 05:52:09 CET\n"
    )
    assert await SystemdTimers.process(CannedShellHost(output)) == {
        "logrotate.timer": {"active_state": "active", "unit_file_state": "enabled",
                            "next_elapse_usec": None, "last_trigger_usec": None},
    }


async def test_timers_empty_output_is_empty_dict():
    assert await SystemdTimers.process(CannedShellHost("")) == {}


async def test_timers_seam_read_is_a_copy():
    host = SimulatedHost(name="h", systemd_timers=_TIMERS_FACT)
    result = await SystemdTimers.process(host)
    assert result == _TIMERS_FACT
    result["logrotate.timer"]["active_state"] = "inactive"
    assert host.systemd_timers["logrotate.timer"]["active_state"] == "active"


# --- SystemdUnitFiles --------------------------------------------------------

_UNIT_FILES_OUTPUT = (
    "httpd.service enabled enabled\n"
    "nginx.service disabled disabled\n"
    "getty@.service enabled enabled\n"
    "systemd-tmpfiles-clean.timer static -\n"
    "foo.service generated\n"
    "5 unit files listed.\n"
)
_UNIT_FILES_FACT = {
    "httpd.service": {"state": "enabled", "preset": "enabled"},
    "nginx.service": {"state": "disabled", "preset": "disabled"},
    "getty@.service": {"state": "enabled", "preset": "enabled"},
    "systemd-tmpfiles-clean.timer": {"state": "static", "preset": "-"},
    "foo.service": {"state": "generated", "preset": ""},
}


def test_unit_files_command_rendering():
    assert SystemdUnitFiles.command() == "systemctl list-unit-files --no-legend --no-pager"
    assert SystemdUnitFiles.command(user_mode=True, user_name="u") == (
        "systemctl --user --machine=u@.host list-unit-files --no-legend --no-pager"
    )


async def test_unit_files_parses_rows_and_skips_the_footer():
    assert await SystemdUnitFiles.process(CannedShellHost(_UNIT_FILES_OUTPUT)) == _UNIT_FILES_FACT


async def test_unit_files_empty_output_is_empty_dict():
    assert await SystemdUnitFiles.process(CannedShellHost("")) == {}


async def test_unit_files_seam_read_is_a_copy():
    host = SimulatedHost(name="h", systemd_unit_files=_UNIT_FILES_FACT)
    result = await SystemdUnitFiles.process(host)
    assert result == _UNIT_FILES_FACT
    result["httpd.service"]["state"] = "masked"
    assert host.systemd_unit_files["httpd.service"]["state"] == "enabled"


# --- SystemdVersion ----------------------------------------------------------

_VERSION_OUTPUT = (
    "systemd 255 (255.4-1ubuntu8.6)\n"
    "+PAM +AUDIT +SELINUX +APPARMOR +IMA +SMACK +SECCOMP\n"
)
_VERSION_FACT = {
    "version": 255,
    "release": "255.4-1ubuntu8.6",
    "features": "+PAM +AUDIT +SELINUX +APPARMOR +IMA +SMACK +SECCOMP",
}


def test_version_command_is_global():
    assert SystemdVersion.COMMAND == "systemctl --version"


async def test_version_parses_the_banner():
    host = CannedShellHost(_VERSION_OUTPUT)
    assert await SystemdVersion.process(host) == _VERSION_FACT
    assert host.shells == ["systemctl --version"]


async def test_version_empty_output_is_version_none():
    assert await SystemdVersion.process(CannedShellHost("")) == {
        "version": None, "release": "", "features": ""
    }


async def test_version_seam_default_and_seeded():
    assert await SystemdVersion.process(SimulatedHost(name="h")) == {
        "version": None, "release": "", "features": ""
    }
    host = SimulatedHost(name="h", systemd_version=_VERSION_FACT)
    assert await SystemdVersion.process(host) == _VERSION_FACT


# --- SystemdSystemState ------------------------------------------------------


def test_system_state_command_rendering():
    assert SystemdSystemState.command() == "systemctl is-system-running || true"
    assert SystemdSystemState.command(user_mode=True) == (
        "systemctl --user is-system-running || true"
    )


async def test_system_state_parses_the_health_word():
    assert await SystemdSystemState.process(CannedShellHost("degraded\n")) == "degraded"
    assert await SystemdSystemState.process(CannedShellHost("running\n")) == "running"


async def test_system_state_empty_output_is_unknown():
    assert await SystemdSystemState.process(CannedShellHost("")) == "unknown"
    assert await SystemdSystemState.process(CannedShellHost("\n\n")) == "unknown"


async def test_system_state_seam_default_and_seeded():
    assert await SystemdSystemState.process(SimulatedHost(name="h")) == "unknown"
    host = SimulatedHost(name="h", systemd_system_state="running")
    assert await SystemdSystemState.process(host) == "running"


# --- SystemdDependencies -----------------------------------------------------

_DEPENDENCIES_OUTPUT = (
    "Requires=network.target remote-fs.target\n"
    "Wants=\n"
    "After=network.target remote-fs.target basic.target\n"
    "Before=multi-user.target\n"
    "Conflicts=\n"
)
_DEPENDENCIES_FACT = {
    "Requires": ["network.target", "remote-fs.target"],
    "Wants": [],
    "After": ["network.target", "remote-fs.target", "basic.target"],
    "Before": ["multi-user.target"],
    "Conflicts": [],
}


def test_dependencies_command_rendering():
    props = "Requires,Wants,After,Before,Conflicts"
    assert SystemdDependencies.command("httpd") == (
        f"systemctl show httpd.service --property={props}"
    )
    assert SystemdDependencies.command("httpd", machine="m", user_name="u") == (
        f"systemctl --machine=u@m show httpd.service --property={props}"
    )


async def test_dependencies_parses_unit_lists():
    assert await SystemdDependencies.process(CannedShellHost(_DEPENDENCIES_OUTPUT), "httpd") == (
        _DEPENDENCIES_FACT
    )


async def test_dependencies_ignores_stray_keys_and_empty_output():
    assert await SystemdDependencies.process(CannedShellHost(""), "httpd") == {}
    assert await SystemdDependencies.process(CannedShellHost("Foo=bar\n"), "httpd") == {}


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


async def test_mask_masks_an_unmasked_unit():
    host = SimulatedHost(
        name="h", systemd_unit_properties={"httpd.service": {"UnitFileState": "disabled"}}
    )
    ctx, commands = await materialize(host, op(systemd.mask, unit="httpd"))
    assert ctx.changed
    assert "will mask" in ctx.reason
    assert commands == [SystemctlCommand(action="mask", unit="httpd.service")]


async def test_mask_no_change_when_already_masked():
    host = SimulatedHost(
        name="h", systemd_unit_properties={"httpd.service": {"UnitFileState": "masked"}}
    )
    ctx, commands = await materialize(host, op(systemd.mask, unit="httpd"))
    assert not ctx.changed
    assert ctx.reason == "httpd.service already masked"
    assert commands == []


async def test_mask_unmasks_a_masked_unit():
    host = SimulatedHost(
        name="h", systemd_unit_properties={"httpd.service": {"UnitFileState": "masked"}}
    )
    ctx, commands = await materialize(host, op(systemd.mask, unit="httpd", masked=False))
    assert ctx.changed
    assert commands == [SystemctlCommand(action="unmask", unit="httpd.service")]


async def test_mask_unmask_no_change_when_not_masked():
    host = SimulatedHost(name="h", systemd_unit_properties={})
    ctx, commands = await materialize(host, op(systemd.mask, unit="httpd", masked=False))
    assert not ctx.changed
    assert ctx.reason == "httpd.service already unmasked"
    assert commands == []


async def test_mask_forwards_scope_to_fact_and_descriptor():
    host = SimulatedHost(
        name="h", systemd_unit_properties={"httpd.service": {"UnitFileState": "disabled"}}
    )
    _ctx, commands = await materialize(host, op(systemd.mask, unit="httpd", user_mode=True))
    assert commands == [SystemctlCommand(action="mask", unit="httpd.service", user_mode=True)]
    assert command_shell(commands[0]) == "systemctl --user mask httpd.service"


async def test_mask_forwards_global_options_and_converges():
    host = SimulatedHost(
        name="h",
        systemd_unit_files={"httpd.service": {"state": "disabled", "preset": ""}},
    )
    options = {"global_scope": True, "no_block": True, "force": True}
    ctx, commands = await materialize(host, op(systemd.mask, unit="httpd", **options))
    assert ctx.changed
    assert commands == [SystemctlCommand(action="mask", unit="httpd.service", **options)]
    assert command_shell(commands[0]) == (
        "systemctl --global --no-block --force mask httpd.service"
    )

    await send_command(host, commands[0])
    ctx, commands = await materialize(host, op(systemd.mask, unit="httpd", **options))
    assert not ctx.changed
    assert commands == []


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


async def test_reset_failed_clears_a_failed_unit():
    host = SimulatedHost(name="h", services={"httpd.service": "failed"})
    ctx, commands = await materialize(host, op(systemd.reset_failed, unit="httpd"))
    assert ctx.changed
    assert "will reset-failed" in ctx.reason
    assert commands == [SystemctlCommand(action="reset-failed", unit="httpd.service")]


async def test_reset_failed_no_change_when_not_failed():
    host = SimulatedHost(name="h", services={"httpd.service": "active"})
    ctx, commands = await materialize(host, op(systemd.reset_failed, unit="httpd"))
    assert not ctx.changed
    assert commands == []


async def test_reset_failed_rejects_global_scope():
    host = SimulatedHost(name="h", services={"httpd.service": "failed"})
    with pytest.raises(ValueError):
        await materialize(host, op(systemd.reset_failed, unit="httpd", global_scope=True))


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
_SYSUSERS_CONTENT = 'u myapp - "My App" /nonexistent /sbin/nologin\n'
_SYSUSERS_PATH = "/etc/sysusers.d/myapp.conf"
# The dest-derived spools (and their sha1-derived parent directories) the
# file operations upload to -- one per managed path, and always inside a /tmp
# subdirectory rather than at the top level of /tmp.
_DROPIN_SPOOL = _spool_path(_DROPIN_PATH)
_DROPIN_SPOOL_DIR = _DROPIN_SPOOL.rsplit("/", 1)[0]
_TMPFILES_SPOOL = _spool_path(_TMPFILES_PATH)
_SYSUSERS_SPOOL = _spool_path(_SYSUSERS_PATH)


async def test_dropin_writes_when_absent_then_reloads():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host,
        op(systemd.dropin, unit="httpd", filename="override", content=_DROPIN_CONTENT),
    )
    assert ctx.changed
    assert commands == [
        SystemdFileUploadCommand(content=_DROPIN_CONTENT, dest=_DROPIN_SPOOL),
        SystemdFileInstallCommand(spool=_DROPIN_SPOOL, dest=_DROPIN_PATH),
        SystemctlCommand(action="daemon-reload"),
    ]


async def test_dropin_appends_conf_and_normalizes_the_unit():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host,
        op(systemd.dropin, unit="httpd", filename="override.conf", content=_DROPIN_CONTENT),
    )
    # An explicit .conf is not doubled; the bare unit gains .service.
    assert commands[1] == SystemdFileInstallCommand(spool=_DROPIN_SPOOL, dest=_DROPIN_PATH)


async def test_dropin_no_change_when_content_matches():
    host = SimulatedHost(name="h", remote_files={_DROPIN_PATH: _DROPIN_CONTENT.encode()})
    ctx, commands = await materialize(
        host,
        op(systemd.dropin, unit="httpd", filename="override", content=_DROPIN_CONTENT),
    )
    assert not ctx.changed
    assert ctx.reason == f"drop-in already up to date ({_DROPIN_PATH})"
    assert commands == []


async def test_dropin_restart_and_daemon_reload_options():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host,
        op(
            systemd.dropin, unit="httpd", filename="override", content=_DROPIN_CONTENT,
            restart=True,
        ),
    )
    assert commands[-1] == SystemctlCommand(action="restart", unit="httpd.service")
    assert SystemctlCommand(action="daemon-reload") in commands

    _ctx, commands = await materialize(
        host,
        op(
            systemd.dropin, unit="httpd", filename="override", content=_DROPIN_CONTENT,
            daemon_reload=False,
        ),
    )
    assert commands == [
        SystemdFileUploadCommand(content=_DROPIN_CONTENT, dest=_DROPIN_SPOOL),
        SystemdFileInstallCommand(spool=_DROPIN_SPOOL, dest=_DROPIN_PATH),
    ]


async def test_dropin_removes_when_absent_requested():
    host = SimulatedHost(name="h", remote_files={_DROPIN_PATH: _DROPIN_CONTENT.encode()})
    ctx, commands = await materialize(
        host,
        op(systemd.dropin, unit="httpd", filename="override", content="", present=False),
    )
    assert ctx.changed
    assert commands == [
        SystemdFileRemoveCommand(path=_DROPIN_PATH),
        SystemctlCommand(action="daemon-reload"),
    ]


async def test_dropin_absent_no_change_when_already_missing():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host,
        op(systemd.dropin, unit="httpd", filename="override", content="", present=False),
    )
    assert not ctx.changed
    assert commands == []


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


@pytest.mark.parametrize("runtime_option", [{"daemon_reload": True}, {"restart": True}])
async def test_dropin_global_scope_rejects_manager_commands(runtime_option):
    host = SimulatedHost(name="h")
    with pytest.raises(ValueError):
        await materialize(
            host,
            op(
                systemd.dropin,
                unit="httpd",
                filename="override",
                content=_DROPIN_CONTENT,
                global_scope=True,
                **runtime_option,
            ),
        )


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


async def test_tmpfiles_writes_and_applies():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, op(systemd.tmpfiles, filename="myapp", content=_TMPFILES_CONTENT)
    )
    assert ctx.changed
    assert commands == [
        SystemdFileUploadCommand(content=_TMPFILES_CONTENT, dest=_TMPFILES_SPOOL),
        SystemdFileInstallCommand(spool=_TMPFILES_SPOOL, dest=_TMPFILES_PATH),
        SystemdTmpfilesCommand(path=_TMPFILES_PATH),
    ]


async def test_tmpfiles_no_change_when_content_matches():
    host = SimulatedHost(name="h", remote_files={_TMPFILES_PATH: _TMPFILES_CONTENT.encode()})
    ctx, commands = await materialize(
        host, op(systemd.tmpfiles, filename="myapp", content=_TMPFILES_CONTENT)
    )
    assert not ctx.changed
    assert commands == []


async def test_tmpfiles_removes_the_file_only():
    host = SimulatedHost(name="h", remote_files={_TMPFILES_PATH: _TMPFILES_CONTENT.encode()})
    ctx, commands = await materialize(
        host, op(systemd.tmpfiles, filename="myapp", content="", present=False)
    )
    assert ctx.changed
    # No apply step on removal -- already-created runtime files are untouched.
    assert commands == [SystemdFileRemoveCommand(path=_TMPFILES_PATH)]


async def test_sysusers_writes_and_applies():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, op(systemd.sysusers, filename="myapp", content=_SYSUSERS_CONTENT)
    )
    assert ctx.changed
    assert commands == [
        SystemdFileUploadCommand(content=_SYSUSERS_CONTENT, dest=_SYSUSERS_SPOOL),
        SystemdFileInstallCommand(spool=_SYSUSERS_SPOOL, dest=_SYSUSERS_PATH),
        SystemdSysusersCommand(path=_SYSUSERS_PATH),
    ]


async def test_sysusers_no_change_when_content_matches():
    host = SimulatedHost(name="h", remote_files={_SYSUSERS_PATH: _SYSUSERS_CONTENT.encode()})
    ctx, commands = await materialize(
        host, op(systemd.sysusers, filename="myapp", content=_SYSUSERS_CONTENT)
    )
    assert not ctx.changed
    assert commands == []


async def test_sysusers_removes_the_file_only_not_the_users():
    host = SimulatedHost(name="h", remote_files={_SYSUSERS_PATH: _SYSUSERS_CONTENT.encode()})
    ctx, commands = await materialize(
        host, op(systemd.sysusers, filename="myapp", content="", present=False)
    )
    assert ctx.changed
    assert commands == [SystemdFileRemoveCommand(path=_SYSUSERS_PATH)]


@pytest.mark.parametrize(
    ("operation", "filename", "content"),
    [
        (systemd.tmpfiles, "myapp", _TMPFILES_CONTENT),
        (systemd.sysusers, "myapp", _SYSUSERS_CONTENT),
    ],
)
async def test_system_scope_file_operations_reject_global_scope(
    operation, filename, content
):
    host = SimulatedHost(name="h")
    with pytest.raises(ValueError, match="global_scope is not supported"):
        await materialize(
            host,
            op(operation, filename=filename, content=content, global_scope=True),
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


async def test_timer_writes_rendered_unit_then_reloads():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host,
        op(
            systemd.timer,
            unit="backup",
            on_calendar="*-*-* 02:00:00",
            persistent=True,
            description="Nightly backup",
        ),
    )
    assert ctx.changed
    assert commands == [
        SystemdFileUploadCommand(content=_TIMER_CONTENT, dest=_TIMER_SPOOL),
        SystemdFileInstallCommand(spool=_TIMER_SPOOL, dest=_TIMER_PATH),
        SystemctlCommand(action="daemon-reload"),
    ]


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


async def test_timer_no_change_when_content_matches():
    host = SimulatedHost(name="h", remote_files={_TIMER_PATH: _TIMER_CONTENT.encode()})
    ctx, commands = await materialize(
        host,
        op(
            systemd.timer,
            unit="backup",
            on_calendar="*-*-* 02:00:00",
            persistent=True,
            description="Nightly backup",
        ),
    )
    assert not ctx.changed
    assert ctx.reason == f"timer already up to date ({_TIMER_PATH})"
    assert commands == []


async def test_timer_daemon_reload_and_no_block_force_options():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host,
        op(
            systemd.timer,
            unit="backup",
            on_calendar="daily",
            daemon_reload=False,
            no_block=True,
            force=True,
        ),
    )
    assert commands == [
        SystemdFileUploadCommand(content=_TIMER_DAILY_CONTENT, dest=_TIMER_SPOOL),
        SystemdFileInstallCommand(spool=_TIMER_SPOOL, dest=_TIMER_PATH),
    ]

    _ctx, commands = await materialize(
        host,
        op(
            systemd.timer,
            unit="backup",
            on_calendar="daily",
            no_block=True,
            force=True,
        ),
    )
    assert commands[-1] == SystemctlCommand(
        action="daemon-reload", no_block=True, force=True
    )
    assert command_shell(commands[-1]) == "systemctl --no-block --force daemon-reload"


async def test_timer_removes_when_absent_requested():
    host = SimulatedHost(name="h", remote_files={_TIMER_PATH: _TIMER_CONTENT.encode()})
    ctx, commands = await materialize(
        host, op(systemd.timer, unit="backup", present=False)
    )
    assert ctx.changed
    assert ctx.reason == f"timer {_TIMER_PATH} present, will remove"
    assert commands == [
        SystemdFileRemoveCommand(path=_TIMER_PATH),
        SystemctlCommand(action="daemon-reload"),
    ]

    _ctx, commands = await materialize(
        host,
        op(systemd.timer, unit="backup", present=False, daemon_reload=False),
    )
    assert commands == [SystemdFileRemoveCommand(path=_TIMER_PATH)]


async def test_timer_absent_no_change_when_already_missing():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host, op(systemd.timer, unit="backup", present=False)
    )
    assert not ctx.changed
    assert ctx.reason == f"timer already absent ({_TIMER_PATH})"
    assert commands == []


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


async def test_timer_global_scope_rejects_daemon_reload():
    host = SimulatedHost(name="h")
    with pytest.raises(ValueError, match="global_scope timers cannot chain"):
        await materialize(
            host,
            op(
                systemd.timer,
                unit="backup",
                on_calendar="daily",
                global_scope=True,
                daemon_reload=True,
            ),
        )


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


@pytest.mark.parametrize(
    "options",
    [
        {"on_calendar": None},
        {"on_calendar": ""},
        {"on_calendar": ("daily", "")},
        {"on_calendar": "daily\nPersistent=true"},
        {"on_calendar": "daily\r"},
        {"on_calendar": "daily\x00"},
        {"on_calendar": "daily\\"},
        {"on_calendar": ()},
        {"on_calendar": "daily", "description": ""},
        {"on_calendar": "daily", "description": "line\nbreak"},
        {"on_calendar": "daily", "description": "desc\\"},
        {"on_calendar": "daily", "unit": "backup.service"},
        {"on_calendar": "daily", "unit": ""},
        {"on_calendar": "daily", "unit": "bad/name"},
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
        {"on_calendar": 123},
        {"on_calendar": "daily", "persistent": "yes"},
        {"on_calendar": "daily", "description": 123},
        {"on_calendar": "daily", "present": "yes"},
        {"on_calendar": "daily", "daemon_reload": "yes"},
        {"on_calendar": "daily", "unit": 123},
    ],
)
async def test_timer_rejects_invalid_field_types(options):
    host = SimulatedHost(name="h")
    kwargs = {"unit": "backup", **options}
    with pytest.raises(TypeError):
        await materialize(host, op(systemd.timer, **kwargs))


# --- preset ------------------------------------------------------------------


async def test_preset_all_is_stateless():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(host, op(systemd.preset, all_units=True))
    assert ctx.changed
    assert ctx.reason == "preset-all"
    assert commands == [SystemctlCommand(action="preset-all")]


async def test_preset_applies_when_state_differs_from_policy():
    host = SimulatedHost(
        name="h", systemd_unit_files={"httpd.service": {"state": "disabled", "preset": "enabled"}}
    )
    ctx, commands = await materialize(host, op(systemd.preset, unit="httpd"))
    assert ctx.changed
    assert commands == [SystemctlCommand(action="preset", unit="httpd.service")]


async def test_preset_no_change_when_state_matches_policy():
    host = SimulatedHost(
        name="h", systemd_unit_files={"httpd.service": {"state": "enabled", "preset": "enabled"}}
    )
    ctx, commands = await materialize(host, op(systemd.preset, unit="httpd"))
    assert not ctx.changed
    assert commands == []


async def test_preset_no_policy_is_a_no_change():
    host = SimulatedHost(
        name="h", systemd_unit_files={"httpd.service": {"state": "disabled", "preset": ""}}
    )
    ctx, commands = await materialize(host, op(systemd.preset, unit="httpd"))
    assert not ctx.changed
    assert commands == []


async def test_preset_absent_unit_is_reported_not_preset_blindly():
    host = SimulatedHost(name="h", systemd_unit_files={})
    ctx, commands = await materialize(host, op(systemd.preset, unit="httpd"))
    assert not ctx.changed
    assert ctx.reason == "httpd.service not found in unit files"
    assert commands == []


async def test_preset_requires_a_unit_unless_all_units():
    host = SimulatedHost(name="h")
    with pytest.raises(ValueError):
        await materialize(host, op(systemd.preset))


async def test_preset_forwards_global_options():
    host = SimulatedHost(
        name="h",
        systemd_unit_files={"httpd.service": {"state": "disabled", "preset": "enabled"}},
    )
    options = {"global_scope": True, "no_block": True, "force": True}
    _ctx, commands = await materialize(host, op(systemd.preset, unit="httpd", **options))
    assert commands == [SystemctlCommand(action="preset", unit="httpd.service", **options)]
    _ctx, commands = await materialize(host, op(systemd.preset, all_units=True, **options))
    assert commands == [SystemctlCommand(action="preset-all", **options)]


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