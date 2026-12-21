# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``netplan`` role (design doc section 17.7, T5).

The role is replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, netplan(v), host_factory=...)``. Two claims carry the
migration, one per recovery mode:

* **recovery mode** (the default) is structurally non-convergent on two
  transient records -- the cloud-init backup is created and cleaned up on
  every pass, exactly as upstream's ``block`` did -- so the rerun claim here
  is narrower: the second pass changes *only* those two transients, touches
  no netplan command, and queues no handler.
* **no-recovery mode** carries the apache-style full claim:
  ``changed_entries(second) == []``, because the content-idempotent
  ``netplan.config`` request no-ops and the checkpoint then selects nobody.

The handler-gating claim is the recovery-mode one: the ``sudo netplan
generate``/``sudo netplan apply`` barriers run only on the pass whose
``checkpoint("configure done")`` found ``Configure netplan`` changed.

Seeding choices, none of them a bridge:

* the two handler commands ride the first-class action seam: ``seed()``
  plants their ``"sudo netplan …"`` renderings in ``host.shell_results`` and
  ``host.ran_shells`` is what the exactly-once/never-on-rerun assertions read.
* ``WaitForConnection`` polls the real ``Host.connect``, so the autouse
  fixture replaces it with a no-op: a wait always succeeds immediately,
  which is the offline model of "connectivity held".
* the cloud-init file is seeded as a root-owned ``0600`` triple
  (``remote_files``/``existing_files``/``file_stats``); the netplan seams
  read ``remote_files`` back, so the config write converges without help.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.roles import NetplanVars, netplan
from reemote.roles.netplan import (
    APPLY_COMMAND,
    BACKUP_NAME,
    CLEANUP_NAME,
    CLOUD_INIT_BACKUP,
    CLOUD_INIT_FILE,
    CONFIG_NAME,
    EPEL_PACKAGES,
    GENERATE_COMMAND,
    REDHAT_NETPLAN_PACKAGES,
    UBUNTU_NETPLAN_PACKAGES,
    deep_merge,
    default_configuration,
    render_configuration,
)
from reemote.rolevars import resolve_vars
from tests.simulated_host import SimulatedHost

CONFIG_PATH = "/etc/netplan/ansible-config.yaml"
NETPLAN_DIR = "/etc/netplan"
SYSCTL_CONF = "/etc/sysctl.conf"

#: The keys the elevated ``act(Shell, sudo=True)`` barriers render to (the
#: ``test_apache.py`` ``GENCERTS_SHELL`` precedent).
GENERATE_SHELL = f"sudo {GENERATE_COMMAND}"
APPLY_SHELL = f"sudo {APPLY_COMMAND}"

CLOUD_INIT_TEXT = (
    b"network:\n  version: 2\n  ethernets:\n    enp0s3:\n      dhcp4: true\n"
)

INSTALL_NAME = "Install netplan"
EPEL_NAME = "Install EPEL release"
NM_NAME = "Install network-manager when used as renderer"
SYSCTL_NAME = "Set ipv4_forward"
APPLY_HANDLER_NAME = "Applying Netplan Configuration (handler)"

ETHERNETS_CONFIG = {"network": {"ethernets": {"enp0s3": {"dhcp4": True}}}}


@pytest.fixture(autouse=True)
def _offline_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every connectivity wait succeed at once.

    ``WaitForConnection`` polls the real ``Host.connect``; the no-op stands in
    for a host whose SSH never dropped.
    """

    async def fake_connect(self: SimulatedHost) -> None:
        return None

    monkeypatch.setattr(SimulatedHost, "connect", fake_connect)


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one Ubuntu target, one Alpine host to be skipped.

    The role variables ride the entry's ``roles.netplan`` mapping under the
    model's bare field names (the ``test_apache.py`` convention); the base
    entry carries a plain dhcp4 configuration, so every test starts on the
    role's default path and steers one knob with *overrides*.
    """
    entry: dict[str, Any] = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"netplan": {"configuration": ETHERNETS_CONFIG}},
    }
    entry["roles"]["netplan"].update(overrides)
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
        },
    ]


def seed(
    host: SimulatedHost,
    *,
    cloud_init: bool = True,
    generate_exit: int = 0,
    apply_exit: int = 0,
) -> None:
    """Pre-state: a stock Ubuntu machine with netplan not yet installed.

    ``/etc`` and ``/etc/netplan`` exist (cloud-init's doing), the cloud-init
    netplan file is the root-owned ``0600`` original, and the two handler
    commands answer with the exits the test asked for.
    """
    host.apt_packages = {}
    host.directory_stats = {
        "/etc": {"mode": 755, "user": "root", "group": "root"},
        NETPLAN_DIR: {"mode": 755, "user": "root", "group": "root"},
    }
    if cloud_init:
        host.remote_files = {CLOUD_INIT_FILE: CLOUD_INIT_TEXT}
        host.existing_files = {CLOUD_INIT_FILE}
        host.file_stats = {
            CLOUD_INIT_FILE: {
                "user": "root",
                "group": "root",
                "mode": 600,
                "size": len(CLOUD_INIT_TEXT),
            }
        }
    host.shell_results[GENERATE_SHELL] = {
        "exit_status": generate_exit,
        "stdout": "",
        "stderr": "parse error on line 3" if generate_exit else "",
    }
    host.shell_results[APPLY_SHELL] = {
        "exit_status": apply_exit,
        "stdout": "",
        "stderr": "connection would be lost" if apply_exit else "",
    }
    host.services = {}
    host.enabled_services = set()


def make_hosts(inventory: list[dict[str, Any]], **kwargs: Any) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeding Ubuntu."""
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") == "Ubuntu":
            seed(host, **kwargs)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts."""
    v = resolve_vars(NetplanVars, "netplan", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, netplan(v), host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_named(report: Any, name: str, host: str = "ubuntu") -> Any:
    """The one log entry with *name* on *host*."""
    return next(
        entry
        for entry in report.merged().log
        if entry.name == name and entry.host == host
    )


def host_records(report: Any, host: str = "ubuntu") -> list[Any]:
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


def written_config(host: SimulatedHost) -> str:
    """What the role wrote to the managed netplan file."""
    return host.remote_files[CONFIG_PATH].decode("utf-8")


# --- the pure helpers ----------------------------------------------------------


def test_default_configuration_renderer_gate():
    """``netplan_renderer`` adds ``network.renderer`` only when set."""
    assert default_configuration(None) == {"network": {"version": 2}}
    assert default_configuration("NetworkManager") == {
        "network": {"version": 2, "renderer": "NetworkManager"}
    }


def test_deep_merge_matches_recursive_combine():
    """Mappings merge in place; scalars and lists replace wholesale."""
    base = {"network": {"version": 2, "renderer": "networkd"}}
    override = {
        "network": {
            "version": 3,
            "ethernets": {"enp0s3": {"dhcp4": True}},
        }
    }
    merged = deep_merge(base, override)
    assert merged == {
        "network": {
            "version": 3,
            "renderer": "networkd",
            "ethernets": {"enp0s3": {"dhcp4": True}},
        }
    }
    assert "ethernets" not in base["network"]  # inputs untouched


def test_render_configuration_round_trip_and_empty():
    """The rendered YAML *is* the deep-merged document; ``{}`` renders nothing."""
    rendered = render_configuration(
        NetplanVars(renderer="networkd", configuration=ETHERNETS_CONFIG)
    )
    from reemote.roles._render import yaml

    assert yaml.safe_load(rendered) == {
        "network": {
            "ethernets": {"enp0s3": {"dhcp4": True}},
            "renderer": "networkd",
            "version": 2,
        }
    }
    assert render_configuration(NetplanVars()) is None


def test_vars_validation():
    """D5: the assert task and the ``.yaml`` requirement are up-front validation."""
    with pytest.raises(ValidationError, match="must have 'network' as root key"):
        NetplanVars(configuration={"ethernets": {}})
    with pytest.raises(ValidationError, match="must end in .yaml"):
        NetplanVars(config_file="/etc/netplan/ansible-config.yml")


# --- the default (recovery) stream ---------------------------------------------


async def test_first_pass_installs_backs_up_writes_and_applies():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert "netplan.io" in host.apt_packages
    assert request_kwargs(report, INSTALL_NAME)["packages"] == UBUNTU_NETPLAN_PACKAGES
    assert written_config(host) == render_configuration(
        resolve_vars(NetplanVars, "netplan", inventory)["ubuntu"]
    )
    # The transient backup is created in wave 1 and cleaned up after the wait.
    assert CLOUD_INIT_BACKUP not in host.remote_files
    assert host.remote_files[CLOUD_INIT_FILE] == CLOUD_INIT_TEXT

    # The recovery-mode barriers: the backup gate, the configure checkpoint,
    # then the generate/apply/wait actions of a notified, successful pass.
    assert [type(b).__name__ for b in barriers(report)] == [
        "FactRequest",
        "CheckpointRequest",
        "ActionRequest",
        "ActionRequest",
        "ActionRequest",
    ]
    assert host.ran_shells == [GENERATE_SHELL, APPLY_SHELL]

    assert [e.name for e in changed_entries(report)] == [
        INSTALL_NAME,
        BACKUP_NAME,
        CONFIG_NAME,
        CLEANUP_NAME,
    ]
    assert "configure done → 1 host notified" in report.tree(show_commands=True)


async def test_rerun_only_repeats_the_transient_backup_pair():
    """The recovery-mode convergence claim (see the module docstring).

    The config no-ops, so the checkpoint selects nobody: no ``netplan``
    command runs again. The backup/cleanup pair is the role's own
    per-pass snapshot -- upstream reported both as changed on every run too.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    second = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert [e.name for e in changed_entries(second)] == [BACKUP_NAME, CLEANUP_NAME]
    assert [type(b).__name__ for b in barriers(second)] == [
        "FactRequest",
        "CheckpointRequest",
        "ActionRequest",
    ]
    assert host.ran_shells == [GENERATE_SHELL, APPLY_SHELL]  # pass 1's, only
    # The tree's notified count is the wave's *any-change* summary -- the
    # transient backup still shows there. The role's own gate is CONFIG_NAME,
    # and the absent third-wave actions above are what prove it selected nobody.
    assert "configure done \u2192 1 host notified" in second.tree(show_commands=True)

    third = await run_role(inventory, hosts)
    assert [e.name for e in changed_entries(third)] == [BACKUP_NAME, CLEANUP_NAME]


async def test_missing_cloud_init_drops_the_backup_waves():
    """The ``fact(FileExists)`` gate: no cloud-init file, no backup/cleanup."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, cloud_init=False)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert [e.name for e in changed_entries(report)] == [
        INSTALL_NAME,
        CONFIG_NAME,
    ]
    assert [type(b).__name__ for b in barriers(report)] == [
        "FactRequest",
        "CheckpointRequest",
        "ActionRequest",
        "ActionRequest",
        "ActionRequest",  # generate, apply, then the recovery wait
    ]
    assert CLOUD_INIT_BACKUP not in host.remote_files


async def test_dry_preview_parks_at_the_backup_barrier():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)
    host = hosts["ubuntu"]

    assert report.merged().log == []
    assert host.apt_packages == {}
    assert CONFIG_PATH not in host.remote_files
    assert host.ran_shells == []
    assert "unknown until run" in report.tree(show_commands=True)


# --- the rollback branch --------------------------------------------------------


async def test_apply_failure_restores_and_removes_then_raises():
    """The rescue deploy runs, then the body raises the ``fail`` task's text.

    The exception escapes ``run_waves``, so the proof is the host's state:
    the failed config is gone, the cloud-init original is intact, and the
    cleanup never ran (the backup is still on disk).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory, apply_exit=1)
    host = hosts["ubuntu"]

    with pytest.raises(ValueError, match="Rollback successful but configuration"):
        await run_role(inventory, hosts)

    assert CONFIG_PATH not in host.remote_files
    assert host.remote_files[CLOUD_INIT_FILE] == CLOUD_INIT_TEXT
    assert CLOUD_INIT_BACKUP in host.remote_files
    # generate, the failed apply, then the rollback's re-apply.
    assert host.ran_shells == [GENERATE_SHELL, APPLY_SHELL, APPLY_SHELL]


async def test_generate_failure_skips_the_apply_and_rolls_back():
    inventory = make_inventory()
    hosts = make_hosts(inventory, generate_exit=1)
    host = hosts["ubuntu"]

    with pytest.raises(ValueError, match="Network configuration failed"):
        await run_role(inventory, hosts)

    # The apply handler never ran; only the rollback's re-apply did.
    assert host.ran_shells == [GENERATE_SHELL, APPLY_SHELL]
    assert CONFIG_PATH not in host.remote_files


# --- the no-recovery stream ------------------------------------------------------


async def test_no_recovery_converges_completely():
    """``enable_recovery: false``: the plain checkpoint-gated handler idiom."""
    inventory = make_inventory(enable_recovery=False)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert [e.name for e in changed_entries(report)] == [
        INSTALL_NAME,
        CONFIG_NAME,
        APPLY_HANDLER_NAME,
    ]
    # No fact gate, no action barriers: the generate ran inline in the config
    # request, and the apply was a request of the handler wave.
    assert [type(b).__name__ for b in barriers(report)] == ["CheckpointRequest"]
    assert hosts["ubuntu"].ran_shells == []  # inline command, not an act seam

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert "configure done → 0 hosts notified" in second.tree(show_commands=True)


async def test_apply_false_skips_the_apply_on_both_modes():
    """``netplan_apply`` gates the apply handler only, never the generate."""
    inventory = make_inventory(apply=False)
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    assert hosts["ubuntu"].ran_shells == [GENERATE_SHELL]  # recovery: generate only

    inventory = make_inventory(apply=False, enable_recovery=False)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    ordered = [e.name for e in report.merged().log if e.host == "ubuntu"]
    assert APPLY_HANDLER_NAME not in ordered
    assert hosts["ubuntu"].ran_shells == []  # the inline generate still ran


# --- the variable-driven branches -------------------------------------------------


async def test_renderer_installs_network_manager_and_names_it():
    inventory = make_inventory(renderer="NetworkManager")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert request_kwargs(report, NM_NAME)["packages"] == ("network-manager",)
    assert "renderer: NetworkManager" in written_config(host)


async def test_packages_variable_replaces_the_family_default():
    inventory = make_inventory(packages=["netplan.io", "some-plugin"])
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_NAME)["packages"] == (
        "netplan.io",
        "some-plugin",
    )


async def test_tunnels_set_ipv4_forward_and_converge():
    inventory = make_inventory(
        configuration={"network": {"tunnels": {"wg0": {}}, "version": 2}}
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert entry_named(report, SYSCTL_NAME).changed
    assert host.sysctls["net.ipv4.ip_forward"] == 1
    assert SYSCTL_CONF in host.remote_files  # persisted, the ansible.posix default

    second = await run_role(inventory, hosts)
    assert [e.name for e in changed_entries(second)] == [BACKUP_NAME, CLEANUP_NAME]


async def test_enabled_false_emits_nothing():
    """The ``netplan_enabled`` switch joins the family guard at the top (D1)."""
    inventory = make_inventory(enabled=False)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert host_records(report, "ubuntu") == []
    assert hosts["ubuntu"].ran_shells == []


async def test_check_install_false_skips_only_the_packages():
    inventory = make_inventory(check_install=False)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    ordered = [e.name for e in report.merged().log if e.host == "ubuntu"]
    assert INSTALL_NAME not in ordered
    assert CONFIG_NAME in ordered
    assert hosts["ubuntu"].apt_packages == {}


async def test_off_target_host_emits_nothing():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    skipped = hosts["web1"]
    assert host_records(report, "web1") == []
    assert skipped.remote_files == {}
    assert skipped.apt_packages == {}
    assert skipped.ran_shells == []


async def test_inert_variables_change_nothing():
    """D8: the out-of-scope knobs bind, and provably emit no request."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    baseline = await run_role(inventory, hosts)

    inventory = make_inventory(
        remove_existing=True,
        backup_existing=True,
        blacklist_e1000e=True,
        enable_nic_watchdog=True,
        pri_domain="other.example",
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert report.tree(show_commands=True) == baseline.tree(show_commands=True)


# --- the RedHat family -------------------------------------------------------------


def make_redhat_inventory(**overrides: Any) -> list[dict[str, Any]]:
    entry: dict[str, Any] = {
        "host": "rocky",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"netplan": {"configuration": ETHERNETS_CONFIG}},
    }
    entry["roles"]["netplan"].update(overrides)
    return [entry]


def make_redhat_hosts(
    inventory: list[dict[str, Any]], **kwargs: Any
) -> dict[str, SimulatedHost]:
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        seed(host, **kwargs)
        host.packages = {}
        host.apt_packages = {}
        hosts[host.name] = host
    return hosts


async def test_redhat_installs_netplan_through_epel():
    """The role's RedHat ordering: epel-release first, update on second."""
    inventory = make_redhat_inventory(renderer="NetworkManager")
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    assert set(EPEL_PACKAGES) <= set(host.packages)
    assert set(REDHAT_NETPLAN_PACKAGES) <= set(host.packages)
    assert "network-manager" not in host.packages
    assert "NetworkManager" in host.packages
    assert host.apt_packages == {}  # apt is never touched

    assert request_kwargs(report, INSTALL_NAME)["update"] is True
    ordered = [e.name for e in report.merged().log if e.host == "rocky"]
    assert ordered.index(EPEL_NAME) < ordered.index(INSTALL_NAME)


async def test_redhat_recovery_rollback_matches_ubuntu():
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory, apply_exit=1)
    host = hosts["rocky"]

    with pytest.raises(ValueError, match="Network configuration failed"):
        await run_role(inventory, hosts)

    assert CONFIG_PATH not in host.remote_files
    assert host.remote_files[CLOUD_INIT_FILE] == CLOUD_INIT_TEXT
    assert host.ran_shells == [GENERATE_SHELL, APPLY_SHELL, APPLY_SHELL]
