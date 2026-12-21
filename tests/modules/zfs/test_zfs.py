# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the five read-only ZFS facts and four management operations."""

from collections.abc import Generator
from shlex import quote

import pytest

import reemote
from reemote.commands import Command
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
from reemote.modules import zfs
from reemote.modules.zfs.zfs import (
    ZfsDatasetCommand,
    ZfsDatasets,
    ZfsFilesystems,
    ZfsPools,
    ZfsSnapshotCommand,
    ZfsSnapshots,
    ZfsVolumes,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Return fixed stdout and record the shell instead of connecting."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.shells: list[str] = []

    async def run_shell(self, shell: str) -> str:
        self.shells.append(shell)
        return self._stdout


# pyinfra's tests/facts/zfs.Pools/pools.yaml output and fact, verbatim.
POOLS_OUTPUT = """\
tank\tcompression\tlz4\t-
tank\tashift\t12\tlocal
"""
POOLS_FACT = {"tank": {"compression": "lz4", "ashift": "12"}}

# pyinfra's tests/facts/zfs.Datasets/datasets.yaml output and fact, verbatim.
# The stray quote in the ``tank/home`` source column is preserved: the source
# is ignored, and the fixture proves that it does not corrupt the value.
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


async def test_pools_real_transport_matches_pyinfra_fixture():
    host = CannedShellHost(POOLS_OUTPUT)
    assert await ZfsPools.process(host) == POOLS_FACT
    assert host.shells == ["zpool get -H all"]


async def test_datasets_real_transport_matches_pyinfra_fixture():
    host = CannedShellHost(DATASETS_OUTPUT)
    assert await ZfsDatasets.process(host) == DATASETS_FACT
    assert host.shells == ["zfs get -H all"]


@pytest.mark.parametrize(
    ("fact", "expected"),
    [
        (ZfsFilesystems, FILESYSTEMS_FACT),
        (ZfsSnapshots, SNAPSHOTS_FACT),
        (ZfsVolumes, VOLUMES_FACT),
    ],
)
async def test_type_projections_match_pyinfra_fixtures(fact, expected):
    # The same dataset fixture backs pyinfra's Filesystems/Snapshots/Volumes
    # fixtures; each short fact filters it by its own ``type`` value.
    host = CannedShellHost(DATASETS_OUTPUT)
    assert await fact.process(host) == expected
    assert host.shells == ["zfs get -H all"]


def test_parser_ignores_source_sorts_and_keeps_raw_strings():
    parsed = ZfsDatasets.parse(
        [
            "z/child\ttype\tvolume\tlocal",
            "a\tashift\t12\tlocal",
            "a\ttype\tfilesystem\t-",
            "a\tashift\t13\tdefault",
        ]
    )
    assert list(parsed) == ["a", "z/child"]
    assert parsed["a"]["ashift"] == "13"
    assert parsed["a"]["type"] == "filesystem"


def test_parser_skips_blank_and_malformed_rows():
    """The parser is total where pyinfra's four-value unpack would raise."""
    assert ZfsDatasets.parse(
        [
            "",
            "   ",
            "no tabs",
            "a\tb\tc",
            "a\tb\tc\td\te",
            "\ttype\tfilesystem\t-",
            "a\t\tvalue\t-",
            "a\ttype\tfilesystem\t-",
        ]
    ) == {"a": {"type": "filesystem"}}


def test_parse_preserves_whitespace_inside_values():
    parsed = ZfsDatasets.parse(["a\tcomment\t  spaced value  \tlocal"])
    assert parsed == {"a": {"comment": "  spaced value  "}}


@pytest.mark.parametrize("fact", [ZfsPools, ZfsDatasets])
async def test_empty_real_output_is_an_empty_mapping(fact):
    host = CannedShellHost("")
    assert await fact.process(host) == {}


@pytest.mark.parametrize(
    "fact", [ZfsFilesystems, ZfsSnapshots, ZfsVolumes]
)
async def test_empty_projection_does_not_need_a_type_property(fact):
    host = CannedShellHost("a\tsize\t2.71T\t-\n")
    assert await fact.process(host) == {}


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


# --- Operations -----------------------------------------------------------------


async def materialize(operation, host: Host, **kwargs):
    """Run one operation against a fresh prepare-phase fact cache."""
    ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
    commands = [command async for command in operation(ctx, **kwargs)]
    return ctx, commands


# pyinfra's tests/operations/zfs.*/*.yaml cases, with the fact fixtures and
# expected command strings preserved verbatim. The operation kwargs use
# pyinfra's dict-valued properties and extra_props shorthand directly.
OPERATION_CASES = [
    (
        "dataset",
        {"dataset_name": "tank/home/james", "present": True,
         "compression": "lz4", "properties": {"com.sun:auto_snapshot": "true"}},
        {},
        ["zfs create -o com.sun:auto_snapshot=true -o compression=lz4 tank/home/james"],
    ),
    (
        "dataset",
        {"dataset_name": "tank/home/james", "present": True,
         "mountpoint": "/home/james", "properties": {"com.sun:auto_snapshot": "true"}},
        {},
        ["zfs create -o com.sun:auto_snapshot=true -o mountpoint=/home/james tank/home/james"],
    ),
    (
        "dataset",
        {"dataset_name": "tank/myzvol", "present": True,
         "recursive": True, "compression": "lz4"},
        {},
        ["zfs create -o compression=lz4 -p tank/myzvol"],
    ),
    (
        "dataset",
        {"dataset_name": "tank/myzvol", "present": True,
         "sparse": True, "compression": "lz4", "volume_size": "5G"},
        {},
        ["zfs create -o compression=lz4 -s -V 5G tank/myzvol"],
    ),
    (
        "dataset",
        {"dataset_name": "tank/myzvol", "present": True,
         "compression": "lz4", "volume_size": "5G"},
        {},
        ["zfs create -o compression=lz4 -V 5G tank/myzvol"],
    ),
    (
        "dataset",
        {"dataset_name": "tank/x; reboot", "present": True, "compression": "lz4"},
        {},
        ["zfs create -o compression=lz4 'tank/x; reboot'"],
    ),
    (
        "dataset",
        {"dataset_name": "tank/home/james", "present": False},
        {"tank/home/james": {"mountpoint": "/home/james"}},
        ["zfs destroy tank/home/james"],
    ),
    (
        "dataset",
        {"dataset_name": "tank/home", "present": False, "recursive": True},
        {"tank/home": {"mountpoint": "/home"},
         "tank/home/james": {"mountpoint": "/home/james"}},
        ["zfs destroy -r tank/home"],
    ),
    (
        "dataset",
        {"dataset_name": "tank/home/james", "present": True,
         "mountpoint": "/home/james", "compression": "lz4",
         "properties": {"com.sun:auto_snapshot": "true"}},
        {"tank/home/james": {"compression": "zstd", "mountpoint": "/home/james",
                              "com.sun:auto_snapshot": "false"}},
        ["zfs set com.sun:auto_snapshot=true compression=lz4 tank/home/james"],
    ),
    (
        "dataset",
        {"dataset_name": "tank/home/james", "present": True,
         "quota": "1T", "properties": {"compression": "lz4"}},
        {"tank/home/james": {"compression": "zstd"}},
        ["zfs set compression=lz4 quota=1T tank/home/james"],
    ),
    (
        "dataset",
        {"dataset_name": "tank/home/james", "present": True,
         "compression": "lz4"},
        {"tank/home/james": {"compression": "lz4"}},
        [],
    ),
    (
        "dataset",
        {"dataset_name": "tank/home/james", "present": False},
        {},
        [],
    ),
    (
        "filesystem",
        {"fs_name": "tank/home/james", "present": True,
         "mountpoint": "/home/james", "properties": {"com.sun:auto_snapshot": "true"}},
        {},
        ["zfs create -o com.sun:auto_snapshot=true -o mountpoint=/home/james tank/home/james"],
    ),
    (
        "filesystem",
        {"fs_name": "tank/home/james", "present": False},
        {"tank/home/james": {"mountpoint": "/home/james"}},
        ["zfs destroy tank/home/james"],
    ),
    (
        "snapshot",
        {"snapshot_name": "tank/home/james@2024-02-29", "present": True,
         "properties": {"com.example:created_timestamp": "1583020799"}},
        {},
        ["zfs snap -o com.example:created_timestamp=1583020799 tank/home/james@2024-02-29"],
    ),
    (
        "volume",
        {"volume_name": "tank/myzvol", "size": "5G", "present": True,
         "compression": "lz4"},
        {},
        ["zfs create -o compression=lz4 -V 5G tank/myzvol"],
    ),
]


@pytest.mark.parametrize(
    ("operation_name", "kwargs", "datasets", "expected"), OPERATION_CASES
)
async def test_operation_fixtures_match_pyinfra(
    operation_name, kwargs, datasets, expected
):
    operation = getattr(zfs, operation_name)
    host = SimulatedHost(name="h", zfs_datasets=datasets)
    ctx, commands = await materialize(operation, host, **kwargs)
    assert [command.shell() for command in commands] == expected
    assert ctx.changed is bool(expected)
    assert ctx.reason
    assert host.ran_shells == []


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


def test_descriptor_quoting_and_elevated_rendering():
    command = ZfsDatasetCommand(
        "create",
        "tank/x; reboot",
        properties=(("comment", "two words; $(reboot)"),),
        recursive=True,
        sparse=True,
        volume_size="5G",
    )
    assert command.shell() == (
        "zfs create -o 'comment=two words; $(reboot)' -p -s -V 5G 'tank/x; reboot'"
    )
    assert command_shell(command, sudo=True) == "sudo " + command.shell()
    assert command_shell(command, su=True) == "su -c " + quote(command.shell())
    assert ZfsSnapshotCommand(
        "tank/home@old", properties=(("comment", "two words"),), recursive=True
    ).shell() == "zfs snap -o 'comment=two words' -r tank/home@old"


def test_clone_and_dependent_destroy_descriptor_rendering():
    clone = ZfsDatasetCommand(
        "clone",
        "tank/clone; reboot",
        properties=(("compression", "lz4"),),
        recursive=True,
        origin="tank/home@old; reboot",
    )
    assert clone.shell() == (
        "zfs clone -o compression=lz4 -p 'tank/home@old; reboot' 'tank/clone; reboot'"
    )
    assert command_shell(clone, sudo=True) == "sudo " + clone.shell()
    assert command_shell(clone, su=True) == "su -c " + quote(clone.shell())
    assert ZfsDatasetCommand(
        "destroy", "tank/home", recursive=True, destroy_dependents=True
    ).shell() == "zfs destroy -R tank/home"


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
async def test_clone_rejects_volume_creation_options(clone_kwargs):
    with pytest.raises(
        ValueError, match="cannot specify sparse or volume_size when cloning"
    ):
        await materialize(
            zfs.dataset,
            SimulatedHost(name="h"),
            dataset_name="tank/clone",
            origin="tank/home@old",
            **clone_kwargs,
        )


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


@pytest.mark.parametrize(
    "clone_kwargs",
    [
        {"sparse": True},
        {"volume_size": "1G"},
    ],
)
async def test_existing_dataset_ignores_clone_creation_options(clone_kwargs):
    host = SimulatedHost(name="h", zfs_datasets={
        "tank/clone": {"type": "filesystem", "origin": "tank/home@old"}
    })
    ctx, commands = await materialize(
        zfs.dataset,
        host,
        dataset_name="tank/clone",
        origin="tank/home@old",
        **clone_kwargs,
    )
    assert commands == []
    assert not ctx.changed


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


@pytest.mark.parametrize(
    ("operation", "name_kwargs"),
    [
        (zfs.dataset, {"dataset_name": "tank/home@old"}),
        (zfs.filesystem, {"fs_name": "tank/home@old"}),
    ],
)
async def test_origin_is_rejected_for_snapshot_names(operation, name_kwargs):
    with pytest.raises(ValueError, match="cannot specify origin"):
        await materialize(
            operation,
            SimulatedHost(name="h"),
            origin="tank/home@older",
            **name_kwargs,
        )


async def test_create_only_property_mismatch_fails_by_default():
    host = SimulatedHost(name="h", zfs_datasets={
        "tank/home": {"type": "filesystem", "encryption": "off"}
    })
    with pytest.raises(ValueError, match="Property encryption can only be set"):
        await materialize(
            zfs.dataset, host, dataset_name="tank/home", encryption="on"
        )


async def test_create_only_property_warn_still_updates_writable_properties():
    host = SimulatedHost(name="h", zfs_datasets={
        "tank/home": {
            "type": "filesystem",
            "encryption": "off",
            "compression": "zstd",
        }
    })
    with pytest.warns(UserWarning, match="Property encryption can only be set"):
        ctx, commands = await materialize(
            zfs.dataset,
            host,
            dataset_name="tank/home",
            encryption="on",
            compression="lz4",
            create_only_mismatch="warn",
        )
    assert commands == [
        ZfsDatasetCommand(
            "set", "tank/home", properties=(("compression", "lz4"),)
        )
    ]
    assert ctx.changed
    assert "create-only properties left unchanged: encryption" in ctx.reason


async def test_create_only_property_ignore_is_an_unchanged_noop():
    host = SimulatedHost(name="h", zfs_datasets={
        "tank/home": {"type": "filesystem", "encryption": "off"}
    })
    ctx, commands = await materialize(
        zfs.dataset,
        host,
        dataset_name="tank/home",
        encryption="on",
        create_only_mismatch="ignore",
    )
    assert commands == []
    assert not ctx.changed
    assert ctx.reason == "tank/home is already present"


async def test_create_only_size_properties_compare_as_bytes():
    host = SimulatedHost(name="h", zfs_datasets={
        "tank/home": {"type": "filesystem", "volblocksize": "16K"}
    })
    ctx, commands = await materialize(
        zfs.dataset, host, dataset_name="tank/home", volblocksize="16384"
    )
    assert commands == []
    assert not ctx.changed


@pytest.mark.parametrize(
    ("current", "requested", "changed"),
    [
        ("1G", "1024M", False),
        ("1536M", "1.5G", False),
        ("1073741824", "1G", False),
        ("1G", "2G", True),
    ],
)
async def test_size_properties_compare_as_bytes(current, requested, changed):
    host = SimulatedHost(name="h", zfs_datasets={
        "tank/home": {"type": "filesystem", "quota": current}
    })
    ctx, commands = await materialize(
        zfs.dataset, host, dataset_name="tank/home", quota=requested
    )
    assert ctx.changed is changed
    assert commands == (
        [ZfsDatasetCommand("set", "tank/home", properties=(("quota", requested),))]
        if changed
        else []
    )


async def test_boolean_properties_use_zfs_on_off_spelling():
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        zfs.dataset,
        host,
        dataset_name="tank/home",
        properties=(("canmount", True), ("readonly", False)),
    )
    assert commands[0].properties == (("canmount", "on"), ("readonly", "off"))
    await send_command(host, commands[0])
    ctx, commands = await materialize(
        zfs.dataset, host, dataset_name="tank/home", canmount=True, readonly=False
    )
    assert commands == []
    assert not ctx.changed


@pytest.mark.parametrize(
    ("operation", "name_kwargs", "size_kwargs"),
    [
        (zfs.dataset, {"dataset_name": "tank/home"}, {}),
        (zfs.snapshot, {"snapshot_name": "tank/home@old"}, {}),
        (zfs.volume, {"volume_name": "tank/vm"}, {"size": "1G"}),
        (zfs.filesystem, {"fs_name": "tank/home"}, {}),
    ],
)
async def test_invalid_create_only_mismatch_mode_is_rejected(
    operation, name_kwargs, size_kwargs
):
    with pytest.raises(ValueError, match="create_only_mismatch must be one of"):
        await materialize(
            operation,
            SimulatedHost(name="h"),
            create_only_mismatch="sometimes",
            **name_kwargs,
            **size_kwargs,
        )


@pytest.mark.parametrize(
    ("operation", "name_kwargs", "size_kwargs", "dataset_name"),
    [
        (zfs.dataset, {"dataset_name": "tank/home"}, {}, "tank/home"),
        (zfs.snapshot, {"snapshot_name": "tank/home@old"}, {}, "tank/home@old"),
        (zfs.volume, {"volume_name": "tank/vm"}, {"size": "1G"}, "tank/vm"),
        (zfs.filesystem, {"fs_name": "tank/home"}, {}, "tank/home"),
    ],
)
async def test_dependent_destruction_is_exposed_by_every_operation(
    operation, name_kwargs, size_kwargs, dataset_name
):
    host = SimulatedHost(name="h", zfs_datasets={
        dataset_name: {
            "type": "snapshot" if "@" in dataset_name else "filesystem"
        }
    })
    ctx, commands = await materialize(
        operation,
        host,
        present=False,
        destroy_dependents=True,
        **name_kwargs,
        **size_kwargs,
    )
    assert commands == [
        ZfsDatasetCommand(
            "destroy", dataset_name, destroy_dependents=True
        )
    ]
    assert ctx.changed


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


@pytest.mark.parametrize(
    ("operation", "name_kwargs", "size_kwargs", "expected"),
    [
        (
            zfs.dataset,
            {"dataset_name": "tank/vm"},
            {"volume_size": None},
            "zfs create tank/vm",
        ),
        (
            zfs.dataset,
            {"dataset_name": "tank/vm"},
            {"volume_size": ""},
            "zfs create tank/vm",
        ),
        (
            zfs.dataset,
            {"dataset_name": "tank/vm"},
            {"volume_size": 0},
            "zfs create tank/vm",
        ),
        (
            zfs.dataset,
            {"dataset_name": "tank/vm"},
            {"volume_size": "0"},
            "zfs create -V 0 tank/vm",
        ),
        (
            zfs.dataset,
            {"dataset_name": "tank/vm"},
            {"volume_size": 10},
            "zfs create -V 10 tank/vm",
        ),
        (
            zfs.volume,
            {"volume_name": "tank/vm"},
            {"size": ""},
            "zfs create tank/vm",
        ),
        (
            zfs.volume,
            {"volume_name": "tank/vm"},
            {"size": 0},
            "zfs create tank/vm",
        ),
        (
            zfs.volume,
            {"volume_name": "tank/vm"},
            {"size": "1G"},
            "zfs create -V 1G tank/vm",
        ),
    ],
)
async def test_volume_size_truthiness_matches_pyinfra(
    operation, name_kwargs, size_kwargs, expected
):
    host = SimulatedHost(name="h")
    _ctx, commands = await materialize(
        operation, host, **name_kwargs, **size_kwargs
    )
    assert [command.shell() for command in commands] == [expected]


async def test_numeric_volume_size_and_existing_size_change_are_ignored():
    host = SimulatedHost(name="h", zfs_datasets={
        "tank/vm": {"type": "volume", "volsize": "5G"}
    })
    ctx, commands = await materialize(
        zfs.volume, host, volume_name="tank/vm", size=10
    )
    assert commands == []
    assert not ctx.changed
    assert ctx.reason == "tank/vm is already present"


async def test_snapshot_existing_uses_set_and_absent_destroy_is_noop():
    host = SimulatedHost(name="h", zfs_datasets={
        "tank/home@old": {"type": "snapshot", "compression": "lz4"}
    })
    ctx, commands = await materialize(
        zfs.snapshot, host, snapshot_name="tank/home@old", compression="zstd"
    )
    assert [command.shell() for command in commands] == [
        "zfs set compression=zstd tank/home@old"
    ]
    assert ctx.changed
    ctx, commands = await materialize(
        zfs.snapshot, host, snapshot_name="tank/home@new", present=False
    )
    assert commands == []
    assert not ctx.changed
    assert ctx.reason == "tank/home@new is already absent"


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
