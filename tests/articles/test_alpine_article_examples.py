# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Focused offline checks for the runnable Alpine article examples.

These tests import the actual scripts under ``examples/articles/alpine`` rather
than only the article's fenced copies. They build requests but never execute
them, so no Docker, SSH, or network connection is opened.
"""

import importlib
import json
import sys
from pathlib import Path

import pytest

from reemote import Host, OperationRequest, iptables

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
EXAMPLE_DIR = REPO_ROOT / "examples" / "articles" / "alpine"
ARTICLE = REPO_ROOT / "docs" / "articles" / "alpine.md"
EXAMPLE_NAMES = (
    "alpine_article_common",
    "bootstrap",
    "configure",
    "fallback",
    "firewall",
    "hello",
    "inventory_summary",
    "restart_ssh",
    "stage_scan",
)


@pytest.fixture(scope="module")
def examples():
    """Import every runnable module by its real sibling-import name."""
    sys.path.insert(0, str(EXAMPLE_DIR))
    try:
        return {name: importlib.import_module(name) for name in EXAMPLE_NAMES}
    finally:
        sys.path.remove(str(EXAMPLE_DIR))


# A stand-in entry lets the offline request tests run without inspecting the
# repository inventory; loader selection is proved separately on synthetic data.
STAND_IN = [{"host": "alpine", "family": "Alpine", "connection": {}}]


@pytest.fixture(scope="module")
def host():
    """A lazily connected Host value; constructing it sends no command."""
    return Host.from_inventory(STAND_IN[0])


def drain(factory, host: Host, **kwargs) -> list[OperationRequest]:
    requests = list(factory(host, **kwargs))
    assert requests, f"{factory.__name__} built no requests"
    assert all(isinstance(request, OperationRequest) for request in requests)
    for request in requests:
        hash(request)
    return requests


def request_names(requests: list[OperationRequest]) -> set[str]:
    return {request.name for request in requests}


def test_every_example_shares_the_common_alpine_inventory_binding(examples):
    common = examples["alpine_article_common"]
    for name, module in examples.items():
        assert module.INVENTORY is common.INVENTORY, name


def test_alpine_loader_keeps_only_alpine_hosts(examples, tmp_path, monkeypatch):
    common = examples["alpine_article_common"]
    path = tmp_path / "inventory.json"
    monkeypatch.setattr(common, "INVENTORY_PATH", path)
    path.write_text(
        json.dumps(
            [
                {"host": "u1", "family": "Ubuntu", "connection": {}},
                {"host": "a1", "family": "Alpine", "connection": {}},
                {"host": "r1", "family": "RedHat", "connection": {}},
            ]
        ),
        encoding="utf-8",
    )
    assert common._load_alpine_inventory() == [
        {"host": "a1", "family": "Alpine", "connection": {}}
    ]
    path.write_text(json.dumps([]), encoding="utf-8")
    assert common._load_alpine_inventory() == []


def test_privileged_examples_mark_every_request_for_doas(examples, host):
    factories = (
        examples["bootstrap"].deploy,
        examples["configure"].deploy,
        examples["firewall"].deploy,
        examples["restart_ssh"].harden,
        examples["stage_scan"].deploy,
    )
    for factory in factories:
        requests = drain(factory, host)
        assert all(request.doas.elevates() for request in requests), factory.__name__

    restart = drain(
        examples["restart_ssh"].restart,
        host,
        notified=frozenset({host.name}),
    )
    assert all(request.doas.elevates() for request in restart)


def test_hello_remains_unprivileged_and_writes_only_under_tmp(examples, host):
    requests = drain(examples["hello"].deploy, host)
    assert len(requests) == 2
    assert all(not request.doas.elevates() for request in requests)
    assert all(request.kwargs["dest"].startswith("/tmp/") for request in requests)


def test_apply_flag_defaults_to_preview_and_requires_explicit_opt_in(
    examples, monkeypatch
):
    parse_apply_flag = examples["alpine_article_common"].parse_apply_flag

    monkeypatch.setattr(sys, "argv", ["example.py"])
    assert parse_apply_flag("example") is False

    monkeypatch.setattr(sys, "argv", ["example.py", "--apply"])
    assert parse_apply_flag("example") is True


@pytest.mark.asyncio
async def test_execute_previews_first_and_applies_only_after_opt_in(
    examples, monkeypatch
):
    common = examples["alpine_article_common"]
    monkeypatch.setattr(common, "INVENTORY", STAND_IN)
    calls = []
    report = object()

    async def fake_run(inventory, deploy, dry=False):
        calls.append((inventory, deploy, dry))
        if dry:
            return [], None, []
        return [], report, []

    monkeypatch.setattr(common, "run", fake_run)
    monkeypatch.setattr(common, "format_plan", lambda plans: "plan")
    monkeypatch.setattr(
        common, "format_log", lambda result, **kwargs: "log"
    )

    def empty_deploy(host):
        yield from ()

    assert await common.execute(empty_deploy, apply_changes=False) is None
    assert [call[2] for call in calls] == [True]

    calls.clear()
    assert await common.execute(empty_deploy, apply_changes=True) is report
    assert [call[2] for call in calls] == [True, False]
    assert calls[0][1] is calls[1][1]


def test_configure_network_and_dns_writes_are_independent_opt_ins(examples, host):
    configure = examples["configure"]

    default = drain(configure.deploy, host)
    assert default == drain(configure.build_deploy, host)
    assert "Configure network interfaces" not in request_names(default)
    assert "Configure DNS" not in request_names(default)

    network = drain(configure.build_deploy, host, network=True)
    assert "Configure network interfaces" in request_names(network)
    assert "Configure DNS" not in request_names(network)

    dns = drain(configure.build_deploy, host, dns=True)
    assert "Configure network interfaces" not in request_names(dns)
    assert "Configure DNS" in request_names(dns)

    both = drain(configure.build_deploy, host, network=True, dns=True)
    assert {"Configure network interfaces", "Configure DNS"} <= request_names(both)
    assert all(request.doas.elevates() for request in both)


def test_configure_cli_parses_network_and_dns_opt_ins(examples):
    parse_configure_args = examples["configure"].parse_configure_args

    defaults = parse_configure_args([])
    assert defaults.apply is False
    assert defaults.network is False
    assert defaults.dns is False

    enabled = parse_configure_args(["--apply", "--network", "--dns"])
    assert enabled.apply is True
    assert enabled.network is True
    assert enabled.dns is True


def test_configure_keeps_firewall_mutations_in_the_separate_example(examples, host):
    configure_requests = drain(examples["configure"].deploy, host)
    assert not any(
        request.func in (iptables.rule, iptables.save) for request in configure_requests
    )
    assert all(
        request.kwargs.get("dest") != "/etc/iptables/rules-save"
        for request in configure_requests
    )

    firewall_requests = drain(examples["firewall"].deploy, host)
    firewall_names = request_names(firewall_requests)
    assert "Accept established connections" in firewall_names
    assert "Persist firewall rules" in firewall_names
    assert any(request.func is iptables.rule for request in firewall_requests)
    assert any(request.func is iptables.save for request in firewall_requests)


def test_configure_installs_both_dcron_runtime_and_openrc_script(examples):
    packages = examples["configure"].BASELINE_PACKAGES
    assert "dcron" in packages
    assert "dcron-openrc" in packages


def test_article_puts_clone_instructions_after_ssh_inventory():
    text = ARTICLE.read_text(encoding="utf-8")
    inventory_heading = "## Inventory for SSH connections to Alpine hosts"
    examples_heading = "## Runnable examples for the inventory Alpine host"
    assert text.index(inventory_heading) < text.index(examples_heading)

    section = text.split(examples_heading, 1)[1].split("\n## ", 1)[0]
    assert "https://github.com/kimjarvis/reemote" in section
    assert "git clone https://github.com/kimjarvis/reemote.git" in section
    assert "--network" in section
    assert "--dns" in section


def test_article_documents_completed_live_ssh_convergence():
    text = ARTICLE.read_text(encoding="utf-8")
    validation = text.split("## Test the examples, then check convergence", 1)[1]
    validation = validation.split("\n## ", 1)[0]

    assert "real Alpine" in validation
    assert "bootstrap.py" in validation
    assert "configure.py" in validation
    assert "apk.update" in validation
    assert "converg" in validation.lower()
