# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Integration and seam tests for the five ZFS facts and four operations.

Fact commands, output parsing, projection filtering and operation command,
no-op and validation branches live in ``tests/fixtures/modules/zfs``. The
tests kept here cover what the fixture harness cannot model: SimulatedHost
fact seams and copy semantics, descriptor dispatch via ``send_command``,
``gather_fact`` fan-out, the real-transport fact-cache path, unknown
``**kwargs`` extra-property absorption, lazy descriptor validation, the
``UserWarning`` policy for create-only mismatches, pure helper rejection of
one-shot iterators, two-pass/dry-run convergence, determinism checks, and the
public export surface.
"""

from collections.abc import Generator
from types import SimpleNamespace

import pytest

import reemote
from reemote.commands import Command
from reemote.core import FactCache, OpContext, OperationRequest, op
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
from reemote.hosts import CommandError, CommandNotFoundError, Host
from reemote.modules import zfs
from reemote.modules.zfs.zfs import (
    ZfsDatasetCommand,
    ZfsDatasets,
    ZfsFilesystems,
    ZfsPools,
    ZfsSnapshots,
    ZfsVolumes,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Answer shell calls from canned output and record each shell offline."""

    def __init__(
        self,
        stdout: str,
        *,
        results: dict[str, tuple[int, str, str]] | None = None,
        privilege: dict | None = None,
    ):
        super().__init__(
            name="canned",
            privilege=dict(privilege)
            if privilege is not None
            else {"method": "sudo"},
        )
        self._stdout = stdout
        self._results = dict(results or {})
        self.shells: list[str] = []

    async def _run_shell(self, shell: str):
        self.shells.append(shell)
        exit_status, stdout, stderr = self._results.get(
            shell, (0, self._stdout, "")
        )
        return SimpleNamespace(
            exit_status=exit_status, stdout=stdout, stderr=stderr
        )


POOLS_FACT = {"tank": {"compression": "lz4", "ashift": "12"}}


# pyinfra's tests/facts/zfs.Datasets/datasets.yaml output, verbatim, for the
# real-transport fact-cache path. The stray quote in the ``tank/home`` source
# column is preserved: the source is ignored and must not corrupt the value.
DATASETS_OUTPUT = """\
tank\ttype\tfilesystem\t-
tank\tsize\t2.71T\t-
tank\tfeature@encryption\tenabled\tlocal
tank\tcom.sun:auto_snapshot\ttrue\t-
tank/home\ttype\tfilesystem\t-"
tank/home\tcom.sun:auto_snapshot\ttrue\tinherited from tank
tank/home@old\ttype\tsnapshot\t-
tank/home@old\tencryption\toff\tdefault
tank/myvol\ttype\tvolume\t-
"""


DATASETS_FACT = {
    "tank": {
        "type": "filesystem",
        "size": "2.71T",
        "feature@encryption": "enabled",
        "com.sun:auto_snapshot": "true",
    },
    "tank/home": {"type": "filesystem", "com.sun:auto_snapshot": "true"},
    "tank/myvol": {"type": "volume"},
    "tank/home@old": {"type": "snapshot", "encryption": "off"},
}


FILESYSTEMS_FACT = {
    "tank": DATASETS_FACT["tank"],
    "tank/home": DATASETS_FACT["tank/home"],
}


SNAPSHOTS_FACT = {"tank/home@old": DATASETS_FACT["tank/home@old"]}


VOLUMES_FACT = {"tank/myvol": DATASETS_FACT["tank/myvol"]}


def test_commands_match_pyinfra():
    assert ZfsPools.COMMAND == "zpool get -H all"
    assert ZfsDatasets.COMMAND == "zfs get -H all"


async def test_pools_seam_returns_a_deep_copy():
    host = SimulatedHost(name="h", zfs_pools=POOLS_FACT)
    result = await ZfsPools.process(host)
    assert result == POOLS_FACT
    assert result is not host.zfs_pools
    assert result["tank"] is not host.zfs_pools["tank"]
    result["tank"]["compression"] = "zstd"
    assert host.zfs_pools == POOLS_FACT


async def test_dataset_seam_returns_a_deep_copy():
    host = SimulatedHost(name="h", zfs_datasets=DATASETS_FACT)
    result = await ZfsDatasets.process(host)
    assert result == DATASETS_FACT
    assert list(result) == sorted(DATASETS_FACT)
    assert result["tank"] is not host.zfs_datasets["tank"]
    result["tank"]["size"] = "9T"
    assert host.zfs_datasets == DATASETS_FACT


@pytest.mark.parametrize(
    ("fact", "expected"),
    [
        (ZfsFilesystems, FILESYSTEMS_FACT),
        (ZfsSnapshots, SNAPSHOTS_FACT),
        (ZfsVolumes, VOLUMES_FACT),
    ],
)
async def test_projections_share_the_dataset_seam_and_copy_records(fact, expected):
    host = SimulatedHost(name="h", zfs_datasets=DATASETS_FACT)
    result = await fact.process(host)
    assert result == expected
    for name, props in result.items():
        assert props is not host.zfs_datasets[name]
        props["type"] = "changed"
    assert host.zfs_datasets == DATASETS_FACT


async def test_default_seams_are_empty_and_never_reach_the_shell():
    host = SimulatedHost(name="h")
    for fact in (ZfsPools, ZfsDatasets, ZfsFilesystems, ZfsSnapshots, ZfsVolumes):
        assert await fact.process(host) == {}
    assert host.ran_shells == []


@pytest.mark.parametrize(
    ("fact", "pools", "datasets", "expected"),
    [
        (ZfsPools, POOLS_FACT, DATASETS_FACT, POOLS_FACT),
        (ZfsDatasets, POOLS_FACT, DATASETS_FACT, DATASETS_FACT),
        (ZfsFilesystems, POOLS_FACT, DATASETS_FACT, FILESYSTEMS_FACT),
        (ZfsSnapshots, POOLS_FACT, DATASETS_FACT, SNAPSHOTS_FACT),
        (ZfsVolumes, POOLS_FACT, DATASETS_FACT, VOLUMES_FACT),
    ],
)
async def test_gather_fact_fans_out_over_inventory_order(
    fact, pools, datasets, expected
):
    first = SimulatedHost(name="first", zfs_pools=pools, zfs_datasets=datasets)
    second = SimulatedHost(name="second")
    results = await gather_fact([first, second], fact)
    assert list(results) == ["first", "second"]
    assert results["first"] == expected
    assert results["second"] == {}


def test_public_exports_are_identical_at_every_level():
    for name in (
        "ZfsPools",
        "ZfsDatasets",
        "ZfsFilesystems",
        "ZfsSnapshots",
        "ZfsVolumes",
    ):
        assert getattr(reemote, name) is getattr(zfs, name)
        assert getattr(zfs, name) is getattr(zfs.zfs, name)
        assert name in reemote.__all__
        assert name in zfs.__all__
        assert name in zfs.zfs.__all__
    assert reemote.zfs is zfs
    assert "zfs" in reemote.modules.__all__


async def materialize(operation, host: Host, **kwargs):
    """Run one operation against a fresh prepare-phase fact cache."""
    ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
    commands = [command async for command in operation(ctx, **kwargs)]
    return ctx, commands


async def test_real_transport_operation_reads_the_dataset_fixture():
    host = CannedShellHost(DATASETS_OUTPUT)
    ctx, commands = await materialize(
        zfs.dataset, host, dataset_name="tank/home", compression="zstd"
    )
    assert [command.shell() for command in commands] == [
        "zfs set compression=zstd tank/home"
    ]
    assert ctx.changed
    assert host.shells == ["zfs get -H all"]


async def test_denied_property_reads_retry_elevated():
    denial = (1, "", "Permission denied the ZFS utilities must be run as root.")
    pools_host = CannedShellHost(
        "",
        results={
            "zpool get -H all": denial,
            "sudo zpool get -H all": (
                0,
                "tank\tcompression\tlz4\t-\n",
                "",
            ),
        },
    )
    assert await ZfsPools.process(pools_host) == {
        "tank": {"compression": "lz4"}
    }
    assert pools_host.shells == ["zpool get -H all", "sudo zpool get -H all"]

    datasets_host = CannedShellHost(
        "",
        results={
            "zfs get -H all": denial,
            "sudo zfs get -H all": (0, "tank\ttype\tfilesystem\t-\n", ""),
        },
    )
    assert await ZfsDatasets.process(datasets_host) == {
        "tank": {"type": "filesystem"}
    }
    assert datasets_host.shells == ["zfs get -H all", "sudo zfs get -H all"]


async def test_missing_zfs_binary_raises_command_not_found():
    host = CannedShellHost(
        "", results={"zpool get -H all": (127, "", "zpool: not found")}
    )
    with pytest.raises(CommandNotFoundError):
        await ZfsPools.process(host)


async def test_other_property_read_failure_raises_command_error():
    host = CannedShellHost(
        "",
        results={"zfs get -H all": (1, "", "The ZFS modules are not loaded.")},
    )
    with pytest.raises(CommandError):
        await ZfsDatasets.process(host)


async def test_unobservable_denial_without_escalation_answers_login_output():
    host = CannedShellHost(
        "",
        results={
            "zpool get -H all": (
                1,
                "",
                "Permission denied the ZFS utilities must be run as root.",
            ),
            "sudo -n true": (127, "", "sudo: not found"),
            "doas -n true": (127, "", "doas: not found"),
        },
        privilege={},
    )
    assert await ZfsPools.process(host) == {}


@pytest.mark.parametrize(
    ("operation", "name_kwargs"),
    [
        (zfs.dataset, {"dataset_name": "tank/clone"}),
        (zfs.filesystem, {"fs_name": "tank/clone"}),
    ],
)
async def test_clone_creation_and_convergence(operation, name_kwargs):
    host = SimulatedHost(name="h", zfs_datasets={
        "tank/home": {"type": "filesystem"},
        "tank/home@old": {"type": "snapshot"},
    })
    ctx, commands = await materialize(
        operation,
        host,
        **name_kwargs,
        origin="tank/home@old",
        recursive=True,
        compression="lz4",
    )
    assert commands == [
        ZfsDatasetCommand(
            "clone",
            "tank/clone",
            properties=(("compression", "lz4"),),
            recursive=True,
            origin="tank/home@old",
        )
    ]
    assert ctx.changed
    assert ctx.reason == "tank/clone is absent, will clone from tank/home@old"
    await send_command(host, commands[0])
    assert host.zfs_datasets["tank/clone"] == {
        "type": "filesystem",
        "origin": "tank/home@old",
        "compression": "lz4",
    }
    ctx, commands = await materialize(
        operation,
        host,
        **name_kwargs,
        origin="tank/home@old",
        compression="lz4",
    )
    assert commands == []
    assert not ctx.changed


@pytest.mark.parametrize(
    "clone_kwargs",
    [
        {"sparse": True},
        {"volume_size": "1G"},
    ],
)
def test_clone_descriptor_rejects_volume_creation_options(clone_kwargs):
    command = ZfsDatasetCommand(
        "clone", "tank/clone", origin="tank/home@old", **clone_kwargs
    )
    with pytest.raises(
        ValueError, match="cannot specify sparse or volume_size when cloning"
    ):
        command.shell()


async def test_simulated_clone_inherits_destination_parent_properties():
    host = SimulatedHost(name="h", zfs_datasets={
        "tank": {"type": "filesystem", "compression": "lz4", "quota": "1G"},
        "tank/home": {"type": "filesystem", "compression": "zstd", "readonly": "on"},
        "tank/home@old": {"type": "snapshot"},
    })
    _ctx, commands = await materialize(
        zfs.dataset,
        host,
        dataset_name="tank/clone",
        origin="tank/home@old",
    )
    await send_command(host, commands[0])
    assert host.zfs_datasets["tank/clone"] == {
        "type": "filesystem",
        "origin": "tank/home@old",
        "compression": "lz4",
        "quota": "1G",
    }

    ctx, commands = await materialize(
        zfs.dataset,
        host,
        dataset_name="tank/clone",
        origin="tank/home@old",
        compression="lz4",
    )
    assert commands == []
    assert not ctx.changed

    ctx, commands = await materialize(
        zfs.dataset,
        host,
        dataset_name="tank/clone",
        origin="tank/home@old",
        compression="zstd",
    )
    assert commands == [
        ZfsDatasetCommand(
            "set", "tank/clone", properties=(("compression", "zstd"),)
        )
    ]
    assert ctx.changed


async def test_clone_of_volume_snapshot_inherits_volume_type():
    host = SimulatedHost(name="h", zfs_datasets={
        "tank/vm": {"type": "volume"},
        "tank/vm@old": {"type": "snapshot"},
    })
    _ctx, commands = await materialize(
        zfs.dataset,
        host,
        dataset_name="tank/vm-clone",
        origin="tank/vm@old",
    )
    await send_command(host, commands[0])
    assert host.zfs_datasets["tank/vm-clone"]["type"] == "volume"


async def test_create_only_property_warn_emits_user_warning():
    host = SimulatedHost(name="h", zfs_datasets={
        "tank/home": {"type": "filesystem", "encryption": "off"}
    })
    with pytest.warns(UserWarning, match="Property encryption can only be set"):
        await materialize(
            zfs.dataset,
            host,
            dataset_name="tank/home",
            encryption="on",
            create_only_mismatch="warn",
        )


async def test_simulated_dependent_destroy_removes_clones_but_plain_recursive_does_not():
    seeded = {
        "tank/home": {"type": "filesystem"},
        "tank/home/child": {"type": "filesystem"},
        "tank/home@old": {"type": "snapshot"},
        "tank/clone": {"type": "filesystem", "origin": "tank/home@old"},
        "tank/other": {"type": "filesystem", "origin": "tank/other@old"},
    }
    host = SimulatedHost(name="h", zfs_datasets=seeded)
    await send_command(
        host, ZfsDatasetCommand("destroy", "tank/home", recursive=True)
    )
    assert "tank/clone" in host.zfs_datasets

    host = SimulatedHost(name="h", zfs_datasets=seeded)
    await send_command(
        host,
        ZfsDatasetCommand("destroy", "tank/home", destroy_dependents=True),
    )
    assert host.zfs_datasets == {
        "tank/other": {"type": "filesystem", "origin": "tank/other@old"}
    }


async def test_two_pass_clone_example_converges():
    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(
            zfs.snapshot,
            name="Ensure clone source",
            snapshot_name="tank/home@old",
            sudo=True,
        )
        yield op(
            zfs.dataset,
            name="Ensure clone",
            dataset_name="tank/clone",
            origin="tank/home@old",
            sudo=True,
        )

    inventory = [{"host": "h", "family": "RedHat", "connection": {}}]
    plans, report, hosts = await run(
        inventory,
        deploy,
        host_factory=lambda entry: SimulatedHost.from_inventory(entry),
    )
    assert all(plan.changed for plan in plans["h"])
    assert report is not None
    log = format_log(report, show_commands=True)
    assert "$ sudo zfs snap tank/home@old" in log
    assert "$ sudo zfs clone tank/home@old tank/clone" in log
    _runtimes, plans2 = await run_prepare(hosts, deploy)
    assert all(not plan.changed for plan in plans2["h"])


async def test_properties_shorthand_overrides_mapping_and_coerces_values():
    host = SimulatedHost(name="h")
    ctx, commands = await materialize(
        zfs.dataset,
        host,
        dataset_name="tank/home",
        properties={"compression": "lz4", "quota": "1T"},
        compression="zstd",
        canmount="noecho\"; reboot",
        arbitrary_keyword="value",
    )
    assert commands == [
        ZfsDatasetCommand(
            "create",
            "tank/home",
            properties=(
                ("compression", "zstd"),
                ("quota", "1T"),
                ("canmount", "noecho\"; reboot"),
                ("arbitrary_keyword", "value"),
            ),
        )
    ]
    assert ctx.changed
    assert commands[0].shell().endswith(" tank/home")


@pytest.mark.parametrize(
    ("operation", "name_kwargs", "size_kwargs"),
    [
        (zfs.dataset, {"dataset_name": "tank/home"}, {}),
        (zfs.snapshot, {"snapshot_name": "tank/home@old"}, {}),
        (zfs.volume, {"volume_name": "tank/vm"}, {"size": "1G"}),
        (zfs.filesystem, {"fs_name": "tank/home"}, {}),
    ],
)
async def test_properties_reject_one_shot_iterators(
    operation, name_kwargs, size_kwargs
):
    host = SimulatedHost(name="h")
    properties = ((key, value) for key, value in [("compression", "lz4")])
    with pytest.raises(TypeError, match="properties must be a mapping or tuple"):
        await materialize(
            operation,
            host,
            properties=properties,
            **name_kwargs,
            **size_kwargs,
        )


async def test_snapshot_recursive_creation_and_nonrecursive_deletion():
    host = SimulatedHost(name="h", zfs_datasets={
        "tank/home": {"type": "filesystem"},
        "tank/home/child": {"type": "filesystem"},
    })
    _ctx, commands = await materialize(
        zfs.snapshot, host, snapshot_name="tank/home@old", recursive=True
    )
    assert [command.shell() for command in commands] == [
        "zfs snap -r tank/home@old"
    ]
    await send_command(host, commands[0])
    assert host.zfs_datasets == {
        "tank/home": {"type": "filesystem"},
        "tank/home/child": {"type": "filesystem"},
        "tank/home@old": {"type": "snapshot"},
        "tank/home/child@old": {"type": "snapshot"},
    }
    _ctx, commands = await materialize(
        zfs.snapshot,
        host,
        snapshot_name="tank/home@old",
        present=False,
        recursive=True,
    )
    assert [command.shell() for command in commands] == [
        "zfs destroy tank/home@old"
    ]
    await send_command(host, commands[0])
    assert host.zfs_datasets == {
        "tank/home": {"type": "filesystem"},
        "tank/home/child": {"type": "filesystem"},
        "tank/home/child@old": {"type": "snapshot"},
    }


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (
            ZfsDatasetCommand("create", "tank/a/b", recursive=True),
            {"tank": {"type": "filesystem"},
             "tank/a": {"type": "filesystem"},
             "tank/a/b": {"type": "filesystem"}},
        ),
        (
            ZfsDatasetCommand("create", "tank/vm", volume_size="5G"),
            {"tank/vm": {"type": "volume"}},
        ),
        (
            ZfsDatasetCommand("set", "tank/a", properties=(("quota", "1T"),)),
            {"tank/a": {"type": "filesystem", "quota": "1T"}},
        ),
    ],
)
async def test_simulated_dataset_descriptor_mutators(command, expected):
    host = SimulatedHost(name="h")
    await send_command(host, command)
    assert host.zfs_datasets == expected
    assert host.ran_shells == []


async def test_simulated_recursive_destroy_removes_only_descendants():
    host = SimulatedHost(name="h", zfs_datasets={
        "tank/home": {"type": "filesystem"},
        "tank/home/child": {"type": "filesystem"},
        "tank/home/child@old": {"type": "snapshot"},
        "tank/home@old": {"type": "snapshot"},
        "tank/homework": {"type": "filesystem"},
    })
    await send_command(host, ZfsDatasetCommand("destroy", "tank/home", recursive=True))
    assert host.zfs_datasets == {
        "tank/homework": {"type": "filesystem"},
    }


async def test_simulated_recursive_snapshot_destroy_removes_matching_descendants():
    host = SimulatedHost(name="h", zfs_datasets={
        "tank/home@old": {"type": "snapshot"},
        "tank/home/child@old": {"type": "snapshot"},
        "tank/home/child@keep": {"type": "snapshot"},
        "tank/homework@old": {"type": "snapshot"},
    })
    await send_command(
        host, ZfsDatasetCommand("destroy", "tank/home@old", recursive=True)
    )
    assert host.zfs_datasets == {
        "tank/home/child@keep": {"type": "snapshot"},
        "tank/homework@old": {"type": "snapshot"},
    }


async def test_unknown_descriptor_remains_a_hard_error():
    class UnknownCommand(Command):
        def shell(self) -> str:
            return "unknown"

    with pytest.raises(TypeError, match="unknown command descriptor"):
        await send_command(SimulatedHost(name="h"), UnknownCommand())


@pytest.mark.parametrize(
    ("operation", "kwargs", "name_property"),
    [
        (zfs.dataset, {"dataset_name": "tank/op-demo"}, "tank/op-demo"),
        (zfs.filesystem, {"fs_name": "tank/op-demo"}, "tank/op-demo"),
        (zfs.volume, {"volume_name": "tank/op-demo", "size": "1G"},
         "tank/op-demo"),
        (zfs.snapshot, {"snapshot_name": "tank/op-demo@old"}, "tank/op-demo@old"),
    ],
)
async def test_two_pass_runs_converge_for_every_operation(
    operation, kwargs, name_property
):
    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(operation, name="Manage ZFS object", sudo=True, **kwargs)

    inventory = [{"host": "h", "family": "RedHat", "connection": {}}]
    plans, report, hosts = await run(inventory, deploy, host_factory=lambda entry: (
        SimulatedHost.from_inventory(entry)
    ))
    assert plans["h"][0].changed
    assert report is not None
    log = format_log(report, show_commands=True)
    assert "$ sudo zfs " in log
    assert format_plan(plans).count("Manage ZFS object") == 1
    _runtimes, plans2 = await run_prepare(hosts, deploy)
    assert not plans2["h"][0].changed
    assert name_property in hosts[0].zfs_datasets


async def test_dry_run_does_not_mutate_simulated_state():
    def deploy(host: Host) -> Generator[OperationRequest]:
        yield op(zfs.dataset, name="Dry dataset", dataset_name="tank/dry", sudo=True)

    plans, report, hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        deploy,
        host_factory=lambda entry: SimulatedHost.from_inventory(entry),
        dry=True,
    )
    assert plans["h"][0].changed
    assert report is None
    assert hosts[0].zfs_datasets == {}


def branching_on_live_state(host: Host) -> Generator[OperationRequest]:
    yield op(zfs.dataset, name="First", dataset_name="tank/first", sudo=True)
    if "tank/first" in host.zfs_datasets:
        yield op(zfs.dataset, name="Second", dataset_name="tank/second", sudo=True)


async def test_branching_on_live_state_raises_determinism_error():
    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], branching_on_live_state)
    assert [plan.request.name for plan in plans["h"]] == ["First"]
    with pytest.raises(DeterminismError):
        await run_apply(runtimes, plans=plans)


def test_operation_and_descriptor_export_surface():
    for name in ("dataset", "snapshot", "volume", "filesystem"):
        assert getattr(zfs, name) is getattr(zfs.zfs, name)
        assert name in zfs.__all__
        assert name in zfs.zfs.__all__
        assert name not in reemote.__all__
    for name in ("ZfsDatasetCommand", "ZfsSnapshotCommand"):
        assert getattr(reemote, name) is getattr(zfs, name)
        assert getattr(zfs, name) is getattr(zfs.zfs, name)
        assert name in reemote.__all__
        assert name in zfs.__all__
        assert name in zfs.zfs.__all__


def test_properties_tuple_is_hashable_through_op():
    request = op(
        zfs.dataset,
        name="Hashable properties",
        dataset_name="tank/home",
        properties=(("compression", "lz4"),),
        compression="zstd",
        sudo=True,
    )
    assert isinstance(hash(request), int)
    with pytest.raises(reemote.UnhashableArgumentError):
        op(
            zfs.dataset,
            name="Mutable properties",
            dataset_name="tank/home",
            properties={"compression": "lz4"},
        )
