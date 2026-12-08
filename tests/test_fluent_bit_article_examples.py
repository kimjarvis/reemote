# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Execute every Fluent Bit article example offline against persistent hosts."""

import ast
import copy
import hashlib
import importlib
import inspect
import json
import re
import shlex
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from reemote import CommandError, Host, Shell, fluent_bit, run, validate_inventory
from reemote.modules.apt.apt import AptUpdateCommand
from reemote.modules.files.files import InstallCommand, InstallValidateCommand
from reemote.modules.fluent_bit.fluent_bit import FluentBitPackageCommand
from reemote.modules.systemd.systemd import SystemctlCommand
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
ARTICLE = ROOT / "docs/articles/fluent_bit.md"
EXAMPLES = ROOT / "examples/articles/fluent_bit"
NAMES = (
    "fluent_bit_article_common",
    "fluent_bit_hello",
    "fluent_bit_bootstrap",
    "fluent_bit_cpu",
    "fluent_bit_service",
    "fluent_bit_logs",
    "fluent_bit_inspect",
)
CONFIG_PATH = "/etc/fluent-bit/fluent-bit.conf"
UNIT = "fluent-bit.service"
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)


def distro(distro_id="rocky", major=9):
    return {
        "name": "Rocky Linux",
        "family": "RedHat",
        "major": major,
        "minor": 0,
        "release_meta": {"ID": distro_id},
    }


def ubuntu_distro(codename="noble"):
    # ``server.LinuxDistribution`` reports the Ansible-style family, so an
    # Ubuntu host reads as ``Debian`` with its codename in ``release_meta`` --
    # the value the vendor apt lane is named after.
    return {
        "name": "Ubuntu",
        "family": "Debian",
        "major": 24,
        "minor": 4,
        "release_meta": {"ID": "ubuntu", "VERSION_CODENAME": codename},
    }


@pytest.fixture(scope="module")
def examples():
    old_path = sys.path[:]
    saved = {name: sys.modules.pop(name, None) for name in NAMES}
    sys.path.insert(0, str(EXAMPLES))
    try:
        yield {name: importlib.import_module(name) for name in NAMES}
    finally:
        sys.path[:] = old_path
        for name, module in saved.items():
            sys.modules.pop(name, None)
            if module is not None:
                sys.modules[name] = module


@pytest.fixture
def inventory():
    block = re.search(r"```json\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)
    return json.loads(block[1])


@pytest.fixture
def fleet(examples, inventory, monkeypatch, tmp_path):
    commands = []
    reject = set()
    validations = []

    class FleetHost(SimulatedHost):
        def execute_command(self, cmd, **kwargs):
            commands.append((self.name, cmd))
            if isinstance(cmd, InstallValidateCommand):
                # Model dependency existence/order, not a Fluent Bit parser.
                text = self.remote_files[cmd.spool].decode()
                parser_match = re.search(r"^    Parsers_File (.+)$", text, re.MULTILINE)
                if parser_match:
                    assert parser_match[1] in self.remote_files
                validations.append((self.name, text))
                if self.name in reject:
                    raise CommandError(self.name, cmd.validate, 1, "invalid config")
            return super().execute_command(cmd, **kwargs)

    hosts = {entry["host"]: FleetHost.from_inventory(entry) for entry in inventory}
    for entry in inventory:
        host = hosts[entry["host"]]
        # The inventory ``family`` field does not drive the distribution read:
        # seed each host with its own facts so a mixed fleet dispatches the
        # vendor lane its family actually uses.
        host.linux_distribution = (
            ubuntu_distro() if entry["family"] == "Ubuntu" else distro("almalinux")
        )
        host.services[UNIT] = "inactive"
        monkeypatch.setattr(host, "aclose", AsyncMock())
    calls = []

    async def driver(entries, deploy, *, dry=False):
        result = await run(
            entries, deploy, host_factory=lambda entry: hosts[entry["host"]], dry=dry
        )
        calls.append((dry, result))
        return result

    common = examples[NAMES[0]]
    monkeypatch.setattr(common, "run", driver)
    factory = SimpleNamespace(from_inventory=lambda entry: hosts[entry["host"]])
    monkeypatch.setattr(examples["fluent_bit_bootstrap"], "Host", factory)
    monkeypatch.setattr(examples["fluent_bit_inspect"], "Host", factory)
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(inventory))
    key_path = tmp_path / "fluentbit.key"
    key_path.write_text(
        "-----BEGIN PGP PUBLIC KEY BLOCK-----\noffline-public-key-fixture\n"
        "-----END PGP PUBLIC KEY BLOCK-----\n"
    )
    return SimpleNamespace(
        hosts=hosts,
        commands=commands,
        calls=calls,
        inventory=inventory,
        path=path,
        key_path=key_path,
        reject=reject,
        validations=validations,
        common=common,
    )


async def invoke(examples, fleet, name, *args):
    argv = ["--inventory", str(fleet.path), *args]
    if name == "fluent_bit_bootstrap":
        argv += ["--repo-key", str(fleet.key_path)]
    return await examples[name].main(argv)


async def replay(examples, fleet, marker):
    tail = ARTICLE.read_text().split(f"<!-- {marker} -->", 1)[1]
    block = re.search(r"```bash\n(.*?)\n```", tail, re.DOTALL)[1]
    for line in block.splitlines():
        command = shlex.split(line)
        assert command[:3] == ["uv", "run", "python"]
        argv = command[4:]
        argv[argv.index("--inventory") + 1] = str(fleet.path)
        if "--repo-key" in argv:
            argv[argv.index("--repo-key") + 1] = str(fleet.key_path)
        await examples[Path(command[3]).stem].main(argv)


def test_canonical_copy_structure_and_navigation():
    heading = "## Try the canonical example first"
    alpine = (ROOT / "docs/articles/alpine.md").read_text()
    canonical = alpine.split(heading, 1)[1].split("\n## ", 1)[0].strip()
    text = ARTICLE.read_text()
    copied = text.split(heading, 1)[1].split("\n## ", 1)[0].strip()
    bridge = (
        "Unlike the throwaway-container quickstart, the migration examples below reuse "
        "the same Ubuntu and RedHat-family hosts, so repeated runs demonstrate convergence "
        "against persistent host state. The existing-container demonstration mentioned "
        "above belongs to the [Alpine walkthrough](https://github.com/kimjarvis/reemote/blob/main/docs/articles/alpine.md); here we use "
        "SSH throughout."
    )
    assert copied == canonical + "\n\n" + bridge
    assert text.startswith("# How to install and configure Fluent Bit using Python\n")
    intro = text.split("\n## ", 1)[0]
    assert "Fluent Bit is" in intro and "Reemote is" in intro
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    assert text.index("## Inventory") < text.index("## Runnable example index")
    assert text.rsplit("\n## ", 1)[-1].startswith("Implementation summary")
    assert "Fluent Bit: articles/fluent_bit.md" in (ROOT / "mkdocs.yml").read_text()


async def test_canonical_python_executes_and_matches_transcript(monkeypatch, capsys):
    source = PYTHON_FENCE.findall(ARTICLE.read_text())[0]
    tree = ast.parse(source)
    tree.body = [
        node
        for node in tree.body
        if not (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and ast.unparse(node.value.func) == "asyncio.run"
        )
    ]
    module = types.ModuleType("fluent_bit_canonical")
    exec(compile(tree, str(ARTICLE), "exec"), module.__dict__)  # noqa: S102
    calls = []

    async def simulated_run(inventory, deploy, *, dry=False):
        result = await run(
            inventory, deploy, host_factory=SimulatedHost.from_inventory, dry=dry
        )
        calls.append((dry, result))
        return result

    monkeypatch.setattr(module, "run", simulated_run)
    await module.main()
    assert [dry for dry, _ in calls] == [True, False]
    assert all(not host.remote_files for host in calls[0][1][2])
    for host in calls[1][1][2]:
        assert host.remote_files["/tmp/reemote-hello.txt"] == b"Hello from reemote!\n"
        assert host.remote_files["/tmp/reemote-host.txt"] == (
            f"written on {host.name}\n".encode()
        )
    expected = re.search(r"```text\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)[1]
    assert capsys.readouterr().out.strip() == expected.strip()


def test_all_inline_python_and_configs_match_examples(examples):
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text())
    assert len(blocks) == 2
    for block in blocks:
        ast.parse(block)
    source = inspect.getsource(examples["fluent_bit_cpu"].deploy).strip()
    assert blocks[1].split("\n", 1)[1] == source
    configs = re.findall(r"```ini\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)
    assert configs == [
        examples["fluent_bit_cpu"].CONFIG.getvalue().strip(),
        examples["fluent_bit_logs"].PARSER_TEXT.strip(),
    ]


@pytest.mark.parametrize("name", NAMES[1:])
def test_every_example_is_indexed_and_direct_cli_help_works(name, tmp_path):
    assert f"[`{name}.py`]" in ARTICLE.read_text()
    assert name not in sys.stdlib_module_names
    result = subprocess.run(
        [sys.executable, str(EXAMPLES / f"{name}.py"), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--inventory" in result.stdout


def test_article_links_and_sources():
    text = ARTICLE.read_text()
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
        if not target.startswith(("https://", "http://", "#")):
            assert (ARTICLE.parent / target.split("#")[0]).resolve().is_file(), target
    for domain in (
        "betterstack.com",
        "docs.fluentbit.io/manual",
        "coralogix.com",
        "https://github.com/kimjarvis/reemote/blob/main/docs/modules/fluent_bit.md",
    ):
        assert domain in text


def test_inventory_selection_covers_both_supported_families(examples, inventory, tmp_path):
    validate_inventory(inventory)
    assert {entry["family"] for entry in inventory} == {"Ubuntu", "RedHat"}
    assert all(entry["connection"]["connector"] == "ssh" for entry in inventory)
    assert all("known_hosts" not in entry["connection"] for entry in inventory)
    common = examples[NAMES[0]]
    assert common.SUPPORTED_FAMILIES == ("Ubuntu", "RedHat")
    path = tmp_path / "inventory.json"
    # Alpine is outside the suite: apk ships no fluent-bit package at all.
    other = {"host": "not-selected", "family": "Alpine", "connection": {}}
    path.write_text(json.dumps([*inventory, other]))
    assert common.load_inventory(path) == inventory
    assert common.is_ubuntu_or_redhat(Host(name="h", family="RedHat"))
    assert common.is_ubuntu_or_redhat(Host(name="h", family="Ubuntu"))
    assert not common.is_ubuntu_or_redhat(Host(name="h", family="Alpine"))
    # An inventory with no supported host is a valid no-op, not an error.
    path.write_text(json.dumps([other]))
    assert common.load_inventory(path) == []
    inventory[0]["connection"] = {
        "connector": "docker",
        "identifier": "ubuntu:24.04",
        "docker_cmd": "podman",
    }
    path.write_text(json.dumps(inventory))
    with pytest.raises(ValueError, match="persistent SSH"):
        common.load_inventory(path)


@pytest.mark.parametrize(
    "name", ("fluent_bit_hello", "fluent_bit_cpu", "fluent_bit_logs")
)
async def test_deploys_preview_apply_and_converge(examples, fleet, name):
    module = examples[name]
    host = next(iter(fleet.hosts.values()))
    requests = list(module.deploy(host))
    assert requests == list(module.deploy(host))
    for request in requests:
        hash(request)
        assert request.when == (fleet.common.is_ubuntu_or_redhat,)
        assert request.sudo.elevates() is (name != "fluent_bit_hello")
    await invoke(examples, fleet, name)
    assert not fleet.commands
    assert all(not h.remote_files for h in fleet.hosts.values())
    await invoke(examples, fleet, name, "--apply")
    assert fleet.commands
    if name != "fluent_bit_hello":
        assert all(h.services[UNIT] == "active" for h in fleet.hosts.values())
        assert all(UNIT in h.enabled_services for h in fleet.hosts.values())
    files_before = {
        name: copy.deepcopy(h.remote_files) for name, h in fleet.hosts.items()
    }
    fleet.commands.clear()
    await invoke(examples, fleet, name, "--apply")
    assert not fleet.commands
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)
    assert files_before == {name: h.remote_files for name, h in fleet.hosts.items()}


@pytest.mark.parametrize(
    "name", ("fluent_bit_hello", "fluent_bit_cpu", "fluent_bit_logs")
)
async def test_off_family_hosts_are_not_mutated(examples, name):
    host = SimulatedHost(name="off", family="Alpine")
    _, report, _ = await run(
        [{"host": "off", "family": "Alpine", "connection": {}}],
        examples[name].deploy,
        host_factory=lambda _: host,
    )
    assert not host.remote_files
    assert not host.services
    assert not any(entry.changed for entry in report.log)


async def test_bootstrap_orders_signed_vendor_repository_before_package(
    examples, fleet
):
    await invoke(examples, fleet, "fluent_bit_bootstrap")
    assert not fleet.commands
    await invoke(examples, fleet, "fluent_bit_bootstrap", "--apply")
    bootstrap = examples["fluent_bit_bootstrap"]
    key = fleet.key_path.read_text(encoding="ascii")
    families = {entry["host"]: entry["family"] for entry in fleet.inventory}
    assert set(families) == set(fleet.hosts)
    for name, family in families.items():
        host = fleet.hosts[name]
        sent = [cmd for host_name, cmd in fleet.commands if host_name == name]
        package_index = next(
            i for i, cmd in enumerate(sent) if isinstance(cmd, FluentBitPackageCommand)
        )
        assert sent[package_index].manager == ("apt" if family == "Ubuntu" else "dnf")
        marker = "sources" if family == "Ubuntu" else "repo"
        assert any(marker in type(cmd).__name__.lower() for cmd in sent[:package_index])
        if family == "Ubuntu":
            assert any(isinstance(cmd, AptUpdateCommand) for cmd in sent[:package_index])
            assert "fluent-bit" in host.apt_packages
            assert not host.packages
            assert host.remote_files[bootstrap.APT_KEY_PATH].decode() == key
            source = host.remote_files[
                f"/etc/apt/sources.list.d/{bootstrap.REPO_ID}.sources"
            ].decode()
            assert "URIs: https://packages.fluentbit.io/ubuntu/noble" in source
            assert "Suites: noble" in source
            assert f"Signed-By: {bootstrap.APT_KEY_PATH}" in source
        else:
            assert not host.apt_packages
            assert "fluent-bit" in host.packages
            assert host.remote_files[bootstrap.EL_KEY_PATH].decode() == key
            source = host.remote_files[
                f"/etc/yum.repos.d/{bootstrap.REPO_ID}.repo"
            ].decode()
            assert "gpgcheck=1" in source and "repo_gpgcheck=1" in source
            assert f"file://{bootstrap.EL_KEY_PATH}" in source
            assert "almalinux/9/" in source
    fleet.commands.clear()
    await invoke(examples, fleet, "fluent_bit_bootstrap", "--apply")
    assert not fleet.commands


@pytest.mark.parametrize(
    ("distro_id", "repository"),
    [
        ("rocky", "rockylinux"),
        ("almalinux", "almalinux"),
        ("centos", "centos"),
        ("rhel", "rockylinux"),
    ],
)
def test_distribution_specific_repository(examples, distro_id, repository):
    bootstrap = examples["fluent_bit_bootstrap"]
    deploy = bootstrap.installer({"h": distro(distro_id)}, "public-key")
    requests = list(deploy(Host(name="h", family="RedHat")))
    for request in requests:
        hash(request)
        assert request.sudo.elevates()
    assert (
        dict(requests[2].kwargs)["baseurl"]
        == f"https://packages.fluentbit.io/{repository}/9/"
    )
    assert list(deploy(Host(name="other", family="Alpine"))) == []


def test_ubuntu_lane_signs_by_the_reviewed_keyring(examples):
    bootstrap = examples["fluent_bit_bootstrap"]
    deploy = bootstrap.installer({"h": ubuntu_distro("resolute")}, "public-key")
    requests = list(deploy(Host(name="h", family="Ubuntu")))
    for request in requests:
        hash(request)
        assert request.sudo.elevates()
    kwargs = dict(requests[2].kwargs)
    assert kwargs["filename"] == bootstrap.REPO_ID
    assert kwargs["uris"] == ("https://packages.fluentbit.io/ubuntu/resolute",)
    assert kwargs["suites"] == ("resolute",)
    assert kwargs["signed_by"] == bootstrap.APT_KEY_PATH
    assert kwargs["update_cache"] is True
    # The install request rides the cache the source write just refreshed, and
    # leaves ``present`` at its default -- name and sudo are meta-parameters, so
    # no operation argument is needed to ask for the package.
    assert requests[3].func is fluent_bit.install
    assert requests[3].kwargs == {}


@pytest.mark.parametrize(
    ("distribution", "expected"),
    [
        (distro("fedora", 39), "Stream 9 or 10"),
        (distro("rocky", 8), "Stream 9 or 10"),
        (ubuntu_distro(""), "VERSION_CODENAME"),
        ({"family": "Alpine", "release_meta": {"ID": "alpine"}}, "Ubuntu and RedHat"),
        ({}, "Ubuntu and RedHat"),
    ],
)
def test_bootstrap_rejects_unsupported_releases_before_deploy(
    examples, distribution, expected
):
    with pytest.raises(ValueError, match=expected):
        examples["fluent_bit_bootstrap"].installer({"h": distribution}, "key")


async def test_bootstrap_rejects_unarmored_key_without_connecting(examples, fleet):
    fleet.key_path.write_text("not a public key")
    with pytest.raises(ValueError, match="ASCII-armored"):
        await invoke(examples, fleet, "fluent_bit_bootstrap", "--apply")
    assert not fleet.calls
    assert not fleet.commands
    assert all(not host.aclose.called for host in fleet.hosts.values())


async def test_bootstrap_closes_fact_connections_on_failure(
    examples, fleet, monkeypatch
):
    module = examples["fluent_bit_bootstrap"]
    monkeypatch.setattr(
        module, "gather_fact", AsyncMock(side_effect=RuntimeError("offline"))
    )
    with pytest.raises(RuntimeError, match="offline"):
        await invoke(examples, fleet, "fluent_bit_bootstrap")
    assert all(host.aclose.await_count == 1 for host in fleet.hosts.values())
    assert not fleet.calls


async def test_documented_workflow_preserves_tail_state_and_converges(examples, fleet):
    await replay(examples, fleet, "initial-workflow")
    assert all(b"Name cpu" in h.remote_files[CONFIG_PATH] for h in fleet.hosts.values())
    await replay(examples, fleet, "log-workflow")
    logs = examples["fluent_bit_logs"]
    for host in fleet.hosts.values():
        assert host.remote_files[CONFIG_PATH].decode() == logs.CONFIG.getvalue()
        assert host.remote_files[logs.PARSER_PATH].decode() == logs.PARSER_TEXT
        assert host.remote_files[f"{logs.LOG_DIR}/sample.jsonl"].decode() == logs.SAMPLE
        host.remote_files[f"{logs.STATE_DIR}/tail.db"] = b"persistent offset database"
        host.remote_files[f"{logs.STATE_DIR}/buffers/chunk"] = b"pending chunk"
    saved = {name: copy.deepcopy(h.remote_files) for name, h in fleet.hosts.items()}
    fleet.commands.clear()
    await replay(examples, fleet, "converged-workflow")
    assert not fleet.commands
    assert saved == {name: h.remote_files for name, h in fleet.hosts.items()}
    assert not any(entry.changed for entry in fleet.calls[-1][1][1].log)


def test_log_pipeline_config_and_fixture(examples):
    logs = examples["fluent_bit_logs"]
    assert hashlib.sha256(logs.PARSER_TEXT.encode()).hexdigest() in logs.PARSER_PATH
    text = logs.CONFIG.getvalue()
    for directive in (
        f"Parsers_File {logs.PARSER_PATH}",
        "Parser article_json",
        "Tag app.local",
        "Regex level ^(warn|error)$",
        "Record managed_by reemote",
        "Format json_lines",
        "storage.type filesystem",
        "storage.total_limit_size 50M",
        "HTTP_Listen 127.0.0.1",
        "storage.metrics On",
        "Read_From_Head On",
        f"DB {logs.STATE_DIR}/tail.db",
    ):
        assert directive in text
    assert [json.loads(line)["level"] for line in logs.SAMPLE.splitlines()] == [
        "info",
        "error",
    ]


async def test_failed_log_validation_preserves_working_cpu_config(examples, fleet):
    await invoke(examples, fleet, "fluent_bit_cpu", "--apply")
    fleet.commands.clear()
    fleet.reject.update(fleet.hosts)
    with pytest.raises(CommandError, match="invalid config"):
        await invoke(examples, fleet, "fluent_bit_logs", "--apply")
    assert not any(isinstance(cmd, SystemctlCommand) for _, cmd in fleet.commands)
    assert not any(
        isinstance(cmd, InstallCommand) and cmd.dest == CONFIG_PATH
        for _, cmd in fleet.commands
    )
    assert all(
        h.remote_files[CONFIG_PATH].decode()
        == examples["fluent_bit_cpu"].CONFIG.getvalue()
        and h.services[UNIT] == "active"
        for h in fleet.hosts.values()
    )


async def test_service_actions_convergence_and_boot_state(examples, fleet):
    await invoke(examples, fleet, "fluent_bit_cpu", "--apply")
    fleet.commands.clear()
    for action in ("stop", "start", "restart"):
        await invoke(examples, fleet, "fluent_bit_service", action)
    assert not fleet.commands
    for action, expected in (("stop", "inactive"), ("start", "active")):
        await invoke(examples, fleet, "fluent_bit_service", action, "--apply")
        assert all(h.services[UNIT] == expected for h in fleet.hosts.values())
        assert all(UNIT in h.enabled_services for h in fleet.hosts.values())
        fleet.commands.clear()
        await invoke(examples, fleet, "fluent_bit_service", action, "--apply")
        assert not fleet.commands
    for _ in range(2):
        await invoke(examples, fleet, "fluent_bit_service", "restart", "--apply")
        assert [cmd.action for _, cmd in fleet.commands] == ["restart", "restart"]
        fleet.commands.clear()
    await invoke(examples, fleet, "fluent_bit_service", "stop", "--apply")
    fleet.commands.clear()
    await invoke(examples, fleet, "fluent_bit_service", "restart", "--apply")
    assert [cmd.action for _, cmd in fleet.commands] == ["start", "start"]
    with pytest.raises(ValueError, match="unsupported"):
        examples["fluent_bit_service"].service_deploy("reload")


async def test_inspection_reads_all_facts_journal_and_closes(
    examples, fleet, monkeypatch
):
    for host in fleet.hosts.values():
        host.fluent_bit_version = "4.2.0"
        host.fluent_bit_config_checks[CONFIG_PATH] = {"valid": True, "errors": []}
        host.fluent_bit_plugins = ["input:cpu", "input:tail", "output:stdout"]
        host.fluent_bit_buffer_stats = {
            "storage_layer": {"chunks": {"total_chunks": 0}}
        }
        host.services[UNIT] = "active"
        host.enabled_services.add(UNIT)
    actions = []

    async def shell(host, command, *, sudo=False, **kwargs):
        actions.append((host.name, command, sudo))
        return {"stdout": "cpu.local: sample", "stderr": "", "exit_status": 0}

    monkeypatch.setattr(Shell, "process", shell)
    result = await invoke(examples, fleet, "fluent_bit_inspect", "--check", "--journal")
    assert set(result) == set(fleet.hosts)
    for row in result.values():
        assert row["version"] == "4.2.0" and row["enabled"] is True
        assert row["config"]["valid"] and row["state"] == "active"
        assert "input:tail" in row["plugins"]
        assert row["storage"]["storage_layer"]["chunks"]["total_chunks"] == 0
        assert row["journal"]["stdout"] == "cpu.local: sample"
    assert len(actions) == len(fleet.hosts)
    assert all(
        command == "journalctl -u fluent-bit --no-pager -n 30" and sudo
        for _, command, sudo in actions
    )
    assert all(host.aclose.await_count >= 1 for host in fleet.hosts.values())
    assert not fleet.commands


async def test_inspection_missing_binary_fails_check_not_plain_inspection(
    examples, fleet
):
    result = await invoke(examples, fleet, "fluent_bit_inspect")
    assert all(
        row["version"] is None and row["storage"] == {} for row in result.values()
    )
    with pytest.raises(SystemExit) as exc:
        await invoke(examples, fleet, "fluent_bit_inspect", "--check")
    assert exc.value.code == 1


async def test_inspection_closes_connections_on_error(examples, fleet, monkeypatch):
    module = examples["fluent_bit_inspect"]
    monkeypatch.setattr(
        module, "gather_fact", AsyncMock(side_effect=RuntimeError("offline"))
    )
    with pytest.raises(RuntimeError, match="offline"):
        await invoke(examples, fleet, "fluent_bit_inspect")
    assert all(host.aclose.await_count == 1 for host in fleet.hosts.values())
    assert not fleet.commands
