# SPDX-License-Identifier: EPL-2.0

"""Offline coverage for the snap provisioning helper and its marker gating."""

import json
from types import SimpleNamespace

import pytest

import examples.modules.snap.provision_snap as provision
from reemote import CommandError


class _FakeHost:
    def __init__(self, entry):
        self.name = entry["host"]
        self.family = entry["family"]

    @classmethod
    def from_inventory(cls, entry):
        return cls(entry)

    async def aclose(self):
        pass


def _fake_hosts(monkeypatch):
    built = []
    closed = []

    class FakeHost(_FakeHost):
        def __init__(self, entry):
            super().__init__(entry)
            built.append(self)

        async def aclose(self):
            closed.append(self.name)

    monkeypatch.setattr(provision, "Host", FakeHost)
    return built, closed


def _write_inventory(tmp_path, inventory):
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(inventory), encoding="utf-8")
    return path


def test_epel_release_installed_matches_release_prefix():
    assert provision.epel_release_installed(["epel-release"])
    assert provision.epel_release_installed(["epel-release-almalinux-altarch"])
    assert provision.epel_release_installed(["other", "epel-release-extra"])
    assert not provision.epel_release_installed([])
    assert not provision.epel_release_installed(["snapd", "pam-u2f"])
    assert not provision.epel_release_installed(["my-epel-release"])


def test_install_deploy_emits_markers_only_for_missing_packages(monkeypatch):
    monkeypatch.setattr(
        provision,
        "EPEL_WAS_MISSING",
        {"both": True, "snapd_only": False, "none": False},
    )
    monkeypatch.setattr(
        provision,
        "SNAPD_WAS_MISSING",
        {"both": True, "snapd_only": True, "none": False},
    )

    both = list(provision.install_snapd_dnf(SimpleNamespace(name="both")))
    assert [request.name for request in both] == [
        "Record ownership of the EPEL repository",
        "Install EPEL repository",
        "Record ownership of the snapd package",
        "Install snapd",
    ]
    assert both[0].kwargs == {
        "content": provision.EPEL_STATE_CONTENT,
        "dest": provision.EPEL_STATE_PATH,
        "mode": "0644",
    }
    assert both[1].kwargs == {"packages": provision.EPEL_PACKAGES}
    assert both[2].kwargs == {
        "content": provision.SNAPD_STATE_CONTENT,
        "dest": provision.SNAPD_STATE_PATH,
        "mode": "0644",
    }
    assert both[3].kwargs == {"packages": provision.SNAPD_PACKAGES}

    snapd_only = list(provision.install_snapd_dnf(SimpleNamespace(name="snapd_only")))
    assert [request.name for request in snapd_only] == [
        "Record ownership of the snapd package",
        "Install snapd",
    ]
    assert list(provision.install_snapd_dnf(SimpleNamespace(name="none"))) == []


def test_install_deploy_defaults_missing_packages_offline(monkeypatch):
    monkeypatch.setattr(provision, "EPEL_WAS_MISSING", {})
    monkeypatch.setattr(provision, "SNAPD_WAS_MISSING", {})

    requests = list(provision.install_snapd_dnf(SimpleNamespace(name="h")))

    assert [request.name for request in requests] == [
        "Record ownership of the EPEL repository",
        "Install EPEL repository",
        "Record ownership of the snapd package",
        "Install snapd",
    ]


def test_remove_deploy_removes_only_marked_packages(monkeypatch):
    monkeypatch.setattr(
        provision,
        "SNAPD_MARKER_PRESENT",
        {"both": True, "snapd": True, "epel": False, "none": False},
    )
    monkeypatch.setattr(
        provision,
        "EPEL_MARKER_PRESENT",
        {"both": True, "snapd": False, "epel": True, "none": False},
    )

    both = list(provision.remove_snapd_dnf(SimpleNamespace(name="both")))
    assert [request.name for request in both] == [
        "Stop and disable snapd.socket",
        "Stop and disable snapd",
        "Remove snapd",
        "Remove the snapd provisioning marker",
        "Remove the provisioning-installed EPEL repository",
        "Remove the EPEL provisioning marker",
    ]
    assert both[0].kwargs == {
        "service": "snapd.socket",
        "running": False,
        "enabled": False,
    }
    assert both[2].kwargs == {"packages": provision.SNAPD_PACKAGES, "present": False}
    assert both[3].kwargs == {"path": provision.SNAPD_STATE_PATH, "present": False}
    assert both[4].kwargs == {"packages": provision.EPEL_PACKAGES, "present": False}
    assert both[5].kwargs == {"path": provision.EPEL_STATE_PATH, "present": False}

    snapd_only = list(provision.remove_snapd_dnf(SimpleNamespace(name="snapd")))
    assert [request.name for request in snapd_only] == [
        "Stop and disable snapd.socket",
        "Stop and disable snapd",
        "Remove snapd",
        "Remove the snapd provisioning marker",
    ]
    epel_only = list(provision.remove_snapd_dnf(SimpleNamespace(name="epel")))
    assert [request.name for request in epel_only] == [
        "Remove the provisioning-installed EPEL repository",
        "Remove the EPEL provisioning marker",
    ]
    assert list(provision.remove_snapd_dnf(SimpleNamespace(name="none"))) == []


async def test_provision_snap_preflights_redhat_and_marks_missing_packages(
    monkeypatch,
):
    inventory = [
        {"host": "u", "family": "Ubuntu", "connection": {}},
        {"host": "r_missing", "family": "RedHat", "connection": {}},
        {"host": "r_present", "family": "RedHat", "connection": {}},
        {"host": "a", "family": "Alpine", "connection": {}},
    ]
    built, closed = _fake_hosts(monkeypatch)
    gathered = []

    async def fake_gather_fact(hosts, fact):
        assert fact is provision.DnfPackages
        gathered.append([host.name for host in hosts])
        return {
            "r_missing": [],
            "r_present": [
                {"name": "epel-release-almalinux-altarch", "versions": []},
                {"name": "snapd", "versions": []},
            ],
        }

    run_calls = []
    shell_calls = []

    async def fake_run(entries, deploy):
        requests = {
            entry["host"]: list(deploy(SimpleNamespace(name=entry["host"])))
            for entry in entries
        }
        run_calls.append((entries, requests))

    async def fake_run_shell(entries, command):
        shell_calls.append((entries, command))

    monkeypatch.setattr(provision, "gather_fact", fake_gather_fact)
    monkeypatch.setattr(provision, "run", fake_run)
    monkeypatch.setattr(provision, "_run_shell", fake_run_shell)
    monkeypatch.setattr(provision, "EPEL_WAS_MISSING", {})
    monkeypatch.setattr(provision, "SNAPD_WAS_MISSING", {})

    await provision.provision_snap(inventory)

    assert gathered == [["r_missing", "r_present"]]
    assert [host.name for host in built] == ["r_missing", "r_present"]
    assert sorted(closed) == ["r_missing", "r_present"]
    assert provision.EPEL_WAS_MISSING == {
        "r_missing": True,
        "r_present": False,
    }
    assert provision.SNAPD_WAS_MISSING == {
        "r_missing": True,
        "r_present": False,
    }
    assert len(run_calls) == 1
    entries, requests = run_calls[0]
    assert [entry["host"] for entry in entries] == ["r_missing", "r_present"]
    assert [request.name for request in requests["r_missing"]] == [
        "Record ownership of the EPEL repository",
        "Install EPEL repository",
        "Record ownership of the snapd package",
        "Install snapd",
    ]
    assert requests["r_present"] == []
    assert len(shell_calls) == 1
    setup_entries, setup_command = shell_calls[0]
    assert [entry["host"] for entry in setup_entries] == ["r_missing"]
    assert setup_command == provision.SNAP_SETUP_COMMAND


async def test_provision_snap_skips_setup_shell_when_snapd_preexisted(
    monkeypatch,
):
    inventory = [
        {"host": "both", "family": "RedHat", "connection": {}},
        {"host": "epel_missing", "family": "RedHat", "connection": {}},
    ]
    _fake_hosts(monkeypatch)

    async def fake_gather_fact(hosts, fact):
        assert fact is provision.DnfPackages
        return {
            "both": [
                {"name": "epel-release", "versions": []},
                {"name": "snapd", "versions": []},
            ],
            "epel_missing": [{"name": "snapd", "versions": []}],
        }

    run_calls = []
    requests_by_host = {}

    async def fake_run(entries, deploy):
        run_calls.append([entry["host"] for entry in entries])
        for entry in entries:
            requests_by_host[entry["host"]] = [
                request.name for request in deploy(SimpleNamespace(name=entry["host"]))
            ]

    async def fail_shell(entries, command):
        raise AssertionError("setup shell should not run for pre-existing snapd")

    monkeypatch.setattr(provision, "gather_fact", fake_gather_fact)
    monkeypatch.setattr(provision, "run", fake_run)
    monkeypatch.setattr(provision, "_run_shell", fail_shell)
    monkeypatch.setattr(provision, "EPEL_WAS_MISSING", {})
    monkeypatch.setattr(provision, "SNAPD_WAS_MISSING", {})

    await provision.provision_snap(inventory)

    assert run_calls == [["both", "epel_missing"]]
    assert provision.EPEL_WAS_MISSING == {
        "both": False,
        "epel_missing": True,
    }
    assert provision.SNAPD_WAS_MISSING == {
        "both": False,
        "epel_missing": False,
    }
    assert requests_by_host["both"] == []
    assert requests_by_host["epel_missing"] == [
        "Record ownership of the EPEL repository",
        "Install EPEL repository",
    ]


async def test_provision_snap_is_noop_without_redhat_hosts(monkeypatch):
    inventory = [
        {"host": "u", "family": "Ubuntu", "connection": {}},
        {"host": "a", "family": "Alpine", "connection": {}},
    ]

    async def fail(*args, **kwargs):
        raise AssertionError("no host should be contacted")

    monkeypatch.setattr(provision, "gather_fact", fail)
    monkeypatch.setattr(provision, "run", fail)
    monkeypatch.setattr(provision, "_run_shell", fail)

    await provision.provision_snap(inventory)


async def test_gather_markers_reads_both_paths_and_closes_hosts(monkeypatch):
    built, closed = _fake_hosts(monkeypatch)
    paths = []

    async def fake_gather_fact(hosts, fact, path):
        assert fact is provision.File
        paths.append(([host.name for host in hosts], path))
        if path == provision.EPEL_STATE_PATH:
            return {"h1": {"exists": True}, "h2": None}
        assert path == provision.SNAPD_STATE_PATH
        return {"h1": None, "h2": {"exists": True}}

    monkeypatch.setattr(provision, "gather_fact", fake_gather_fact)
    entries = [
        {"host": "h1", "family": "RedHat", "connection": {}},
        {"host": "h2", "family": "RedHat", "connection": {}},
    ]

    epel, snapd = await provision._gather_markers(entries)

    assert epel == {"h1": True, "h2": False}
    assert snapd == {"h1": False, "h2": True}
    assert paths == [
        (["h1", "h2"], provision.EPEL_STATE_PATH),
        (["h1", "h2"], provision.SNAPD_STATE_PATH),
    ]
    assert [host.name for host in built] == ["h1", "h2"]
    assert sorted(closed) == ["h1", "h2"]


async def test_deprovision_snap_gates_packages_and_link_cleanup_on_markers(
    monkeypatch,
):
    inventory = [
        {"host": "u", "family": "Ubuntu", "connection": {}},
        {"host": "r_both", "family": "RedHat", "connection": {}},
        {"host": "r_epel", "family": "RedHat", "connection": {}},
        {"host": "r_none", "family": "RedHat", "connection": {}},
        {"host": "a", "family": "Alpine", "connection": {}},
    ]
    marker_calls = []

    async def fake_gather_markers(redhat_entries):
        marker_calls.append([entry["host"] for entry in redhat_entries])
        return (
            {"r_both": True, "r_epel": True, "r_none": False},
            {"r_both": True, "r_epel": False, "r_none": False},
        )

    run_calls = []
    shell_calls = []

    async def fake_run(entries, deploy):
        requests = {
            entry["host"]: list(deploy(SimpleNamespace(name=entry["host"])))
            for entry in entries
        }
        run_calls.append((entries, requests))

    async def fake_run_shell(entries, command):
        shell_calls.append((entries, command))

    monkeypatch.setattr(provision, "_gather_markers", fake_gather_markers)
    monkeypatch.setattr(provision, "run", fake_run)
    monkeypatch.setattr(provision, "_run_shell", fake_run_shell)
    monkeypatch.setattr(provision, "EPEL_MARKER_PRESENT", {})
    monkeypatch.setattr(provision, "SNAPD_MARKER_PRESENT", {})

    await provision.deprovision_snap(inventory)

    assert marker_calls == [["r_both", "r_epel", "r_none"]]
    assert provision.EPEL_MARKER_PRESENT == {
        "r_both": True,
        "r_epel": True,
        "r_none": False,
    }
    assert provision.SNAPD_MARKER_PRESENT == {
        "r_both": True,
        "r_epel": False,
        "r_none": False,
    }
    assert len(run_calls) == 1
    entries, requests = run_calls[0]
    assert [entry["host"] for entry in entries] == ["r_both", "r_epel", "r_none"]
    assert [request.name for request in requests["r_both"]] == [
        "Stop and disable snapd.socket",
        "Stop and disable snapd",
        "Remove snapd",
        "Remove the snapd provisioning marker",
        "Remove the provisioning-installed EPEL repository",
        "Remove the EPEL provisioning marker",
    ]
    assert [request.name for request in requests["r_epel"]] == [
        "Remove the provisioning-installed EPEL repository",
        "Remove the EPEL provisioning marker",
    ]
    assert requests["r_none"] == []
    assert shell_calls == [([inventory[1]], provision.SNAP_LINK_CLEANUP_COMMAND)]


async def test_deprovision_snap_is_noop_without_redhat_hosts(monkeypatch):
    inventory = [{"host": "u", "family": "Ubuntu", "connection": {}}]

    async def fail(*args, **kwargs):
        raise AssertionError("no host should be contacted")

    monkeypatch.setattr(provision, "_gather_markers", fail)
    monkeypatch.setattr(provision, "run", fail)
    monkeypatch.setattr(provision, "_run_shell", fail)

    await provision.deprovision_snap(inventory)


async def test_run_shell_success_and_failure(monkeypatch):
    _fake_hosts(monkeypatch)
    entries = [{"host": "h", "family": "RedHat", "connection": {}}]
    results = {"h": {"exit_status": 0, "stderr": ""}}
    calls = []

    async def fake_gather_action(hosts, action, **kwargs):
        calls.append(([host.name for host in hosts], action, kwargs))
        return results

    monkeypatch.setattr(provision, "gather_action", fake_gather_action)

    await provision._run_shell(entries, provision.SNAP_SETUP_COMMAND)
    assert calls == [
        (
            ["h"],
            provision.Shell,
            {"command": provision.SNAP_SETUP_COMMAND, "sudo": True},
        )
    ]

    results["h"] = {"exit_status": 1, "stderr": "boom"}
    with pytest.raises(CommandError) as excinfo:
        await provision._run_shell(entries, provision.SNAP_SETUP_COMMAND)
    assert excinfo.value.host == "h"
    assert excinfo.value.command == f"sudo {provision.SNAP_SETUP_COMMAND}"
    assert excinfo.value.exit_status == 1
    assert excinfo.value.stderr == "boom"


async def test_main_lists_only_actionable_hosts_in_banner(
    monkeypatch, tmp_path, capsys
):
    inventory = [
        {"host": "u", "family": "Ubuntu", "connection": {}},
        {"host": "a", "family": "Alpine", "connection": {}},
        {"host": "r", "family": "RedHat", "connection": {}},
    ]
    inventory_path = _write_inventory(tmp_path, inventory)
    calls = []

    async def fake_provision(received_inventory):
        calls.append(("provision", received_inventory))

    async def fake_deprovision(received_inventory):
        calls.append(("deprovision", received_inventory))

    monkeypatch.setattr(provision, "provision_snap", fake_provision)
    monkeypatch.setattr(provision, "deprovision_snap", fake_deprovision)

    await provision.main(["--inventory", str(inventory_path), "--present", "True"])
    out = capsys.readouterr().out
    assert f"== Inventory loaded from {inventory_path} ==" in out
    assert "u, a, r" in out
    assert "== Provisioning snapd on: r ==" in out
    assert "Provisioning snapd on: u" not in out
    assert "Provisioning snapd on: a" not in out
    assert "== snap ready (sudo snap list runs on the host) ==" in out
    assert calls == [("provision", inventory)]

    calls.clear()
    await provision.main(["--inventory", str(inventory_path), "-p", "False"])
    out = capsys.readouterr().out
    assert "== Deprovisioning snapd on: r ==" in out
    assert "only packages and markers this helper installed were removed" in out
    assert calls == [("deprovision", inventory)]


async def test_main_reports_no_actionable_hosts_and_returns(
    monkeypatch, tmp_path, capsys
):
    inventory = [
        {"host": "u", "family": "Ubuntu", "connection": {}},
        {"host": "a", "family": "Alpine", "connection": {}},
    ]
    inventory_path = _write_inventory(tmp_path, inventory)
    called = []

    async def fail(*args, **kwargs):
        called.append(args)
        raise AssertionError("nothing should run")

    monkeypatch.setattr(provision, "provision_snap", fail)
    monkeypatch.setattr(provision, "deprovision_snap", fail)

    await provision.main(["--inventory", str(inventory_path), "--present", "True"])
    out = capsys.readouterr().out
    assert (
        "== No host in a family this helper can provision ('RedHat'); "
        "nothing to provision =="
    ) in out
    assert called == []

    await provision.main(["--inventory", str(inventory_path), "--present", "False"])
    out = capsys.readouterr().out
    assert (
        "== No host in a family this helper can deprovision ('RedHat'); "
        "nothing to deprovision =="
    ) in out
    assert called == []


async def test_main_requires_present_and_existing_inventory(tmp_path, capsys):
    inventory_path = _write_inventory(tmp_path, [])

    with pytest.raises(SystemExit) as excinfo:
        await provision.main(["--inventory", str(inventory_path)])
    assert excinfo.value.code == 2
    capsys.readouterr()

    with pytest.raises(SystemExit) as excinfo:
        await provision.main(["--present", "True"])
    assert excinfo.value.code == 2
    capsys.readouterr()

    with pytest.raises(SystemExit) as excinfo:
        await provision.main(
            ["--inventory", str(tmp_path / "missing.json"), "--present", "True"]
        )
    assert excinfo.value.code == 2


async def test_main_reports_invalid_inventory(tmp_path, capsys):
    inventory_path = tmp_path / "inventory.json"
    inventory_path.write_text("{not json", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        await provision.main(
            ["--inventory", str(inventory_path), "--present", "True"]
        )

    assert excinfo.value.code == 1
    assert "ERROR:" in capsys.readouterr().err
