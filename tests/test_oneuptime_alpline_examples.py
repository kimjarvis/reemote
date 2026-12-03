# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline regression tests for the OneUptime Alpine article examples.

The article's runnable blocks are executable documentation: this module reads
the actual fenced source, removes only the script entrypoint calls, and exercises
the definitions with request drains and small control-flow fakes.  No Docker,
Podman, SSH, or network connection is opened.

Keeping the article as the source of truth is deliberate.  Copying the examples
into this test file would let the prose drift while the tests continued to pass;
extracting the fences makes a broken documented command fail the regular pytest
suite instead.
"""

import ast
import json
import re
import sys
import types
from pathlib import Path

import pytest

from reemote import Host, OperationRequest, apk, files, op, openrc, validate_inventory
from reemote.drivers import ApplyReport, LogEntry
from tests.simulated_host import SimulatedHost

REPO_ROOT = Path(__file__).resolve().parent.parent
ARTICLE = REPO_ROOT / "docs" / "articles" / "alpine.md"
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
TEXT_FENCE = re.compile(r"```text\n(.*?)\n```", re.DOTALL)


def article_text() -> str:
    """Read the article, failing loudly if it was not included in the checkout."""
    assert ARTICLE.is_file(), (
        f"{ARTICLE.relative_to(REPO_ROOT)} is required by the offline example "
        "tests; include it when committing the test suite"
    )
    return ARTICLE.read_text(encoding="utf-8")


def python_blocks() -> list[str]:
    """Every Python fence, in document order."""
    return PYTHON_FENCE.findall(article_text())


def block_containing(marker: str) -> str:
    """The unique Python fence containing *marker*."""
    matches = [block for block in python_blocks() if marker in block]
    assert len(matches) == 1, f"expected one Python block containing {marker!r}"
    return matches[0]


def text_block_containing(marker: str) -> str:
    """The unique text fence containing *marker*."""
    matches = [block for block in TEXT_FENCE.findall(article_text()) if marker in block]
    assert len(matches) == 1, f"expected one text block containing {marker!r}"
    return matches[0]


def load_script(source: str, name: str) -> types.ModuleType:
    """Exec a fenced script's definitions without running its entrypoint.

    Article scripts end in either ``asyncio.run(main())`` or a
    ``if __name__ == "__main__":`` guard.  Both are removed from the parsed
    module; imports, constants and function definitions remain exactly as the
    reader sees them.
    """
    tree = ast.parse(source, filename=f"{ARTICLE.name}:{name}")
    kept = []
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            call = node.value
            if (
                isinstance(call.func, ast.Attribute)
                and call.func.attr == "run"
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id == "asyncio"
            ):
                continue
        if (
            isinstance(node, ast.If)
            and ast.unparse(node.test) == "__name__ == '__main__'"
        ):
            continue
        kept.append(node)
    tree.body = kept
    ast.fix_missing_locations(tree)

    module = types.ModuleType(name)
    module.__file__ = str(ARTICLE)
    exec(compile(tree, module.__file__, "exec"), module.__dict__)  # noqa: S102
    return module


def load_yield_snippet(source: str) -> types.ModuleType:
    """Turn two top-level ``yield op(...)`` statements into a deploy function."""
    tree = ast.parse(source, filename=f"{ARTICLE.name}:openrc-snippet")
    function = ast.FunctionDef(
        name="deploy",
        args=ast.arguments(
            posonlyargs=[],
            args=[ast.arg(arg="host")],
            kwonlyargs=[],
            kw_defaults=[],
            defaults=[],
        ),
        body=tree.body,
        decorator_list=[],
    )
    module = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(module)

    namespace = types.ModuleType("openrc_snippet")
    namespace.op = op
    namespace.openrc = openrc
    exec(compile(module, str(ARTICLE), "exec"), namespace.__dict__)  # noqa: S102
    return namespace


def drain(factory, host: Host) -> list[OperationRequest]:
    """Build every request and prove the documented arguments stay hashable."""
    requests = list(factory(host))
    assert requests, "the documented deploy built no requests"
    assert all(isinstance(request, OperationRequest) for request in requests)
    for request in requests:
        hash(request)
    return requests


def requests_by_name(requests: list[OperationRequest]) -> dict[str, OperationRequest]:
    """Index requests by their human-readable name."""
    return {request.name: request for request in requests}


def docker_host() -> Host:
    """A real DockerHost value without connecting to a container."""
    return Host.from_inventory(
        {
            "host": "alpine-lab",
            "family": "Alpine",
            "connection": {
                "connector": "docker",
                "identifier": "alpine-lab",
                "docker_cmd": "podman",
            },
        }
    )


def ssh_host() -> Host:
    """A real SSH Host value without opening its connection."""
    return Host.from_inventory(
        {
            "host": "alpine-edge01",
            "family": "Alpine",
            "connection": {
                "connector": "ssh",
                "address": "10.0.9.10",
                "port": 22,
                "username": "admin",
                "key_path": "~/.ssh/id_ed25519",
            },
        }
    )


@pytest.fixture
def configure_module() -> types.ModuleType:
    """The article's configure.py definitions, imported without main()."""
    return load_script(block_containing("# configure.py"), "article_configure")


def test_article_contains_the_expected_runnable_surface():
    """The extraction is non-vacuous and every documented block still parses."""
    blocks = python_blocks()
    assert len(blocks) >= 9
    for index, block in enumerate(blocks):
        ast.parse(block, filename=f"{ARTICLE.name}:python-{index}")

    markers = (
        "# hello.py",
        "inventory = json.loads",
        "# bootstrap.py",
        "# configure.py",
        "# stage_scan.py",
        'name="Enable sshd"',
        "# restart_ssh.py",
        "# inventory_summary.py",
        "# fallback.py",
    )
    for marker in markers:
        block_containing(marker)


def test_ssh_inventory_example_validates_without_connecting():
    """The JSON inventory is accepted and its key path reaches asyncssh options."""
    match = JSON_FENCE.search(article_text())
    assert match is not None, "the SSH inventory JSON fence is missing"
    inventory = json.loads(match.group(1))

    validate_inventory(inventory)
    host = Host.from_inventory(inventory[0])
    assert host.name == "alpine-edge01"
    assert host.family == "Alpine"
    assert host.group == "edge"
    assert host.tags == ["alpine", "production"]

    address, options = host._connect_options()
    assert address == "10.0.9.10"
    assert options["username"] == "admin"
    assert options["port"] == 22
    assert options["client_keys"] == [str(Path("~/.ssh/id_ed25519").expanduser())]


def test_canonical_example_builds_the_two_host_lockstep_deploy():
    """The introduced canonical example builds two requests on each Docker host."""
    module = load_script(block_containing("# hello.py"), "article_hello")
    assert len(module.INVENTORY) == 2
    assert all(
        entry["connection"]["connector"] == "docker"
        and entry["connection"]["docker_cmd"] == "podman"
        for entry in module.INVENTORY
    )

    for entry in module.INVENTORY:
        requests = drain(module.deploy, Host.from_inventory(entry))
        assert [request.name for request in requests] == [
            "Write a greeting",
            "Record the host name",
        ]
        assert requests[0].kwargs["content"] == "Hello from reemote!\n"
        assert requests[1].kwargs["content"] == f"written on {entry['host']}\n"


async def test_canonical_example_runs_dry_then_apply_with_lockstep_output(
    monkeypatch, capsys
):
    """The documented script previews, applies, and prints lockstep evidence."""
    module = load_script(block_containing("# hello.py"), "article_hello_simulated")
    real_run = module.run
    runs = []

    async def simulated_run(inventory, deploy, *, dry=False):
        result = await real_run(
            inventory,
            deploy,
            host_factory=SimulatedHost.from_inventory,
            dry=dry,
        )
        runs.append((dry, result))
        return result

    monkeypatch.setattr(module, "run", simulated_run)
    await module.main()

    assert [dry for dry, _result in runs] == [True, False]

    dry_hosts = runs[0][1][2]
    assert [host.name for host in dry_hosts] == ["demo0", "demo1"]
    assert all(not host.remote_files for host in dry_hosts)

    applied_hosts = runs[1][1][2]
    assert [host.name for host in applied_hosts] == ["demo0", "demo1"]
    for host in applied_hosts:
        assert host.remote_files == {
            "/tmp/reemote-hello.txt": b"Hello from reemote!\n",
            "/tmp/reemote-host.txt": f"written on {host.name}\n".encode(),
        }

    output = capsys.readouterr().out
    documented_output = text_block_containing("== Dry run ==")
    assert output.strip() == documented_output.strip()

    dry_output, applied_output = output.split("== Applied ==", 1)
    assert dry_output.startswith("== Dry run ==\n")

    dry_lines = [
        line
        for line in dry_output.splitlines()
        if line.startswith(("demo0:", "demo1:"))
    ]
    assert len(dry_lines) == 4
    for line, prefix in zip(
        dry_lines,
        (
            "demo0: Write a greeting",
            "demo0: Record the host name",
            "demo1: Write a greeting",
            "demo1: Record the host name",
        ),
    ):
        assert line.startswith(prefix)

    applied_lines = [
        line
        for line in applied_output.splitlines()
        if line.startswith(("demo0:", "demo1:"))
    ]
    assert len(applied_lines) == 4
    for line, prefix in zip(
        applied_lines,
        (
            "demo0: Write a greeting",
            "demo1: Write a greeting",
            "demo0: Record the host name",
            "demo1: Record the host name",
        ),
    ):
        assert line.startswith(prefix)


@pytest.mark.parametrize(
    ("marker", "module_name"),
    (
        ("# hello.py", "article_hello_main"),
        ("# configure.py", "article_configure_main"),
    ),
)
async def test_preview_then_apply_entrypoints_use_the_documented_run_contract(
    marker: str, module_name: str, monkeypatch
):
    """The two full scripts preview first, then apply and inspect the report."""
    module = load_script(block_containing(marker), module_name)
    calls = []

    async def fake_run(inventory, deploy, *, dry=False):
        calls.append(dry)
        assert callable(deploy)
        if dry:
            return {}, None, []
        return {}, ApplyReport(), []

    monkeypatch.setattr(module, "run", fake_run)
    if marker == "# configure.py":
        monkeypatch.setattr(sys, "argv", ["configure.py"])
    await module.main()
    assert calls == [True, False]


async def test_bootstrap_entrypoint_prints_the_committed_image(monkeypatch, capsys):
    """The bootstrap script keeps the image id needed by the next step."""
    module = load_script(block_containing("# bootstrap.py"), "article_bootstrap")
    host = types.SimpleNamespace(image_id="sha256:offline-image")

    async def fake_run(inventory, deploy, *, dry=False):
        assert not dry
        assert inventory[0]["connection"]["identifier"] == "alpine:3.20"
        requests = drain(deploy, docker_host())
        assert requests[0].func is apk.packages
        return {}, ApplyReport(), [host]

    monkeypatch.setattr(module, "run", fake_run)
    await module.main()
    assert "BASE_IMAGE=sha256:offline-image" in capsys.readouterr().out


def test_bootstrap_installs_openrc_and_firewall_tooling():
    """The base image contains the prerequisites the later deploy plans against."""
    module = load_script(
        block_containing("# bootstrap.py"), "article_bootstrap_requests"
    )
    request = drain(module.bootstrap, docker_host())[0]
    assert request.func is apk.packages
    assert {"openrc", "iptables"} <= set(request.kwargs["packages"])
    assert request.kwargs["no_cache"] is True


def test_configuration_example_builds_the_complete_alpine_deploy(configure_module):
    """Every major source-article topic maps to a real request in configure.py."""
    requests = drain(
        lambda host: configure_module.build_deploy(host, network=True),
        docker_host(),
    )
    by_name = requests_by_name(requests)

    expected = {
        "Refresh apk indexes",
        "Upgrade installed packages",
        "Install baseline packages",
        "Set timezone",
        "Link timezone data",
        "Configure chrony",
        "Enable sshd",
        "Enable chronyd",
        "Enable dcron",
        "Enable networking at boot",
        "Accept established connections",
        "Accept loopback",
        "Allow TCP port 22",
        "Allow TCP port 80",
        "Allow TCP port 443",
        "Allow ICMP",
        "Drop other input",
        "Drop forwarded traffic",
        "Persist firewall rules",
        "Configure network interfaces",
        "Harden SSH",
        "Enable reverse path filtering",
        "Disable accepting redirects",
        "Increase listen backlog",
        "Increase file handle limit",
        "Schedule weekly compliance scan",
    }
    assert set(by_name) == expected
    assert "procps-ng" in by_name["Install baseline packages"].kwargs["packages"]
    assert by_name["Enable dcron"].kwargs["service"] == "dcron"
    assert by_name["Allow ICMP"].kwargs["extras"] == "--icmp-type any"
    assert by_name["Allow ICMP"].kwargs["append"] is False
    assert (
        by_name["Persist firewall rules"].kwargs["path"] == "/etc/iptables/rules-save"
    )


def test_configuration_example_separates_docker_and_ssh_host_state(configure_module):
    """Container-safe skips do not remove hostname or opt-in DNS management."""
    docker_requests = requests_by_name(drain(configure_module.deploy, docker_host()))
    ssh_requests = requests_by_name(drain(configure_module.deploy, ssh_host()))

    assert "Configure network interfaces" not in docker_requests
    assert "Configure network interfaces" not in ssh_requests
    assert "Configure DNS" not in docker_requests
    assert "Configure DNS" not in ssh_requests
    assert "Set persistent hostname" not in docker_requests
    assert "Set runtime hostname" not in docker_requests
    assert ssh_requests["Set persistent hostname"].kwargs["dest"] == "/etc/hostname"
    assert ssh_requests["Set runtime hostname"].kwargs["hostname"] == "alpine-edge01"

    network_requests = requests_by_name(
        drain(
            lambda host: configure_module.build_deploy(host, network=True),
            ssh_host(),
        )
    )
    assert network_requests["Configure network interfaces"].kwargs["dest"] == (
        "/etc/network/interfaces"
    )

    dns_requests = requests_by_name(
        drain(
            lambda host: configure_module.build_deploy(host, dns=True),
            ssh_host(),
        )
    )
    assert dns_requests["Configure DNS"].kwargs["dest"] == "/etc/resolv.conf"
    docker_dns_requests = requests_by_name(
        drain(
            lambda host: configure_module.build_deploy(host, dns=True),
            docker_host(),
        )
    )
    assert "Configure DNS" not in docker_dns_requests

    for name in (
        "Enable reverse path filtering",
        "Disable accepting redirects",
        "Increase listen backlog",
        "Increase file handle limit",
    ):
        assert docker_requests[name].kwargs["sysctl_set"] is False
        assert docker_requests[name].kwargs["reload"] is False
        assert "sysctl_set" not in ssh_requests[name].kwargs
        assert "reload" not in ssh_requests[name].kwargs


def test_configuration_cli_keeps_network_and_dns_opt_in(configure_module, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["configure.py"])
    defaults = configure_module.parse_configure_args()
    assert defaults.network is False
    assert defaults.dns is False

    monkeypatch.setattr(sys, "argv", ["configure.py", "--network", "--dns"])
    enabled = configure_module.parse_configure_args()
    assert enabled.network is True
    assert enabled.dns is True


def test_ssh_transform_is_pure_and_idempotent(configure_module):
    """The documented module-level transform is stable across repeated applies."""
    original = (
        "#PermitRootLogin prohibit-password\n"
        "PasswordAuthentication yes\n"
        "#MaxAuthTries 6\n"
    )
    once = configure_module.harden_ssh(original)
    twice = configure_module.harden_ssh(once)

    assert once == twice
    assert "PermitRootLogin no" in once
    assert "PasswordAuthentication no" in once
    assert "MaxAuthTries 3" in once


def test_inline_openrc_example_builds_boot_membership_requests():
    """The short OpenRC snippet yields sshd and dcron without starting them."""
    module = load_yield_snippet(block_containing('name="Enable sshd"'))
    requests = drain(module.deploy, docker_host())

    assert [request.kwargs["service"] for request in requests] == ["sshd", "dcron"]
    assert all(request.func is openrc.service for request in requests)
    assert all(request.kwargs["running"] is None for request in requests)
    assert all(request.kwargs["enabled"] is True for request in requests)


def test_scan_staging_example_installs_the_cron_target(configure_module, monkeypatch):
    """stage_scan.py imports configure safely and installs an executable script."""
    monkeypatch.setitem(sys.modules, "configure", configure_module)
    module = load_script(block_containing("# stage_scan.py"), "article_stage_scan")
    request = drain(module.stage, docker_host())[0]

    assert request.func is files.install
    assert request.kwargs["dest"] == "/usr/local/bin/compliance-scan.sh"
    assert request.kwargs["mode"] == "0755"
    assert request.kwargs["content"].startswith("#!/bin/sh\n")


def changed_report(host: Host, *, changed: bool) -> ApplyReport:
    """A minimal real ApplyReport for the documented handler helper."""
    return ApplyReport(
        [LogEntry(host=host.name, name="Harden SSH", changed=changed, reason="test")]
    )


async def test_docker_handler_reports_a_change_without_starting_openrc(
    configure_module, monkeypatch, capsys
):
    """A notified Docker host skips the impossible init-service restart."""
    monkeypatch.setitem(sys.modules, "configure", configure_module)
    module = load_script(block_containing("# restart_ssh.py"), "article_restart_ssh")
    host = docker_host()
    calls = []

    async def fake_run(inventory, deploy, *, dry=False):
        calls.append((inventory, deploy))
        return {}, changed_report(host, changed=True), [host]

    monkeypatch.setattr(module, "run", fake_run)
    await module.main()

    assert len(calls) == 1
    assert "restart skipped in Docker lab" in capsys.readouterr().out


async def test_unchanged_docker_handler_does_not_run_a_second_deploy(
    configure_module, monkeypatch, capsys
):
    """An empty notification set performs no handler run at all."""
    monkeypatch.setitem(sys.modules, "configure", configure_module)
    module = load_script(
        block_containing("# restart_ssh.py"), "article_restart_ssh_noop"
    )
    host = docker_host()
    calls = []

    async def fake_run(inventory, deploy, *, dry=False):
        calls.append((inventory, deploy))
        return {}, changed_report(host, changed=False), [host]

    monkeypatch.setattr(module, "run", fake_run)
    await module.main()

    assert len(calls) == 1
    assert "no restart needed" in capsys.readouterr().out


async def test_ssh_handler_runs_the_openrc_restart_only_when_notified(
    configure_module, monkeypatch
):
    """The SSH branch turns the notification into one restarted=True request."""
    monkeypatch.setitem(sys.modules, "configure", configure_module)
    inventory_match = JSON_FENCE.search(article_text())
    assert inventory_match is not None
    monkeypatch.setattr(
        configure_module, "INVENTORY", json.loads(inventory_match.group(1))
    )
    module = load_script(
        block_containing("# restart_ssh.py"), "article_restart_ssh_live"
    )
    host = ssh_host()
    handler_requests = []
    runs = []

    async def fake_run(inventory, deploy, *, dry=False):
        runs.append((inventory, deploy))
        if len(runs) == 1:
            return {}, changed_report(host, changed=True), [host]
        handler_requests.extend(drain(deploy, host))
        return {}, ApplyReport(), [host]

    monkeypatch.setattr(module, "run", fake_run)
    await module.main()

    assert len(handler_requests) == 1
    request = handler_requests[0]
    assert request.func is openrc.service
    assert request.kwargs["service"] == "sshd"
    assert request.kwargs["restarted"] is True


class FakeFactHost:
    """Small host value for the monitoring example's explicit-close contract."""

    def __init__(self, entry):
        self.name = entry["host"]
        self.closed = False

    async def aclose(self):
        self.closed = True


async def test_monitoring_example_gathers_facts_and_closes_hosts(
    configure_module, monkeypatch, capsys
):
    """inventory_summary.py reads typed facts and owns none of the connections."""
    monkeypatch.setitem(sys.modules, "configure", configure_module)
    module = load_script(block_containing("# inventory_summary.py"), "article_summary")
    hosts = [FakeFactHost(entry) for entry in configure_module.INVENTORY]
    gathered = []

    async def fake_gather_fact(selected, fact):
        gathered.append(fact)
        return {host.name: fact.__name__ for host in selected}

    monkeypatch.setattr(
        module, "Host", types.SimpleNamespace(from_inventory=lambda entry: hosts[0])
    )
    monkeypatch.setattr(module, "gather_fact", fake_gather_fact)
    await module.main()

    assert [fact.__name__ for fact in gathered] == [
        "Hostname",
        "LinuxDistribution",
        "Memory",
    ]
    assert hosts[0].closed is True
    assert "alpine-lab" in capsys.readouterr().out


async def test_fallback_example_treats_nonzero_probe_as_data(
    configure_module, monkeypatch, capsys
):
    """fallback.py runs the second probe instead of raising on exit status 1."""
    monkeypatch.setitem(sys.modules, "configure", configure_module)
    module = load_script(block_containing("# fallback.py"), "article_fallback")
    host = FakeFactHost(configure_module.INVENTORY[0])
    calls = []

    async def fake_gather_action(selected, action, **kwargs):
        calls.append(([item.name for item in selected], action, kwargs))
        return {host.name: {"exit_status": 1, "stdout": "", "stderr": ""}}

    monkeypatch.setattr(
        module, "Host", types.SimpleNamespace(from_inventory=lambda entry: host)
    )
    monkeypatch.setattr(module, "gather_action", fake_gather_action)
    await module.main()

    assert len(calls) == 2
    assert calls[0][2]["command"] == "test -x /opt/app/primary-task.sh"
    assert calls[1][2]["command"] == "test -x /opt/app/fallback-task.sh"
    assert "fallback" in capsys.readouterr().out
