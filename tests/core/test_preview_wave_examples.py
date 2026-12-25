# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Full-preview tests for the ``barrier_act`` and ``control_fetch`` examples."""

import importlib.util
import io
import pathlib

import pytest

from reemote import run_waves
from reemote.core import op
from reemote.modules import files
from reemote.modules.server import LinuxDistribution
from reemote.stages import ActionRequest, ControlRequest, FactRequest, control, fact
from tests.simulated_host import SimulatedHost

WAVES_ROOT = (
    pathlib.Path(__file__).resolve().parent.parent.parent / "examples" / "core" / "waves"
)
SHELL_STAND_IN = {"exit_status": 0, "stdout": "", "stderr": ""}
DISTRIBUTION = {
    "name": "Ubuntu",
    "family": "Debian",
    "major": 24,
    "minor": 4,
    "release_meta": {},
}


def load_example(filename: str, module_name: str):
    path = WAVES_ROOT / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_inventory() -> list[dict]:
    return [
        {
            "host": "host1",
            "family": "Ubuntu",
            "connection": {
                "address": "192.0.2.10",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
        }
    ]


def make_host(entry: dict, *, distribution: dict | None = None) -> SimulatedHost:
    host = SimulatedHost.from_inventory(entry)
    host.privilege_tools = {"sudo": "usable", "doas": "usable"}
    host.remote_files = {}
    host.shell_results = {}
    if distribution is not None:
        host.linux_distribution = distribution
    return host


async def test_barrier_act_full_preview_omits_the_gated_version_record(capsys):
    module = load_example("barrier_act.py", "barrier_act_example")
    inventory = make_inventory()
    host = make_host(inventory[0])

    report, _hosts = await run_waves(
        inventory,
        module.deploy,
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    assert host.ran_shells == []
    assert host.remote_files == {}
    assert not any(record.truncated for record in report.records)
    assert not any(record.unknown for record in report.records)

    planned = [record for record in report.records if record.planned]
    assert [
        (record.planned.request.name, record.estimated) for record in planned
    ] == [("Install nginx", True)]
    assert planned[0].planned.request.func is module.apt.packages

    actions = [
        record
        for record in report.records
        if isinstance(record.barrier, ActionRequest)
    ]
    assert [
        (
            record.barrier.name,
            record.assumed,
            record.estimated,
            record.outcome,
        )
        for record in actions
    ] == [
        ("Probe nginx before install", True, False, SHELL_STAND_IN),
        ("Probe nginx after install", True, True, SHELL_STAND_IN),
    ]
    assert all(record.barrier.kwargs["command"] == module.PROBE for record in actions)
    assert "Record the deployed version" not in {
        record.planned.request.name for record in planned
    }
    output = capsys.readouterr().out.splitlines()
    assert output == [
        "host1: before install exit=0 (not installed)",
        "host1: after install exit=0 version=None",
    ]


async def test_control_fetch_full_preview_plans_after_empty_text_stand_in(
    monkeypatch: pytest.MonkeyPatch,
):
    module = load_example("control_fetch.py", "control_fetch_example")
    inventory = make_inventory()
    host = make_host(inventory[0], distribution=dict(DISTRIBUTION))
    calls: list[str] = []

    async def spy_fetch(url: str) -> str:
        calls.append(url)
        raise AssertionError("control fetch_key must not be awaited in a preview")

    monkeypatch.setattr(module, "fetch_key", spy_fetch)

    report, _hosts = await run_waves(
        inventory,
        module.deploy,
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    assert calls == []
    assert host.ran_shells == []
    assert host.remote_files == {}
    assert not any(record.truncated for record in report.records)
    assert not any(record.unknown for record in report.records)

    planned = [record for record in report.records if record.planned]
    assert [
        (record.planned.request.name, record.estimated) for record in planned
    ] == [
        ("Ensure the key spool directory", False),
        ("Stage key file", True),
        ("Install key file", True),
    ]
    assert [record.planned.request.func for record in planned] == [
        files.directory,
        files.put,
        files.install,
    ]
    assert planned[2].planned.request.kwargs["dest"] == module.KEY_DESTS["Debian"]

    facts = [
        record
        for record in report.records
        if isinstance(record.barrier, FactRequest)
    ]
    assert [
        (
            record.barrier.fact_cls,
            record.assumed,
            record.estimated,
            record.outcome,
        )
        for record in facts
    ] == [(LinuxDistribution, False, False, DISTRIBUTION)]

    controls = [
        record
        for record in report.records
        if isinstance(record.barrier, ControlRequest)
    ]
    assert [
        (
            record.barrier.func,
            record.barrier.preview,
            record.assumed,
            record.estimated,
            record.outcome,
        )
        for record in controls
    ] == [(spy_fetch, "", True, False, "")]


def default_preview_free_control_body(module):
    """The pre-Stage-4 deploy body, whose control leaves ``preview=None``."""

    def deploy(host):
        yield op(
            files.directory,
            name="Ensure the key spool directory",
            path=module.SPOOL_DIR,
        )
        distro = yield fact(LinuxDistribution, name="Which distribution")
        family = distro["family"]
        dest = module.KEY_DESTS[family]
        url = f"https://example.invalid/keys/{family.lower()}.asc"
        key_text = yield control(module.fetch_key, url, name="Fetch archive key")
        stream = io.BytesIO(key_text.encode("utf-8"))
        yield op(
            files.put,
            name="Stage key file",
            src=stream,
            dest=f"{module.SPOOL_DIR}/{host.name}.asc",
        )
        yield op(
            files.install,
            name="Install key file",
            dest=dest,
            content=key_text,
            mode="0644",
            **module.privilege_kwargs(host.family),
        )

    return deploy


async def test_control_fetch_default_none_preview_truncates_only_its_host(
    monkeypatch: pytest.MonkeyPatch,
):
    module = load_example("control_fetch.py", "control_fetch_default_example")
    inventory = make_inventory()
    host = make_host(inventory[0], distribution=dict(DISTRIBUTION))
    calls: list[str] = []

    async def spy_fetch(url: str) -> str:
        calls.append(url)
        raise AssertionError("control fetch_key must not be awaited in a preview")

    monkeypatch.setattr(module, "fetch_key", spy_fetch)

    report, _hosts = await run_waves(
        inventory,
        default_preview_free_control_body(module),
        host_factory=lambda entry: host,
        dry=True,
        preview_barriers=True,
    )

    assert calls == []
    assert host.ran_shells == []
    assert host.remote_files == {}
    assert not any(record.unknown for record in report.records)

    controls = [
        record
        for record in report.records
        if isinstance(record.barrier, ControlRequest)
    ]
    assert [
        (
            record.barrier.func,
            record.barrier.preview,
            record.assumed,
            record.estimated,
            record.outcome,
        )
        for record in controls
    ] == [(spy_fetch, None, True, False, None)]

    truncated = [record for record in report.records if record.truncated]
    assert len(truncated) == 1
    record = truncated[0]
    assert record.host == "host1"
    assert record.truncated == (
        "AttributeError: 'NoneType' object has no attribute 'encode'"
    )
    assert record.barrier is None
    assert record.planned is None
    assert record.log is None
    assert record.assumed is False
    assert record.estimated is False
