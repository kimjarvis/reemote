# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for the Incus facts, operations and simulated seams."""

import json
from types import SimpleNamespace

import pytest

import reemote
from reemote.core import FactCache, OpContext, OperationError, op
from reemote.drivers import (
    command_shell,
    format_log,
    format_plan,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import CommandNotFoundError, Host
from reemote.modules import incus
from reemote.modules.incus.incus import (
    IncusInitCommand,
    IncusInstances,
    IncusLaunchCommand,
    IncusNetworkCreateCommand,
    IncusNetworks,
    IncusProfileCreateCommand,
    IncusProfileDeviceAddCommand,
    IncusProfileDeviceSetCommand,
    IncusProfiles,
    IncusSetCommand,
    IncusStateCommand,
    IncusStorageCreateCommand,
    IncusStoragePools,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Return fixed stdout and record the fact shell instead of connecting."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.shells: list[str] = []

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        self.shells.append(shell)
        return self._stdout


class CannedPrivilegedHost(CannedShellHost):
    """Record elevated fact reads and return a configurable raw result."""

    def __init__(self, stdout: str = "[]", *, exit_status: int = 0, stderr: str = ""):
        super().__init__(stdout)
        self.exit_status = exit_status
        self.stderr = stderr
        self.privileged_shells: list[tuple[str, bool, bool, bool]] = []

    async def run_shell_privileged_result(
        self, shell: str, *, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> SimpleNamespace:
        self.privileged_shells.append((shell, sudo, su, doas))
        return SimpleNamespace(
            stdout=self._stdout, stderr=self.stderr, exit_status=self.exit_status
        )


async def materialize(host: Host, operation, **kwargs):
    """Materialize one operation against a fresh prepare-phase fact cache."""
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [command async for command in operation(ctx, **kwargs)]
    return ctx, commands


FACTS = [
    (IncusInstances, "incus_instances", "incus list"),
    (IncusStoragePools, "incus_storage_pools", "incus storage list"),
    (IncusNetworks, "incus_networks", "incus network list"),
    (IncusProfiles, "incus_profiles", "incus profile list"),
]


@pytest.mark.parametrize("fact,seam,prefix", FACTS)
def test_incus_fact_parsers_are_total_and_name_keyed(fact, seam, prefix):
    output = json.dumps(
        [
            {"name": "one", "config": {"limits.cpu": "2"}},
            {"name": "two", "status": "Running"},
            {"name": "one", "status": "Stopped"},
            {"name": 42},
            "not-a-record",
        ]
    )
    assert fact.parse([output]) == {
        "one": {"name": "one", "status": "Stopped"},
        "two": {"name": "two", "status": "Running"},
    }
    for malformed in ("", "not json", "{}", "null", "[", "\x00"):
        assert fact.parse([malformed]) == {}
    assert fact.parse([None]) == {}


@pytest.mark.parametrize("fact,seam,prefix", FACTS)
async def test_incus_facts_use_real_transport_and_quote_project(fact, seam, prefix):
    host = CannedShellHost('[{"name": "demo"}]')
    assert await fact.process(host, project="my project") == {
        "demo": {"name": "demo"}
    }
    assert host.shells == [f"{prefix} --project 'my project' --format json"]


@pytest.mark.parametrize("fact,seam,prefix", FACTS)
async def test_incus_facts_preserve_unicode_line_separators(fact, seam, prefix):
    host = CannedShellHost(
        json.dumps([{"name": "demo", "description": "left\u2028right"}], ensure_ascii=False)
    )
    assert (await fact.process(host))["demo"]["description"] == "left\u2028right"


@pytest.mark.parametrize("fact,seam,prefix", FACTS)
async def test_incus_fact_seams_are_copied_and_elevated_reads_are_separate(
    fact, seam, prefix
):
    host = SimulatedHost(
        name="h",
        **{
            seam: {"demo": {"name": "demo", "config": {"key": "login"}}},
            f"elevated_{seam}": {"demo": {"name": "demo", "config": {"key": "root"}}},
        },
    )
    login = await fact.process(host)
    login["demo"]["config"]["key"] = "mutated"
    assert host.__getattribute__(seam)["demo"]["config"]["key"] == "login"
    elevated = await fact.process(host, sudo=True)
    assert elevated["demo"]["config"]["key"] == "root"


@pytest.mark.parametrize("fact,seam,prefix", FACTS)
async def test_incus_elevated_fact_transport_forwards_flags(fact, seam, prefix):
    host = CannedPrivilegedHost('[{"name": "demo"}]')
    assert await fact.process(host, project="prod", doas=True) == {
        "demo": {"name": "demo"}
    }
    assert host.privileged_shells == [
        (f"{prefix} --project prod --format json", False, False, True)
    ]


async def test_incus_elevated_fact_reports_missing_binary():
    host = CannedPrivilegedHost(exit_status=127, stderr="incus: not found")
    with pytest.raises(CommandNotFoundError):
        await IncusInstances.process(host, sudo=True)


def test_incus_descriptor_shells_quote_user_values():
    commands = [
        (
            IncusStorageCreateCommand(
                pool_name="fast pool",
                driver="dir",
                config=(("source", "/srv/incus data"),),
                project="my project",
            ),
            (
                "incus storage create --project 'my project' 'fast pool' dir "
                "'source=/srv/incus data'"
            ),
        ),
        (
            IncusNetworkCreateCommand(
                network_name="br0",
                network_type="bridge",
                config=(("ipv4.address", "10.0.0.1/24"),),
            ),
            "incus network create br0 --type=bridge ipv4.address=10.0.0.1/24",
        ),
        (
            IncusProfileCreateCommand(profile_name="web profile", project="prod"),
            "incus profile create --project prod 'web profile'",
        ),
        (
            IncusProfileDeviceAddCommand(
                profile_name="web",
                device_name="eth0",
                device_type="nic",
                config=(("network", "incusbr0"), ("name", "eth0")),
            ),
            "incus profile device add web eth0 nic network=incusbr0 name=eth0",
        ),
        (
            IncusProfileDeviceSetCommand(
                profile_name="web",
                device_name="eth0",
                key="name",
                value="eth1",
            ),
            "incus profile device set web eth0 name=eth1",
        ),
        (
            IncusSetCommand(
                resource="config",
                target="app01",
                key="user.note",
                value="hello world",
            ),
            "incus config set app01 'user.note=hello world'",
        ),
        (
            IncusLaunchCommand(
                image="images:debian/13",
                instance_name="app01",
                profiles=("default", "web profile"),
                config=(("limits.cpu", "2"),),
                vm=True,
                project="prod",
            ),
            (
                "incus launch --project prod images:debian/13 app01 --vm "
                "--profile default --profile 'web profile' --config limits.cpu=2"
            ),
        ),
        (
            IncusInitCommand(
                image="images:debian/13",
                instance_name="app01",
                profiles=("default", "web profile"),
                config=(("limits.cpu", "2"),),
                vm=True,
                project="prod",
            ),
            (
                "incus init --project prod images:debian/13 app01 --vm "
                "--profile default --profile 'web profile' --config limits.cpu=2"
            ),
        ),
        (
            IncusStateCommand(instance_name="app01", action="stop", project="prod"),
            "incus stop --project prod app01",
        ),
    ]
    for command, expected in commands:
        assert command.shell() == expected
        assert hash(command)
        assert command_shell(command, sudo=True) == f"sudo {expected}"


async def test_ensure_storage_pool_creates_then_converges():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host,
        incus.ensure_storage_pool,
        pool_name="fast",
        driver="dir",
        config=(("source", "/srv/fast"),),
    )
    assert ctx.changed
    assert commands == [
        IncusStorageCreateCommand(
            pool_name="fast", driver="dir", config=(("source", "/srv/fast"),)
        )
    ]
    for command in commands:
        await send_command(host, command)
    ctx, commands = await materialize(
        host,
        incus.ensure_storage_pool,
        pool_name="fast",
        driver="dir",
        config=(("source", "/srv/fast"),),
    )
    assert not ctx.changed
    assert commands == []


async def test_ensure_storage_pool_reconciles_only_requested_keys():
    host = SimulatedHost(
        name="h",
        incus_storage_pools={
            "fast": {
                "name": "fast",
                "driver": "dir",
                "config": {
                    "source": "/old",
                    "rsync.compression": "false",
                    "keep": "yes",
                },
            }
        },
    )
    ctx, commands = await materialize(
        host,
        incus.ensure_storage_pool,
        pool_name="fast",
        driver="dir",
        config=(("source", "/old"), ("rsync.compression", "true")),
        ignored_future_option=True,
    )
    assert ctx.changed
    assert commands == [
        IncusSetCommand(
            resource="storage",
            target="fast",
            key="rsync.compression",
            value="true",
        )
    ]
    for command in commands:
        await send_command(host, command)
    assert host.incus_storage_pools["fast"]["config"] == {
        "source": "/old",
        "rsync.compression": "true",
        "keep": "yes",
    }
    assert host.incus_storage_pools["fast"]["driver"] == "dir"


async def test_ensure_storage_pool_rejects_source_drift_without_mutating():
    host = SimulatedHost(
        name="h",
        incus_storage_pools={
            "fast": {
                "name": "fast",
                "driver": "dir",
                "config": {"source": "/old", "rsync.compression": "false"},
            }
        },
    )
    with pytest.raises(OperationError, match="source is creation-only"):
        await materialize(
            host,
            incus.ensure_storage_pool,
            pool_name="fast",
            driver="dir",
            config=(
                ("rsync.compression", "true"),
                ("source", "/new"),
            ),
        )
    assert host.incus_storage_pools["fast"]["config"] == {
        "source": "/old",
        "rsync.compression": "false",
    }


async def test_ensure_network_creates_and_reconciles_config():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        host,
        incus.ensure_network,
        network_name="incusbr0",
        config=(("ipv4.address", "10.10.10.1/24"), ("ipv4.nat", "true")),
    )
    assert commands == [
        IncusNetworkCreateCommand(
            network_name="incusbr0",
            network_type="bridge",
            config=(("ipv4.address", "10.10.10.1/24"), ("ipv4.nat", "true")),
        )
    ]
    for command in commands:
        await send_command(host, command)
    host.incus_networks["incusbr0"]["config"]["ipv4.nat"] = "false"
    _ctx, commands = await materialize(
        host,
        incus.ensure_network,
        network_name="incusbr0",
        network_type="macvlan",
        config=(("ipv4.nat", "true"),),
    )
    assert commands == [
        IncusSetCommand(
            resource="network", target="incusbr0", key="ipv4.nat", value="true"
        )
    ]
    assert host.incus_networks["incusbr0"]["type"] == "bridge"


async def test_ensure_profile_creates_config_and_positional_device_type():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host,
        incus.ensure_profile,
        profile_name="web",
        config=(("limits.cpu", "2"),),
        devices=(("eth0", (("type", "nic"), ("network", "incusbr0"))),),
    )
    assert ctx.changed
    assert commands == [
        IncusProfileCreateCommand(profile_name="web"),
        IncusSetCommand(resource="profile", target="web", key="limits.cpu", value="2"),
        IncusProfileDeviceAddCommand(
            profile_name="web",
            device_name="eth0",
            device_type="nic",
            config=(("network", "incusbr0"),),
        ),
    ]
    for command in commands:
        await send_command(host, command)
    assert host.incus_profiles["web"]["devices"]["eth0"] == {
        "type": "nic",
        "network": "incusbr0",
    }
    ctx, commands = await materialize(
        host,
        incus.ensure_profile,
        profile_name="web",
        config=(("limits.cpu", "2"),),
        devices=(("eth0", (("type", "nic"), ("network", "incusbr0"))),),
    )
    assert not ctx.changed
    assert commands == []


async def test_ensure_profile_updates_device_properties_without_replacing_type():
    host = SimulatedHost(
        name="h",
        incus_profiles={
            "web": {
                "name": "web",
                "config": {"keep": "yes"},
                "devices": {
                    "eth0": {"type": "nic", "network": "old", "keep": "yes"},
                    "stale": {"type": "disk", "path": "/data"},
                },
            }
        },
    )
    _ctx, commands = await materialize(
        host,
        incus.ensure_profile,
        profile_name="web",
        devices=(("eth0", (("type", "disk"), ("network", "new"))),),
    )
    assert commands == [
        IncusProfileDeviceSetCommand(
            profile_name="web", device_name="eth0", key="network", value="new"
        )
    ]
    for command in commands:
        await send_command(host, command)
    assert host.incus_profiles["web"]["devices"]["eth0"]["type"] == "nic"
    assert host.incus_profiles["web"]["devices"]["stale"]["type"] == "disk"


async def test_ensure_instance_inits_stopped_without_starting():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        host,
        incus.ensure_instance,
        instance_name="app01",
        image="images:debian/13",
        profiles=("default", "web"),
        config=(("limits.cpu", "2"),),
        vm=True,
        running=False,
    )
    assert ctx.reason == "incus instance app01 will be created stopped"
    assert commands == [
        IncusInitCommand(
            image="images:debian/13",
            instance_name="app01",
            profiles=("default", "web"),
            config=(("limits.cpu", "2"),),
            vm=True,
        )
    ]
    for command in commands:
        await send_command(host, command)
    assert host.incus_instances["app01"]["status"] == "Stopped"
    assert host.incus_instances["app01"]["type"] == "virtual-machine"
    ctx, commands = await materialize(
        host,
        incus.ensure_instance,
        instance_name="app01",
        image="images:debian/13",
        running=False,
    )
    assert not ctx.changed
    assert commands == []


async def test_ensure_instance_reconciles_config_and_power_state():
    host = SimulatedHost(
        name="h",
        incus_instances={
            "app01": {
                "name": "app01",
                "status": "Running",
                "type": "container",
                "config": {"limits.cpu": "1", "keep": "yes"},
            }
        },
    )
    _ctx, commands = await materialize(
        host,
        incus.ensure_instance,
        instance_name="app01",
        image="images:debian/13",
        config=(("limits.cpu", "2"),),
        running=False,
    )
    assert commands == [
        IncusSetCommand(resource="config", target="app01", key="limits.cpu", value="2"),
        IncusStateCommand(instance_name="app01", action="stop"),
    ]
    for command in commands:
        await send_command(host, command)
    assert host.incus_instances["app01"]["config"]["keep"] == "yes"
    assert host.incus_instances["app01"]["status"] == "Stopped"


async def test_incus_elevated_operations_use_only_elevated_state():
    host = SimulatedHost(
        name="h",
        incus_instances={"app01": {"name": "app01", "status": "Running", "config": {}}},
    )
    ctx = OpContext(
        host=host, facts=FactCache(host, phase="prepare"), sudo=True
    )
    commands = [
        command
        async for command in incus.ensure_instance(
            ctx, instance_name="app01", image="images:debian/13"
        )
    ]
    assert commands == [
        IncusLaunchCommand(image="images:debian/13", instance_name="app01")
    ]
    for command in commands:
        await send_command(host, command, sudo=True)
    assert host.incus_instances["app01"]["status"] == "Running"
    assert host.elevated_incus_instances["app01"]["status"] == "Running"


@pytest.mark.parametrize(
    "operation,kwargs",
    [
        (incus.ensure_storage_pool, {"pool_name": "p", "driver": "dir", "config": ("bad",)}),
        (incus.ensure_network, {"network_name": "n", "config": (("k", 1),)}),
        (incus.ensure_profile, {"profile_name": "p", "devices": (("eth0", (("network", "n"),)),)}),
        (incus.ensure_instance, {"instance_name": "i", "image": "img", "config": (("k", "v", "extra"),)}),
    ],
)
async def test_incus_operations_validate_collection_shapes(operation, kwargs):
    with pytest.raises((TypeError, ValueError)):
        await materialize(SimulatedHost(name="h"), operation, **kwargs)


async def test_incus_stopped_end_to_end_uses_init_and_stays_stopped():
    def deploy(host):
        yield op(
            incus.ensure_instance,
            name="Init app01 stopped",
            instance_name="app01",
            image="images:debian/13",
            running=False,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], deploy)
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    log = format_log(report, show_commands=True)
    assert "$ sudo incus init images:debian/13 app01" in log
    assert "incus launch" not in log
    assert "incus stop" not in log
    assert host.elevated_incus_instances["app01"]["status"] == "Stopped"

    _runtimes, plans = await run_prepare([host], deploy)
    assert not plans["h"][0].changed


async def test_incus_end_to_end_plan_apply_log_and_second_pass_noop():
    def deploy(host):
        yield op(
            incus.ensure_instance,
            name="Ensure app01",
            instance_name="app01",
            image="images:debian/13",
            sudo=True,
        )

    inventory = [{"host": "h", "family": "Ubuntu", "connection": {}}]
    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        inventory, deploy, host_factory=lambda entry: host, dry=True
    )
    assert report is None
    assert host.elevated_incus_instances == {}
    assert format_plan(plans).count("Ensure app01") == 1

    runtimes, plans = await run_prepare([host], deploy)
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert "$ sudo incus launch images:debian/13 app01" in format_log(report, show_commands=True)
    assert host.elevated_incus_instances["app01"]["status"] == "Running"

    _runtimes, plans = await run_prepare([host], deploy)
    assert not plans["h"][0].changed


def test_incus_public_exports_and_namespace_only_operations():
    for name in (
        "IncusInstance",
        "IncusInstances",
        "IncusInitCommand",
        "IncusLaunchCommand",
        "IncusNetwork",
        "IncusNetworkCreateCommand",
        "IncusNetworks",
        "IncusProfile",
        "IncusProfileCreateCommand",
        "IncusProfileDeviceAddCommand",
        "IncusProfileDeviceSetCommand",
        "IncusProfiles",
        "IncusSetCommand",
        "IncusStateCommand",
        "IncusStorageCreateCommand",
        "IncusStoragePool",
        "IncusStoragePools",
    ):
        assert getattr(reemote, name) is getattr(incus, name)
        assert name in reemote.__all__
        assert name in incus.__all__
        assert name in incus.incus.__all__
    for name in (
        "ensure_storage_pool",
        "ensure_network",
        "ensure_profile",
        "ensure_instance",
    ):
        assert getattr(incus, name) is getattr(incus.incus, name)
        assert getattr(reemote, name, None) is not getattr(incus, name)
