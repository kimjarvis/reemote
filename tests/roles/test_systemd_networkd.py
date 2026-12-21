# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``systemd_networkd`` role.

The role is library code, so it is imported (``from reemote.roles import
systemd_networkd``) and replayed against ``SimulatedHost`` through the real wave
driver: ``run_waves(inventory, systemd_networkd(v), host_factory=...)``. Two
assertions carry the migration's claims, exactly as in the ``test_apache.py``
precedent:

* **convergence** -- run the role, then run it again against the same persistent
  hosts, and the second pass reports no change anywhere. The unit writes are
  content-idempotent (``network_unit`` compares bytes against
  ``NetworkdUnitFile``), so the converged rerun also proves the handler gate: the
  ``configure done`` checkpoint notifies nobody, so the whole handler wave holds
  nothing.
* **handler gating** -- the ``Update initramfs`` container probe is a real
  barrier whose exit is data: answering a container type skips the command,
  answering ``none`` (or empty) runs it.

Seeding choices, none of them a bridge:

* the simulated apt/dnf install records package names only, so the directory and
  the unit files are whatever the role's own writes make them -- there is no
  post-install state to seed.
* the container probe and the escalated ``update-initramfs``/``dracut`` command
  ride the first-class action seam: ``make_hosts`` plants their canned
  ``{exit_status, stdout, stderr}`` records in ``host.shell_results`` and
  ``host.ran_shells`` is what the exactly-once assertions read.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.roles import SystemdNetworkdVars, systemd_networkd
from reemote.roles.systemd_networkd import (
    ANSIBLE_MANAGED,
    CONTAINER_PROBE,
    NETDEV_NAME,
    PACKAGE_NAME,
    REDHAT_PACKAGES,
    RESOLVED_NAME,
    RESOLVED_PATH,
    UBUNTU_PACKAGES,
    UDEV_TRIGGER_OVERRIDE,
    _cidr,
    named_netdevs,
    named_networks,
    render_link,
    render_netdev,
    render_network,
    render_resolved,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from tests.simulated_host import SimulatedHost

NETWORK_DIR = "/etc/systemd/network"
UBUNTU_UPDATE = "sudo /usr/sbin/update-initramfs -u"
REDHAT_DRACUT = "sudo dracut -f"

#: The stable request names the base inventory's default path emits, in wave order.
UBUNTU_INSTALL_NAMES = ("Update apt cache", PACKAGE_NAME)
DIRECTORY_NAME = "Create systemd-networkd directory"
# ``filename`` is a base name (the role's tasks append the ``.netdev``/``.link``/
# ``.network`` suffix), so the netdev entry sets ``50-br0`` and the unit lands at
# ``50-br0.netdev``.
NETDEV_FILE = "50-br0"
NETDEV_REQUEST = NETDEV_NAME.format(filename=f"{NETDEV_FILE}.netdev")
NETDEV_PATH = f"{NETWORK_DIR}/{NETDEV_FILE}.netdev"


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one Ubuntu target, one Alpine host to be skipped.

    The role variables ride on the entry's ``roles`` mapping under
    ``"systemd_networkd"``, written with the model's bare field names. The base
    entry exercises a fixed-filename netdev and a resolved DNS line; ``networks``
    (which would add a ``.link`` and so the initramfs barrier) is left empty so
    the base tests stay two waves deep. The skipped host is Alpine, a third
    family outside both targets, so it proves the guard.
    """
    entry: dict[str, Any] = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {
            "systemd_networkd": {
                "netdevs": [
                    {
                        "filename": NETDEV_FILE,
                        "NetDev": {"Name": "br0", "Kind": "bridge"},
                        "Bridge": {"VLANFiltering": "yes"},
                    }
                ],
                "resolved": {"DNS": "9.9.9.9"},
            },
        },
    }
    entry["roles"]["systemd_networkd"].update(overrides)
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
        },
    ]


def make_redhat_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A one-host RedHat inventory mirroring the Ubuntu entry (resolved set)."""
    entry: dict[str, Any] = {
        "host": "rocky",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {
            "systemd_networkd": {
                "netdevs": [
                    {
                        "filename": NETDEV_FILE,
                        "NetDev": {"Name": "br0", "Kind": "bridge"},
                    }
                ],
                # RedHat's ``_systemd_resolved_available`` is false, so this
                # mapping is bound but writes nothing (the D6/family gate).
                "resolved": {"DNS": "9.9.9.9"},
            },
        },
    }
    entry["roles"]["systemd_networkd"].update(overrides)
    return [entry]


def seed_bash(host: SimulatedHost) -> None:
    """Pre-state for the initramfs barrier so a full-apply test never blocks.

    The probe answers ``none`` (a non-container host), so the escalated command
    runs; both keys are seeded even when the base inventory writes no ``.link``
    and so never reaches them -- an unused seed is harmless.
    """
    host.shell_results[CONTAINER_PROBE] = {
        "exit_status": 0,
        "stdout": "none\n",
        "stderr": "",
    }
    for command in (UBUNTU_UPDATE, REDHAT_DRACUT):
        host.shell_results[command] = {"exit_status": 0, "stdout": "", "stderr": ""}


def make_hosts(inventory: list[dict[str, Any]]) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded target.

    Only the target-family entries get their stores cleared (packages empty, so
    the install changes) and their action shells seeded; the Alpine host keeps its
    stock stores so an accidental request on it is caught.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") == "Ubuntu":
            host.apt_packages = {}
            host.apt_update_stamp = None
        elif entry.get("family") == "RedHat":
            host.packages = {}
        else:
            hosts[host.name] = host
            continue
        host.services = {}
        host.enabled_services = set()
        seed_bash(host)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts."""
    v = resolve_vars(SystemdNetworkdVars, "systemd_networkd", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, systemd_networkd(v), host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any, host: str | None = None) -> list[Any]:
    """Every changed log entry of one pass (optionally filtered by host)."""
    return [
        entry
        for entry in report.merged().log
        if entry.changed and (host is None or entry.host == host)
    ]


def entry_names(report: Any, host: str) -> list[str]:
    """Every log entry name attributed to *host*, in order."""
    return [entry.name for entry in report.merged().log if entry.host == host]


def entry_named(report: Any, name: str, host: str = "ubuntu") -> Any:
    """The one log entry with *name* on *host*."""
    return next(
        entry for entry in report.merged().log if entry.name == name and entry.host == host
    )


def host_records(report: Any, host: str) -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


def barriers(report: Any, host: str = "ubuntu") -> list[Any]:
    """The barrier objects *host* parked on, in wave order."""
    return [record.barrier for record in host_records(report, host) if record.barrier]


def waves(report: Any, host: str = "ubuntu") -> list[int]:
    """The distinct wave numbers *host* emitted records in."""
    return sorted({record.wave for record in host_records(report, host)})


def request_kwargs(report: Any, name: str) -> dict:
    """The forwarded keyword arguments of the one planned request called *name*."""
    record = next(
        record
        for record in report.records
        if record.planned is not None and record.planned.request.name == name
    )
    return record.planned.request.kwargs


# --- the pure renderers ------------------------------------------------------


def test_cidr_folds_netmask_to_prefix():
    assert _cidr("192.0.2.5", "255.255.255.0") == "192.0.2.5/24"
    assert _cidr("192.0.2.5", 24) == "192.0.2.5/24"
    assert _cidr("192.0.2.5/16", None) == "192.0.2.5/16"
    assert _cidr("192.0.2.5", None) == "192.0.2.5"
    assert _cidr("192.0.2.5/", None) == "192.0.2.5"


def test_render_netdev_emits_every_section():
    v = resolve_vars(
        SystemdNetworkdVars,
        "systemd_networkd",
        [
            {
                "host": "h",
                "family": "Ubuntu",
                "connection": {"address": "192.0.2.1"},
                "roles": {
                    "systemd_networkd": {
                        "netdevs": [
                            {
                                "filename": NETDEV_FILE,
                                "NetDev": {"Name": "br0", "Kind": "bridge"},
                                "Bridge": {"VLANFiltering": "yes"},
                            }
                        ]
                    }
                },
            }
        ],
    )["h"]
    spec = v.netdevs[0]
    text = render_netdev(spec)
    assert text.startswith(f"{ANSIBLE_MANAGED}\n")
    assert "[NetDev]\nName=br0\nKind=bridge\n" in text
    assert "[Bridge]\nVLANFiltering=yes\n" in text
    # exactly one trailing newline
    assert text.endswith("yes\n") and not text.endswith("\n\n")


def test_render_network_address_gateway_and_flags():
    from reemote.roles.systemd_networkd import NetworkSpec

    spec = NetworkSpec.model_validate(
        {
            "interface": "eth0",
            "address": "192.0.2.5",
            "netmask": "255.255.255.0",
            "gateway": "192.0.2.1",
            "mtu": 1500,
            "ipforward": True,
            "dns": ["9.9.9.9", "8.8.8.8"],
        }
    )
    text = render_network(spec)
    assert "[Match]\nName=eth0\n" in text
    assert "Address=192.0.2.5/24\n" in text
    assert "Gateway=192.0.2.1\n" in text
    assert "IPForward=yes\n" in text
    assert "DNS=9.9.9.9\nDNS=8.8.8.8\n" in text
    assert "MTUBytes=1500\n" in text


def test_render_network_dhcp_scalar():
    from reemote.roles.systemd_networkd import NetworkSpec

    spec = NetworkSpec.model_validate({"interface": "eth0", "address": "dhcp", "usedns": True})
    text = render_network(spec)
    assert "[Network]\nDHCP=yes\n" in text
    assert "[DHCP]\nUseDNS=yes\nUseNTP=yes\nRouteMetric=20\n" in text


def test_render_resolved_has_no_header():
    text = render_resolved((("DNS", "9.9.9.9"), ("Domains", "example.com")))
    assert text == "[Resolve]\nDNS=9.9.9.9\nDomains=example.com\n"


def test_named_files_keep_explicit_and_index_auto_names():
    from reemote.roles.systemd_networkd import NetdevSpec, NetworkSpec

    netdevs = (
        NetdevSpec.model_validate({"filename": "90-fixed", "NetDev": {"Name": "x"}}),
        NetdevSpec.model_validate({"NetDev": {"Name": "br0", "Kind": "bridge"}}),
        NetdevSpec.model_validate({"NetDev": {"Name": "vlan7", "Kind": "vlan"}}),
    )
    named = named_netdevs(netdevs, "general")
    assert [base for base, _ in named] == [
        "90-fixed",
        "0-general-br0",
        "1-general-vlan7",
    ]

    networks = (
        NetworkSpec.model_validate({"interface": "eth9", "filename": "60-keep"}),
        NetworkSpec.model_validate({"interface": "eth0"}),
    )
    assert [base for base, _ in named_networks(networks, "general")] == [
        "60-keep",
        "0-general-eth0",
    ]


def test_render_link_carries_mtu_and_defaults():
    from reemote.roles.systemd_networkd import NetworkSpec

    spec = NetworkSpec.model_validate({"interface": "eth0", "mtu": 9000})
    text = render_link(spec, (("MACAddressPolicy", "persistent"),))
    assert "[Match]\nOriginalName=eth0\n" in text
    assert "MTUBytes=9000\n" in text
    assert "MACAddressPolicy=persistent\n" in text


# --- the first pass really deploys the role ----------------------------------


async def test_first_pass_installs_and_writes_units():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # The apt pair runs and the family packages land.
    assert set(UBUNTU_PACKAGES) <= set(host.apt_packages)
    assert host.apt_update_stamp is not None

    # The directory is created.
    assert NETWORK_DIR in host.directory_stats

    # The netdev file is written under /etc/systemd/network with the header.
    content = host.remote_files[NETDEV_PATH].decode("utf-8")
    assert content.startswith(f"{ANSIBLE_MANAGED}\n")
    assert "[NetDev]\nName=br0\nKind=bridge\n" in content
    assert host.file_stats[NETDEV_PATH]["mode"] == 644

    # The resolved config is written outside the network dir (D6).
    assert host.remote_files[RESOLVED_PATH] == b"[Resolve]\nDNS=9.9.9.9\n"

    # The service handler started and enabled the required units.
    assert host.services["dbus.service"] == "active"
    assert host.services["systemd-udevd.service"] == "active"
    assert host.services["systemd-udev-trigger.service"] == "active"
    assert {"dbus.service", "systemd-udevd.service"} <= host.enabled_services

    # The resolved change queued the resolved restart handler.
    assert entry_named(report, "Restart systemd-resolved (handler)").changed
    assert host.services["systemd-resolved.service"] == "active"

    # The notifying writes are the changed entries; the checkpoint found one host.
    assert "configure done → 1 host notified" in report.tree(show_commands=True)
    for name in (*UBUNTU_INSTALL_NAMES, DIRECTORY_NAME, RESOLVED_NAME, NETDEV_REQUEST):
        assert name in entry_names(report, "ubuntu")
        assert entry_named(report, name).changed


async def test_one_stream_is_two_waves_when_no_link_changes():
    """configure → checkpoint → handlers, with no initramfs barrier (no .link)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert [type(b).__name__ for b in barriers(report)] == ["CheckpointRequest"]
    assert waves(report) == [0, 1]


async def test_reload_is_never_chained():
    """Every network_unit request is asked with reload=False (D7)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, NETDEV_REQUEST)["reload"] is False


# --- the family guard --------------------------------------------------------


async def test_off_target_host_emits_nothing():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert host_records(report, "web1") == []
    assert [e for e in report.merged().log if e.host == "web1"] == []
    assert hosts["web1"].remote_files == {}
    assert hosts["web1"].services == {}
    assert hosts["web1"].ran_shells == []


# --- the RedHat family -------------------------------------------------------


async def test_redhat_first_pass_uses_dnf_and_skips_resolved():
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    # dnf installs the EL package set; apt is never touched (no update request).
    assert set(REDHAT_PACKAGES) <= set(host.packages)
    assert host.apt_packages == {}
    assert "Update apt cache" not in entry_names(report, "rocky")

    # resolved_available is false on RedHat, so the resolved mapping writes nothing.
    assert RESOLVED_PATH not in host.remote_files
    assert RESOLVED_NAME not in entry_names(report, "rocky")

    # The netdev write still lands and the service handler still fires.
    assert host.remote_files[NETDEV_PATH].decode("utf-8").startswith(f"{ANSIBLE_MANAGED}\n")
    assert entry_named(report, NETDEV_REQUEST, "rocky").changed
    assert host.services["dbus.service"] == "active"


def make_redhat_hosts(inventory: list[dict[str, Any]]) -> dict[str, SimulatedHost]:
    return make_hosts(inventory)


async def test_redhat_run_networkd_restarts_and_cleans_el_override():
    """run_networkd=True unblocks the gated restart handlers and the EL cleanup."""
    inventory = make_redhat_inventory(run_networkd=True, networks=[{"interface": "eth0"}])
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert entry_named(report, "Restart systemd-networkd (handler)", "rocky").changed
    assert entry_named(report, "Restart systemd-udev (handler)", "rocky").changed
    # The EL systemd-udev-trigger override removal is a RedHat-only file task.
    cleanup = request_kwargs(report, "Clean-up systemd-udev override for EL (handler)")
    assert cleanup["path"] == UDEV_TRIGGER_OVERRIDE
    assert cleanup["present"] is False


# --- the link write pulls in the initramfs barrier ---------------------------


async def test_link_change_runs_initramfs_on_a_non_container():
    inventory = make_inventory(networks=[{"interface": "eth0", "address": "dhcp"}])
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # A .link write queues the initramfs handler; its container probe barrier
    # opens a wave, and answering "none" runs the escalated command.
    assert f"{NETWORK_DIR}/0-general-eth0.link" in host.remote_files
    assert [type(b).__name__ for b in barriers(report)] == [
        "CheckpointRequest",
        "ActionRequest",
        "ActionRequest",
    ]
    assert host.ran_shells == [CONTAINER_PROBE, UBUNTU_UPDATE]


async def test_container_probe_skips_the_initramfs_command():
    """A container answer (D2) parks the probe wave but runs no command."""
    inventory = make_inventory(networks=[{"interface": "eth0", "address": "dhcp"}])
    hosts = make_hosts(inventory)
    hosts["ubuntu"].shell_results[CONTAINER_PROBE] = {
        "exit_status": 0,
        "stdout": "docker\n",
        "stderr": "",
    }
    await run_role(inventory, hosts)

    assert hosts["ubuntu"].ran_shells == [CONTAINER_PROBE]


# --- convergence -------------------------------------------------------------


async def test_second_pass_changes_nothing():
    inventory = make_inventory(networks=[{"interface": "eth0", "address": "dhcp"}])
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    # The converged rerun notifies nobody, so the handler wave -- initramfs
    # included -- holds nothing: no probe barrier, no command.
    assert "configure done → 0 hosts notified" in second.tree(show_commands=True)
    assert hosts["ubuntu"].ran_shells == [CONTAINER_PROBE, UBUNTU_UPDATE]


async def test_dry_preview_stops_at_the_checkpoint():
    """A dry pass plans the configure wave and never reads the report."""
    inventory = make_inventory(networks=[{"interface": "eth0", "address": "dhcp"}])
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]

    report = await run_role(inventory, hosts, dry=True)

    assert report.merged().log == []
    assert host.ran_shells == []
    assert host.apt_packages == {}
    assert NETDEV_PATH not in host.remote_files
    assert host.services == {}


# --- the variables -----------------------------------------------------------


async def test_inert_variables_still_bind():
    """The four scoped-out knobs bind, and change no request."""
    inventory = make_inventory(
        interface_cleanup=True,
        disable_network_manager=True,
        repos=[{"baseurl": "http://example.invalid/x"}],
        package_repos_keys=[{"id": "nope"}],
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    # Nothing about the output changes: still the netdev + directory + resolved +
    # apt pair and the service handlers.
    assert RESOLVED_PATH in hosts["ubuntu"].remote_files
    assert entry_named(report, NETDEV_REQUEST).changed
    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_packages_override_replaces_the_family_constant():
    inventory = make_inventory(packages=["custom-netd"])
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, PACKAGE_NAME)["packages"] == ("custom-netd",)


async def test_unknown_variable_key_raises():
    inventory = make_inventory()
    inventory[0]["roles"]["systemd_networkd"]["netddevs"] = []  # a spelling mistake
    with pytest.raises(RoleVarsError, match="is not a variable"):
        resolve_vars(SystemdNetworkdVars, "systemd_networkd", inventory)


async def test_bad_network_shape_raises():
    inventory = make_inventory()
    # NetworkSpec requires ``interface``; a network entry without it is rejected
    # by pydantic (a ValidationError, which is a ValueError).
    inventory[0]["roles"]["systemd_networkd"]["networks"] = [{"address": "dhcp"}]
    with pytest.raises(ValidationError):
        resolve_vars(SystemdNetworkdVars, "systemd_networkd", inventory)
