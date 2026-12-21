# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline parser, operation, descriptor and simulated-transport tests for Proxmox ``qm``."""

import json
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
from reemote.core import UnhashableArgumentError
from reemote.drivers import command_shell, gather_fact, send_command
from reemote.modules import qm
from reemote.modules.qm.qm import (
    QemuCommand,
    QemuLocalNode,
    QemuNextVmId,
    QemuVm,
    QemuVmConfig,
    QemuVmLock,
    QemuVms,
    QemuVmSnapshots,
    QemuVmStatus,
    _drive_size,
    _drive_size_set,
    _format_size,
    _option_pairs,
    _parse_size,
    _validate_vmid,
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


def cluster_resource(
    vmid: int,
    name: str,
    status: str,
    *,
    node: str = "node",
    maxmem: int = 2 * 1024**3,
    maxdisk: int = 32 * 1024**3,
    kind: str = "qemu",
) -> dict:
    """One ``/cluster/resources`` entry, in the shape ``pvesh`` prints it.

    Sizes are bytes, as the API reports them: ``maxmem`` is the allocated
    memory and ``maxdisk`` the boot disk, both of which a stopped guest keeps
    (unlike ``qm list``'s MEMORY column, which reads 0 until the guest runs).
    """
    return {
        "id": f"{kind}/{vmid}",
        "vmid": vmid,
        "type": kind,
        "node": node,
        "name": name,
        "status": status,
        "template": 0,
        "maxcpu": 2,
        "maxmem": maxmem,
        "maxdisk": maxdisk,
        "mem": 0,
        "memhost": 0,
        "uptime": 0,
    }


CLUSTER_RESOURCES = json.dumps(
    [
        cluster_resource(100, "web-01", "running"),
        cluster_resource(101, "", "stopped", maxdisk=8 * 1024**3),
        cluster_resource(9000, "base-24", "stopped", maxdisk=1536 * 1024**2),
        # ``--type vm`` lists containers too, and ``qm`` cannot manage them.
        cluster_resource(200, "ct-01", "running", kind="lxc"),
    ]
)

CLUSTER_STATUS = json.dumps(
    [
        {"id": "node/node", "type": "node", "name": "node", "local": 1, "online": 1},
        {"id": "node/peer", "type": "node", "name": "peer", "local": 0, "online": 1},
    ]
)


def snapshot_line(prefix: str, name: str, timestring: str, description: str) -> str:
    """One ``print_snapshot_tree`` row, including its aligned description."""
    return f"{prefix} {name:<{30 - len(prefix)}} {timestring:<23} {description}"


SNAPSHOT_TREE = "\n".join(
    [
        snapshot_line("`->", "base", "2024-01-01 10:00:00", "fresh install"),
        snapshot_line(" `->", "before-upgrade", "2024-02-02 09:30:00", "no-description"),
        snapshot_line("   `->", "current", "", "You are here!"),
    ]
)

# ``qm config`` prints sorted keys, drops ``digest`` itself and percent-encodes
# ``description``; every other value is the stored property string verbatim.
CONFIG_TEXT = (
    "agent: 1\n"
    "boot: order=scsi0\n"
    "cores: 2\n"
    "description: web%20node\n"
    "memory: 2048\n"
    "name: web-01\n"
    "net0: virtio=BC:24:11:22:A8:4A,bridge=vmbr0\n"
    "parent: base\n"
    "scsi0: local-lvm:vm-100-disk-0,size=32G\n"
    "snaptime: 1700000000\n"
    "tags: web;prod\n"
    "vmid: 100"
)


def row(
    name: str, status: str, mem_mib: float, bootdisk_gib: float, node: str = "node"
) -> QemuVm:
    """One cluster inventory record, as the fact returns it."""
    return {
        "node": node,
        "name": name,
        "status": status,
        "mem_mib": mem_mib,
        "bootdisk_gib": bootdisk_gib,
    }


def proxmox_node() -> SimulatedHost:
    """A node holding stopped VM 100 (``web-01``) and template 9000 (``base-24``)."""
    host = SimulatedHost(name="node")
    host.elevated_qemu_vms.update(
        {
            100: row("web-01", "stopped", 2048.0, 32.0),
            9000: row("base-24", "stopped", 512.0, 8.0),
        }
    )
    host.elevated_qemu_vm_status.update({100: "stopped", 9000: "stopped"})
    host.elevated_qemu_vm_config.update(
        {
            100: {
                "agent": "1",
                "boot": "order=scsi0",
                "cores": "2",
                "memory": "2048",
                "name": "web-01",
                "net0": "virtio,bridge=vmbr0",
                "scsi0": "local-lvm:vm-100-disk-0,size=32G",
                "vmid": "100",
            },
            9000: {
                "cores": "1",
                "memory": "512",
                "name": "base-24",
                "net0": "virtio,bridge=vmbr0",
                "scsi0": "local-lvm:vm-9000-disk-0,size=8G",
                "template": "1",
                "vmid": "9000",
            },
        }
    )
    host.elevated_qemu_vm_snapshots.update({100: [], 9000: []})
    host.elevated_qemu_next_vm_id = 101
    return host


def power(host: SimulatedHost, vmid: int, status: str) -> None:
    """Move a seeded guest to ``status`` in both places ``qm`` reports it.

    Nothing else about the row moves: ``mem_mib`` is the allocated memory the
    cluster listing publishes, which a stopped guest keeps, and ``node`` is
    where the guest lives rather than what it is doing.
    """
    host.elevated_qemu_vm_status[vmid] = status
    host.elevated_qemu_vms[vmid]["status"] = status


def remote_vm(host: SimulatedHost, vmid: int = 100) -> None:
    """Move a seeded guest to another node, taking its local reads with it.

    A node holds no configuration file, QMP status, snapshot list or lock for
    a guest another node runs -- every per-node ``qm`` read answers nothing --
    so the simulation drops all four. Only the cluster inventory still names
    the guest, which is what lets the refusal name the node it lives on.
    """
    host.elevated_qemu_vms[vmid]["node"] = "peer"
    host.elevated_qemu_vm_status.pop(vmid, None)
    host.elevated_qemu_vm_config.pop(vmid, None)
    host.elevated_qemu_vm_snapshots.pop(vmid, None)
    host.elevated_qemu_vm_lock.pop(vmid, None)


async def materialize(host: Host, request: OperationRequest, *, planning: bool = False):
    """Plan ``request`` against ``host`` without sending anything.

    ``planning`` builds the context a ``dry=True`` step threads (issue #73),
    which is the only mode in which the operations tolerate an input that an
    earlier request of the same deploy is meant to produce.
    """
    ctx = OpContext(
        host=host,
        facts=FactCache(host, phase="wave" if planning else "test"),
        sudo=request.sudo.elevates(),
        su=request.su.elevates(),
        doas=request.doas.elevates(),
        planning=planning,
    )
    commands = [command async for command in request.func(ctx, **request.kwargs)]
    return ctx, commands


# --- Facts -------------------------------------------------------------------


def test_cluster_inventory_parser_reads_qemu_rows_and_names_defaults():
    assert QemuVms.parse(CLUSTER_RESOURCES.splitlines()) == {
        100: row("web-01", "running", 2048.0, 32.0),
        # An unnamed guest carries Proxmox's own ``VM <vmid>`` default.
        101: row("VM 101", "stopped", 2048.0, 8.0),
        9000: row("base-24", "stopped", 2048.0, 1.5),
    }
    # ``pvesh`` prints ``[]`` for a cluster holding no guest; a blank answer is
    # a failed call, and reading one as an empty cluster would let a broken
    # read look like "no such guest" to every operation.
    assert QemuVms.parse(["[]"]) == {}
    for blank in ([], ["", "   "]):
        with pytest.raises(ValueError, match="no cluster inventory"):
            QemuVms.parse(blank)
    with pytest.raises(ValueError, match="expected a JSON array"):
        QemuVms.parse(['{"vmid": 100}'])


def test_cluster_inventory_parser_skips_rows_that_are_not_keyable_guests():
    # A row with no integer VMID cannot key the dict at all.
    assert QemuVms.parse(
        [
            (
                '[{"type": "qemu", "vmid": true}, {"type": "qemu"}, '
                '{"type": "qemu", "vmid": "100"}, {}]'
            )
        ]
    ) == {}
    # A missing node, name, status or size still yields a usable record: the
    # name falls back to Proxmox's own default and the status to the word the
    # module's down-state set already recognises.
    assert QemuVms.parse(['[{"type": "qemu", "vmid": 100}]']) == {
        100: row("VM 100", "unknown", 0.0, 0.0, node="")
    }


async def test_cluster_inventory_uses_plain_shell_until_a_flag_asks_for_elevation():
    host = CannedShellHost({QemuVms.COMMAND: CLUSTER_RESOURCES + "\n"})
    assert (await QemuVms.process(host))[100]["status"] == "running"
    assert host.shells == ["pvesh get /cluster/resources --type vm --output-format json"]
    assert not host.privileged_shells
    host = CannedShellHost({QemuVms.COMMAND: CLUSTER_RESOURCES + "\n"})
    await QemuVms.process(host, su=True)
    assert host.privileged_shells == [(QemuVms.COMMAND, False, True, False)]


def test_local_node_is_the_entry_the_cluster_marks_local():
    assert QemuLocalNode.parse(CLUSTER_STATUS.splitlines()) == "node"
    # A standalone node answers with its own single, local entry -- the same
    # rule over a cluster of one.
    assert QemuLocalNode.parse(['[{"type": "node", "name": "solo", "local": 1}]']) == (
        "solo"
    )
    # ``local`` decides, not position, and a storage of the same name is not
    # the node that answered.
    assert (
        QemuLocalNode.parse(
            [
                (
                    '[{"type": "storage", "name": "node", "local": 1}, '
                    '{"type": "node", "name": "peer", "local": 0}, '
                    '{"type": "node", "name": "solo", "local": 1}]'
                )
            ]
        )
        == "solo"
    )
    with pytest.raises(ValueError, match="no cluster status"):
        QemuLocalNode.parse([])
    with pytest.raises(ValueError, match="no local cluster node"):
        QemuLocalNode.parse(["[]"])
    with pytest.raises(ValueError, match="no local cluster node"):
        QemuLocalNode.parse(['[{"type": "node", "name": "peer", "local": 0}]'])


async def test_local_node_reads_the_seam_or_the_cluster_status():
    host = proxmox_node()
    assert await QemuLocalNode.process(host, sudo=True) == "node"
    # The unprivileged seam is filled the same way, so a bare test host is a
    # one-node cluster rather than a host with no seat in the cluster.
    assert await QemuLocalNode.process(host) == "node"
    canned = CannedShellHost({QemuLocalNode.COMMAND: CLUSTER_STATUS + "\n"})
    assert await QemuLocalNode.process(canned, sudo=True) == "node"
    assert canned.privileged_shells == [(QemuLocalNode.COMMAND, True, False, False)]


async def test_qm_status_reads_only_the_plain_status_line():
    assert QemuVmStatus.parse("status: running\n") == "running"
    # ``--verbose`` renders a recursive hash (``status       : running``); the
    # fact never issues that form, and guessing at it would be worse than None.
    assert QemuVmStatus.parse("status       : running\n") is None
    assert QemuVmStatus.parse("") is None
    assert QemuVmStatus.command(100) == "qm status 100"
    host = CannedShellHost({"qm status 100": "status: paused\n"})
    assert await QemuVmStatus.process(host, "100", doas=True) == "paused"
    assert host.privileged_shells == [("qm status 100", False, False, True)]


async def test_qm_config_keeps_property_strings_and_reports_absence_as_none():
    assert QemuVmConfig.parse(CONFIG_TEXT) == {
        "agent": "1",
        "boot": "order=scsi0",
        "cores": "2",
        "description": "web%20node",
        "memory": "2048",
        "name": "web-01",
        "net0": "virtio=BC:24:11:22:A8:4A,bridge=vmbr0",
        "parent": "base",
        "scsi0": "local-lvm:vm-100-disk-0,size=32G",
        "snaptime": "1700000000",
        "tags": "web;prod",
        "vmid": "100",
    }
    assert QemuVmConfig.parse("") is None
    assert QemuVmConfig.parse("VM 100 does not exist\n") == {}
    host = CannedShellHost({"qm config 100": CONFIG_TEXT + "\n"})
    config = await QemuVmConfig.process(host, 100, sudo=True)
    assert config["scsi0"].endswith("size=32G")
    assert host.privileged_shells == [("qm config 100", True, False, False)]


async def test_qm_lock_projects_the_lock_key_and_nothing_else():
    assert QemuVmLock.parse("lock: backup\nname: web-01\n") == "backup"
    # An unlocked guest simply has no such key, and a failed read parses to None
    # too -- the callers tell the two apart with ``QemuVms``.
    assert QemuVmLock.parse("name: web-01\n") is None
    assert QemuVmLock.parse("") is None
    assert QemuVmLock.command(100) == "qm config 100"
    host = CannedShellHost({"qm config 100": "lock: snapshot\nname: web-01\n"})
    assert await QemuVmLock.process(host, "100", doas=True) == "snapshot"
    assert host.privileged_shells == [("qm config 100", False, False, True)]


def test_snapshot_parser_skips_the_current_leaf_and_keeps_tree_order():
    assert QemuVmSnapshots.parse(SNAPSHOT_TREE) == ["base", "before-upgrade"]
    # A guest that was never snapshotted has only the pseudo ``current`` entry.
    assert QemuVmSnapshots.parse(snapshot_line("`->", "current", "", "You are here!")) == []
    assert QemuVmSnapshots.parse("") is None
    assert QemuVmSnapshots.command(100) == "qm listsnapshot 100"


async def test_next_vmid_accepts_the_plain_and_json_scalar():
    assert QemuNextVmId.parse("1012\n") == 1012
    assert QemuNextVmId.parse('"1012"\n') == 1012
    with pytest.raises(ValueError, match="no next VMID"):
        QemuNextVmId.parse("\n")
    host = CannedShellHost({QemuNextVmId.COMMAND: "1012\n"})
    assert await QemuNextVmId.process(host) == 1012
    assert host.shells == ["pvesh get /cluster/nextid"]


async def test_all_simulated_seams_are_copied_and_elevation_selects_identity():
    host = proxmox_node()
    host.qemu_vms[101] = row("local-only", "stopped", 2048.0, 8.0)
    host.qemu_vm_snapshots[101] = ["one"]
    host.qemu_vm_lock[101] = "backup"
    vms = await QemuVms.process(host, sudo=True)
    vms[100]["name"] = "mutated"
    assert host.elevated_qemu_vms[100]["name"] == "web-01"
    assert (await QemuVms.process(host))[101]["name"] == "local-only"
    assert await QemuLocalNode.process(host, sudo=True) == "node"
    assert await QemuLocalNode.process(host) == "node"
    assert await QemuVmStatus.process(host, 100, sudo=True) == "stopped"
    assert await QemuVmStatus.process(host, 4242) is None
    assert (await QemuVmConfig.process(host, 100, sudo=True))["memory"] == "2048"
    assert await QemuVmConfig.process(host, 4242) is None
    assert await QemuVmLock.process(host, 100, sudo=True) is None
    assert await QemuVmLock.process(host, 101) == "backup"
    assert await QemuVmSnapshots.process(host, 100, sudo=True) == []
    assert await QemuVmSnapshots.process(host, 101) == ["one"]
    assert await QemuNextVmId.process(host, sudo=True) == 101
    # The unprivileged seam keeps the datacenter lower bound it is seeded with.
    assert await QemuNextVmId.process(host) == 100
    assert await gather_fact([host], QemuVms) == {"node": {101: host.qemu_vms[101]}}
    assert await gather_fact([host], QemuLocalNode) == {"node": "node"}


# --- Size and option helpers --------------------------------------------------


def test_size_helpers_round_trip_proxmox_notation():
    assert _parse_size("8G") == 8 * 1024**3
    assert _parse_size("+512M") == 512 * 1024**2
    assert _parse_size("1024") == 1024
    assert _parse_size("1.5G") == 1536 * 1024**2
    for bad in ("8X", "", "-1G", "G"):
        with pytest.raises(ValueError, match="invalid disk size"):
            _parse_size(bad)
    assert _format_size(48 * 1024**3) == "48G"
    assert _format_size(4096) == "4K"
    # A size that is not a round multiple of a unit is printed as bytes.
    assert _format_size(1536) == "1536"
    assert _drive_size("local-lvm:vm-100-disk-0,size=32G") == 32 * 1024**3
    assert _drive_size("local:iso/ubuntu.iso,media=cdrom") is None
    assert _drive_size("local-lvm:vm-100-disk-0,size=bogus") is None
    assert _drive_size_set("local-lvm:vm-100-disk-0,size=32G", 64 * 1024**3) == (
        "local-lvm:vm-100-disk-0,size=64G"
    )
    assert _drive_size_set("local:iso/ubuntu.iso,media=cdrom", 4096) == (
        "local:iso/ubuntu.iso,media=cdrom,size=4K"
    )


def test_option_and_identifier_validators():
    assert _option_pairs(("name=web-01", "net0=virtio,bridge=vmbr0")) == (
        ("name", "web-01"),
        ("net0", "virtio,bridge=vmbr0"),
    )
    for bad in ("novalue", "=x", "bad key=x", "k="):
        with pytest.raises(ValueError, match="invalid qm option"):
            _option_pairs((bad,))
    assert _validate_vmid("100") == 100
    for bad in (99, 10**9, "abc", "0100"):
        with pytest.raises(ValueError, match="invalid Proxmox VMID"):
            _validate_vmid(bad)
    for bad in (True, 100.0, None, [100]):
        with pytest.raises(TypeError, match="VMID must be an int or str"):
            _validate_vmid(bad)


# --- Descriptors --------------------------------------------------------------


def test_lifecycle_descriptor_rendering():
    assert QemuCommand("start", 100).shell() == "qm start 100"
    assert QemuCommand("stop", 100).shell() == "qm stop 100"
    assert QemuCommand("shutdown", 100).shell() == "qm shutdown 100"
    assert QemuCommand("reboot", 100).shell() == "qm reboot 100"
    assert QemuCommand("resume", 100).shell() == "qm resume 100"
    assert QemuCommand("destroy", 100, options=(("purge", "1"),)).shell() == (
        "qm destroy 100 --purge 1"
    )
    assert command_shell(QemuCommand("start", 100), sudo=True) == "sudo qm start 100"
    assert command_shell(QemuCommand("stop", 100), doas=True) == "doas -n qm stop 100"
    assert command_shell(
        QemuCommand("start", 100), sudo=True, env={"LC_ALL": "C"}
    ) == "sudo env LC_ALL=C qm start 100"


def test_option_carrying_descriptor_rendering():
    assert QemuCommand(
        "create", 100, options=(("name", "web-01"), ("memory", "2048"))
    ).shell() == "qm create 100 --name web-01 --memory 2048"
    assert QemuCommand(
        "clone",
        9000,
        new_id=101,
        options=(("full", "1"), ("name", "web-02"), ("storage", "local")),
    ).shell() == "qm clone 9000 101 --full 1 --name web-02 --storage local"
    assert QemuCommand(
        "set", 100, options=(("onboot", "1"),), delete_keys=("tags", "agent")
    ).shell() == "qm set 100 --onboot 1 --delete tags,agent"
    assert QemuCommand(
        "snapshot",
        100,
        snapshot_name="base",
        options=(("description", "before upgrade"), ("vmstate", "1")),
    ).shell() == "qm snapshot 100 base --description 'before upgrade' --vmstate 1"
    assert QemuCommand("delsnapshot", 100, snapshot_name="base").shell() == (
        "qm delsnapshot 100 base"
    )
    assert QemuCommand(
        "rollback", 100, snapshot_name="base", options=(("start", "1"),)
    ).shell() == "qm rollback 100 base --start 1"
    assert QemuCommand("disk_resize", 100, drive="scsi0", size="+16G").shell() == (
        "qm disk resize 100 scsi0 +16G"
    )
    unlink = QemuCommand("disk_unlink", 100, drive="scsi0", options=(("force", "1"),))
    assert unlink.shell() == "qm disk unlink 100 --idlist scsi0 --force 1"
    # The bare form still renders: the flag is the operation's policy, not
    # something the descriptor forces on every caller.
    assert QemuCommand("disk_unlink", 100, drive="scsi0").shell() == (
        "qm disk unlink 100 --idlist scsi0"
    )


def test_template_and_cloudinit_descriptor_rendering():
    assert QemuCommand("template", 100).shell() == "qm template 100"
    assert QemuCommand("cloudinit_update", 100).shell() == "qm cloudinit update 100"
    assert command_shell(QemuCommand("template", 100), sudo=True) == "sudo qm template 100"
    with pytest.raises(ValueError, match="invalid Proxmox VMID"):
        QemuCommand("cloudinit_update", 99).shell()


def test_suspend_wait_and_unlock_descriptor_rendering():
    # The two lifecycle verbs that carry options of their own, and the one
    # lock repair, which takes none.
    assert QemuCommand("suspend", 100).shell() == "qm suspend 100"
    assert QemuCommand("suspend", 100, options=(("todisk", "1"),)).shell() == (
        "qm suspend 100 --todisk 1"
    )
    assert QemuCommand(
        "suspend", 100, options=(("todisk", "1"), ("statestorage", "local-lvm"))
    ).shell() == "qm suspend 100 --todisk 1 --statestorage local-lvm"
    assert QemuCommand("wait", 100).shell() == "qm wait 100"
    assert QemuCommand("wait", 100, options=(("timeout", "60"),)).shell() == (
        "qm wait 100 --timeout 60"
    )
    assert QemuCommand("unlock", 100).shell() == "qm unlock 100"
    assert command_shell(QemuCommand("unlock", 100), sudo=True) == "sudo qm unlock 100"


def test_descriptors_reject_what_qm_would_refuse():
    with pytest.raises(ValueError, match="requires a new_id"):
        QemuCommand("clone", 9000).shell()
    with pytest.raises(ValueError, match="requires a drive and a size"):
        QemuCommand("disk_resize", 100, drive="scsi0").shell()
    with pytest.raises(ValueError, match="invalid disk size"):
        QemuCommand("disk_resize", 100, drive="scsi0", size="lots").shell()
    with pytest.raises(ValueError, match="requires a drive"):
        QemuCommand("disk_unlink", 100).shell()
    with pytest.raises(ValueError, match="requires a snapshot_name"):
        QemuCommand("rollback", 100).shell()
    with pytest.raises(ValueError, match="invalid drive name"):
        QemuCommand("disk_unlink", 100, drive="disk0").shell()
    with pytest.raises(ValueError, match="reserved by qm"):
        QemuCommand("snapshot", 100, snapshot_name="current").shell()
    with pytest.raises(ValueError, match="invalid guest config key"):
        QemuCommand("set", 100, options=(("bad key", "x"),)).shell()
    with pytest.raises(ValueError, match="invalid guest config key"):
        QemuCommand("set", 100, delete_keys=("no pe",)).shell()
    with pytest.raises(ValueError, match="invalid Proxmox VMID"):
        QemuCommand("start", 99).shell()
    with pytest.raises(ValueError, match="unsupported qm action"):
        QemuCommand("reset", 100).shell()


# --- Operations: existence, cloning, power ------------------------------------


async def test_vm_creates_a_stopped_guest_with_the_requested_options():
    host = SimulatedHost(name="node")
    ctx, commands = await materialize(
        host,
        op(
            qm.vm,
            vmid=100,
            options=("name=web-01", "memory=2048", "net0=virtio,bridge=vmbr0"),
            sudo=True,
        ),
    )
    assert ctx.changed
    assert [command.shell() for command in commands] == [
        "qm create 100 --name web-01 --memory 2048 --net0 virtio,bridge=vmbr0"
    ]
    assert "VM 100 will be created" in ctx.reason
    # Creation never starts the guest: ``qm.state`` owns power state.
    assert not any(command.action == "start" for command in commands)


async def test_vm_reconciles_only_drifted_keys_against_the_printed_config():
    host = proxmox_node()
    ctx, commands = await materialize(
        host,
        op(qm.vm, vmid=100, options=("memory=2048", "cores=2"), sudo=True),
    )
    assert not ctx.changed and commands == []
    assert ctx.reason == "VM 100 already exists"
    ctx, commands = await materialize(
        host, op(qm.vm, vmid=100, options=("memory=4096", "onboot=1"), sudo=True)
    )
    assert ctx.changed
    assert [command.shell() for command in commands] == [
        "qm set 100 --memory 4096 --onboot 1"
    ]
    # ``pool`` is a create-only argument: ``qm config`` never prints it, so it
    # can not drift, and ``qm set --pool`` is not a valid command at all.
    ctx, commands = await materialize(
        host, op(qm.vm, vmid=100, options=("memory=2048", "pool=reemote"), sudo=True)
    )
    assert not ctx.changed and commands == []
    ctx, commands = await materialize(
        host, op(qm.vm, vmid=101, options=("name=web-02", "pool=reemote"), sudo=True)
    )
    assert [command.shell() for command in commands] == [
        "qm create 101 --name web-02 --pool reemote"
    ]
    with pytest.raises(ValueError, match="no configuration on this node"):
        bare = SimulatedHost(name="node")
        bare.elevated_qemu_vms[100] = row("web-01", "stopped", 2048.0, 0.0)
        await materialize(bare, op(qm.vm, vmid=100, options=("onboot=1",), sudo=True))


async def test_vm_stops_a_running_guest_before_destroying_it():
    host = proxmox_node()
    power(host, 100, "running")
    ctx, commands = await materialize(host, op(qm.vm, vmid=100, present=False, sudo=True))
    assert ctx.changed
    assert [command.shell() for command in commands] == [
        "qm stop 100",
        "qm destroy 100 --purge 1",
    ]
    ctx, commands = await materialize(
        host, op(qm.vm, vmid=9000, present=False, purge=False, sudo=True)
    )
    assert [command.shell() for command in commands] == ["qm destroy 9000 --purge 0"]
    ctx, commands = await materialize(host, op(qm.vm, vmid=101, present=False, sudo=True))
    assert not ctx.changed and commands == []


async def test_clone_describes_one_full_clone_of_the_resolved_source():
    host = proxmox_node()
    ctx, commands = await materialize(
        host,
        op(
            qm.clone,
            vmid=101,
            template="base-24",
            vm_name="web-02",
            storage="local",
            options=("format=qcow2",),
            sudo=True,
        ),
    )
    assert ctx.changed
    assert [command.shell() for command in commands] == [
        "qm clone 9000 101 --full 1 --name web-02 --storage local --format qcow2"
    ]
    ctx, commands = await materialize(
        host, op(qm.clone, vmid=102, template=9000, full=False, sudo=True)
    )
    assert [command.shell() for command in commands] == ["qm clone 9000 102 --full 0"]
    # A claimed target VMID is no change, never a second clone.
    ctx, commands = await materialize(
        host, op(qm.clone, vmid=100, template=9000, sudo=True)
    )
    assert not ctx.changed and commands == []


async def test_clone_rejects_unknown_sources_and_duplicate_names():
    host = proxmox_node()
    with pytest.raises(ValueError, match="template VM 9001 does not exist"):
        await materialize(host, op(qm.clone, vmid=101, template=9001, sudo=True))
    with pytest.raises(ValueError, match="no VM in this cluster is named"):
        await materialize(host, op(qm.clone, vmid=101, template="ghost", sudo=True))
    with pytest.raises(ValueError, match="already belongs to VMID 100"):
        await materialize(
            host, op(qm.clone, vmid=101, template=9000, vm_name="web-01", sudo=True)
        )
    # Cloning a guest onto its own VMID is refused even though that VMID is
    # taken, and a name resolves to the same VMID as the number would; a
    # claimed target with a *different* source stays the no-op a repeat needs.
    with pytest.raises(ValueError, match="cannot be cloned onto itself"):
        await materialize(host, op(qm.clone, vmid=9000, template=9000, sudo=True))
    with pytest.raises(ValueError, match="cannot be cloned onto itself"):
        await materialize(host, op(qm.clone, vmid=9000, template="base-24", sudo=True))
    ctx, commands = await materialize(
        host, op(qm.clone, vmid=100, template="base-24", sudo=True)
    )
    assert not ctx.changed and commands == []
    host.elevated_qemu_vms[102] = row("base-24", "stopped", 512.0, 8.0)
    with pytest.raises(ValueError, match="is ambiguous"):
        await materialize(host, op(qm.clone, vmid=101, template="base-24", sudo=True))
    with pytest.raises(TypeError, match="template must be an int VMID or a str name"):
        await materialize(host, op(qm.clone, vmid=101, template=9.5, sudo=True))


async def test_state_starts_resumes_and_shuts_down_per_the_reported_status():
    host = proxmox_node()
    ctx, commands = await materialize(host, op(qm.state, vmid=100, sudo=True))
    assert ctx.changed and [c.shell() for c in commands] == ["qm start 100"]
    power(host, 100, "running")
    ctx, commands = await materialize(host, op(qm.state, vmid=100, sudo=True))
    assert not ctx.changed and commands == []
    ctx, commands = await materialize(
        host, op(qm.state, vmid=100, running=False, sudo=True)
    )
    assert [c.shell() for c in commands] == ["qm shutdown 100"]
    ctx, commands = await materialize(
        host, op(qm.state, vmid=100, running=False, force=True, sudo=True)
    )
    assert [c.shell() for c in commands] == ["qm stop 100"]
    power(host, 100, "suspended")
    ctx, commands = await materialize(host, op(qm.state, vmid=100, sudo=True))
    assert [c.shell() for c in commands] == ["qm resume 100"]
    # A paused or migrating guest still has a QEMU process, so only the hard
    # stop can act on it -- ``qm shutdown`` cannot reach it.
    power(host, 100, "paused")
    ctx, commands = await materialize(
        host, op(qm.state, vmid=100, running=False, sudo=True)
    )
    assert [c.shell() for c in commands] == ["qm stop 100"]
    with pytest.raises(ValueError, match="VM 4242 does not exist"):
        await materialize(host, op(qm.state, vmid=4242, sudo=True))


async def test_state_restart_cycles_a_running_guest_and_starts_a_stopped_one():
    host = proxmox_node()
    ctx, commands = await materialize(
        host, op(qm.state, vmid=100, restart=True, sudo=True)
    )
    assert [c.shell() for c in commands] == ["qm start 100"]
    power(host, 100, "running")
    ctx, commands = await materialize(
        host, op(qm.state, vmid=100, restart=True, sudo=True)
    )
    assert ctx.changed and [c.shell() for c in commands] == ["qm reboot 100"]
    power(host, 100, "suspended")
    ctx, commands = await materialize(
        host, op(qm.state, vmid=100, restart=True, sudo=True)
    )
    assert [c.shell() for c in commands] == ["qm resume 100"]


# --- Operations: suspend, wait, unlock ---------------------------------------


async def test_suspend_parks_a_running_guest_and_settles_on_its_status():
    host = proxmox_node()
    # Only a guest that still has a QEMU process can be suspended -- this is
    # what ``qm suspend`` itself refuses, so the operation refuses it earlier.
    with pytest.raises(ValueError, match="only a running guest can be suspended"):
        await materialize(host, op(qm.suspend, vmid=100, sudo=True))
    power(host, 100, "running")
    ctx, commands = await materialize(host, op(qm.suspend, vmid=100, sudo=True))
    assert ctx.changed
    assert [c.shell() for c in commands] == ["qm suspend 100"]
    assert ctx.reason == "VM 100 will be suspended to RAM"
    # Sending the plan parks the guest, so the repeat converges on the status.
    await send_command(host, commands[0], sudo=True)
    assert host.elevated_qemu_vm_status[100] == "suspended"
    ctx, commands = await materialize(host, op(qm.suspend, vmid=100, sudo=True))
    assert not ctx.changed and commands == []
    assert ctx.reason == "VM 100 is already suspended"
    # The to-disk form writes the RAM out and leaves the guest stopped.
    power(host, 100, "running")
    ctx, commands = await materialize(
        host, op(qm.suspend, vmid=100, todisk=True, sudo=True)
    )
    assert [c.shell() for c in commands] == ["qm suspend 100 --todisk 1"]
    assert ctx.reason == "VM 100 will be suspended to disk"
    await send_command(host, commands[0], sudo=True)
    assert host.elevated_qemu_vm_status[100] == "stopped"
    power(host, 100, "running")
    ctx, commands = await materialize(
        host,
        op(qm.suspend, vmid=100, todisk=True, state_storage="local-lvm", sudo=True),
    )
    assert [c.shell() for c in commands] == [
        "qm suspend 100 --todisk 1 --statestorage local-lvm"
    ]
    with pytest.raises(ValueError, match="state_storage requires todisk=True"):
        await materialize(
            host, op(qm.suspend, vmid=100, state_storage="local-lvm", sudo=True)
        )
    with pytest.raises(ValueError, match="VM 4242 does not exist"):
        await materialize(host, op(qm.suspend, vmid=4242, sudo=True))


async def test_wait_blocks_only_while_the_guest_still_has_a_process():
    host = proxmox_node()
    ctx, commands = await materialize(host, op(qm.wait, vmid=100, sudo=True))
    assert not ctx.changed and commands == []
    assert ctx.reason == "VM 100 is already stopped"
    power(host, 100, "running")
    ctx, commands = await materialize(
        host, op(qm.wait, vmid=100, timeout=30, sudo=True)
    )
    assert ctx.changed
    assert [c.shell() for c in commands] == ["qm wait 100 --timeout 30"]
    assert ctx.reason == "VM 100 will be waited on until it stops"
    # Omitting the timeout waits forever, which is ``qm wait``'s own default.
    ctx, commands = await materialize(host, op(qm.wait, vmid=100, sudo=True))
    assert [c.shell() for c in commands] == ["qm wait 100"]
    # A suspended guest still has a process, so the wait only short-circuits on
    # the fully down states.
    power(host, 100, "suspended")
    ctx, commands = await materialize(host, op(qm.wait, vmid=100, sudo=True))
    assert [c.shell() for c in commands] == ["qm wait 100"]
    with pytest.raises(ValueError, match="timeout must be at least 1 second"):
        await materialize(host, op(qm.wait, vmid=100, timeout=0, sudo=True))
    with pytest.raises(ValueError, match="VM 4242 does not exist"):
        await materialize(host, op(qm.wait, vmid=4242, sudo=True))


async def test_unlock_clears_only_a_lock_the_guest_actually_holds():
    host = proxmox_node()
    ctx, commands = await materialize(host, op(qm.unlock, vmid=100, sudo=True))
    assert not ctx.changed and commands == []
    assert ctx.reason == "VM 100 is not locked"
    host.elevated_qemu_vm_lock[100] = "backup"
    ctx, commands = await materialize(host, op(qm.unlock, vmid=100, sudo=True))
    assert ctx.changed
    assert [c.shell() for c in commands] == ["qm unlock 100"]
    assert ctx.reason == "VM 100 lock 'backup' will be cleared"
    await send_command(host, commands[0], sudo=True)
    assert 100 not in host.elevated_qemu_vm_lock
    ctx, commands = await materialize(host, op(qm.unlock, vmid=100, sudo=True))
    assert not ctx.changed and commands == []
    # A guest this node does not list raises rather than being created.
    host.elevated_qemu_vm_lock[4242] = "clone"
    with pytest.raises(ValueError, match="VM 4242 does not exist"):
        await materialize(host, op(qm.unlock, vmid=4242, sudo=True))


# --- Operations: config, disks, snapshots -------------------------------------


async def test_config_sets_and_deletes_in_one_command():
    host = proxmox_node()
    ctx, commands = await materialize(
        host,
        op(
            qm.config,
            vmid=100,
            options=("onboot=1", "memory=2048"),
            delete_keys=("tags", "agent"),
            sudo=True,
        ),
    )
    assert ctx.changed
    # ``memory`` already matches and ``tags`` is not set, so neither travels.
    assert [command.shell() for command in commands] == ["qm set 100 --onboot 1 --delete agent"]
    # ``materialize`` plans only, so the next read still sees the old config;
    # sending the plan is what makes the second call a no-op.
    await send_command(host, commands[0], sudo=True)
    assert host.elevated_qemu_vm_config[100]["onboot"] == "1"
    assert "agent" not in host.elevated_qemu_vm_config[100]
    host.elevated_qemu_vm_config[100]["tags"] = "web;prod"
    ctx, commands = await materialize(
        host,
        op(qm.config, vmid=100, options=("onboot=1",), delete_keys=("tags",), sudo=True),
    )
    assert ctx.changed
    assert [command.shell() for command in commands] == ["qm set 100 --delete tags"]
    await send_command(host, commands[0], sudo=True)
    ctx, commands = await materialize(
        host,
        op(qm.config, vmid=100, options=("onboot=1",), delete_keys=("tags",), sudo=True),
    )
    assert not ctx.changed and commands == []
    assert ctx.reason == "VM 100 configuration already matches"
    with pytest.raises(ValueError, match="does not exist in this cluster"):
        await materialize(
            host, op(qm.config, vmid=4242, options=("onboot=1",), sudo=True)
        )


async def test_disk_attaches_grows_to_an_absolute_total_and_unlinks():
    host = proxmox_node()
    ctx, commands = await materialize(
        host,
        op(qm.disk, vmid=100, drive="virtio1", volume="local-lvm:16G", sudo=True),
    )
    assert [command.shell() for command in commands] == ["qm set 100 --virtio1 local-lvm:16G"]
    ctx, commands = await materialize(
        host, op(qm.disk, vmid=100, drive="scsi0", size="48G", sudo=True)
    )
    assert ctx.changed
    assert [command.shell() for command in commands] == ["qm disk resize 100 scsi0 +16G"]
    ctx, commands = await materialize(
        host, op(qm.disk, vmid=100, drive="scsi0", size="32G", sudo=True)
    )
    assert not ctx.changed and commands == []
    ctx, commands = await materialize(
        host, op(qm.disk, vmid=100, drive="scsi0", present=False, sudo=True)
    )
    assert ctx.changed
    # ``--force 1`` is what deletes the volume: without it ``qm disk unlink``
    # only drops the drive key and parks the volume under ``unusedN``, so the
    # storage would stay allocated with nothing left to reclaim it.
    assert [command.shell() for command in commands] == [
        "qm disk unlink 100 --idlist scsi0 --force 1"
    ]
    await send_command(host, commands[0], sudo=True)
    assert "scsi0" not in host.elevated_qemu_vm_config[100]
    assert not any(
        key.startswith("unused") for key in host.elevated_qemu_vm_config[100]
    )
    ctx, commands = await materialize(
        host, op(qm.disk, vmid=100, drive="ide0", present=False, sudo=True)
    )
    assert not ctx.changed and commands == []


async def test_disk_refuses_shrinking_and_ambiguous_requests():
    host = proxmox_node()
    with pytest.raises(ValueError, match="cannot shrink disks"):
        await materialize(host, op(qm.disk, vmid=100, drive="scsi0", size="8G", sudo=True))
    with pytest.raises(ValueError, match="volume is required to attach it"):
        await materialize(host, op(qm.disk, vmid=100, drive="scsi1", sudo=True))
    with pytest.raises(ValueError, match="put the requested size in volume"):
        await materialize(
            host,
            op(qm.disk, vmid=100, drive="scsi1", volume="local-lvm:8G", size="16G", sudo=True),
        )
    host.elevated_qemu_vm_config[100]["ide2"] = "local:iso/ubuntu.iso,media=cdrom"
    with pytest.raises(ValueError, match="cannot determine the current size"):
        await materialize(host, op(qm.disk, vmid=100, drive="ide2", size="16G", sudo=True))
    with pytest.raises(ValueError, match="invalid drive name"):
        await materialize(host, op(qm.disk, vmid=100, drive="disk0", size="16G", sudo=True))
    with pytest.raises(ValueError, match="VM 4242 does not exist"):
        await materialize(host, op(qm.disk, vmid=4242, drive="scsi0", sudo=True))


async def test_snapshot_create_and_delete_converge_on_the_listing():
    host = proxmox_node()
    ctx, commands = await materialize(
        host,
        op(
            qm.snapshot,
            vmid=100,
            snapshot_name="base",
            description="before upgrade",
            vmstate=True,
            sudo=True,
        ),
    )
    assert ctx.changed
    assert [command.shell() for command in commands] == [
        "qm snapshot 100 base --description 'before upgrade' --vmstate 1"
    ]
    await send_command(host, commands[0], sudo=True)
    assert host.elevated_qemu_vm_snapshots[100] == ["base"]
    ctx, commands = await materialize(
        host, op(qm.snapshot, vmid=100, snapshot_name="base", sudo=True)
    )
    assert not ctx.changed and commands == []
    ctx, commands = await materialize(
        host,
        op(qm.snapshot, vmid=100, snapshot_name="base", present=False, force=True, sudo=True),
    )
    assert [command.shell() for command in commands] == [
        "qm delsnapshot 100 base --force 1"
    ]
    await send_command(host, commands[0], sudo=True)
    ctx, commands = await materialize(
        host, op(qm.snapshot, vmid=100, snapshot_name="base", present=False, sudo=True)
    )
    assert not ctx.changed and commands == []
    with pytest.raises(ValueError, match="VM 4242 does not exist"):
        await materialize(host, op(qm.snapshot, vmid=4242, snapshot_name="base", sudo=True))
    for bad, message in (("current", "reserved by qm"), ("1bad", "invalid snapshot name")):
        with pytest.raises(ValueError, match=message):
            await materialize(host, op(qm.snapshot, vmid=100, snapshot_name=bad, sudo=True))


async def test_rollback_is_idempotent_on_the_parent_key():
    host = proxmox_node()
    host.elevated_qemu_vm_snapshots[100] = ["base", "before-upgrade"]
    ctx, commands = await materialize(
        host, op(qm.rollback, vmid=100, snapshot_name="base", start_after=True, sudo=True)
    )
    assert ctx.changed
    assert [command.shell() for command in commands] == ["qm rollback 100 base --start 1"]
    await send_command(host, commands[0], sudo=True)
    assert host.elevated_qemu_vm_config[100]["parent"] == "base"
    ctx, commands = await materialize(
        host, op(qm.rollback, vmid=100, snapshot_name="base", sudo=True)
    )
    assert not ctx.changed and commands == []
    with pytest.raises(ValueError, match="snapshot 'missing' does not exist"):
        await materialize(host, op(qm.rollback, vmid=100, snapshot_name="missing", sudo=True))
    with pytest.raises(ValueError, match="VM 4242 does not exist"):
        await materialize(host, op(qm.rollback, vmid=4242, snapshot_name="base", sudo=True))


async def test_template_converts_a_stopped_guest_once():
    host = proxmox_node()
    ctx, commands = await materialize(host, op(qm.template, vmid=100, sudo=True))
    assert ctx.changed
    assert [command.shell() for command in commands] == ["qm template 100"]
    await send_command(host, commands[0], sudo=True)
    assert host.elevated_qemu_vm_config[100]["template"] == "1"
    ctx, commands = await materialize(host, op(qm.template, vmid=100, sudo=True))
    assert not ctx.changed and commands == []
    assert ctx.reason == "VM 100 is already a template"
    # The seeded template 9000 already carries the flag.
    ctx, commands = await materialize(host, op(qm.template, vmid=9000, sudo=True))
    assert not ctx.changed and commands == []


async def test_template_refuses_a_running_guest_and_an_absent_one():
    host = proxmox_node()
    power(host, 100, "running")
    with pytest.raises(ValueError, match="VM 100 is running; stop it"):
        await materialize(host, op(qm.template, vmid=100, sudo=True))
    with pytest.raises(ValueError, match="VM 4242 does not exist"):
        await materialize(host, op(qm.template, vmid=4242, sudo=True))


async def test_cloudinit_regenerates_the_seed_whenever_the_guest_exists():
    host = proxmox_node()
    ctx, commands = await materialize(host, op(qm.cloudinit, vmid=100, sudo=True))
    assert ctx.changed
    assert [command.shell() for command in commands] == ["qm cloudinit update 100"]
    assert ctx.reason == "VM 100 cloud-init seed will be regenerated"
    # A request, not a reconciliation: PVE keeps the seed's inputs in a section
    # ``qm config`` does not print, so there is no fact to converge on.
    ctx, commands = await materialize(host, op(qm.cloudinit, vmid=100, sudo=True))
    assert ctx.changed
    with pytest.raises(ValueError, match="VM 4242 does not exist"):
        await materialize(host, op(qm.cloudinit, vmid=4242, sudo=True))


async def test_operations_absorb_unknown_kwargs_and_reject_mutable_arguments():
    host = proxmox_node()
    power(host, 100, "running")
    ctx, commands = await materialize(
        host, op(qm.state, vmid=100, ignored=True, sudo=True)
    )
    assert not ctx.changed and commands == []
    with pytest.raises(UnhashableArgumentError, match=r"kwargs\['options'\]"):
        op(qm.vm, vmid=100, options=["name=web-01"], sudo=True)


# --- Operations: cluster locality --------------------------------------------


async def test_a_guest_on_another_node_is_refused_rather_than_read_as_absent():
    """Every ``qm`` command here reaches the local node only.

    A remote guest's per-node reads answer nothing, exactly as an absent
    guest's do, so without the cluster inventory it would be created over or
    reported destroyed while still running. The refusal names the node that
    holds it, which is the one thing the operator needs to know.
    """
    host = proxmox_node()
    remote_vm(host)
    requests = (
        op(qm.vm, vmid=100, sudo=True),
        op(qm.vm, vmid=100, present=False, sudo=True),
        op(qm.state, vmid=100, sudo=True),
        op(qm.suspend, vmid=100, sudo=True),
        op(qm.wait, vmid=100, sudo=True),
        op(qm.unlock, vmid=100, sudo=True),
        op(qm.config, vmid=100, options=("onboot=1",), sudo=True),
        op(qm.disk, vmid=100, drive="scsi0", size="48G", sudo=True),
        op(qm.snapshot, vmid=100, snapshot_name="base", sudo=True),
        op(qm.rollback, vmid=100, snapshot_name="base", sudo=True),
        op(qm.template, vmid=100, sudo=True),
        op(qm.cloudinit, vmid=100, sudo=True),
        op(qm.clone, vmid=101, template=100, sudo=True),
    )
    for request in requests:
        with pytest.raises(ValueError, match="VM 100 lives on cluster node 'peer'"):
            await materialize(host, request)
        # A preview refuses too: no plan line can describe a request this host
        # could never converge.
        with pytest.raises(ValueError, match="lives on cluster node 'peer'"):
            await materialize(host, request, planning=True)


async def test_a_cluster_wide_inventory_keeps_remote_guests_visible():
    host = proxmox_node()
    host.elevated_qemu_vms[101] = row("web-02", "running", 2048.0, 32.0, node="peer")
    vms = await QemuVms.process(host, sudo=True)
    # Both nodes' guests are listed, which is the whole point of the change...
    assert sorted(vms) == [100, 101, 9000]
    assert vms[101]["node"] == "peer"
    # ...and a VMID another node already spent is claimed cluster-wide, so the
    # clone reports no change instead of failing when it reaches the node.
    ctx, commands = await materialize(
        host, op(qm.clone, vmid=101, template=9000, sudo=True)
    )
    assert not ctx.changed and commands == []
    assert ctx.reason == "VM 101 already exists"


async def test_clone_refuses_a_source_that_lives_on_another_node():
    host = proxmox_node()
    remote_vm(host, 9000)
    # ``qm clone`` copies from the local node's own storage, so a source it
    # cannot read has to be refused rather than handed to ``qm``.
    with pytest.raises(ValueError, match="VM 9000 lives on cluster node 'peer'"):
        await materialize(host, op(qm.clone, vmid=101, template=9000, sudo=True))
    # Resolving the source by name goes through the same cluster inventory, so
    # the refusal is the same one however the template was named.
    with pytest.raises(ValueError, match="VM 9000 lives on cluster node 'peer'"):
        await materialize(host, op(qm.clone, vmid=101, template="base-24", sudo=True))


async def test_the_local_node_seam_decides_which_guests_are_manageable():
    host = proxmox_node()
    # Re-pointing the login at another member makes the seeded guests remote:
    # the per-node reads hold nothing for them and the inventory says they live
    # on ``node``, which is what a deploy sent to the wrong member sees. Nothing
    # is hard-coded -- the seam is the only thing that decides.
    host.elevated_qemu_local_node = "peer"
    host.elevated_qemu_vm_status.pop(100)
    with pytest.raises(ValueError, match="VM 100 lives on cluster node 'node'"):
        await materialize(host, op(qm.state, vmid=100, sudo=True))


# --- Simulation and end-to-end -------------------------------------------------


async def test_simulated_mutations_follow_the_request_identity():
    host = SimulatedHost(name="node")
    await send_command(host, QemuCommand("create", 100), sudo=False, su=False, doas=False)
    assert 100 in host.qemu_vms and 100 not in host.elevated_qemu_vms
    # An un-named guest keeps ``qm list``'s own ``VM <vmid>`` default, and the
    # row names the node the login sits on.
    assert host.qemu_vms[100]["name"] == "VM 100"
    assert host.qemu_vms[100]["node"] == "node"
    await send_command(host, QemuCommand("start", 100), sudo=True)
    assert 100 not in host.elevated_qemu_vms
    assert host.elevated_qemu_vm_status == {}


async def test_simulated_mutations_keep_the_five_stores_consistent():
    host = SimulatedHost(name="node")
    await send_command(
        host,
        QemuCommand(
            "create",
            100,
            options=(("name", "web-01"), ("memory", "1024"), ("scsi0", "local-lvm:8G")),
        ),
        sudo=True,
    )
    assert host.elevated_qemu_vm_config[100] == {
        "name": "web-01",
        "memory": "1024",
        "scsi0": "local-lvm:vm-100-disk-0,size=8G",
        "cores": "1",
        "net0": "virtio,bridge=vmbr0",
    }
    assert host.elevated_qemu_vms[100] == row("web-01", "stopped", 1024.0, 8.0)
    await send_command(host, QemuCommand("start", 100), sudo=True)
    assert host.elevated_qemu_vms[100] == row("web-01", "running", 1024.0, 8.0)
    # The listing's memory is the allocated one (``maxmem``), not what the
    # process holds, so no power verb moves it -- a stopped guest keeps it too.
    await send_command(host, QemuCommand("suspend", 100), sudo=True)
    assert host.elevated_qemu_vm_status[100] == "suspended"
    assert host.elevated_qemu_vms[100] == row("web-01", "suspended", 1024.0, 8.0)
    await send_command(
        host, QemuCommand("suspend", 100, options=(("todisk", "1"),)), sudo=True
    )
    assert host.elevated_qemu_vm_status[100] == "stopped"
    assert host.elevated_qemu_vms[100] == row("web-01", "stopped", 1024.0, 8.0)
    # ``qm wait`` blocks on a real node until the guest stops; the simulated
    # guest is already at the state the previous steps left it in.
    await send_command(host, QemuCommand("wait", 100), sudo=True)
    assert host.elevated_qemu_vm_status[100] == "stopped"
    await send_command(host, QemuCommand("start", 100), sudo=True)
    # A clone of a locked source starts unlocked, the way ``clone_vm`` drops
    # the source's bookkeeping keys.
    host.elevated_qemu_vm_lock[100] = "clone"
    await send_command(
        host,
        QemuCommand("clone", 100, new_id=101, options=(("full", "1"), ("name", "clone-01"))),
        sudo=True,
    )
    assert 101 not in host.elevated_qemu_vm_lock
    assert host.elevated_qemu_vm_lock[100] == "clone"
    clone = host.elevated_qemu_vm_config[101]
    assert clone["scsi0"] == "local-lvm:vm-101-disk-0,size=8G"
    assert clone["cores"] == "1"
    assert host.elevated_qemu_vm_snapshots[101] == []
    await send_command(
        host,
        QemuCommand("snapshot", 100, snapshot_name="base", options=(("vmstate", "1"),)),
        sudo=True,
    )
    assert host.elevated_qemu_vm_snapshots[100] == ["base"]
    assert host.elevated_qemu_vm_config[100]["vmstate"] == "1"
    # ``qm unlock`` is the only safe way to drop the ``lock`` key a task left.
    await send_command(host, QemuCommand("unlock", 100), sudo=True)
    assert 100 not in host.elevated_qemu_vm_lock
    await send_command(
        host,
        QemuCommand("set", 100, options=(("onboot", "1"),), delete_keys=("cores",)),
        sudo=True,
    )
    assert host.elevated_qemu_vm_config[100]["onboot"] == "1"
    assert "cores" not in host.elevated_qemu_vm_config[100]
    await send_command(
        host, QemuCommand("disk_resize", 100, drive="scsi0", size="+8G"), sudo=True
    )
    assert host.elevated_qemu_vm_config[100]["scsi0"] == "local-lvm:vm-100-disk-0,size=16G"
    assert host.elevated_qemu_vms[100]["bootdisk_gib"] == 16.0
    await send_command(
        host,
        QemuCommand("rollback", 100, snapshot_name="base", options=(("start", "1"),)),
        sudo=True,
    )
    assert host.elevated_qemu_vm_config[100]["parent"] == "base"
    assert host.elevated_qemu_vm_status[100] == "running"
    await send_command(host, QemuCommand("disk_unlink", 101, drive="scsi0"), sudo=True)
    # An unforced unlink is what the operation must never issue: the drive key
    # goes but the volume is parked under ``unused0``, still allocated.
    assert "scsi0" not in host.elevated_qemu_vm_config[101]
    assert host.elevated_qemu_vm_config[101]["unused0"] == (
        "local-lvm:vm-101-disk-0,size=8G"
    )
    assert host.elevated_qemu_vms[101]["bootdisk_gib"] == 0.0
    # ``--force 1`` is the form ``qm.disk(present=False)`` emits, and unlinking
    # the ``unusedN`` alias always removes the volume physically.
    await send_command(
        host,
        QemuCommand("disk_unlink", 101, drive="unused0", options=(("force", "1"),)),
        sudo=True,
    )
    assert not any(
        key.startswith("unused") for key in host.elevated_qemu_vm_config[101]
    )
    # A locked guest still tears down with its lock entry.
    host.elevated_qemu_vm_lock[100] = "backup"
    await send_command(host, QemuCommand("destroy", 100, options=(("purge", "1"),)), sudo=True)
    assert 100 not in host.elevated_qemu_vms
    assert 100 not in host.elevated_qemu_vm_status
    assert 100 not in host.elevated_qemu_vm_config
    assert 100 not in host.elevated_qemu_vm_snapshots
    assert 100 not in host.elevated_qemu_vm_lock
    assert list(host.elevated_qemu_vms) == [101]


async def test_a_preview_describes_a_guest_a_earlier_request_will_create():
    """Only a never-applied materialization trades the ``ValueError`` for a plan line.

    ``run()`` reads the facts as they were *before* the deploy, so a request
    that follows the one creating its guest cannot see it. Issue #73 lets a dry
    preview describe that request anyway; the same materialization that will be
    applied stays strict, so a create-then-configure flow still spans two runs.
    """
    host = SimulatedHost(name="node")
    absent = (
        (
            op(qm.state, vmid=100, sudo=True),
            "VM 100 absent at plan time; power state is reconciled once it exists",
        ),
        (
            op(qm.suspend, vmid=100, sudo=True),
            "VM 100 absent at plan time; the guest is suspended once it exists",
        ),
        (
            op(qm.wait, vmid=100, sudo=True),
            "VM 100 absent at plan time; the stop is awaited once it exists",
        ),
        (
            op(qm.unlock, vmid=100, sudo=True),
            "VM 100 absent at plan time; the lock is cleared once it exists",
        ),
        (
            op(qm.config, vmid=100, options=("onboot=1",), sudo=True),
            "VM 100 absent at plan time; the configuration is applied once it exists",
        ),
        (
            op(qm.disk, vmid=100, drive="scsi0", size="48G", sudo=True),
            "VM 100 absent at plan time; drive scsi0 is reconciled once it exists",
        ),
        (
            op(qm.snapshot, vmid=100, snapshot_name="base", sudo=True),
            "VM 100 absent at plan time; snapshot base is reconciled once it exists",
        ),
        (
            op(qm.rollback, vmid=100, snapshot_name="base", sudo=True),
            "VM 100 absent at plan time; rollback to base is described once it exists",
        ),
        (
            op(qm.template, vmid=100, sudo=True),
            "VM 100 absent at plan time; the template conversion is described once it exists",
        ),
        (
            op(qm.cloudinit, vmid=100, sudo=True),
            "VM 100 absent at plan time; the cloud-init seed is regenerated once it exists",
        ),
    )
    for request, reason in absent:
        ctx, commands = await materialize(host, request, planning=True)
        assert ctx.changed and commands == []
        assert ctx.reason == reason
        with pytest.raises(ValueError, match="does not exist in this cluster"):
            await materialize(host, request)
    # A clone waits for its template the same way, and the strict path still
    # names the template rather than the target.
    ctx, commands = await materialize(
        host, op(qm.clone, vmid=101, template=9000, sudo=True), planning=True
    )
    assert (
        ctx.reason
        == "template VM 9000 absent at plan time; the clone is described once it exists"
    )
    with pytest.raises(ValueError, match="template VM 9000 does not exist"):
        await materialize(host, op(qm.clone, vmid=101, template=9000, sudo=True))


async def test_end_to_end_provisioning_converges_on_the_second_run():
    host = SimulatedHost(name="node")

    def create(_host: Host) -> Generator[OperationRequest]:
        yield op(
            qm.vm,
            vmid=100,
            options=("name=web-01", "memory=2048", "cores=2"),
            sudo=True,
        )

    def attach(_host: Host) -> Generator[OperationRequest]:
        # The disk is attached by its own request: ``qm.vm`` compares options
        # against the printed config, and a shorthand ``scsi0=local-lvm:32G``
        # never reads back as the volume name the node stores.
        yield op(qm.disk, vmid=100, drive="scsi0", volume="local-lvm:32G", sudo=True)

    def manage(_host: Host) -> Generator[OperationRequest]:
        yield op(qm.config, vmid=100, options=("onboot=1",), delete_keys=("tags",), sudo=True)
        yield op(qm.disk, vmid=100, drive="scsi0", size="48G", sudo=True)
        yield op(qm.snapshot, vmid=100, snapshot_name="base", sudo=True)
        yield op(qm.state, vmid=100, running=True, sudo=True)

    def flow(_host: Host) -> Generator[OperationRequest]:
        yield from create(_host)
        yield from attach(_host)
        yield from manage(_host)

    inventory = [{"host": "node", "family": "Ubuntu", "connection": {}}]
    plans, report, _ = await run(inventory, flow, host_factory=lambda entry: host, dry=True)
    assert report is None
    assert host.elevated_qemu_vms == {}  # a preview sends nothing
    assert [plan.changed for plan in plans["node"]] == [True] * 6
    assert plans["node"][1].reason.startswith("VM 100 absent at plan time")

    # The create has to land before the guest can be managed, so each step is
    # its own run: the apply phase reads the facts the previous command
    # changed, but the prepare phase that planned this deploy saw no guest.
    plans, report, _ = await run(inventory, create, host_factory=lambda entry: host)
    assert [plan.changed for plan in plans["node"]] == [True]
    assert (
        "$ sudo qm create 100 --name web-01 --memory 2048 --cores 2" in format_log(report, show_commands=True)
    )
    plans, report, _ = await run(inventory, attach, host_factory=lambda entry: host)
    assert [plan.changed for plan in plans["node"]] == [True]
    assert host.elevated_qemu_vm_config[100]["scsi0"] == "local-lvm:vm-100-disk-0,size=32G"

    plans, report, _ = await run(inventory, manage, host_factory=lambda entry: host)
    assert [plan.changed for plan in plans["node"]] == [True] * 4
    config = host.elevated_qemu_vm_config[100]
    assert config["scsi0"] == "local-lvm:vm-100-disk-0,size=48G"
    assert config["onboot"] == "1"
    assert "tags" not in config
    assert host.elevated_qemu_vm_snapshots[100] == ["base"]
    assert host.elevated_qemu_vms[100] == row("web-01", "running", 2048.0, 48.0)
    assert "$ sudo qm disk resize 100 scsi0 +16G" in format_log(report, show_commands=True)

    plans, report, _ = await run(inventory, manage, host_factory=lambda entry: host)
    assert not any(plan.changed for plan in plans["node"])
    # The whole intent, previewed once the node is already there: no plan line.
    plans, report, _ = await run(inventory, flow, host_factory=lambda entry: host, dry=True)
    assert not any(plan.changed for plan in plans["node"])


async def test_a_template_build_flow_spans_one_run_per_phase():
    """The shape ``scripts/initilize_templates.py`` drives: one run per phase.

    Each phase re-reads the facts its predecessor changed, because a single
    deploy materializes every request against the pre-deployment snapshot.
    """
    host = SimulatedHost(name="node")
    inventory = [{"host": "node", "family": "Ubuntu", "connection": {}}]

    def create(_host: Host) -> Generator[OperationRequest]:
        yield op(
            qm.vm,
            vmid=1001,
            options=(
                "name=alma10",
                "cpu=host",
                "sockets=1",
                "cores=2",
                "memory=8196",
                "numa=1",
                "net0=virtio,bridge=vmbr0",
                "ostype=l26",
                "agent=1",
                "pool=reemote",
                "scsihw=virtio-scsi-single",
            ),
            sudo=True,
        )

    def import_disk(_host: Host) -> Generator[OperationRequest]:
        yield op(
            qm.disk,
            vmid=1001,
            drive="scsi0",
            volume="local-lvm:0,import-from=/images/alma10.qcow2",
            sudo=True,
        )

    def seed(_host: Host) -> Generator[OperationRequest]:
        yield op(
            qm.disk, vmid=1001, drive="ide2", volume="local-lvm:cloudinit", sudo=True
        )
        yield op(
            qm.config,
            vmid=1001,
            options=(
                "boot=order=scsi0",
                "ipconfig0=ip=dhcp",
                "nameserver=1.1.1.1",
                "searchdomain=example.com",
                "ciupgrade=0",
                "ciuser=supervisor",
                "sshkeys=/root/id_ed25519.pub",
            ),
            sudo=True,
        )

    def regenerate(_host: Host) -> Generator[OperationRequest]:
        yield op(qm.cloudinit, vmid=1001, sudo=True)

    def finish(_host: Host) -> Generator[OperationRequest]:
        yield op(qm.config, vmid=1001, options=("name=alma10-Template",), sudo=True)
        yield op(qm.template, vmid=1001, sudo=True)

    for phase in (create, import_disk, seed, regenerate, finish):
        plans, _, _ = await run(inventory, phase, host_factory=lambda entry: host)
        assert all(plan.changed for plan in plans["node"]), phase.__name__

    config = host.elevated_qemu_vm_config[1001]
    assert config["template"] == "1"
    assert config["name"] == "alma10-Template"
    assert config["scsi0"].startswith("local-lvm:vm-1001-disk-0")
    assert config["ide2"] == "local-lvm:cloudinit"
    assert config["ciuser"] == "supervisor"
    # A second pass over the phases a built template still takes is a no-op:
    # the imported drive is attached, the seed keys match and the guest is
    # already a template. ``create`` is not one of them -- the script skips a
    # VMID the node already holds, which is also why ``pool`` and the
    # un-suffixed name never have to reconcile against a converted guest.
    for phase in (import_disk, seed, finish):
        plans, _, _ = await run(inventory, phase, host_factory=lambda entry: host)
        assert not any(plan.changed for plan in plans["node"]), phase.__name__
    # Re-running the create phase would drift on the name the conversion gave
    # the guest, which is the drift the skip rule exists to avoid.
    plans, _, _ = await run(inventory, create, host_factory=lambda entry: host)
    assert any(plan.changed for plan in plans["node"])
    # ``qm.cloudinit`` is the one request: it re-writes the seed every time.
    plans, _, _ = await run(inventory, regenerate, host_factory=lambda entry: host)
    assert [plan.changed for plan in plans["node"]] == [True]


async def test_public_exports_are_complete():
    for name in qm.qm.__all__:
        assert hasattr(qm, name)
    for name in (
        "QemuCommand",
        "QemuLocalNode",
        "QemuNextVmId",
        "QemuVm",
        "QemuVmConfig",
        "QemuVmLock",
        "QemuVmSnapshots",
        "QemuVmStatus",
        "QemuVms",
    ):
        assert name in reemote.__all__ and hasattr(reemote, name)
    assert "qm" in reemote.modules.__all__ and hasattr(reemote.modules, "qm")
    # Operations stay reachable through the namespace only, as everywhere else.
    for name in (
        "vm",
        "clone",
        "state",
        "suspend",
        "wait",
        "unlock",
        "config",
        "disk",
        "snapshot",
        "rollback",
        "template",
        "cloudinit",
    ):
        assert name not in reemote.__all__
