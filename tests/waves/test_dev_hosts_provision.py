# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``dev_hosts.provision`` wave."""

import importlib
import json
import pathlib

import pytest
from pydantic import ValidationError

from reemote import resolve_vars, run_waves
from reemote.hosts import Host
from reemote.modules import qm
from scripts.dev_hosts import DevHostsProvisionVars
from scripts.dev_hosts import provision as provision_wave
from tests.simulated_host import SimulatedHost

provision_module = importlib.import_module("scripts.dev_hosts.provision")

PROVISION_ROLE = "dev_hosts.provision"
NODE_NAME = "proxmox"
REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]

GUESTS = provision_module.load_guests(
    str(REPO_ROOT / "guests" / "development_guests.json")
)
BRIDGE = provision_module.BRIDGE
DISK_SIZE = provision_module.DISK_SIZE
DROP_KEYS = provision_module.DROP_KEYS


def make_inventory(family: str = "Ubuntu", host: str = NODE_NAME) -> list[dict]:
    return [
        {
            "host": host,
            "family": family,
            "connection": {
                "address": "192.168.0.20",
                "username": "root",
                "known_hosts": None,
                "key_path": "~/.ssh/id_ed25519",
            },
        }
    ]


def provision_vars(
    inventory: list[dict],
    *,
    guests_file: str = str(REPO_ROOT / "guests" / "development_guests.json"),
    present: bool = True,
    reseed: bool = False,
    guests: tuple[str, ...] = (),
):
    """Resolve the wave's role variables with explicit call-site overrides."""
    return resolve_vars(
        DevHostsProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={
            "guests_file": guests_file,
            "present": present,
            "reseed": reseed,
            "guests": guests,
        },
    )


def row(
    name: str,
    *,
    status: str = "stopped",
    mem_mib: float = 2048.0,
    bootdisk_gib: float = 10.0,
) -> dict:
    return {
        "node": NODE_NAME,
        "name": name,
        "status": status,
        "mem_mib": mem_mib,
        "bootdisk_gib": bootdisk_gib,
    }


def template_config(guest) -> dict[str, str]:
    return {
        "cores": "2",
        "memory": "2048",
        "name": f"{guest.name}-template",
        "net0": "virtio=BC:24:11:00:09:99,bridge=vmbr0",
        "scsi0": f"local-lvm:vm-{guest.template}-disk-0,size=10G",
        "searchdomain": "example.com",
        "template": "1",
    }


def guest_config(guest) -> dict[str, str]:
    return {
        "cores": "2",
        "memory": "2048",
        "name": guest.name,
        "net0": "virtio=BC:24:11:00:09:99,bridge=vmbr0",
        "scsi0": f"local-lvm:vm-{guest.vmid}-disk-0,size=10G",
        "searchdomain": "example.com",
    }


def seed_node(entry: dict, *, with_guests: bool = True) -> SimulatedHost:
    """A Proxmox node holding the three stopped templates and the dev guests."""
    host = SimulatedHost.from_inventory(entry)
    host.qemu_local_node = NODE_NAME
    host.qemu_next_vm_id = 119
    for guest in GUESTS:
        host.qemu_vms[guest.template] = row(f"{guest.name}-template")
        host.qemu_vm_status[guest.template] = "stopped"
        host.qemu_vm_config[guest.template] = template_config(guest)
        host.qemu_vm_snapshots[guest.template] = []
        if with_guests:
            host.qemu_vms[guest.vmid] = row(guest.name, status="running")
            host.qemu_vm_status[guest.vmid] = "running"
            host.qemu_vm_config[guest.vmid] = guest_config(guest)
            host.qemu_vm_snapshots[guest.vmid] = []
    return host


def host_records(report, hostname: str = NODE_NAME) -> list:
    return [record for record in report.records if record.host == hostname]


def planned_requests(report, hostname: str = NODE_NAME) -> list:
    return [
        record.planned.request
        for record in host_records(report, hostname)
        if record.planned
    ]


def emitted_requests(inventory: list[dict], **kwargs) -> list:
    """Drain the deploy into its stage items without applying anything."""
    deploy = provision_wave(provision_vars(inventory, **kwargs))
    return list(deploy(Host(name=NODE_NAME, family="Ubuntu")))


def expected_rebuild_names(guests) -> list[str]:
    names = [
        f"Destroy VM {guest.vmid} ({guest.name})" for guest in guests
    ]
    names += [
        f"Clone VM {guest.template} as {guest.name}" for guest in guests
    ]
    names += [f"Name and wire {guest.name}" for guest in guests]
    names += [f"Grow {guest.name} to {DISK_SIZE}" for guest in guests]
    names += [f"Start {guest.name}" for guest in guests]
    return names


async def test_rebuild_all_guests_destroys_clones_configures_and_starts():
    inventory = make_inventory()
    host = seed_node(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory)),
        host_factory=lambda entry: host,
    )

    assert [request.name for request in planned_requests(report)] == (
        expected_rebuild_names(GUESTS)
    )
    for guest in GUESTS:
        assert guest.vmid in host.qemu_vms
        assert host.qemu_vms[guest.vmid]["name"] == guest.name
        assert host.qemu_vms[guest.vmid]["node"] == NODE_NAME
        assert host.qemu_vms[guest.vmid]["status"] == "running"
        assert host.qemu_vm_status[guest.vmid] == "running"
        assert host.qemu_vms[guest.vmid]["bootdisk_gib"] == 32.0
        config = host.qemu_vm_config[guest.vmid]
        assert config["name"] == guest.name
        assert config["net0"] == f"virtio={guest.mac},bridge={BRIDGE}"
        assert "searchdomain" not in config
        assert config["scsi0"].endswith("size=32G")
        assert "template" not in config
    # The templates are left untouched.
    for guest in GUESTS:
        assert guest.template in host.qemu_vms
        assert host.qemu_vm_config[guest.template] == template_config(guest)


async def test_guest_selection_leaves_other_guests_and_templates_alone():
    inventory = make_inventory()
    host = seed_node(inventory[0])
    selected = GUESTS[2]
    untouched = GUESTS[:2]

    report, _hosts = await run_waves(
        inventory,
        provision_wave(
            provision_vars(inventory, guests=(selected.name,)),
        ),
        host_factory=lambda entry: host,
    )

    assert [request.name for request in planned_requests(report)] == (
        expected_rebuild_names((selected,))
    )
    assert {request.kwargs["vmid"] for request in planned_requests(report)} == {
        selected.vmid
    }
    assert host.qemu_vms[selected.vmid]["name"] == selected.name
    assert host.qemu_vms[selected.vmid]["status"] == "running"
    assert "searchdomain" not in host.qemu_vm_config[selected.vmid]
    assert host.qemu_vm_config[selected.vmid]["scsi0"].endswith("size=32G")

    for guest in untouched:
        assert host.qemu_vms[guest.vmid]["status"] == "running"
        assert host.qemu_vm_config[guest.vmid] == guest_config(guest)
    for guest in GUESTS:
        assert host.qemu_vm_config[guest.template] == template_config(guest)


async def test_destroy_only_with_present_false_removes_selected_guests():
    inventory = make_inventory()
    host = seed_node(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(
            provision_vars(
                inventory,
                present=False,
                guests=("dev-ubuntu26",),
            ),
        ),
        host_factory=lambda entry: host,
    )

    removed = GUESTS[1]
    assert [request.name for request in planned_requests(report)] == [
        f"Destroy VM {removed.vmid} ({removed.name})"
    ]
    assert removed.vmid not in host.qemu_vms
    assert removed.vmid not in host.qemu_vm_status
    assert removed.vmid not in host.qemu_vm_config
    assert removed.vmid not in host.qemu_vm_snapshots
    for guest in GUESTS:
        assert host.qemu_vm_config[guest.template] == template_config(guest)
    for guest in (GUESTS[0], GUESTS[2]):
        assert guest.vmid in host.qemu_vms
        assert host.qemu_vms[guest.vmid]["status"] == "running"
        assert host.qemu_vm_config[guest.vmid] == guest_config(guest)


def test_reseed_adds_a_forced_stop_before_the_start():
    inventory = make_inventory()
    selected = GUESTS[2]

    items = emitted_requests(
        inventory,
        guests=(selected.name,),
        reseed=True,
    )

    assert [item.name for item in items] == [
        f"Destroy VM {selected.vmid} ({selected.name})",
        f"Clone VM {selected.template} as {selected.name}",
        f"Name and wire {selected.name}",
        f"Grow {selected.name} to {DISK_SIZE}",
        f"Stop {selected.name} to reseed it",
        f"Start {selected.name}",
    ]
    assert [item.func for item in items] == [
        qm.vm,
        qm.clone,
        qm.config,
        qm.disk,
        qm.state,
        qm.state,
    ]
    stop, start = items[-2], items[-1]
    assert stop.kwargs["vmid"] == selected.vmid
    assert stop.kwargs["running"] is False
    assert stop.kwargs["force"] is True
    assert start.kwargs["vmid"] == selected.vmid
    assert start.kwargs["running"] is True


def test_emitted_requests_have_expected_arguments_and_no_escalation():
    inventory = make_inventory()
    selected = GUESTS[0]

    items = emitted_requests(inventory, guests=(selected.name,))

    assert [item.name for item in items] == [
        f"Destroy VM {selected.vmid} ({selected.name})",
        f"Clone VM {selected.template} as {selected.name}",
        f"Name and wire {selected.name}",
        f"Grow {selected.name} to {DISK_SIZE}",
        f"Start {selected.name}",
    ]
    destroy, clone, config, disk, start = items
    assert destroy.kwargs["vmid"] == selected.vmid
    assert destroy.kwargs["present"] is False
    assert destroy.kwargs["purge"] is True
    assert clone.kwargs["vmid"] == selected.vmid
    assert clone.kwargs["template"] == selected.template
    assert clone.kwargs["full"] is True
    assert config.kwargs["options"] == (
        f"name={selected.name}",
        f"net0=virtio={selected.mac},bridge={BRIDGE}",
    )
    assert config.kwargs["delete_keys"] == DROP_KEYS
    assert disk.kwargs["drive"] == provision_module.DRIVE
    assert disk.kwargs["size"] == DISK_SIZE
    assert start.kwargs["vmid"] == selected.vmid
    assert start.kwargs["running"] is True
    for item in items:
        assert item.sudo.elevates() is False
        assert item.su.elevates() is False
        assert item.doas.elevates() is False


async def test_reseed_apply_still_starts_the_rebuilt_guests():
    inventory = make_inventory()
    host = seed_node(inventory[0])
    selected = GUESTS[2]

    report, _hosts = await run_waves(
        inventory,
        provision_wave(
            provision_vars(inventory, guests=(selected.name,), reseed=True)
        ),
        host_factory=lambda entry: host,
    )

    assert host.qemu_vms[selected.vmid]["status"] == "running"
    assert host.qemu_vm_status[selected.vmid] == "running"
    # A fresh clone is stopped, so the reseed stop reports no change while the
    # start does run.
    assert [request.name for request in planned_requests(report)][
        -1
    ] == f"Start {selected.name}"


async def test_dry_preview_plans_the_rebuild_without_touching_the_node():
    inventory = make_inventory()
    host = seed_node(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        provision_wave(provision_vars(inventory)),
        host_factory=lambda entry: host,
        dry=True,
    )

    planned = [request.name for request in planned_requests(report)]
    assert planned
    assert planned[0] == f"Destroy VM {GUESTS[0].vmid} ({GUESTS[0].name})"
    for guest in GUESTS:
        assert host.qemu_vms[guest.vmid]["status"] == "running"
        assert host.qemu_vm_config[guest.vmid] == guest_config(guest)
        assert host.qemu_vm_config[guest.template] == template_config(guest)


def test_vars_default_to_rebuilding_every_guest():
    inventory = make_inventory()
    inventory[0]["roles"] = {
        PROVISION_ROLE: {"guests_file": "guests/development_guests.json"}
    }
    vars_set = resolve_vars(DevHostsProvisionVars, PROVISION_ROLE, inventory)
    host_vars = vars_set[NODE_NAME]
    assert host_vars.guests_file == "guests/development_guests.json"
    assert host_vars.present is True
    assert host_vars.reseed is False
    assert host_vars.guests == ()


def test_guests_file_is_a_required_role_variable():
    inventory = make_inventory()
    with pytest.raises(ValidationError):
        resolve_vars(DevHostsProvisionVars, PROVISION_ROLE, inventory)


@pytest.mark.parametrize("guests_file", ["", "   "])
def test_empty_guests_file_is_rejected_at_resolve_time(guests_file):
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"guests_file": guests_file}}
    with pytest.raises(ValidationError):
        resolve_vars(DevHostsProvisionVars, PROVISION_ROLE, inventory)


def test_guests_file_role_variable_selects_the_roster(tmp_path):
    roster = json.loads(
        (REPO_ROOT / "guests" / "development_guests.json").read_text(encoding="utf-8")
    )
    custom = tmp_path / "custom_guests.json"
    custom.write_text(json.dumps(roster[:1]), encoding="utf-8")
    inventory = make_inventory()
    inventory[0]["roles"] = {PROVISION_ROLE: {"guests_file": str(custom)}}

    vars_set = resolve_vars(DevHostsProvisionVars, PROVISION_ROLE, inventory)

    assert vars_set[NODE_NAME].guests_file == str(custom)
    items = list(provision_wave(vars_set)(Host(name=NODE_NAME, family="Ubuntu")))
    assert {item.kwargs["vmid"] for item in items} == {GUESTS[0].vmid}


def test_inventory_role_variables_select_guests_reseed_and_teardown():
    inventory = make_inventory()
    inventory[0]["roles"] = {
        PROVISION_ROLE: {
            "guests_file": str(REPO_ROOT / "guests" / "development_guests.json"),
            "present": False,
            "reseed": True,
            "guests": ["dev-alma10"],
        }
    }
    vars_set = resolve_vars(DevHostsProvisionVars, PROVISION_ROLE, inventory)
    host_vars = vars_set[NODE_NAME]
    assert host_vars.present is False
    assert host_vars.reseed is True
    assert host_vars.guests == ("dev-alma10",)


def test_override_takes_precedence_over_inventory_role_variables():
    inventory = make_inventory()
    inventory[0]["roles"] = {
        PROVISION_ROLE: {
            "guests_file": str(REPO_ROOT / "guests" / "development_guests.json"),
            "present": False,
            "guests": ["dev-alma10"],
        }
    }
    vars_set = resolve_vars(
        DevHostsProvisionVars,
        PROVISION_ROLE,
        inventory,
        overrides={"present": True, "guests": ("dev-ubuntu26",)},
    )
    host_vars = vars_set[NODE_NAME]
    assert host_vars.present is True
    assert host_vars.guests == ("dev-ubuntu26",)


@pytest.mark.parametrize(
    "guests",
    [
        ("dev-nope",),
        ("dev-alma10", "bogus"),
        ("",),
    ],
)
def test_unknown_guest_name_is_rejected_at_resolve_time(guests):
    inventory = make_inventory()
    inventory[0]["roles"] = {
        PROVISION_ROLE: {
            "guests_file": "guests/development_guests.json",
            "guests": list(guests),
        }
    }
    with pytest.raises(ValidationError):
        resolve_vars(DevHostsProvisionVars, PROVISION_ROLE, inventory)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("present", "maybe"),
        ("present", None),
        ("reseed", "maybe"),
        ("reseed", None),
    ],
)
def test_invalid_boolean_role_variable_is_rejected_at_resolve_time(field, value):
    inventory = make_inventory()
    inventory[0]["roles"] = {
        PROVISION_ROLE: {"guests_file": "guests/development_guests.json", field: value}
    }
    with pytest.raises(ValidationError):
        resolve_vars(DevHostsProvisionVars, PROVISION_ROLE, inventory)


@pytest.mark.parametrize("family", ["RedHat", "Alpine", "Archlinux"])
def test_unsupported_family_returns_before_first_yield(family):
    deploy = provision_wave(
        provision_vars(make_inventory(), guests=("dev-alma10",))
    )
    host = Host(name=NODE_NAME, family=family) if family != "Archlinux" else Host(
        name="other", family="Archlinux"
    )
    assert list(deploy(host)) == []


def test_guest_macs_and_vmids_bind_the_inventory_addresses():
    assert [provision_module.octet(guest.mac) for guest in GUESTS] == [
        guest.vmid for guest in GUESTS
    ]
