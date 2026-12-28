# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for ``examples/waves/provision_all.py``."""

import importlib.util
import json
import pathlib

import pytest
from pydantic import BaseModel, ValidationError

import reemote.provision
from reemote import (
    CommandError,
    ConnectionTimeoutError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    RoleVarsError,
    resolve_vars,
    run_waves,
)
from reemote.hosts import Host
from tests.simulated_host import SimulatedHost

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXAMPLE_PATH = REPO_ROOT / "examples" / "waves" / "provision_all.py"
PROVISION_ROOT = REPO_ROOT / "src" / "reemote" / "provision"


def load_example():
    spec = importlib.util.spec_from_file_location(
        "provision_all_wave_example", EXAMPLE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def host_entry(host: str, family: str = "Ubuntu", username: str = "admin") -> dict:
    return {
        "host": host,
        "family": family,
        "connection": {
            "address": "192.0.2.10",
            "username": username,
            "key_path": "~/.ssh/id_ed25519",
        },
    }


def three_family_inventory() -> list[dict]:
    return [
        host_entry("ubuntu1", "Ubuntu"),
        host_entry("redhat1", "RedHat"),
        host_entry("alpine1", "Alpine"),
    ]


def write_inventory(tmp_path: pathlib.Path, entries: list[dict]) -> pathlib.Path:
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(entries), encoding="utf-8")
    return path


def acting_by_family(output: str) -> dict[str, list[str]]:
    acting = {}
    for line in output.splitlines():
        if line.startswith(("Ubuntu: ", "RedHat: ", "Alpine: ")):
            family, waves = line.split(":", 1)
            waves = waves.strip()
            acting[family] = [] if waves == "(none)" else waves.split(", ")
    return acting


def test_acting_by_family_maps_none_to_an_empty_list():
    assert acting_by_family("Ubuntu: (none)\nRedHat: files, uv\n") == {
        "Ubuntu": [],
        "RedHat": ["files", "uv"],
    }


class FakeReport:
    def __init__(
        self, tree_text: str = "TREE BODY", results_text: str = "RESULTS BODY"
    ):
        self._tree = tree_text
        self._results = results_text

    def tree(self) -> str:
        return self._tree

    def results(self) -> str:
        return self._results


def capture_run_waves(monkeypatch, module, *, report=None, error=None):
    calls = []
    report = report if report is not None else FakeReport()

    async def fake_run_waves(inventory, deploy, **kwargs):
        calls.append((inventory, deploy, kwargs))
        if error is not None:
            raise error
        return report, []

    monkeypatch.setattr(module, "run_waves", fake_run_waves)
    return calls


def _validation_error() -> ValidationError:
    class Model(BaseModel):
        value: int

    try:
        Model(value="not-an-int")
    except ValidationError as exc:
        return exc
    raise AssertionError("validation should have failed")


def test_wave_order_covers_every_provision_package_exactly_once():
    module = load_example()
    expected = {path.parent.name for path in PROVISION_ROOT.glob("*/provision.py")}
    assert len(module.WAVE_ORDER) == len(set(module.WAVE_ORDER))
    assert set(module.WAVE_ORDER) == expected
    assert expected <= set(reemote.provision.__all__)


def test_every_wave_model_resolves_with_default_present_true():
    module = load_example()
    inventory = three_family_inventory()
    host_names = {entry["host"] for entry in inventory}
    for name in module.WAVE_ORDER:
        model = module._wave_model(name)
        vars_set = resolve_vars(model, f"{name}.provision", inventory)
        assert set(vars_set.values) == host_names
        assert all(host_vars.present is True for host_vars in vars_set.values.values())


def test_wave_order_encodes_the_prerequisite_ordering():
    module = load_example()
    index = module.WAVE_ORDER.index
    assert index("files") == 0
    assert index("firewalld") < index("fail2ban")
    assert index("cargo") < index("rustup")
    assert index("podman") < index("quadlet")
    assert index("podman") < index("buildx")
    assert index("podman") < index("docker_compose_v2")
    assert index("uv") < index("ruff")
    assert module.WAVE_ORDER[-1] == "incus"
    prerequisites = {
        "files",
        "server",
        "firewalld",
        "fail2ban",
        "cargo",
        "rustup",
        "podman",
        "uv",
        "ruff",
        "incus",
    }
    middle = [name for name in module.WAVE_ORDER if name not in prerequisites]
    assert middle == sorted(middle)


def test_policy_overrides_match_the_design():
    module = load_example()
    assert module.POLICY_OVERRIDES == {
        "caddy": {"listen_port": 8085},
        "crowdsec": {"lapi_listen": "127.0.0.1:6060"},
    }


DESIGN_WAVE_FAMILIES = {
    ("Ubuntu", "RedHat", "Alpine"): {
        "buildx",
        "caddy",
        "cargo",
        "crontab",
        "docker_compose_v2",
        "fail2ban",
        "gem",
        "git",
        "go",
        "gpg",
        "hardware",
        "incus",
        "logrotate",
        "nftables",
        "pnpm",
        "podman",
        "postgresql",
        "ruff",
        "rustup",
        "server",
        "step_ca",
        "sysctl",
        "tailscale",
        "uv",
        "wireguard",
    },
    ("Ubuntu", "RedHat"): {
        "crowdsec",
        "flatpak",
        "fluent_bit",
        "iptables",
        "lxc",
        "lxd",
        "mysql",
        "npm",
        "pam_u2f",
        "pip",
        "quadlet",
        "sysctl_d",
        "systemd",
        "systemd_journald",
        "zfs",
    },
    ("Ubuntu", "Alpine"): {"files", "ufw"},
    ("Ubuntu",): {"apt", "netplan", "systemd_networkd"},
    ("Alpine",): {"apk", "openrc"},
    ("RedHat",): {"dnf", "firewalld", "selinux", "snap"},
}


def test_wave_families_match_the_design_table():
    module = load_example()
    expected_names = set()
    for families, names in DESIGN_WAVE_FAMILIES.items():
        expected_names.update(names)
        for name in names:
            assert module._wave_families(name) == families, name
    assert expected_names == set(module.WAVE_ORDER)
    assert all(module._wave_families(name) for name in module.WAVE_ORDER)


def test_select_waves_returns_requested_subset_in_dependency_order():
    module = load_example()
    assert module.select_waves() == module.WAVE_ORDER
    assert module.select_waves([]) == module.WAVE_ORDER
    assert module.select_waves(["uv", "files"]) == ("files", "uv")
    assert module.select_waves(["files", "files"]) == ("files",)


def test_select_waves_rejects_unknown_names():
    module = load_example()
    with pytest.raises(module.PreflightError) as excinfo:
        module.select_waves(["files", "bogus"])
    message = str(excinfo.value)
    assert "bogus" in message
    assert "valid names are:" in message


def test_preflight_requires_a_login_username():
    module = load_example()
    inventory = [
        {"host": "web1", "family": "Ubuntu", "connection": {"address": "192.0.2.10"}}
    ]
    with pytest.raises(module.PreflightError, match="web1"):
        module.preflight_inventory(inventory)


def test_preflight_accepts_connection_user_for_incus():
    module = load_example()
    inventory = [{"host": "web1", "family": "Ubuntu", "connection": {"user": "admin"}}]
    assert module.preflight_inventory(inventory) == []


def test_preflight_warns_for_root_login_on_ubuntu_and_redhat():
    module = load_example()
    inventory = [
        host_entry("u1", "Ubuntu", username="root"),
        host_entry("r1", "RedHat", username="root"),
        host_entry("a1", "Alpine", username="root"),
    ]
    warnings = module.preflight_inventory(inventory)
    assert len(warnings) == 2
    assert "u1" in warnings[0] and "SUDO_USER" in warnings[0]
    assert "r1" in warnings[1] and "SUDO_USER" in warnings[1]
    assert all("a1" not in warning for warning in warnings)


def test_provision_all_scopes_children_in_wave_order():
    module = load_example()
    inventory = three_family_inventory()
    gen = module.provision_all(inventory, only=["uv", "files"])(
        Host(name="ubuntu1", family="Ubuntu")
    )
    try:
        first = next(gen)
    finally:
        gen.close()
    assert first.scope[0] == "files.provision"


DISTROS = {
    "Ubuntu": {
        "name": "Ubuntu",
        "family": "Debian",
        "major": "24.04",
        "minor": "",
        "release_meta": {"ID": "ubuntu", "VERSION_CODENAME": "noble"},
    },
    "RedHat": {
        "name": "RedHat",
        "family": "RedHat",
        "major": "9",
        "minor": "",
        "release_meta": {"ID": "rhel"},
    },
    "Alpine": {
        "name": "Alpine",
        "family": "Alpine",
        "major": None,
        "minor": "",
        "release_meta": {"ID": "alpine"},
    },
}


def make_host(entry: dict) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.linux_distribution = dict(DISTROS[entry["family"]])
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    return host


async def test_offline_three_family_dry_preview_orders_and_guards_every_wave():
    module = load_example()
    inventory = three_family_inventory()
    hosts = {entry["host"]: make_host(entry) for entry in inventory}

    report, _hosts = await run_waves(
        inventory,
        module.provision_all(inventory),
        host_factory=lambda entry: hosts[entry["host"]],
        dry=True,
        preview_barriers=True,
    )

    index = {name: position for position, name in enumerate(module.WAVE_ORDER)}
    emitted = set()
    emitted_hosts: dict[str, set[str]] = {}
    by_host: dict[str, list[str]] = {name: [] for name in hosts}
    for record in report.records:
        assert record.scope, record
        label = record.scope[0]
        name = label.removesuffix(".provision")
        assert label == f"{name}.provision"
        assert name in index
        emitted.add(name)
        emitted_hosts.setdefault(name, set()).add(record.host)
        if not by_host[record.host] or by_host[record.host][-1] != name:
            by_host[record.host].append(name)

    assert emitted == set(module.WAVE_ORDER) - module.NOOP_WAVES
    for name in module.WAVE_ORDER:
        if name in module.NOOP_WAVES:
            continue
        expected_hosts = {
            entry["host"]
            for entry in inventory
            if entry["family"] in module._wave_families(name)
        }
        assert emitted_hosts.get(name, set()) == expected_hosts, name
    for host_name, sequence in by_host.items():
        assert sequence, host_name
        positions = [index[name] for name in sequence]
        assert positions == sorted(positions), (host_name, sequence)
    assert not any(record.truncated for record in report.records)

    caddy_records = [
        record
        for record in report.records
        if record.planned
        and record.scope[0] == "caddy.provision"
        and record.planned.request.name == "Write the Caddyfile"
    ]
    assert {record.host for record in caddy_records} == set(hosts)
    for record in caddy_records:
        content = record.planned.request.kwargs["content"]
        assert ":8085 {" in content
        assert ":80 {" not in content

    lapi_contents = [
        record.planned.request.kwargs["content"]
        for record in report.records
        if record.planned
        and record.scope[0] == "crowdsec.provision"
        and record.planned.request.name == "Write the CrowdSec LAPI drop-in"
    ]
    assert lapi_contents
    assert all("listen_uri: 127.0.0.1:6060" in content for content in lapi_contents)

    for host in hosts.values():
        assert host.apt_packages == {}
        assert host.packages == {}
        assert host.apk_packages == {}
        assert host.services == {}
        assert host.enabled_services == set()
        assert host.remote_files == {}
        assert host.existing_files == set()
        assert host.openrc_runlevels == {}
        assert host.openrc_service_states == {}
        assert host.ran_shells == []


async def test_offline_dry_preview_only_subset_excludes_other_waves():
    module = load_example()
    inventory = three_family_inventory()
    hosts = {entry["host"]: make_host(entry) for entry in inventory}
    only = ["uv", "files"]

    report, _hosts = await run_waves(
        inventory,
        module.provision_all(inventory, only=only),
        host_factory=lambda entry: hosts[entry["host"]],
        dry=True,
        preview_barriers=True,
    )

    scopes_by_host: dict[str, set[str]] = {name: set() for name in hosts}
    for record in report.records:
        assert record.scope
        scopes_by_host[record.host].add(record.scope[0])

    assert scopes_by_host == {
        "ubuntu1": {"files.provision", "uv.provision"},
        "redhat1": {"uv.provision"},
        "alpine1": {"files.provision", "uv.provision"},
    }
    for host in hosts.values():
        assert host.apt_packages == {}
        assert host.remote_files == {}


async def test_main_check_runs_dry_preview_and_prints_tree(
    monkeypatch, tmp_path, capsys
):
    module = load_example()
    inventory = three_family_inventory()
    path = write_inventory(tmp_path, inventory)
    calls = capture_run_waves(monkeypatch, module)

    await module.main(["-i", str(path), "--check"])

    assert len(calls) == 1
    assert calls[0][0] == inventory
    assert calls[0][2] == {"dry": True, "preview_barriers": True}
    out = capsys.readouterr().out
    assert f"== Inventory loaded from {path} ==" in out
    assert "ubuntu1, redhat1, alpine1" in out
    assert "== Roster ==" in out
    assert "Ubuntu (1): ubuntu1" in out
    assert "RedHat (1): redhat1" in out
    assert "Alpine (1): alpine1" in out
    assert "== Selected waves (51 of 51) ==" in out
    assert "== Waves that will act, per family ==" in out
    acting = acting_by_family(out)
    assert set(acting) == {"Ubuntu", "RedHat", "Alpine"}
    assert "files" in acting["Ubuntu"]
    assert "files" not in acting["RedHat"]
    assert "snap" in acting["RedHat"]
    assert "snap" not in acting["Ubuntu"]
    assert "crowdsec" not in acting["Alpine"]
    assert "incus" in acting["Alpine"]
    for family in ("Ubuntu", "RedHat", "Alpine"):
        assert not (module.NOOP_WAVES & set(acting[family]))
    assert "== Previewing 51 waves on 3 host(s) ==" in out
    assert "== Dry preview (facts only; no host changes) ==" in out
    assert "TREE BODY" in out
    assert "== Preview complete ==" in out
    assert "RESULTS BODY" not in out


@pytest.mark.parametrize(
    ("roles", "expected_fragment"),
    [
        ({"apt.provision": {"present": False}}, "apt.provision"),
        ({"caddy.provision": {"present": False}}, "caddy.provision"),
    ],
)
async def test_main_rejects_present_false_roles_before_host_contact(
    monkeypatch, tmp_path, capsys, roles, expected_fragment
):
    module = load_example()
    inventory = [host_entry("u1", "Ubuntu"), host_entry("u2", "Ubuntu")]
    inventory[0]["roles"] = roles
    path = write_inventory(tmp_path, inventory)
    calls = capture_run_waves(monkeypatch, module)

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path), "--check"])

    assert excinfo.value.code == 1
    assert calls == []
    err = capsys.readouterr().err
    assert "ERROR:" in err
    assert "present=False" in err
    assert expected_fragment in err and "u1" in err


def test_preflight_one_way_accepts_default_resolution():
    module = load_example()
    inventory = three_family_inventory()
    resolved = {
        name: module._resolve_wave_vars(name, inventory) for name in module.WAVE_ORDER
    }
    assert module.preflight_one_way(resolved, module.WAVE_ORDER) is None


def test_preflight_one_way_checks_only_selected_waves_and_caps_the_listing():
    module = load_example()
    inventory = [host_entry(f"u{index}", "Ubuntu") for index in range(12)]
    for entry in inventory:
        entry["roles"] = {"apt.provision": {"present": False}}
    resolved = {
        name: module._resolve_wave_vars(name, inventory) for name in ("apt", "caddy")
    }

    # apt has present=False on 12 hosts, but is omitted when not in selected.
    assert module.preflight_one_way(resolved, ["caddy"]) is None

    with pytest.raises(module.PreflightError) as excinfo:
        module.preflight_one_way(resolved, ["apt"])
    message = str(excinfo.value)
    assert "--only" in message
    assert "and 2 more" in message
    assert message.count("apt.provision on host") == 10


async def test_main_only_omits_unselected_waves_with_present_false(
    monkeypatch, tmp_path
):
    module = load_example()
    inventory = three_family_inventory()
    inventory[0]["roles"] = {"apt.provision": {"present": False}}
    path = write_inventory(tmp_path, inventory)
    calls = capture_run_waves(monkeypatch, module)

    await module.main(["-i", str(path), "--only", "uv"])

    assert len(calls) == 1


@pytest.mark.parametrize(
    ("results_text", "expected"),
    [("RESULTS BODY", "RESULTS BODY"), ("", "(no changes)")],
)
async def test_main_apply_runs_every_wave_and_prints_tree_and_results(
    monkeypatch, tmp_path, capsys, results_text, expected
):
    module = load_example()
    inventory = three_family_inventory()
    path = write_inventory(tmp_path, inventory)
    report = FakeReport(results_text=results_text)
    calls = capture_run_waves(monkeypatch, module, report=report)

    await module.main(["-i", str(path)])

    assert len(calls) == 1
    assert calls[0][2] == {"dry": False, "preview_barriers": False}
    out = capsys.readouterr().out
    assert "== Provisioning 51 waves on 3 host(s) ==" in out
    assert "== Applied wave tree ==" in out
    assert "TREE BODY" in out
    assert "== Results ==" in out
    assert expected in out
    assert "== Provisioning complete ==" in out


async def test_main_only_restricts_to_the_requested_waves(
    monkeypatch, tmp_path, capsys
):
    module = load_example()
    path = write_inventory(tmp_path, three_family_inventory())
    calls = capture_run_waves(monkeypatch, module)

    await module.main(["-i", str(path), "--only", "uv", "--only", "files"])

    assert len(calls) == 1
    out = capsys.readouterr().out
    assert "== Selected waves (2 of 51) ==" in out
    assert "\nfiles, uv\n" in out
    assert "== Provisioning 2 waves on 3 host(s) ==" in out


async def test_main_rejects_unknown_only_before_running(monkeypatch, tmp_path, capsys):
    module = load_example()
    path = write_inventory(tmp_path, three_family_inventory())
    calls = capture_run_waves(monkeypatch, module)

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path), "--only", "not_a_wave"])

    assert excinfo.value.code == 1
    assert calls == []
    err = capsys.readouterr().err
    assert "ERROR: unknown wave(s) for --only: not_a_wave" in err
    assert "valid names are:" in err


async def test_main_fails_the_username_preflight_before_host_contact(
    monkeypatch, tmp_path, capsys
):
    module = load_example()
    inventory = [
        {"host": "web1", "family": "Ubuntu", "connection": {"address": "192.0.2.10"}}
    ]
    path = write_inventory(tmp_path, inventory)
    calls = capture_run_waves(monkeypatch, module)

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path)])

    assert excinfo.value.code == 1
    assert calls == []
    err = capsys.readouterr().err
    assert "ERROR:" in err and "web1" in err and "username" in err


async def test_main_rejects_unknown_role_keys_before_host_contact(
    monkeypatch, tmp_path, capsys
):
    module = load_example()
    inventory = [host_entry("u1", "Ubuntu")]
    inventory[0]["roles"] = {"caddy.provision": {"listen_prot": 8080}}
    path = write_inventory(tmp_path, inventory)
    calls = capture_run_waves(monkeypatch, module)

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path)])

    assert excinfo.value.code == 1
    assert calls == []
    assert "listen_prot" in capsys.readouterr().err


async def test_main_rejects_bad_role_values_before_host_contact(
    monkeypatch, tmp_path, capsys
):
    module = load_example()
    inventory = [host_entry("u1", "Ubuntu")]
    inventory[0]["roles"] = {"caddy.provision": {"present": "maybe"}}
    path = write_inventory(tmp_path, inventory)
    calls = capture_run_waves(monkeypatch, module)

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path)])

    assert excinfo.value.code == 1
    assert calls == []
    assert "ERROR:" in capsys.readouterr().err


async def test_main_warns_for_root_login_and_continues(monkeypatch, tmp_path, capsys):
    module = load_example()
    inventory = [host_entry("u1", "Ubuntu", username="root")]
    path = write_inventory(tmp_path, inventory)
    calls = capture_run_waves(monkeypatch, module)

    await module.main(["-i", str(path), "--check"])

    assert len(calls) == 1
    out = capsys.readouterr().out
    assert "WARNING:" in out
    assert "'u1' logs in as root" in out
    assert "SUDO_USER" in out


async def test_main_empty_inventory_is_a_noop(monkeypatch, tmp_path, capsys):
    module = load_example()
    path = write_inventory(tmp_path, [])
    calls = capture_run_waves(monkeypatch, module)

    await module.main(["-i", str(path)])

    assert calls == []
    out = capsys.readouterr().out
    assert "Empty inventory; nothing to do." in out
    assert "== Roster ==" not in out


async def test_main_reports_invalid_json(monkeypatch, tmp_path, capsys):
    module = load_example()
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    calls = capture_run_waves(monkeypatch, module)

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path)])

    assert excinfo.value.code == 1
    assert calls == []
    assert "ERROR:" in capsys.readouterr().err


async def test_main_reports_inventory_errors(monkeypatch, tmp_path, capsys):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry("u1", "Archlinux")])
    calls = capture_run_waves(monkeypatch, module)

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path)])

    assert excinfo.value.code == 1
    assert calls == []
    assert "ERROR:" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            CommandError("u1", "cmd", 1, "boom"),
            "ERROR: command failed on u1",
        ),
        (
            HostConnectionError([("u1", "192.0.2.10", OSError("reset"))]),
            "ERROR: SSH connectivity error",
        ),
        (
            PrivilegeError([("u1", "cmd", OSError("denied"))]),
            "ERROR: privilege escalation failed on 1 host: u1",
        ),
        (
            ConnectionTimeoutError([("u1", 300.0, OSError("timed out"))]),
            "ERROR: timed out after 300s waiting for a connection on 1 host: u1",
        ),
        (TimeoutError("u1: timed out"), "ERROR: u1: timed out"),
        (InventoryError("bad inventory"), "ERROR: bad inventory"),
        (RoleVarsError("bad role key"), "ERROR: bad role key"),
        (_validation_error(), "ERROR:"),
    ],
)
async def test_main_maps_wave_errors_to_exit_one(
    monkeypatch, tmp_path, capsys, error, expected
):
    module = load_example()
    path = write_inventory(tmp_path, [host_entry("u1", "Ubuntu")])
    capture_run_waves(monkeypatch, module, error=error)

    with pytest.raises(SystemExit) as excinfo:
        await module.main(["-i", str(path)])

    assert excinfo.value.code == 1
    assert expected in capsys.readouterr().err
