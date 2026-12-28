# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0



"""Non-fixture tests for the firewalld module (Class C pytest scope).

Parse/rendering, two-tier elevated re-reads, scope-specific idempotence,
``reason`` strings, shell quoting and static ``ValueError`` guards for all
nine facts/probes and all eighteen operations are covered by the native YAML
corpus under ``tests/fixtures/modules/firewalld/`` (pyinfra has no firewalld
module). Kept here are only the cases the fixture harness does not model:
``SimulatedHost`` seams and copy-on-read semantics, offline denied-seam
fallbacks, ``gather_fact`` fan-out, the privilege-tool availability probe
sequence, ``CommandNotFoundError`` / ``PrivilegeError`` /
``PrivilegeUnavailableError`` transport outcomes, unknown ``**kwargs``
absorption, pure command-template and root-export structure, ``send_command``
seam mutators, and end-to-end ``run_prepare``/``run_apply``/``run`` convergence,
dry-run and ``DeterminismError`` behaviour.
"""


import shlex
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

import reemote
from reemote.commands import Command
from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    DeterminismError,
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
    PrivilegeError,
    PrivilegeUnavailableError,
)
from reemote.modules import firewalld
from reemote.modules.firewalld.firewalld import (
    FirewalldDefaultZone,
    FirewalldDefaultZoneCommand,
    FirewalldForwardCommand,
    FirewalldIcmpBlockInversionCommand,
    FirewalldIpSet,
    FirewalldIpSets,
    FirewalldLockdownCommand,
    FirewalldPanicCommand,
    FirewalldPolicies,
    FirewalldPolicy,
    FirewalldReloadCommand,
    FirewalldService,
    FirewalldServiceEntryCommand,
    FirewalldServices,
    FirewalldStatus,
    FirewalldStatusInfo,
    FirewalldZone,
    FirewalldZoneCommand,
    FirewalldZoneEntryCommand,
    FirewalldZones,
    FirewalldZoneTargetCommand,
    FirewalldZoneTextCommand,
    _FirewalldLockdown,
    _FirewalldPanicMode,
    _FirewalldServiceDefinition,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Answers the transport seam with canned results instead of connecting.

    The probe tier (the bare read and its ``sudo -n`` retry, one shell
    string) answers ``stdout`` with ``exit_status``/``stderr``; a
    ``sudo``-wrapped elevated re-read answers ``elevated_stdout`` when
    one is set (the denied-login fallback shape, the mysql precedent).
    """

    def __init__(
        self,
        stdout: str,
        *,
        exit_status: int = 0,
        stderr: str = "",
        elevated_stdout: str | None = None,
    ):
        super().__init__(name="canned")
        self._stdout = stdout
        self._exit_status = exit_status
        self._stderr = stderr
        self._elevated_stdout = elevated_stdout
        self.shells: list[str] = []

    @property
    def last_shell(self) -> str | None:
        """The most recent shell the fact issued (the old recorder name)."""
        return self.shells[-1] if self.shells else None

    async def _run_shell(self, shell: str) -> Any:
        self.shells.append(shell)
        if shell.startswith("sudo ") and self._elevated_stdout is not None:
            return SimpleNamespace(
                exit_status=0, stdout=self._elevated_stdout, stderr=""
            )
        return SimpleNamespace(
            exit_status=self._exit_status,
            stdout=self._stdout,
            stderr=self._stderr,
        )


def probe(command: str) -> str:
    """The unprivileged-tier probe shell a fact issues for a raw command.

    The bare read plus the passwordless ``sudo -n`` retry (the
    ``_root_read_shell`` shape); a composite read (the ``sh -c`` status,
    query and listing wrappers) is wrapped whole, so the assertion for a
    composite-command fact is ``probe(X.COMMAND)``, not ``X.COMMAND``.
    """
    return f"{command} || sudo -n {command}"


def zone_record(**overrides) -> FirewalldZone:
    """A fully-shaped zone record with the defaults a fresh zone carries."""
    record = FirewalldZone(
        active=False,
        target="default",
        short="",
        description="",
        icmp_block_inversion=False,
        interfaces=[],
        sources=[],
        services=[],
        ports=[],
        protocols=[],
        forward=False,
        masquerade=False,
        forward_ports=[],
        source_ports=[],
        icmp_blocks=[],
        rich_rules=[],
    )
    record.update(overrides)
    return record


def seeded_host(**kwargs) -> SimulatedHost:
    """A host with a ``public`` zone in BOTH configuration scopes."""
    return SimulatedHost(
        name="h",
        firewalld_zones={
            "public": zone_record(active=True, interfaces=["eth0"], services=["ssh"])
        },
        firewalld_permanent_zones={"public": zone_record(services=["ssh"])},
        **kwargs,
    )


async def materialize_op(host, operation, **kwargs):
    """Run one operation generator against a fresh prepare-phase cache."""
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [cmd async for cmd in operation(ctx, **kwargs)]
    return ctx, commands


# --- SimulatedHost fact seams, fan-out and pure command structure


RICH_RULE = 'rule family="ipv4" source address="10.0.0.0/8" accept'

ZONES_OUTPUT = (
    "public (active)\n"
    "  target: default\n"
    "  icmp-block-inversion: no\n"
    "  interfaces: eth0\n"
    "  sources:\n"
    "  services: ssh dhcpv6-client\n"
    "  ports: 80/tcp 443/tcp\n"
    "  protocols:\n"
    "  forward: yes\n"
    "  masquerade: no\n"
    "  forward-ports:\n"
    "\tport=80:proto=tcp:toport=8080:toaddr=\n"
    "  source-ports:\n"
    "  icmp-blocks:\n"
    "  rich rules:\n"
    f"\t{RICH_RULE}\n"
    "dmz\n"
    "  target: DROP\n"
    "  icmp-block-inversion: no\n"
    "  interfaces:\n"
    "  sources: 192.168.100.0/24\n"
    "  services:\n"
    "  ports:\n"
    "  protocols:\n"
    "  forward: no\n"
    "  masquerade: yes\n"
    "  forward-ports:\n"
    "  source-ports:\n"
    "  icmp-blocks: echo-request\n"
    "  rich rules:\n"
    "ztext: dmz\n"
    "  short: DMZ\n"
    "  description: Demilitarized zone\n"
    "ztext: public\n"
    "  short:\n"
    "  description:\n"
)

ZONES_FACT = {
    "public": zone_record(
        active=True,
        interfaces=["eth0"],
        services=["ssh", "dhcpv6-client"],
        ports=["80/tcp", "443/tcp"],
        forward=True,
        forward_ports=["port=80:proto=tcp:toport=8080:toaddr="],
        rich_rules=[RICH_RULE],
    ),
    "dmz": zone_record(
        target="DROP",
        short="DMZ",
        description="Demilitarized zone",
        sources=["192.168.100.0/24"],
        masquerade=True,
        icmp_blocks=["echo-request"],
    ),
}

SERVICES_FACT = {
    "http": FirewalldService(
        short="WWW (HTTP)",
        description="HTTP is the protocol used to serve Web pages.",
        ports=["80/tcp"],
        source_ports=[],
        protocols=[],
        modules=[],
        destination={},
    ),
    "my-app": FirewalldService(
        short="My App",
        description="",
        ports=["8080/tcp", "8443/tcp"],
        source_ports=["5000/udp"],
        protocols=["gre"],
        modules=["nf_conntrack_ftp"],
        destination={"ipv4": "192.168.1.0/24", "ipv6": "::1"},
    ),
}

IPSETS_FACT = {
    "blocked": FirewalldIpSet(
        type="hash:ip",
        options={"family": "inet", "maxelem": "65536"},
        entries=["203.0.113.50", "198.51.100.25"],
    ),
    "nets": FirewalldIpSet(
        type="hash:net",
        options={"family": "inet6"},
        entries=["2001:db8::/32"],
    ),
}

POLICIES_FACT = {
    "allow-internal": FirewalldPolicy(
        target="CONTINUE",
        ingress_zones=["public"],
        egress_zones=["internal"],
        services=["ssh"],
        ports=["8080/tcp"],
        protocols=[],
        forward_ports=[],
        masquerade=False,
        rich_rules=[],
    )
}


async def test_status_seam_is_copied_on_read():
    """The default seam reads a stopped daemon; mutating the returned dict
    never mutates the simulated state."""
    host = SimulatedHost(name="h")
    assert await FirewalldStatus.process(host) == {"running": False, "version": ""}
    host.firewalld_status = FirewalldStatusInfo(running=True, version="2.1.1")
    result = await FirewalldStatus.process(host)
    result["running"] = False
    assert host.firewalld_status == {"running": True, "version": "2.1.1"}


async def test_default_zone_seam():
    host = SimulatedHost(name="h", firewalld_default_zone="dmz")
    assert await FirewalldDefaultZone.process(host) == "dmz"
    assert await FirewalldDefaultZone.process(SimulatedHost(name="h")) == ""


def test_zones_command_scopes():
    """The composite read gathers the zone listing AND the ``ztext:``
    definition-text loop in one ``sh -c``; the runtime/permanent shells
    differ only by the ``--permanent`` flag the template placeholder fills."""
    assert FirewalldZones.COMMAND.startswith("sh -c ")
    assert "--list-all-zones" in FirewalldZones.COMMAND
    assert "--get-zones" in FirewalldZones.COMMAND
    assert "ztext:" in FirewalldZones.COMMAND
    assert "/etc/firewalld/zones/" in FirewalldZones.COMMAND
    assert FirewalldZones.command(False) == probe(
        FirewalldZones.COMMAND.replace("<permanent>", "")
    )
    assert FirewalldZones.command(True) == probe(
        FirewalldZones.COMMAND.replace("<permanent>", "--permanent ")
    )


async def test_zones_seam_is_copied_on_read():
    """Mutating a returned record's member lists never mutates the state."""
    host = seeded_host()
    result = await FirewalldZones.process(host)
    result["public"]["services"].append("http")
    result["public"]["target"] = "DROP"
    assert host.firewalld_zones["public"]["services"] == ["ssh"]
    assert host.firewalld_zones["public"]["target"] == "default"
    perm = await FirewalldZones.process(host, permanent=True)
    assert perm["public"]["active"] is False


async def test_services_seam_is_copied_on_read():
    host = SimulatedHost(name="h", firewalld_services=dict(SERVICES_FACT))
    result = await FirewalldServices.process(host)
    result["my-app"]["ports"].append("9090/tcp")
    assert host.firewalld_services["my-app"]["ports"] == ["8080/tcp", "8443/tcp"]


def test_ipsets_command_scopes():
    assert FirewalldIpSets.command() == FirewalldIpSets.COMMAND.replace(
        "<permanent>", ""
    )
    assert FirewalldIpSets.command(True) == FirewalldIpSets.COMMAND.replace(
        "<permanent>", "--permanent "
    )


async def test_ipsets_seam_is_copied_on_read():
    host = SimulatedHost(name="h", firewalld_ipsets=dict(IPSETS_FACT))
    result = await FirewalldIpSets.process(host)
    result["blocked"]["entries"].clear()
    result["blocked"]["options"]["maxelem"] = "1"
    assert host.firewalld_ipsets["blocked"]["entries"] == [
        "203.0.113.50",
        "198.51.100.25",
    ]
    assert host.firewalld_ipsets["blocked"]["options"]["maxelem"] == "65536"


async def test_policies_seam_is_copied_on_read():
    host = SimulatedHost(name="h", firewalld_policies=dict(POLICIES_FACT))
    result = await FirewalldPolicies.process(host)
    result["allow-internal"]["ingress_zones"].append("dmz")
    assert host.firewalld_policies["allow-internal"]["ingress_zones"] == ["public"]


async def test_gather_fact_fans_out_over_hosts():
    """The read-only fan-out gathers both scopes independently per host."""
    h1 = SimulatedHost(name="h1", firewalld_default_zone="public")
    h2 = SimulatedHost(name="h2", firewalld_default_zone="dmz")
    assert await gather_fact([h1, h2], FirewalldDefaultZone) == {
        "h1": "public",
        "h2": "dmz",
    }


async def test_lockdown_and_panic_seams():
    assert await _FirewalldLockdown.process(SimulatedHost(name="h")) is False
    assert await _FirewalldPanicMode.process(SimulatedHost(name="h")) is False
    host = SimulatedHost(name="h", firewalld_lockdown=True, firewalld_panic_mode=True)
    assert await _FirewalldLockdown.process(host) is True
    assert await _FirewalldPanicMode.process(host) is True


def test_descriptor_shell_forms_ops_do_not_yield():
    """Descriptor branches the operations never yield (permanent=False text
    setters and entry removal on a service definition)."""
    assert FirewalldZoneTargetCommand(zone="dmz", target="DROP", permanent=False).shell() == (
        "firewall-cmd --zone=dmz --set-target=DROP"
    )
    assert FirewalldZoneTextCommand(
        zone="dmz", kind="description", text="Edge zone", permanent=False
    ).shell() == "firewall-cmd --zone=dmz --set-description='Edge zone'"
    assert FirewalldServiceEntryCommand(
        service="my-app", kind="module", value="nf_conntrack_ftp", present=False
    ).shell() == "firewall-cmd --permanent --service=my-app --remove-module=nf_conntrack_ftp"


# --- Two-tier transport: availability probe, refusals, no-tool fallback


async def test_denied_zones_read_reloads_elevated():
    """The zone listing fact rides the same two tiers, and the elevated one
    picks its tool with a once-per-host availability probe (issue #78)."""
    host = CannedShellHost(
        "",
        exit_status=1,
        stderr="sudo: a password is required",
        elevated_stdout=ZONES_OUTPUT,
    )
    assert await FirewalldZones.process(host) == ZONES_FACT
    # Three shells: the denied probe, ``privilege_method``'s availability probe
    # (which this host answers "installed but wants a password", so sudo is
    # still the tool the elevated read uses), and the elevated re-read itself.
    assert len(host.shells) == 3
    assert host.shells[1] == "sudo -n true"
    assert host.shells[-1].startswith("sudo ")


async def test_missing_firewall_cmd_raises_command_not_found():
    """A missing ``firewall-cmd`` never reads as the empty default (the
    swallowed-127 fix): the probe's failure text raises
    ``CommandNotFoundError``."""
    host = CannedShellHost("", exit_status=1, stderr="sh: 1: firewall-cmd: not found")
    with pytest.raises(CommandNotFoundError):
        await FirewalldStatus.process(host)


async def test_elevated_refusal_propagates():
    """Refusal-on-refusal fails loud (the mysql precedent): when the elevated
    re-read is refused too the ``PrivilegeError`` propagates instead of
    silently reading the empty default."""
    host = CannedShellHost("", exit_status=1, stderr="sudo: a password is required")
    with pytest.raises(PrivilegeError):
        await FirewalldStatus.process(host)


async def test_denied_seam_default_zone_read_reloads_elevated_offline():
    """The SimulatedHost seam honours ``firewall_reads_denied``: the
    unprivileged tier answers the denial sentinel, the elevated re-read falls
    back to the in-memory state -- the two-tier contract, offline."""
    host = SimulatedHost(name="h", firewalld_default_zone="dmz")
    host.firewall_reads_denied = True
    assert await FirewalldDefaultZone.process(host) == "dmz"


async def test_denied_seam_zones_read_reloads_elevated_offline():
    """The zones seam runs the same denied-then-elevated dance offline: a
    denied login still ends up with the seeded record, copied."""
    host = seeded_host()
    host.firewall_reads_denied = True
    zones = await FirewalldZones.process(host)
    assert zones["public"]["services"] == ["ssh"]
    zones["public"]["services"].append("http")
    assert host.firewalld_zones["public"]["services"] == ["ssh"]


class _NoEscalationHost(CannedShellHost):
    """Probe denied and no escalation tool usable on the host."""

    async def run_shell_privileged_auto(self, shell: str) -> str:
        raise PrivilegeUnavailableError(self.name, ["sudo", "doas", "su"])


@pytest.mark.parametrize(
    ("fact_cls", "args", "expected"),
    [
        (FirewalldStatus, (), {"running": False, "version": ""}),
        (FirewalldDefaultZone, (), ""),
        (FirewalldZones, (), {}),
        (FirewalldServices, (), {}),
        (FirewalldIpSets, (), {}),
        (FirewalldPolicies, (), {}),
        (_FirewalldLockdown, (), False),
        (_FirewalldPanicMode, (), False),
        (_FirewalldServiceDefinition, ("my-app",), None),
    ],
    ids=[
        "status",
        "default-zone",
        "zones",
        "services",
        "ipsets",
        "policies",
        "lockdown",
        "panic",
        "service-definition",
    ],
)
async def test_privilege_unavailable_reads_unobservable_fallback(fact_cls, args, expected):
    """When the elevated re-read finds no usable escalation tool at all, each
    fact answers its unobservable fallback instead of raising ``PrivilegeError``."""
    host = _NoEscalationHost("", exit_status=1, stderr="sudo: a password is required")
    assert await fact_cls.process(host, *args) == expected


# --- Root facade exports and kwargs absorption


@pytest.mark.parametrize(
    "descriptor",
    [FirewalldForwardCommand, FirewalldIcmpBlockInversionCommand],
)
def test_zone_boolean_descriptors_are_exported_from_root(descriptor):
    """The root facade re-exports every firewalld command descriptor."""
    assert getattr(reemote, descriptor.__name__) is descriptor
    assert descriptor.__name__ in reemote.__all__


async def test_zone_absorbs_unknown_kwargs():
    ctx, _commands = await materialize_op(
        seeded_host(), firewalld.zone, zone="public", extra_global=True
    )
    assert not ctx.changed


# --- Single-service probe and seam


def test_service_definition_command_quotes_the_name():
    """The name is shell-quoted inside the composite read, so a space in it
    cannot split into two firewall-cmd arguments (the outer ``sh -c`` layer
    is stripped here the way the transport's would be)."""
    outer = shlex.split(_FirewalldServiceDefinition.command("my app"))
    assert outer[:2] == ["sh", "-c"]
    assert "--info-service='my app'" in outer[2]


async def test_service_definition_seam_matches_the_table_fact():
    """The probe reads the same ``firewalld_services`` seam the table fact
    does -- copied on read, and None for a name the seam lacks."""
    host = SimulatedHost(name="h", firewalld_services=dict(SERVICES_FACT))
    found = await _FirewalldServiceDefinition.process(host, "my-app")
    assert found == SERVICES_FACT["my-app"]
    found["ports"].append("9090/tcp")
    assert host.firewalld_services["my-app"]["ports"] == ["8080/tcp", "8443/tcp"]
    assert await _FirewalldServiceDefinition.process(host, "nope") is None
    host.firewall_reads_denied = True
    assert await _FirewalldServiceDefinition.process(host, "http") == (
        SERVICES_FACT["http"]
    )


# --- SimulatedHost send_command seam dispatch


async def test_seam_zone_create_lands_permanent_only():
    host = SimulatedHost(name="h")
    await send_command(host, FirewalldZoneCommand(zone="dmz"))
    assert "dmz" in host.firewalld_permanent_zones
    assert "dmz" not in host.firewalld_zones
    assert host.firewalld_permanent_zones["dmz"]["target"] == "default"


async def test_seam_interface_rebind_removes_from_other_zones():
    host = seeded_host()
    host.firewalld_zones["dmz"] = zone_record()
    await send_command(
        host,
        FirewalldZoneEntryCommand(
            zone="dmz", kind="interface", value="eth0", permanent=False
        ),
    )
    assert host.firewalld_zones["dmz"]["interfaces"] == ["eth0"]
    assert host.firewalld_zones["public"]["interfaces"] == []


async def test_seam_reload_copies_permanent_to_runtime_with_active_marker():
    host = SimulatedHost(name="h")
    await send_command(host, FirewalldZoneCommand(zone="dmz"))
    await send_command(
        host,
        FirewalldZoneEntryCommand(
            zone="dmz", kind="source", value="10.0.0.0/8", permanent=True
        ),
    )
    await send_command(host, FirewalldReloadCommand())
    assert host.firewalld_zones["dmz"]["active"] is True
    assert host.firewalld_zones["dmz"]["sources"] == ["10.0.0.0/8"]
    # The scopes never share mutable lists after the copy.
    host.firewalld_zones["dmz"]["sources"].append("192.168.0.0/16")
    assert host.firewalld_permanent_zones["dmz"]["sources"] == ["10.0.0.0/8"]


async def test_seam_runtime_to_permanent_copies_the_other_way():
    host = seeded_host()
    await send_command(
        host,
        FirewalldZoneEntryCommand(
            zone="public", kind="port", value="8080/tcp", permanent=False
        ),
    )
    await send_command(host, FirewalldReloadCommand(mode="runtime_to_permanent"))
    assert host.firewalld_permanent_zones["public"]["ports"] == ["8080/tcp"]
    assert host.firewalld_permanent_zones["public"]["active"] is False


async def test_seam_scalar_switches():
    host = SimulatedHost(name="h")
    await send_command(host, FirewalldDefaultZoneCommand(zone="dmz"))
    await send_command(host, FirewalldLockdownCommand(enabled=True))
    await send_command(host, FirewalldPanicCommand(enabled=True))
    assert host.firewalld_default_zone == "dmz"
    assert host.firewalld_lockdown is True
    assert host.firewalld_panic_mode is True


BOOLEAN_ZONE_OPERATIONS = (
    pytest.param(
        firewalld.forward,
        FirewalldForwardCommand,
        "forward",
        "forward",
        "--add-forward",
        id="forward",
    ),
    pytest.param(
        firewalld.icmp_block_inversion,
        FirewalldIcmpBlockInversionCommand,
        "icmp_block_inversion",
        "icmp-block-inversion",
        "--add-icmp-block-inversion",
        id="icmp-block-inversion",
    ),
)


@pytest.mark.parametrize(
    ("operation", "descriptor", "field", "label", "flag"), BOOLEAN_ZONE_OPERATIONS
)
async def test_seam_zone_boolean_changes_only_the_selected_scope(
    operation, descriptor, field, label, flag
):
    host = seeded_host()
    await send_command(host, descriptor(zone="public", enabled=True, permanent=True))
    assert host.firewalld_permanent_zones["public"][field] is True
    assert host.firewalld_zones["public"][field] is False
    await send_command(host, descriptor(zone="public", enabled=True, permanent=False))
    assert host.firewalld_zones["public"][field] is True
    await send_command(host, descriptor(zone="nosuch", enabled=True, permanent=False))
    assert "nosuch" not in host.firewalld_zones
    await send_command(
        host, descriptor(zone="public", enabled=False, permanent=False)
    )
    assert host.firewalld_zones["public"][field] is False
    assert host.firewalld_permanent_zones["public"][field] is True


async def test_seam_unknown_descriptor_stays_a_hard_error():
    @dataclass(frozen=True)
    class _UnknownCommand(Command):
        def shell(self) -> str:
            return "true"

    with pytest.raises(TypeError, match="unknown command descriptor"):
        await send_command(SimulatedHost(name="h"), _UnknownCommand())


# --- End to end through the driver


async def test_port_end_to_end_add_then_noop():
    """Through the driver: both scope commands execute under sudo and
    render in the log; a second prepare sees the port in both scopes."""

    def port_deploy(host):
        yield op(
            firewalld.port,
            name="Open 8080",
            zone="public",
            port="8080/tcp",
            sudo=True,
        )

    host = seeded_host()
    runtimes, plans = await run_prepare([host], port_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        FirewalldZoneEntryCommand(
            zone="public", kind="port", value="8080/tcp", permanent=True
        ),
        FirewalldZoneEntryCommand(
            zone="public", kind="port", value="8080/tcp", permanent=False
        ),
    )
    log = format_log(report, show_commands=True)
    assert "$ sudo firewall-cmd --permanent --zone=public --add-port=8080/tcp" in log
    assert "$ sudo firewall-cmd --zone=public --add-port=8080/tcp" in log
    assert host.firewalld_permanent_zones["public"]["ports"] == ["8080/tcp"]
    assert host.firewalld_zones["public"]["ports"] == ["8080/tcp"]
    _runtimes, plans2 = await run_prepare([host], port_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == (
        "port 8080/tcp already in zone public (permanent); "
        "port 8080/tcp already in zone public (runtime)"
    )


@pytest.mark.parametrize(
    ("operation", "descriptor", "field", "label", "flag"), BOOLEAN_ZONE_OPERATIONS
)
async def test_zone_boolean_end_to_end_change_then_noop(
    operation, descriptor, field, label, flag
):
    def deploy(host):
        yield op(operation, name=f"Set {label}", zone="public", sudo=True)

    host = seeded_host()
    runtimes, plans = await run_prepare([host], deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        descriptor(zone="public", enabled=True, permanent=True),
        descriptor(zone="public", enabled=True, permanent=False),
    )
    log = format_log(report, show_commands=True)
    assert f"$ sudo firewall-cmd --permanent --zone=public {flag}" in log
    assert f"$ sudo firewall-cmd --zone=public {flag}" in log
    assert host.firewalld_permanent_zones["public"][field] is True
    assert host.firewalld_zones["public"][field] is True
    _runtimes, plans2 = await run_prepare([host], deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == (
        f"{label} already enabled on zone public (permanent); "
        f"{label} already enabled on zone public (runtime)"
    )


async def test_zone_then_reload_composition():
    """The documented pairing: create the permanent zone, reload to
    materialize it at runtime. A second prepare no-ops the zone but the
    reload stays changed -- its deliberate statelessness."""

    def zone_deploy(host):
        yield op(
            firewalld.zone,
            name="Create dmz",
            zone="dmz",
            target="DROP",
            sudo=True,
        )
        yield op(firewalld.reload, name="Apply permanent config", sudo=True)

    host = seeded_host()
    runtimes, plans = await run_prepare([host], zone_deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ sudo firewall-cmd --permanent --new-zone=dmz" in log
    assert "$ sudo firewall-cmd --permanent --zone=dmz --set-target=DROP" in log
    assert "$ sudo firewall-cmd --reload" in log
    assert host.firewalld_zones["dmz"]["target"] == "DROP"
    assert host.firewalld_zones["dmz"]["active"] is False
    _runtimes, plans2 = await run_prepare([host], zone_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][1].changed


async def test_prepare_cache_persists_apply_cache_is_fresh():
    """Two identical port requests both show changed in the PLAN (the
    prepare FactCache persists and prepare never sends); only the apply
    log, with its per-step cache recreation, shows the second as a no-op."""

    def twice_deploy(host):
        yield op(
            firewalld.port, name="Open 8080 (a)", zone="public", port="8080/tcp", sudo=True
        )
        yield op(
            firewalld.port, name="Open 8080 (b)", zone="public", port="8080/tcp", sudo=True
        )

    host = seeded_host()
    runtimes, plans = await run_prepare([host], twice_deploy)
    assert [p.changed for p in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    assert [e.changed for e in report.log] == [True, False]
    assert host.firewalld_zones["public"]["ports"] == ["8080/tcp"]


INVENTORY = [
    {"host": "web1", "family": "RedHat", "connection": {}},
    {"host": "web2", "family": "RedHat", "connection": {}},
]


def web_factory(entry: dict) -> Host:
    """``host_factory`` building SimulatedHosts with a public zone."""
    host = SimulatedHost.from_inventory(entry)
    host.firewalld_zones = {
        "public": zone_record(active=True, interfaces=["eth0"], services=["ssh"])
    }
    host.firewalld_permanent_zones = {"public": zone_record(services=["ssh"])}
    return host


async def test_membership_runs_across_hosts_in_lockstep():
    def web_deploy(host):
        yield op(
            firewalld.zone_service,
            name="Enable http",
            zone="public",
            service="http",
            sudo=True,
        )

    plans, report, hosts = await run(INVENTORY, web_deploy, host_factory=web_factory)
    assert format_plan(plans).splitlines() == [
        "web1: Enable http              [changed: service http will be added to zone public (permanent); service http will be added to zone public (runtime)]",
        "web2: Enable http              [changed: service http will be added to zone public (permanent); service http will be added to zone public (runtime)]",
    ]
    assert report is not None
    log = format_log(report, show_commands=True)
    assert log.count("$ sudo firewall-cmd --permanent --zone=public --add-service=http") == 2
    assert log.count("$ sudo firewall-cmd --zone=public --add-service=http") == 2
    for host in hosts:
        assert host.firewalld_zones["public"]["services"] == ["ssh", "http"]
        assert host.firewalld_permanent_zones["public"]["services"] == ["ssh", "http"]


async def test_dry_run_plans_without_sending():
    def port_deploy(host):
        yield op(
            firewalld.port, name="Open 8080", zone="public", port="8080/tcp", sudo=True
        )

    host = seeded_host()
    plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        port_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert host.firewalld_zones["public"]["ports"] == []
    assert host.firewalld_permanent_zones["public"]["ports"] == []


async def test_branching_on_live_state_raises_determinism_error():
    """The guard: a deploy generator must not branch on state an earlier
    request mutates (fact branching INSIDE an operation is fine)."""

    def live_branch(host):
        yield op(firewalld.default_zone, name="Set dmz", zone="dmz", sudo=True)
        # The illegal branch: consult live state the first request mutates.
        if host.firewalld_default_zone == "dmz":
            yield op(firewalld.lockdown, name="Lock down", sudo=True)

    host = seeded_host(firewalld_default_zone="public")
    runtimes, plans = await run_prepare([host], live_branch)
    assert [p.request.name for p in plans["h"]] == ["Set dmz"]
    with pytest.raises(DeterminismError):
        await run_apply(runtimes, plans=plans)
