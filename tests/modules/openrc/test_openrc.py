# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the openrc module: ``OpenrcEnabled``, ``OpenrcRunlevels``,
``OpenrcServices``, ``OpenrcStatus``, ``OpenrcVersion``, ``OpenrcConfigFile``
and the ``service``, ``runlevel``, ``custom_runlevel`` and ``config``
operations.

Fixture-expressible behaviour -- fact command output and parsing, operation
commands, reasons, exceptions and validation -- lives in the YAML fixtures
under ``tests/fixtures/modules/openrc``. The tests below cover what the fixture
harness does not model: ``SimulatedHost`` seam projections and copy semantics,
``gather_fact`` fan-outs, command descriptor rendering and elevation, the pure
``openrc.config`` transforms and spool derivation, ``send_command`` seam
mutators, unknown ``**kwargs`` absorption, and multi-step end-to-end
``run`` / ``run_prepare`` + ``run_apply`` convergence (including dry runs).

``asyncio_mode = "auto"`` lets the async tests below run without decorators.
"""

import shlex

from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    command_shell,
    format_log,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import Host
from reemote.modules import openrc
from reemote.modules.openrc.openrc import (
    OpenrcConfigFile,
    OpenrcConfigInstallCommand,
    OpenrcConfigUploadCommand,
    OpenrcEnabled,
    OpenrcRunlevels,
    OpenrcServices,
    OpenrcStatus,
    OpenrcVersion,
    RcServiceCommand,
    RcUpdateCommand,
    RunlevelCommand,
    _config_spool_path,
    _set_config_value,
    _unset_config_value,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell`` instead of connecting."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.last_shell: str | None = None

    async def run_shell(self, shell: str) -> str:
        self.last_shell = shell
        return self._stdout


# --- OpenrcEnabled: the baseline's services.json fixture ---------------------------

# The ``output`` field of the baseline's ``openrc.OpenrcEnabled/services.json``
# fixture verbatim: six ``name | runlevels`` rows including the unassigned
# ``cgroups |`` row whose right-hand side is empty.
RC_UPDATE_OUTPUT = """\
             bootmisc | boot
              cgroups |
                crond |      default
     nftables.default | boot
            hwdrivers |                                 sysinit
 virtualbox-guest-additions |      default
"""

# The fixture's ``fact`` field for the default runlevel.
ENABLED_DEFAULT_FACT = {
    "bootmisc": False,
    "cgroups": False,
    "crond": True,
    "nftables.default": False,
    "hwdrivers": False,
    "virtualbox-guest-additions": True,
}


# --- OpenrcRunlevels: runlevel listing fact ------------------------------------

RUNLEVELS_FACT = {
    "boot": ["bootmisc", "networking", "sysctl"],
    "default": ["crond", "sshd"],
    "shutdown": ["killprocs", "savecache"],
    "sysinit": [],
}


# --- Facts: SimulatedHost seams ------------------------------------------------


async def test_openrc_status_seam_projects_running_bools():
    """The ``openrc_service_states`` store holds raw state words; the fact
    projects them to running bools, so a crashed entry reads False."""
    host = SimulatedHost(
        name="h",
        openrc_service_states={"default": {"sshd": "started", "nginx": "crashed"}},
    )
    assert await OpenrcStatus.process(host) == {"sshd": True, "nginx": False}


async def test_openrc_status_seam_unknown_runlevel_reads_empty():
    """A runlevel the store does not list reads as ``{}``, and so does the
    default empty seam."""
    host = SimulatedHost(name="h", openrc_service_states={"boot": {"x": "started"}})
    assert await OpenrcStatus.process(host, "default") == {}
    assert await OpenrcStatus.process(SimulatedHost(name="h")) == {}


async def test_openrc_services_seam_returns_copies():
    """The raw-state fact reads the same store losslessly; mutating the
    returned dict never touches the simulated state."""
    host = SimulatedHost(
        name="h", openrc_service_states={"default": {"nginx": "crashed"}}
    )
    states = await OpenrcServices.process(host)
    assert states == {"nginx": "crashed"}
    states["nginx"] = "started"
    states["stray"] = "stopped"
    assert host.openrc_service_states == {"default": {"nginx": "crashed"}}


async def test_openrc_runlevels_seam_returns_copies():
    """The runlevel fact copies each list at the seam, so callers never
    mutate simulated state."""
    host = SimulatedHost(name="h", openrc_runlevels={"default": ["sshd"]})
    runlevels = await OpenrcRunlevels.process(host)
    assert runlevels == {"default": ["sshd"]}
    runlevels["default"].append("stray")
    runlevels["boot"] = []
    assert host.openrc_runlevels == {"default": ["sshd"]}


async def test_openrc_enabled_seam_projects_membership():
    """``OpenrcEnabled`` projects membership from the runlevel -> names
    mapping: a service listed in several runlevels is True only for the
    requested one, and an unassigned service is absent (consumers read
    ``.get(service, False)``)."""
    host = SimulatedHost(
        name="h", openrc_runlevels={"boot": ["bootmisc"], "default": ["sshd"]}
    )
    assert await OpenrcEnabled.process(host) == {"bootmisc": False, "sshd": True}
    assert await OpenrcEnabled.process(host, "boot") == {
        "bootmisc": True,
        "sshd": False,
    }
    assert "cgroups" not in await OpenrcEnabled.process(host)


async def test_openrc_version_seam_projects_empty_to_none():
    """The ``openrc_version`` string seam projects its empty default to
    None (None itself is the seam-absent sentinel)."""
    assert await OpenrcVersion.process(SimulatedHost(name="h")) is None
    host = SimulatedHost(name="h", openrc_version="0.54.1")
    assert await OpenrcVersion.process(host) == "0.54.1"


# --- Facts: gather_fact fan-out -------------------------------------------------


async def test_gather_fact_openrc_status_reads_simulated_seams():
    """Across a simulated fleet each host answers from its own seam state,
    keyed by host name; the runlevel argument fans out to every host."""
    host1 = SimulatedHost(
        name="web1", openrc_service_states={"boot": {"net": "started"}}
    )
    host2 = SimulatedHost(name="web2")
    statuses = await gather_fact([host1, host2], OpenrcStatus, "boot")
    assert statuses == {"web1": {"net": True}, "web2": {}}


async def test_gather_fact_openrc_enabled_over_canned_shells():
    """The fan-out drives every host's real-transport path with the same
    COMMAND and keys the parsed results by host name."""
    host1 = CannedShellHost(RC_UPDATE_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    enabled = await gather_fact([host1, host2], OpenrcEnabled)
    assert enabled == {"web1": ENABLED_DEFAULT_FACT, "web2": {}}
    assert host1.last_shell == OpenrcEnabled.COMMAND
    assert host2.last_shell == OpenrcEnabled.COMMAND


async def test_gather_fact_openrc_runlevels_reads_simulated_seams():
    host1 = SimulatedHost(name="web1", openrc_runlevels=RUNLEVELS_FACT)
    host2 = SimulatedHost(name="web2")
    runlevels = await gather_fact([host1, host2], OpenrcRunlevels)
    assert runlevels == {"web1": RUNLEVELS_FACT, "web2": {}}


async def test_gather_fact_openrc_services_reads_simulated_seams():
    host1 = SimulatedHost(
        name="web1", openrc_service_states={"default": {"nginx": "crashed"}}
    )
    host2 = SimulatedHost(name="web2")
    services = await gather_fact([host1, host2], OpenrcServices)
    assert services == {"web1": {"nginx": "crashed"}, "web2": {}}


async def test_gather_fact_openrc_version_reads_simulated_seams():
    host1 = SimulatedHost(name="web1", openrc_version="0.54.1")
    host2 = SimulatedHost(name="web2")
    versions = await gather_fact([host1, host2], OpenrcVersion)
    assert versions == {"web1": "0.54.1", "web2": None}


# --- Command descriptors -------------------------------------------------------


def test_rc_service_command_renders_the_action():
    """The runtime descriptor is the baseline's ``rc-service {0} {1}`` formatter:
    the quoted service name then the verb."""
    assert RcServiceCommand(service="nginx", action="start").shell() == (
        "rc-service nginx start"
    )
    assert RcServiceCommand(service="nginx", action="stop").shell() == (
        "rc-service nginx stop"
    )


def test_rc_service_command_shell_quotes_the_name():
    """The baseline's ``start_needs_quotes`` fixture: a name carrying spaces and
    a semicolon reaches rc-service literally, never the remote shell."""
    cmd = RcServiceCommand(service="my service; whoami", action="start")
    assert cmd.shell() == "rc-service 'my service; whoami' start"


def test_rc_service_command_is_elevated_by_doas():
    """rc-service needs root; stock Alpine ships no sudo, so ``doas=True``
    is the usual escalator -- the passwordless ``doas -n`` prefix wraps the
    whole rendered shell."""
    cmd = RcServiceCommand(service="nginx", action="start")
    assert command_shell(cmd) == "rc-service nginx start"
    assert command_shell(cmd, doas=True) == "doas -n rc-service nginx start"
    assert command_shell(cmd, sudo=True) == "sudo rc-service nginx start"


def test_rc_update_command_renders_add_and_del():
    """One present-flagged descriptor covers both assignment directions
    (the ``ApkHoldCommand`` precedent): add for present, del for absent."""
    assert RcUpdateCommand(service="nginx").shell() == "rc-update add nginx default"
    assert RcUpdateCommand(service="nginx", present=False).shell() == (
        "rc-update del nginx default"
    )
    assert RcUpdateCommand(service="nftables", runlevel="boot").shell() == (
        "rc-update add nftables boot"
    )


def test_rc_update_command_renders_the_stack_flag():
    """``stack=True`` inserts ``-s`` before the verb in both directions:
    the name is then a runlevel being stacked onto (or unstacked from) the
    target runlevel."""
    assert RcUpdateCommand(service="async", runlevel="default", stack=True).shell() == (
        "rc-update -s add async default"
    )
    assert RcUpdateCommand(
        service="async", runlevel="default", present=False, stack=True
    ).shell() == "rc-update -s del async default"


def test_rc_update_command_shell_quotes_both_names():
    """The baseline's ``enable_quotes_injection`` fixture: both arguments are
    shlex-quoted, so a metacharacter in either never executes."""
    cmd = RcUpdateCommand(service="x; reboot")
    assert cmd.shell() == "rc-update add 'x; reboot' default"
    cmd = RcUpdateCommand(service="nginx", runlevel="my level")
    assert cmd.shell() == "rc-update add nginx 'my level'"


def test_runlevel_command_renders_mkdir_and_rm():
    """The runlevel-directory descriptor: a runlevel *is* a directory, so
    creation is ``mkdir -p`` and removal the bare ``rm -rf`` (rc-update(8)
    ships no verb for either)."""
    assert RunlevelCommand(runlevel="async").shell() == "mkdir -p /etc/runlevels/async"
    assert RunlevelCommand(runlevel="async", present=False).shell() == (
        "rm -rf /etc/runlevels/async"
    )


def test_runlevel_command_shell_quotes_the_name():
    """The runlevel name is quoted inside the path, so a metacharacter
    cannot escape the directory argument."""
    cmd = RunlevelCommand(runlevel="my level; reboot")
    assert cmd.shell() == "mkdir -p /etc/runlevels/'my level; reboot'"


def test_runlevel_command_is_elevated_by_doas():
    """Writing under /etc/runlevels needs root; the escalation prefixes the
    whole rendered shell."""
    cmd = RunlevelCommand(runlevel="async", present=False)
    assert command_shell(cmd, doas=True) == "doas -n rm -rf /etc/runlevels/async"
    assert command_shell(cmd, su=True) == (
        f"su -c {shlex.quote('rm -rf /etc/runlevels/async')}"
    )


# --- unknown kwargs absorption ---------------------------------------------------


async def test_openrc_runlevel_absorbs_unknown_kwargs():
    host = SimulatedHost(name="h", openrc_runlevels={"default": []})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in openrc.runlevel(ctx, service="cron", future_flag=True)
    ]
    assert commands == [RcUpdateCommand(service="cron", present=True)]


async def test_openrc_custom_runlevel_absorbs_unknown_kwargs():
    host = SimulatedHost(name="h", openrc_runlevels={"default": []})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in openrc.custom_runlevel(
            ctx, runlevel="async", future_flag=True
        )
    ]
    assert commands == [RunlevelCommand(runlevel="async", present=True)]


# --- SimulatedHost seam dispatch -------------------------------------------------


async def test_rc_service_seam_updates_every_runlevel_listing():
    """Runtime state is global: the state word changes in every runlevel
    listing the service appears in, so both per-runlevel facts agree."""
    host = SimulatedHost(
        name="h",
        openrc_service_states={
            "boot": {"net": "stopped"},
            "default": {"net": "stopped"},
        },
    )
    await send_command(host, RcServiceCommand(service="net", action="start"))
    assert host.openrc_service_states == {
        "boot": {"net": "started"},
        "default": {"net": "started"},
    }
    await send_command(host, RcServiceCommand(service="net", action="stop"))
    assert host.openrc_service_states == {
        "boot": {"net": "stopped"},
        "default": {"net": "stopped"},
    }


async def test_rc_service_seam_inserts_an_unassigned_service_into_default():
    """Starting a service no runlevel lists yet inserts it into the default
    listing, so the change stays observable through the default-runlevel
    facts (the documented simulation simplification)."""
    host = SimulatedHost(name="h")
    await send_command(host, RcServiceCommand(service="nginx", action="start"))
    assert host.openrc_service_states == {"default": {"nginx": "started"}}


async def test_rc_service_seam_reload_leaves_the_state_word():
    """A reload re-reads configuration without a state change."""
    host = SimulatedHost(
        name="h", openrc_service_states={"default": {"nginx": "started"}}
    )
    await send_command(host, RcServiceCommand(service="nginx", action="reload"))
    assert host.openrc_service_states == {"default": {"nginx": "started"}}


async def test_rc_update_seam_add_assigns_and_seeds_stopped():
    """``rc-update add`` appends the assignment and seeds a ``stopped``
    state word -- enabling at boot never starts a service."""
    host = SimulatedHost(name="h")
    await send_command(host, RcUpdateCommand(service="nginx"))
    assert host.openrc_runlevels == {"default": ["nginx"]}
    assert host.openrc_service_states == {"default": {"nginx": "stopped"}}


async def test_rc_update_seam_del_unassigns_only_the_one_runlevel():
    """``rc-update del`` drops the assignment and the runlevel's state
    listing entry; other runlevels' listings are untouched."""
    host = SimulatedHost(
        name="h",
        openrc_runlevels={"boot": ["nginx"], "default": ["nginx"]},
        openrc_service_states={
            "boot": {"nginx": "started"},
            "default": {"nginx": "started"},
        },
    )
    await send_command(host, RcUpdateCommand(service="nginx", present=False))
    assert host.openrc_runlevels == {"boot": ["nginx"], "default": []}
    assert host.openrc_service_states == {
        "boot": {"nginx": "started"},
        "default": {},
    }


async def test_rc_update_seam_stack_and_unstack():
    """The ``-s`` arms edit the target's assignment list: stacking appends
    the runlevel name (the symlink), unstacking removes it."""
    host = SimulatedHost(name="h", openrc_runlevels={"default": []})
    await send_command(
        host, RcUpdateCommand(service="async", runlevel="default", stack=True)
    )
    assert host.openrc_runlevels == {"default": ["async"]}
    await send_command(
        host,
        RcUpdateCommand(
            service="async", runlevel="default", present=False, stack=True
        ),
    )
    assert host.openrc_runlevels == {"default": []}


async def test_runlevel_seam_create_and_remove():
    """The directory arms seed/pop the runlevel stores; removal also drops
    the name from every other list, so no dangling stack entry survives a
    directly driven descriptor."""
    host = SimulatedHost(name="h", openrc_runlevels={"default": []})
    await send_command(host, RunlevelCommand(runlevel="async"))
    assert host.openrc_runlevels == {"default": [], "async": []}
    # Stack it, then drive the removal descriptor directly (no unstack).
    await send_command(
        host, RcUpdateCommand(service="async", runlevel="default", stack=True)
    )
    await send_command(host, RunlevelCommand(runlevel="async", present=False))
    assert host.openrc_runlevels == {"default": []}
    assert "async" not in host.openrc_service_states


# --- openrc.service: end to end ---------------------------------------------------


async def test_openrc_service_end_to_end_start_then_noop_under_doas():
    """Through run_prepare/run_apply: the start executes under doas (stock
    Alpine ships no sudo) and renders in the log; a second prepare sees the
    service started and plans no change (the fresh per-step fact cache
    observes the mutation)."""

    def start_deploy(host):
        yield op(openrc.service, name="Start nginx", service="nginx", doas=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], start_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (RcServiceCommand(service="nginx", action="start"),)
    assert "$ doas -n rc-service nginx start" in format_log(report, show_commands=True)
    assert host.openrc_service_states == {"default": {"nginx": "started"}}
    # A second prepare sees the service running: no change.
    _runtimes, plans2 = await run_prepare([host], start_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "service nginx is running"


async def test_openrc_service_end_to_end_restarts_a_crashed_service():
    """Through run_prepare/run_apply: a service whose process died but whose
    OpenRC state word still reads ``crashed`` is restarted (the ineffective
    ``start`` would leave the state alone), and the mutation converges the
    seam so a second prepare is a no-op."""

    def start_deploy(host):
        yield op(openrc.service, name="Start nginx", service="nginx", doas=True)

    host = SimulatedHost(
        name="h", openrc_service_states={"default": {"nginx": "crashed"}}
    )
    runtimes, plans = await run_prepare([host], start_deploy)
    assert plans["h"][0].changed
    assert plans["h"][0].reason == "service nginx is crashed, will restart"
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (RcServiceCommand(service="nginx", action="restart"),)
    assert "$ doas -n rc-service nginx restart" in format_log(report, show_commands=True)
    assert host.openrc_service_states == {"default": {"nginx": "started"}}
    _runtimes, plans2 = await run_prepare([host], start_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "service nginx is running"


async def test_openrc_service_end_to_end_enable_then_noop():
    """The boot direction through the driver: the rc-update add lands in
    the assignment seam (seeding a stopped state word), and a second
    prepare reads the service enabled."""

    def enable_deploy(host):
        yield op(
            openrc.service,
            name="Enable nginx at boot",
            service="nginx",
            running=None,
            enabled=True,
            doas=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], enable_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (RcUpdateCommand(service="nginx", present=True),)
    assert "$ doas -n rc-update add nginx default" in format_log(report, show_commands=True)
    assert host.openrc_runlevels == {"default": ["nginx"]}
    _runtimes, plans2 = await run_prepare([host], enable_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "service nginx is enabled"


async def test_openrc_service_end_to_end_lockstep_across_hosts():
    """Two hosts, one request each: the apply log pairs the Nth request
    across hosts, and each host's seam mutates independently."""

    def start_deploy(host):
        yield op(openrc.service, name="Start nginx", service="nginx", doas=True)

    host1 = SimulatedHost(name="web1")
    host2 = SimulatedHost(
        name="web2", openrc_service_states={"default": {"nginx": "started"}}
    )
    runtimes, plans = await run_prepare([host1, host2], start_deploy)
    assert plans["web1"][0].changed
    assert not plans["web2"][0].changed
    report = await run_apply(runtimes, plans=plans)
    assert len(report.log) == 2
    assert report.log[0].changed
    assert not report.log[1].changed
    assert host1.openrc_service_states == {"default": {"nginx": "started"}}
    assert host2.openrc_service_states == {"default": {"nginx": "started"}}


async def test_openrc_service_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the start is planned as a change
    but there is no apply report, so nothing runs on the host."""

    def start_deploy(host):
        yield op(openrc.service, name="Start nginx", service="nginx", doas=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        start_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.commands == (RcServiceCommand(service="nginx", action="start"),)
    # Nothing ran: the dry run sent no command.
    assert host.openrc_service_states == {}


# --- openrc.runlevel: end to end ---------------------------------------------------


async def test_openrc_runlevel_end_to_end_add_then_noop():
    """Through run_prepare/run_apply: the assignment executes under doas
    and a second prepare sees the service enabled in the runlevel."""

    def add_deploy(host):
        yield op(
            openrc.runlevel, name="Assign cron to default", service="cron", doas=True
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], add_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (RcUpdateCommand(service="cron", present=True),)
    assert "$ doas -n rc-update add cron default" in format_log(report, show_commands=True)
    assert host.openrc_runlevels == {"default": ["cron"]}
    _runtimes, plans2 = await run_prepare([host], add_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "service cron is enabled in default"


# --- openrc.custom_runlevel: end to end ---------------------------------------------


async def test_openrc_custom_runlevel_end_to_end_create_stack_then_noop():
    """Through run_prepare/run_apply: the directory create and the stack
    execute in order under doas; a second prepare sees the runlevel present
    and stacked (the fresh per-step fact cache observes both mutations)."""

    def create_deploy(host):
        yield op(
            openrc.custom_runlevel,
            name="Create async stacked on default",
            runlevel="async",
            stacked_to="default",
            doas=True,
        )

    host = SimulatedHost(name="h", openrc_runlevels={"default": []})
    runtimes, plans = await run_prepare([host], create_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (
        RunlevelCommand(runlevel="async", present=True),
        RcUpdateCommand(service="async", runlevel="default", stack=True),
    )
    log = format_log(report, show_commands=True)
    assert "$ doas -n mkdir -p /etc/runlevels/async" in log
    assert "$ doas -n rc-update -s add async default" in log
    assert host.openrc_runlevels == {"default": ["async"], "async": []}
    _runtimes, plans2 = await run_prepare([host], create_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == (
        "runlevel async exists; runlevel async is stacked onto default"
    )


async def test_openrc_custom_runlevel_end_to_end_stacked_removal():
    """Removal through the driver: the unstack commands run before the
    directory delete, and a second prepare sees the runlevel gone."""

    def remove_deploy(host):
        yield op(
            openrc.custom_runlevel,
            name="Remove async",
            runlevel="async",
            present=False,
            doas=True,
        )

    host = SimulatedHost(
        name="h", openrc_runlevels={"async": [], "default": ["async", "sshd"]}
    )
    runtimes, plans = await run_prepare([host], remove_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.commands == (
        RcUpdateCommand(service="async", runlevel="default", present=False, stack=True),
        RunlevelCommand(runlevel="async", present=False),
    )
    log = format_log(report, show_commands=True)
    assert "$ doas -n rc-update -s del async default" in log
    assert "$ doas -n rm -rf /etc/runlevels/async" in log
    assert host.openrc_runlevels == {"default": ["sshd"]}
    _runtimes, plans2 = await run_prepare([host], remove_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "runlevel async does not exist"


async def test_openrc_custom_runlevel_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the create is planned but nothing
    is sent, so the runlevel store stays untouched."""

    def create_deploy(host):
        yield op(
            openrc.custom_runlevel, name="Create async", runlevel="async", doas=True
        )

    host = SimulatedHost(name="h", openrc_runlevels={"default": []})
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        create_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.commands == (RunlevelCommand(runlevel="async", present=True),)
    assert host.openrc_runlevels == {"default": []}


# --- OpenrcConfigFile: the raw-content fact -------------------------------------

# A stock-style rc.conf: a header comment, a commented-out assignment, the
# active assignment the operation will replace, and an unrelated setting.
RC_CONF_TEXT = '# /etc/rc.conf\n#rc_parallel=NO\nrc_parallel="NO"\nrc_logger="YES"\n'


async def test_openrc_config_file_seam_absent_reads_none():
    """The simulated seam reports an absent file as None, never \"\"."""
    host = SimulatedHost(name="h")
    assert await OpenrcConfigFile.process(host, "/etc/rc.conf") is None


async def test_openrc_config_file_seam_empty_reads_empty_string():
    """An existing but empty file reads \"\" -- the marker distinction the
    unset direction needs to delete an empty leftover."""
    host = SimulatedHost(name="h", remote_files={"/etc/rc.conf": b""})
    assert await OpenrcConfigFile.process(host, "/etc/rc.conf") == ""


async def test_openrc_config_file_seam_decodes_content():
    """The seam decodes the stored bytes verbatim -- comments, blank lines
    and ordering survive, because the fact never parses the text."""
    host = SimulatedHost(name="h", remote_files={"/etc/rc.conf": RC_CONF_TEXT.encode()})
    assert await OpenrcConfigFile.process(host, "/etc/rc.conf") == RC_CONF_TEXT


async def test_openrc_config_file_gather_fact_forwards_the_path():
    """``gather_fact`` forwards the path argument to every host's read."""
    host1 = SimulatedHost(name="web1", remote_files={"/etc/rc.conf": b"a=1\n"})
    host2 = SimulatedHost(name="web2")
    contents = await gather_fact([host1, host2], OpenrcConfigFile, "/etc/rc.conf")
    assert contents == {"web1": "a=1\n", "web2": None}


# --- openrc.config: the pure transforms -----------------------------------------


def test_set_config_value_absent_file_becomes_the_single_line():
    """None content gains just the quoted assignment and a trailing newline."""
    assert _set_config_value(None, "rc_parallel", "YES") == 'rc_parallel="YES"\n'
    assert _set_config_value("", "rc_parallel", "YES") == 'rc_parallel="YES"\n'


def test_set_config_value_replaces_active_and_commented_assignments():
    """Every assignment of the key is dropped -- commented ones included,
    the recipe's replacement semantics -- and the wanted line appended;
    unrelated lines keep their order and text."""
    assert _set_config_value(RC_CONF_TEXT, "rc_parallel", "YES") == (
        '# /etc/rc.conf\nrc_logger="YES"\nrc_parallel="YES"\n'
    )


def test_set_config_value_matches_whitespace_variants():
    """Leading whitespace, spaces around the ``=`` and a spaced comment
    marker all match the drop pattern."""
    content = '  rc_parallel = "NO"\n#  rc_parallel=NO\nother="KEEP"\n'
    assert _set_config_value(content, "rc_parallel", "YES") == (
        'other="KEEP"\nrc_parallel="YES"\n'
    )


def test_set_config_value_is_a_fixpoint():
    """The appended line matches the drop pattern, so a second pass
    reproduces the same content -- both phases derive the same bytes."""
    once = _set_config_value(RC_CONF_TEXT, "rc_parallel", "YES")
    assert _set_config_value(once, "rc_parallel", "YES") == once


def test_set_config_value_does_not_match_other_keys():
    """The pattern is key-anchored: ``rc_parallel`` never drops
    ``rc_parallel_extra`` or a line merely mentioning the key."""
    content = 'rc_parallel_extra="KEEP"\n# see rc_parallel docs\n'
    assert _set_config_value(content, "rc_parallel", "YES") == (
        'rc_parallel_extra="KEEP"\n# see rc_parallel docs\nrc_parallel="YES"\n'
    )


def test_unset_config_value_drops_assignments_and_keeps_the_rest():
    """Active and commented assignments alike are dropped; the remaining
    lines keep their order and the file's trailing newline."""
    assert _unset_config_value(RC_CONF_TEXT, "rc_parallel") == (
        '# /etc/rc.conf\nrc_logger="YES"\n'
    )


def test_unset_config_value_absent_and_no_match_are_fixpoints():
    """None reads as empty; a file without the key comes back verbatim."""
    assert _unset_config_value(None, "rc_parallel") == ""
    assert _unset_config_value("", "rc_parallel") == ""
    content = 'rc_logger="YES"\n'
    assert _unset_config_value(content, "rc_parallel") == content


def test_unset_config_value_empties_to_empty_string():
    """A file holding nothing but assignments of the key empties to \"\"
    (a legitimate spool payload), never disappears."""
    assert _unset_config_value('#rc_parallel=NO\nrc_parallel="YES"\n', "rc_parallel") == ""


def test_unset_config_value_keeps_a_missing_trailing_newline():
    """Unlike the set transform (which always ends in one newline), the
    unset preserves the file's own ending -- here, none."""
    assert _unset_config_value('a="1"\nrc_parallel="YES"', "rc_parallel") == 'a="1"'


def test_unset_config_value_is_a_fixpoint():
    once = _unset_config_value(RC_CONF_TEXT, "rc_parallel")
    assert _unset_config_value(once, "rc_parallel") == once


# --- openrc.config: spool derivation and descriptors ----------------------------


def test_config_spool_path_is_dest_derived_and_deterministic():
    """The same dest maps to the same spool in both phases, different dests
    never share one, and the name keeps the family prefix."""
    spool = _config_spool_path("/etc/rc.conf")
    assert spool == _config_spool_path("/etc/rc.conf")
    assert spool != _config_spool_path("/etc/conf.d/sshd")
    assert spool.startswith("/tmp/reemote-openrc-config-")
    assert spool.endswith("/config")
    assert len(spool.rsplit("-", 1)[1].split("/")[0]) == 16


def test_openrc_config_upload_str_and_never_elevates():
    """The transfer has no ``shell()``; its loggable form is the ``__str__``
    rendering, and ``command_shell`` never prefixes it with an escalator."""
    spool = _config_spool_path("/etc/rc.conf")
    cmd = OpenrcConfigUploadCommand(content='rc_parallel="YES"\n', dest=spool)
    assert not hasattr(cmd, "shell")
    assert str(cmd) == f"scp <openrc config> -> {spool}"
    assert command_shell(cmd, sudo=True) == str(cmd)
    assert command_shell(cmd, doas=True) == str(cmd)


def test_openrc_config_install_shell_and_elevation():
    """The install wraps the whole ``&&`` chain in ``sh -c`` so the
    escalator elevates every step, cleanup included."""
    spool = _config_spool_path("/etc/rc.conf")
    spool_dir = spool.rsplit("/", 1)[0]
    cmd = OpenrcConfigInstallCommand(spool=spool, dest="/etc/rc.conf")
    inner = (
        f"mkdir -p /etc && cp {spool} /etc/rc.conf && "
        f"chmod 0644 /etc/rc.conf && rm -rf {spool_dir}"
    )
    assert cmd.shell() == f"sh -c {shlex.quote(inner)}"
    assert command_shell(cmd, sudo=True) == f"sudo sh -c {shlex.quote(inner)}"
    assert command_shell(cmd, doas=True) == f"doas -n sh -c {shlex.quote(inner)}"
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(cmd.shell())}"


def test_openrc_config_install_quotes_paths_with_spaces():
    """A space-carrying directory proves the quoting (a space-free path is
    left unquoted by shlex.quote); assert through shlex.split, never a raw
    substring of the quoted wrapper."""
    cmd = OpenrcConfigInstallCommand(
        spool="/tmp/spool dir/config x", dest="/etc/openrc conf.d/wei rd"
    )
    inner = shlex.split(cmd.shell())[2]
    assert "mkdir -p '/etc/openrc conf.d'" in inner
    assert "cp '/tmp/spool dir/config x' '/etc/openrc conf.d/wei rd'" in inner
    assert "chmod 0644 '/etc/openrc conf.d/wei rd'" in inner
    assert "rm -rf '/tmp/spool dir'" in inner


# --- openrc.config: unknown kwargs absorption -----------------------------------


async def test_config_absorbs_unknown_kwargs():
    """An unknown keyword (a future baseline global) is absorbed by
    ``**kwargs`` with no effect."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in openrc.config(
            ctx, key="rc_parallel", value="YES", extra="ignored"
        )
    ]
    assert ctx.changed
    assert commands[0].content == 'rc_parallel="YES"\n'


# --- openrc.config: the SimulatedHost seam --------------------------------------


async def test_config_upload_seam_writes_only_the_spool():
    """The transfer arm stores the bytes at the spool path alone; the
    managed file is untouched until the install runs."""
    host = SimulatedHost(name="h")
    spool = _config_spool_path("/etc/rc.conf")
    await send_command(
        host, OpenrcConfigUploadCommand(content='rc_parallel="YES"\n', dest=spool)
    )
    assert host.remote_files == {spool: b'rc_parallel="YES"\n'}
    assert "/etc/rc.conf" not in host.existing_files


async def test_config_install_seam_moves_the_spool_and_stats_the_dest():
    """The install arm pops the spool, stores it at dest and refreshes the
    existence and metadata seams together (root/root, mode 644, size)."""
    host = SimulatedHost(name="h")
    spool = _config_spool_path("/etc/rc.conf")
    host.remote_files[spool] = b'rc_parallel="YES"\n'
    await send_command(host, OpenrcConfigInstallCommand(spool=spool, dest="/etc/rc.conf"))
    assert host.remote_files == {"/etc/rc.conf": b'rc_parallel="YES"\n'}
    assert "/etc/rc.conf" in host.existing_files
    assert host.file_stats["/etc/rc.conf"] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": 18,
    }
    # The content fact reads the installed text back through the same store.
    assert await OpenrcConfigFile.process(host, "/etc/rc.conf") == 'rc_parallel="YES"\n'


async def test_config_install_seam_without_a_spool_changes_nothing():
    """An absent spool installs nothing (the paired install mutators'
    tolerance)."""
    host = SimulatedHost(name="h")
    spool = _config_spool_path("/etc/rc.conf")
    await send_command(host, OpenrcConfigInstallCommand(spool=spool, dest="/etc/rc.conf"))
    assert host.remote_files == {}
    assert host.existing_files == set()


async def test_config_install_seam_repeat_overwrites_never_appends():
    """A second install with fresh spool content replaces the file -- the
    overlay is content-based, so a repeat never accumulates lines."""
    host = SimulatedHost(name="h")
    spool = _config_spool_path("/etc/rc.conf")
    host.remote_files[spool] = b'rc_parallel="YES"\n'
    await send_command(host, OpenrcConfigInstallCommand(spool=spool, dest="/etc/rc.conf"))
    host.remote_files[spool] = b'rc_parallel="NO"\n'
    await send_command(host, OpenrcConfigInstallCommand(spool=spool, dest="/etc/rc.conf"))
    assert host.remote_files == {"/etc/rc.conf": b'rc_parallel="NO"\n'}


# --- openrc.config: end to end ---------------------------------------------------


async def test_config_end_to_end_set_then_noop_under_doas():
    """Through run_prepare/run_apply: the unprivileged scp spools the text,
    the elevated sh -c installs it, and a second prepare sees the fixpoint
    (the fresh per-step fact cache observes the installed content)."""

    def set_deploy(host):
        yield op(
            openrc.config,
            name="Enable parallel startup",
            key="rc_parallel",
            value="YES",
            doas=True,
        )

    host = SimulatedHost(name="h", remote_files={"/etc/rc.conf": RC_CONF_TEXT.encode()})
    runtimes, plans = await run_prepare([host], set_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    spool = _config_spool_path("/etc/rc.conf")
    assert entry.commands == (
        OpenrcConfigUploadCommand(
            content='# /etc/rc.conf\nrc_logger="YES"\nrc_parallel="YES"\n', dest=spool
        ),
        OpenrcConfigInstallCommand(spool=spool, dest="/etc/rc.conf"),
    )
    log = format_log(report, show_commands=True)
    # Two privilege levels in one request: the transfer never elevates.
    assert f"$ scp <openrc config> -> {spool}" in log
    assert "$ doas -n sh -c 'mkdir -p /etc && cp " in log
    assert host.remote_files["/etc/rc.conf"] == (
        b'# /etc/rc.conf\nrc_logger="YES"\nrc_parallel="YES"\n'
    )
    _runtimes, plans2 = await run_prepare([host], set_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == 'rc_parallel="YES" is already set in /etc/rc.conf'


async def test_config_end_to_end_two_identical_requests_in_one_deploy():
    """Both plan as changes (prepare never sends), but the apply log shows
    the second as a no-op: the first install is visible to its fact read."""

    def twice_deploy(host):
        yield op(openrc.config, name="Set rc_parallel", key="rc_parallel", value="YES", doas=True)
        yield op(openrc.config, name="Set rc_parallel again", key="rc_parallel", value="YES", doas=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], twice_deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    assert report.log[0].changed
    assert not report.log[1].changed
    assert report.log[1].commands == ()


async def test_config_end_to_end_set_then_unset_in_one_deploy():
    """The unset step sees the content the set step installed: the key is
    dropped again and the file empties to the blank payload."""

    def cycle_deploy(host):
        yield op(openrc.config, name="Set", key="rc_parallel", value="YES", doas=True)
        yield op(
            openrc.config,
            name="Unset",
            key="rc_parallel",
            value="",
            present=False,
            doas=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], cycle_deploy)
    # Prepare compares both steps against the same absent file: the set
    # plans a change, the unset plans none.
    assert plans["h"][0].changed
    assert not plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    assert report.log[0].changed
    assert report.log[1].changed
    assert report.log[1].commands[0].content == ""
    assert host.remote_files["/etc/rc.conf"] == b""


async def test_config_end_to_end_conf_d_service_scope():
    """A service-scoped request installs under /etc/conf.d, creating the
    directory through the install's mkdir -p."""

    def sshd_deploy(host):
        yield op(
            openrc.config,
            name="Restrict sshd to IPv4",
            key="sshd_opts",
            value="-4",
            service="sshd",
            doas=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], sshd_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ doas -n sh -c 'mkdir -p /etc/conf.d && cp " in log
    assert host.remote_files["/etc/conf.d/sshd"] == b'sshd_opts="-4"\n'
    assert "/etc/conf.d/sshd" in host.existing_files


async def test_config_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the pair is planned but neither
    the spool nor the managed file appears on the host."""

    def set_deploy(host):
        yield op(openrc.config, name="Set rc_parallel", key="rc_parallel", value="YES", doas=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        set_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert len(planned.commands) == 2
    assert host.remote_files == {}
    assert host.existing_files == set()