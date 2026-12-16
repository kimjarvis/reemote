# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline regression tests for the systemd_journald snapshot/cleanup examples."""

import asyncio
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from reemote import (
    Directory,
    File,
    FileContents,
    SystemdServiceState,
    files,
    systemd,
    systemd_journald,
)
from reemote.core import OperationRequest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples" / "modules" / "systemd_journald"


def load_example(name: str):
    path = EXAMPLES / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_example_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    saved_path = list(sys.path)
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = saved_path
    return module


@pytest.fixture(scope="module")
def config_example():
    return load_example("systemd_journald_config")


@pytest.fixture(scope="module")
def persistent_example():
    return load_example("systemd_journald_persistent")


@pytest.fixture(scope="module")
def persistent_disable_example():
    return load_example("systemd_journald_persistent_disable")


@pytest.fixture(scope="module")
def vacuum_example():
    return load_example("systemd_journald_vacuum")


def fake_gather_fact(monkeypatch, module, values):
    async def gather(hosts, fact, *args):
        key = (fact, *args)
        return {host.name: values[key] for host in hosts}

    monkeypatch.setattr(module, "gather_fact", gather)


def host(name="web1"):
    return SimpleNamespace(name=name, family="Ubuntu")


def cleanup_requests(module, host, snapshot, *args):
    return list(module.build_cleanup({host.name: snapshot}, *args)(host))


def test_config_snapshot_records_present_paths_and_service_state(
    config_example, monkeypatch
):
    module = config_example
    fake_gather_fact(
        monkeypatch,
        module,
        {
            (FileContents, module.DROPIN_PATH): "[Journal]\nSystemMaxUse=2G\n",
            (File, module.DROPIN_PATH): {
                "mode": 644,
                "user": "root",
                "group": "root",
            },
            (FileContents, module.EXTRA_DROPIN_PATH): (
                "[Journal]\nSyncIntervalSec=5m\n"
            ),
            (File, module.EXTRA_DROPIN_PATH): {
                "mode": 644,
                "user": "root",
                "group": "root",
            },
            (Directory, module.DROPIN_DIR): {
                "mode": 755,
                "user": "root",
                "group": "root",
            },
            (SystemdServiceState, module.SERVICE_NAME): "active",
        },
    )
    result = asyncio.run(module._snapshot_original([host()]))
    assert result["web1"] == (
        (
            ("[Journal]\nSystemMaxUse=2G\n", "644", "root", "root"),
            ("[Journal]\nSyncIntervalSec=5m\n", "644", "root", "root"),
        ),
        True,
        True,
    )


def test_config_snapshot_treats_absent_dropin_as_absent(config_example, monkeypatch):
    module = config_example
    fake_gather_fact(
        monkeypatch,
        module,
        {
            (FileContents, module.DROPIN_PATH): None,
            (File, module.DROPIN_PATH): None,
            (FileContents, module.EXTRA_DROPIN_PATH): None,
            (File, module.EXTRA_DROPIN_PATH): None,
            (Directory, module.DROPIN_DIR): None,
            (SystemdServiceState, module.SERVICE_NAME): "inactive",
        },
    )
    result = asyncio.run(module._snapshot_original([host()]))
    assert result["web1"] == ((None, None), False, False)


@pytest.mark.parametrize(
    ("meta", "content", "message"),
    [
        (False, None, "not a regular file"),
        ({"mode": 600, "user": "root", "group": "root"}, None, "cannot read"),
    ],
)
def test_config_snapshot_rejects_non_regular_and_unreadable_dropin(
    config_example, monkeypatch, meta, content, message
):
    module = config_example
    fake_gather_fact(
        monkeypatch,
        module,
        {
            (FileContents, module.DROPIN_PATH): content,
            (File, module.DROPIN_PATH): meta,
        },
    )
    with pytest.raises(module.SnapshotError, match=message):
        asyncio.run(module._snapshot_dropins([host()]))


def test_config_snapshot_rejects_non_directory_parent(config_example, monkeypatch):
    module = config_example
    fake_gather_fact(
        monkeypatch,
        module,
        {(Directory, module.DROPIN_DIR): False},
    )
    with pytest.raises(module.SnapshotError, match="not a directory"):
        asyncio.run(module._snapshot_dropin_dirs([host()]))


@pytest.mark.parametrize("state", [None, "failed", "activating"])
def test_config_snapshot_rejects_unobservable_service_state(
    config_example, monkeypatch, state
):
    module = config_example
    fake_gather_fact(
        monkeypatch,
        module,
        {
            (FileContents, module.DROPIN_PATH): None,
            (File, module.DROPIN_PATH): None,
            (FileContents, module.EXTRA_DROPIN_PATH): None,
            (File, module.EXTRA_DROPIN_PATH): None,
            (Directory, module.DROPIN_DIR): None,
            (SystemdServiceState, module.SERVICE_NAME): state,
        },
    )
    with pytest.raises(module.SnapshotError, match="running state"):
        asyncio.run(module._snapshot_original([host()]))


def test_config_deploy_covers_custom_dropin_name_and_restarted_false(
    config_example,
):
    module = config_example
    requests = list(module.deploy(host()))
    assert [request.func for request in requests] == [
        systemd_journald.config,
        systemd_journald.config,
        systemd_journald.config,
    ]
    assert "dropin_name" not in requests[1].kwargs
    assert requests[2].kwargs["dropin_name"] == module.EXTRA_DROPIN_NAME
    assert requests[2].kwargs["restarted"] is False
    assert requests[2].kwargs["settings"] == module.EXTRA_SETTINGS


def test_config_cleanup_removes_created_directory_and_restores_service(
    config_example,
):
    module = config_example
    requests = cleanup_requests(
        module, host(), ((None, None), False, True), frozenset({"web1"})
    )
    assert [request.func for request in requests] == [
        systemd_journald.config,
        systemd_journald.config,
        files.directory,
        systemd.service,
    ]
    assert requests[0].kwargs["dropin_name"] == module.DROPIN_NAME
    assert requests[1].kwargs["dropin_name"] == module.EXTRA_DROPIN_NAME
    assert requests[0].kwargs["present"] is False
    assert requests[1].kwargs["present"] is False
    assert requests[0].kwargs["restarted"] is False
    assert requests[1].kwargs["restarted"] is False
    assert requests[2].kwargs["path"] == module.DROPIN_DIR
    assert requests[2].kwargs["present"] is False
    assert requests[3].kwargs["running"] is True
    assert requests[3].kwargs["restarted"] is True


def test_config_cleanup_does_not_start_inactive_journald(config_example):
    module = config_example
    requests = cleanup_requests(
        module, host(), ((None, None), True, False), frozenset({"web1"})
    )
    assert [request.func for request in requests] == [
        systemd_journald.config,
        systemd_journald.config,
        systemd.service,
    ]
    assert requests[0].kwargs["restarted"] is False
    assert requests[1].kwargs["restarted"] is False
    assert requests[2].kwargs["running"] is False
    assert requests[2].kwargs["restarted"] is False


def test_config_cleanup_restores_dropin_before_restarting_journald(config_example):
    module = config_example
    snapshot = (
        (
            ("[Journal]\nSystemMaxUse=2G\n", "644", "root", "root"),
            ("[Journal]\nSyncIntervalSec=10m\n", "644", "root", "root"),
        ),
        True,
        True,
    )
    requests = cleanup_requests(module, host(), snapshot, frozenset({"web1"}))
    assert [request.func for request in requests] == [
        files.install,
        files.install,
        systemd.service,
    ]
    assert [request.kwargs["dest"] for request in requests[:2]] == [
        module.DROPIN_PATH,
        module.EXTRA_DROPIN_PATH,
    ]
    assert requests[2].kwargs["running"] is True
    assert requests[2].kwargs["restarted"] is True


def test_config_cleanup_skips_restart_when_dropin_was_not_changed(
    config_example,
):
    module = config_example
    snapshot = (
        (
            ("[Journal]\nSystemMaxUse=2G\n", "644", "root", "root"),
            ("[Journal]\nSyncIntervalSec=10m\n", "644", "root", "root"),
        ),
        True,
        True,
    )
    requests = cleanup_requests(module, host(), snapshot, frozenset())
    assert [request.func for request in requests] == [
        files.install,
        files.install,
        systemd.service,
    ]
    assert requests[0].kwargs["dest"] == module.DROPIN_PATH
    assert requests[1].kwargs["dest"] == module.EXTRA_DROPIN_PATH
    assert requests[2].kwargs["running"] is True
    assert requests[2].kwargs["restarted"] is False


def test_config_cleanup_treats_unknown_changes_conservatively(config_example):
    module = config_example
    requests = cleanup_requests(module, host(), ((None, None), True, True))
    assert [request.func for request in requests] == [
        systemd_journald.config,
        systemd_journald.config,
        systemd.service,
    ]
    assert requests[2].kwargs["running"] is True
    assert requests[2].kwargs["restarted"] is True


def test_config_changed_dropins_detects_actual_post_apply_changes(
    config_example, monkeypatch
):
    module = config_example
    target = host()
    meta = {"mode": 644, "user": "root", "group": "root"}

    def facts(primary, extra):
        return {
            (FileContents, module.DROPIN_PATH): primary,
            (File, module.DROPIN_PATH): meta if primary is not None else None,
            (FileContents, module.EXTRA_DROPIN_PATH): extra,
            (File, module.EXTRA_DROPIN_PATH): meta if extra is not None else None,
        }

    absent = {target.name: ((None, None), True, True)}
    fake_gather_fact(
        monkeypatch,
        module,
        facts(module.DESIRED_CONTENT, module.EXTRA_DESIRED_CONTENT),
    )
    assert asyncio.run(module._changed_dropins([target], absent)) == frozenset(
        {"web1"}
    )

    fake_gather_fact(monkeypatch, module, facts(None, None))
    assert asyncio.run(module._changed_dropins([target], absent)) == frozenset()

    fake_gather_fact(monkeypatch, module, facts(module.DESIRED_CONTENT, None))
    assert asyncio.run(module._changed_dropins([target], absent)) == frozenset(
        {"web1"}
    )

    restored = {
        target.name: (
            (
                ("[Journal]\nSystemMaxUse=2G\n", "644", "root", "root"),
                ("[Journal]\nSyncIntervalSec=10m\n", "644", "root", "root"),
            ),
            True,
            True,
        )
    }
    fake_gather_fact(
        monkeypatch,
        module,
        facts(module.DESIRED_CONTENT, module.EXTRA_DESIRED_CONTENT),
    )
    assert asyncio.run(module._changed_dropins([target], restored)) == frozenset(
        {"web1"}
    )

    fake_gather_fact(
        monkeypatch,
        module,
        facts(
            "[Journal]\nSystemMaxUse=2G\n",
            "[Journal]\nSyncIntervalSec=10m\n",
        ),
    )
    assert asyncio.run(module._changed_dropins([target], restored)) == frozenset()

    fake_gather_fact(
        monkeypatch,
        module,
        facts("[Journal]\nSystemMaxUse=2G\n", None),
    )
    assert asyncio.run(module._changed_dropins([target], restored)) == frozenset(
        {"web1"}
    )


def test_persistent_snapshot_rejects_non_directory_log_path(
    persistent_example, monkeypatch
):
    module = persistent_example
    fake_gather_fact(
        monkeypatch,
        module,
        {
            (FileContents, module.PERSISTENT_DROPIN_PATH): None,
            (File, module.PERSISTENT_DROPIN_PATH): None,
            (Directory, module.DROPIN_DIR): None,
            (Directory, module.PERSISTENT_DIR): False,
            (SystemdServiceState, module.SERVICE_NAME): "active",
        },
    )
    with pytest.raises(module.SnapshotError, match="not a directory"):
        asyncio.run(module._snapshot_original([host()]))


@pytest.mark.parametrize("state", [None, "failed", "activating"])
def test_persistent_snapshot_rejects_unobservable_service_state(
    persistent_example, monkeypatch, state
):
    module = persistent_example
    fake_gather_fact(
        monkeypatch,
        module,
        {
            (FileContents, module.PERSISTENT_DROPIN_PATH): None,
            (File, module.PERSISTENT_DROPIN_PATH): None,
            (Directory, module.DROPIN_DIR): None,
            (Directory, module.PERSISTENT_DIR): None,
            (SystemdServiceState, module.SERVICE_NAME): state,
        },
    )
    with pytest.raises(module.SnapshotError, match="running state"):
        asyncio.run(module._snapshot_original([host()]))


def test_persistent_cleanup_restores_config_before_directory_then_service(
    persistent_example,
):
    module = persistent_example
    requests = cleanup_requests(
        module,
        host(),
        (
            ("[Journal]\nStorage=volatile\n", "644", "root", "root"),
            True,
            None,
            True,
        ),
        frozenset({"web1"}),
        frozenset({"web1"}),
    )
    assert [request.func for request in requests] == [
        files.install,
        systemd.service,
        files.directory,
        systemd.service,
    ]
    assert requests[0].kwargs["dest"] == module.PERSISTENT_DROPIN_PATH
    assert requests[1].kwargs["running"] is False
    assert requests[1].kwargs["restarted"] is False
    assert requests[2].kwargs["path"] == module.PERSISTENT_DIR
    assert requests[2].kwargs["present"] is False
    assert requests[3].kwargs["running"] is True
    assert requests[3].kwargs["restarted"] is False


def test_persistent_cleanup_stops_inactive_journald_and_removes_created_paths(
    persistent_example,
):
    module = persistent_example
    requests = cleanup_requests(
        module,
        host(),
        (None, False, None, False),
        frozenset({"web1"}),
        frozenset({"web1"}),
    )
    assert [request.func for request in requests] == [
        systemd_journald.config,
        systemd.service,
        files.directory,
        files.directory,
        systemd.service,
    ]
    assert requests[0].kwargs["present"] is False
    assert requests[0].kwargs["restarted"] is False
    assert requests[1].kwargs["running"] is False
    assert requests[1].kwargs["restarted"] is False
    assert [request.kwargs["path"] for request in requests[2:4]] == [
        module.PERSISTENT_DIR,
        module.DROPIN_DIR,
    ]
    assert requests[4].kwargs["running"] is False
    assert requests[4].kwargs["restarted"] is False
    assert all(isinstance(request, OperationRequest) for request in requests)


def test_persistent_cleanup_does_not_bounce_unchanged_service(
    persistent_example,
):
    module = persistent_example
    requests = cleanup_requests(
        module,
        host(),
        (
            (module.PERSISTENT_DROPIN_CONTENT, "644", "root", "root"),
            True,
            None,
            True,
        ),
        frozenset(),
        frozenset(),
    )
    assert [request.func for request in requests] == [
        files.directory,
        systemd.service,
    ]
    assert requests[0].kwargs["path"] == module.PERSISTENT_DIR
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["restarted"] is False


def test_persistent_cleanup_skips_service_bounce_when_config_is_restored_in_place(
    persistent_example,
):
    module = persistent_example
    requests = cleanup_requests(
        module,
        host(),
        (
            ("[Journal]\nStorage=volatile\n", "644", "root", "root"),
            True,
            ("2755", "root", "systemd-journal"),
            True,
        ),
        frozenset(),
        frozenset(),
    )
    assert [request.func for request in requests] == [
        files.install,
        systemd.service,
    ]
    assert requests[0].kwargs["dest"] == module.PERSISTENT_DROPIN_PATH
    assert requests[1].kwargs["running"] is True
    assert requests[1].kwargs["restarted"] is False


def test_persistent_cleanup_stops_before_directory_when_only_directory_changed(
    persistent_example,
):
    module = persistent_example
    requests = cleanup_requests(
        module,
        host(),
        (
            (module.PERSISTENT_DROPIN_CONTENT, "644", "root", "root"),
            True,
            None,
            True,
        ),
        frozenset(),
        frozenset({"web1"}),
    )
    assert [request.func for request in requests] == [
        systemd.service,
        files.directory,
        systemd.service,
    ]
    assert requests[0].kwargs["running"] is False
    assert requests[1].kwargs["path"] == module.PERSISTENT_DIR
    assert requests[1].kwargs["present"] is False
    assert requests[2].kwargs["running"] is True
    assert requests[2].kwargs["restarted"] is False


def test_persistent_disable_deploy_covers_disabled_path(
    persistent_disable_example,
):
    module = persistent_disable_example
    requests = list(module.deploy(host()))
    assert [request.func for request in requests] == [
        systemd_journald.persistent,
        systemd_journald.persistent,
    ]
    assert [request.kwargs["enabled"] for request in requests] == [False, False]
    assert all(request.sudo.elevates() for request in requests)
    assert all(request.when == (module.is_supported,) for request in requests)
    assert module.is_supported(host("web1"))
    assert module.is_supported(SimpleNamespace(name="web2", family="RedHat"))
    assert not module.is_supported(SimpleNamespace(name="alpine", family="Alpine"))


def test_vacuum_deploy_covers_size_time_and_files_limits(vacuum_example):
    module = vacuum_example
    requests = list(module.deploy(host()))
    assert [request.func for request in requests] == [systemd_journald.vacuum] * 3
    assert requests[0].kwargs == {"size": "500M"}
    assert requests[1].kwargs == {"time": "14d"}
    assert requests[2].kwargs == {"files": 20}
    assert all(request.sudo.elevates() for request in requests)
    assert all(request.when == (module.is_supported,) for request in requests)
    assert module.is_supported(host("web1"))
    assert module.is_supported(SimpleNamespace(name="web2", family="RedHat"))
    assert not module.is_supported(SimpleNamespace(name="alpine", family="Alpine"))


def test_persistent_changed_state_detects_actual_post_apply_changes(
    persistent_example, monkeypatch
):
    module = persistent_example
    target = host()
    snapshot = {
        target.name: (
            ("[Journal]\nStorage=volatile\n", "644", "root", "root"),
            True,
            None,
            True,
        )
    }
    fake_gather_fact(
        monkeypatch,
        module,
        {
            (FileContents, module.PERSISTENT_DROPIN_PATH): (
                module.PERSISTENT_DROPIN_CONTENT
            ),
            (File, module.PERSISTENT_DROPIN_PATH): {
                "mode": 644,
                "user": "root",
                "group": "root",
            },
            (Directory, module.PERSISTENT_DIR): {
                "mode": 2755,
                "user": "root",
                "group": "systemd-journal",
            },
        },
    )
    assert asyncio.run(module._changed_state([target], snapshot)) == (
        frozenset({"web1"}),
        frozenset({"web1"}),
    )

    fake_gather_fact(
        monkeypatch,
        module,
        {
            (FileContents, module.PERSISTENT_DROPIN_PATH): (
                "[Journal]\nStorage=volatile\n"
            ),
            (File, module.PERSISTENT_DROPIN_PATH): {
                "mode": 644,
                "user": "root",
                "group": "root",
            },
            (Directory, module.PERSISTENT_DIR): None,
        },
    )
    assert asyncio.run(module._changed_state([target], snapshot)) == (
        frozenset(),
        frozenset(),
    )

    metadata_snapshot = {
        target.name: (
            (module.PERSISTENT_DROPIN_CONTENT, "644", "root", "root"),
            True,
            ("2755", "root", "root"),
            True,
        )
    }
    fake_gather_fact(
        monkeypatch,
        module,
        {
            (FileContents, module.PERSISTENT_DROPIN_PATH): (
                module.PERSISTENT_DROPIN_CONTENT
            ),
            (File, module.PERSISTENT_DROPIN_PATH): {
                "mode": 644,
                "user": "root",
                "group": "root",
            },
            (Directory, module.PERSISTENT_DIR): {
                "mode": 2755,
                "user": "root",
                "group": "systemd-journal",
            },
        },
    )
    assert asyncio.run(module._changed_state([target], metadata_snapshot)) == (
        frozenset(),
        frozenset({"web1"}),
    )
