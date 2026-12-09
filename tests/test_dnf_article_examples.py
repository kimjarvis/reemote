# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Execute every DNF article recipe offline; no SSH, containers or HTTP access."""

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
import yaml

from reemote import CommandError, dnf, run, validate_inventory
from reemote.modules.files import files as files_module
from reemote.modules.files.files import InstallCommand, InstallValidateCommand
from reemote.modules.systemd.systemd import SystemctlCommand
from tests.simulated_host import SimulatedHost

ROOT = Path(__file__).resolve().parents[1]
ARTICLE = ROOT / "docs/articles/dnf.md"
EXAMPLES = ROOT / "examples/articles/dnf"
NAMES = (
    "common",
    "hello",
    "packages",
    "versions",
    "groups",
    "repositories",
    "maintenance",
    "rpm",
    "streams",
    "server",
    "inspect",
)
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
BRIDGE = (
    "Unlike the throwaway-container quickstart, the migration examples below reuse "
    "the same RedHat-family hosts, so repeated runs demonstrate convergence against "
    "persistent host state. The existing-container demonstration mentioned above "
    "belongs to the [Alpine walkthrough](https://reemote.org/articles/alpine/); here we use SSH throughout."
)
RPM_DATA = b"\xed\xab\xee\xdb\x00offline RPM fixture\xff"
RPM_DIGEST = hashlib.sha256(RPM_DATA).hexdigest()
RPM_URL = "https://artifacts.example.test/myapp.rpm"


@pytest.fixture(scope="module")
def examples():
    old_path = sys.path[:]
    names = [f"dnf_article_{name}" for name in NAMES]
    saved = {name: sys.modules.pop(name, None) for name in names}
    sys.path.insert(0, str(EXAMPLES))
    try:
        yield {name: importlib.import_module(f"dnf_article_{name}") for name in NAMES}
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
    rpm = examples["rpm"]

    class FleetHost(SimulatedHost):
        def execute_command(self, cmd, **kwargs):
            commands.append((self.name, cmd))
            if isinstance(cmd, InstallValidateCommand) and self.name in reject:
                raise CommandError(self.name, cmd.validate, 1, "RPM validation failed")
            if isinstance(cmd, SystemctlCommand):
                assert "nginx" in self.packages
            result = super().execute_command(cmd, **kwargs)
            if isinstance(cmd, InstallCommand) and cmd.dest == rpm.RPM_PATH:
                # Metadata becomes visible only AFTER binary staging. This is
                # not a real RPM parser or a cryptographic signature check.
                assert self.remote_files[rpm.RPM_PATH] == RPM_DATA
                self.rpm_files[rpm.RPM_PATH] = {"name": "myapp", "version": "1.0-1"}
            return result

    hosts = {entry["host"]: FleetHost.from_inventory(entry) for entry in inventory}
    for index, host in enumerate(hosts.values()):
        host.linux_distribution = {
            "name": "AlmaLinux" if index == 0 else "CentOS",
            "family": "RedHat",
            "major": 10 if index == 0 else 9,
            "minor": 0,
            "release_meta": {"ID": "almalinux" if index == 0 else "centos"},
        }
        host.services["nginx.service"] = "inactive"
        host.available_groups.add("Development Tools")
        host.group_packages["Development Tools"] = ("gcc", "make")
        monkeypatch.setattr(host, "aclose", AsyncMock())
        monkeypatch.setattr(
            host, "run_shell", AsyncMock(side_effect=AssertionError("real transport"))
        )
    calls = []

    async def driver(entries, deploy, *, dry=False):
        result = await run(
            entries, deploy, host_factory=lambda entry: hosts[entry["host"]], dry=dry
        )
        calls.append((dry, result))
        return result

    monkeypatch.setattr(examples["common"], "run", driver)
    factory = SimpleNamespace(from_inventory=lambda entry: hosts[entry["host"]])
    monkeypatch.setattr(examples["common"], "Host", factory)
    monkeypatch.setattr(examples["inspect"], "Host", factory)
    fetched = []

    def fetch(url):
        fetched.append(url)
        assert url == RPM_URL
        return RPM_DATA

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fetch)
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(inventory))
    artifact = tmp_path / "myapp.rpm"
    artifact.write_bytes(RPM_DATA)
    return SimpleNamespace(
        hosts=hosts,
        commands=commands,
        calls=calls,
        path=path,
        inventory=inventory,
        reject=reject,
        fetched=fetched,
        artifact=artifact,
    )


async def invoke(examples, fleet, name, *args):
    return await examples[name].main(["--inventory", str(fleet.path), *args])


def test_canonical_structure_navigation_and_references():
    text = ARTICLE.read_text()
    heading = "## Try the canonical example first"
    canonical = (
        (ROOT / "docs/articles/alpine.md")
        .read_text()
        .split(heading, 1)[1]
        .split("\n## ", 1)[0]
        .strip()
    )
    copied = text.split(heading, 1)[1].split("\n## ", 1)[0].strip()
    assert copied == canonical + "\n\n" + BRIDGE
    intro = text.split("\n\n")[1]
    assert "DNF is" in intro and "Reemote is" in intro
    assert text.split("\n## ")[1].startswith("Try the canonical example first")
    assert text.index("## Inventory") < text.index("## Runnable example index")
    assert text.index("## Implementation summary") < text.index("## References")
    assert text.rsplit("\n## ", 1)[-1].startswith("References")
    config = yaml.safe_load((ROOT / "mkdocs.yml").read_text())
    articles = next(item["Articles"] for item in config["nav"] if "Articles" in item)
    modules = next(item["Modules"] for item in articles if "Modules" in item)
    assert {"DNF": "articles/dnf.md"} in modules
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", text):
        if not target.startswith(("http://", "https://", "#")):
            assert (ARTICLE.parent / target.split("#")[0]).resolve().is_file(), target
    for domain in (
        "dnf.readthedocs.io",
        "dnf5.readthedocs.io",
        "rpm.org",
        "docs.fedoraproject.org",
    ):
        assert domain in text
    assert "oneuptime.com" not in text
    assert "Nawaz" not in text


async def test_canonical_fence_executes_and_reproduces_transcript(monkeypatch, capsys):
    tree = ast.parse(PYTHON_FENCE.findall(ARTICLE.read_text())[0])
    tree.body = [
        node
        for node in tree.body
        if not (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and ast.unparse(node.value.func) == "asyncio.run"
        )
    ]
    module = types.ModuleType("dnf_canonical")
    exec(compile(tree, str(ARTICLE), "exec"), module.__dict__)  # noqa: S102
    calls = []

    async def simulated_run(entries, deploy, *, dry=False):
        result = await run(
            entries, deploy, host_factory=SimulatedHost.from_inventory, dry=dry
        )
        calls.append((dry, result))
        return result

    monkeypatch.setattr(module, "run", simulated_run)
    await module.main()
    assert [dry for dry, _ in calls] == [True, False]
    assert all(not host.remote_files for host in calls[0][1][2])
    for host in calls[1][1][2]:
        assert host.remote_files["/tmp/reemote-hello.txt"] == b"Hello from reemote!\n"
        assert (
            host.remote_files["/tmp/reemote-host.txt"]
            == f"written on {host.name}\n".encode()
        )
    expected = re.search(r"```text\n(.*?)\n```", ARTICLE.read_text(), re.DOTALL)[1]
    assert capsys.readouterr().out.strip() == expected.strip()


def test_python_excerpts_match_the_executed_source_functions(examples):
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text())
    assert len(blocks) == 8
    for block in blocks[1:]:
        label, code = block.split("\n", 1)
        filename, symbol = label.removeprefix("# ").split(": ")
        name = Path(filename).stem.removeprefix("dnf_article_")
        assert code == inspect.getsource(getattr(examples[name], symbol)).strip()
        ast.parse(block)


@pytest.mark.parametrize("name", NAMES[1:])
def test_examples_are_indexed_and_help_works_from_any_directory(name, tmp_path):
    filename = f"dnf_article_{name}.py"
    assert f"[`{filename}`]" in ARTICLE.read_text()
    result = subprocess.run(
        [sys.executable, str(EXAMPLES / filename), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--inventory" in result.stdout
    assert ("--apply" in result.stdout) is (name != "inspect")


def test_inventory_selection_validation_and_ssh_only(examples, inventory, tmp_path):
    validate_inventory(inventory)
    assert all(entry["family"] == "RedHat" for entry in inventory)
    assert all(entry["connection"]["connector"] == "ssh" for entry in inventory)
    assert all("known_hosts" not in entry["connection"] for entry in inventory)
    other = {"host": "ubuntu", "family": "Ubuntu", "connection": {}}
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps([*inventory, other]))
    assert examples["common"].load_inventory(path) == inventory
    path.write_text(json.dumps([other]))
    assert examples["common"].load_inventory(path) == []
    inventory[0]["connection"] = {
        "connector": "docker",
        "identifier": "almalinux:10",
        "docker_cmd": "podman",
    }
    path.write_text(json.dumps(inventory))
    with pytest.raises(ValueError, match="persistent SSH"):
        examples["common"].load_inventory(path)


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("hello", ()),
        ("packages", ()),
        ("versions", ("--version", "2.1-1.el9")),
        ("groups", ()),
        ("repositories", ()),
        ("repositories", ("--mode", "vendor")),
        ("maintenance", ()),
        ("streams", ()),
        ("server", ()),
    ],
)
async def test_every_stateful_cli_previews_applies_and_converges(
    examples, fleet, name, args
):
    before = {
        key: copy.deepcopy(host.remote_files) for key, host in fleet.hosts.items()
    }
    await invoke(examples, fleet, name, *args)
    assert not fleet.commands
    assert before == {key: host.remote_files for key, host in fleet.hosts.items()}
    assert all(not host.packages for host in fleet.hosts.values())
    report = await invoke(examples, fleet, name, *args, "--apply")
    assert any(entry.changed for entry in report.log)
    assert fleet.commands
    fleet.commands.clear()
    report = await invoke(examples, fleet, name, *args, "--apply")
    assert not fleet.commands
    assert not any(entry.changed for entry in report.log)


def all_deploys(examples):
    return [
        examples["hello"].deploy,
        examples["packages"].deploy,
        examples["packages"].remove_tree,
        examples["versions"].build_deploy(),
        examples["groups"].build_deploy(),
        examples["groups"].build_deploy(remove=True),
        examples["repositories"].deploy,
        examples["repositories"].build_vendor(),
        examples["repositories"].build_vendor(present=False),
        examples["maintenance"].latest,
        examples["maintenance"].refresh,
        examples["maintenance"].clean,
        examples["maintenance"].upgrade,
        examples["rpm"].build_deploy(content=RPM_DATA),
        examples["rpm"].build_deploy(url=RPM_URL, checksum=f"sha256:{RPM_DIGEST}"),
        examples["streams"].deploy,
        examples["server"].deploy,
    ]


async def test_hashability_privilege_and_off_family_guards(examples):
    host = SimulatedHost(name="off", family="Ubuntu")
    for deploy in all_deploys(examples):
        requests = list(deploy(host))
        assert requests == list(deploy(host))
        for request in requests:
            hash(request)
            assert request.when == (examples["common"].is_redhat,)
            assert request.sudo.elevates() is (deploy is not examples["hello"].deploy)
        _, report, _ = await run(
            [{"host": "off", "family": "Ubuntu", "connection": {}}],
            deploy,
            host_factory=lambda _: host,
        )
        assert not any(entry.changed or entry.commands for entry in report.log)
    assert not host.packages and not host.remote_files


async def test_package_batch_and_removal_preserve_other_packages(examples, fleet):
    await invoke(examples, fleet, "packages", "--apply")
    for host in fleet.hosts.values():
        sent = [cmd for name, cmd in fleet.commands if name == host.name]
        assert [cmd.packages for cmd in sent] == [
            ("nginx",),
            ("git", "gcc", "make", "cmake", "python3-devel", "openssl-devel", "tree"),
        ]
    fleet.commands.clear()
    await invoke(examples, fleet, "packages", "--remove-tree")
    assert not fleet.commands
    await invoke(examples, fleet, "packages", "--remove-tree", "--apply")
    assert all(
        "tree" not in host.packages and "nginx" in host.packages
        for host in fleet.hosts.values()
    )
    assert all(
        isinstance(cmd, dnf.DnfRemoveCommand) and cmd.packages == ("tree",)
        for _, cmd in fleet.commands
    )
    fleet.commands.clear()
    await invoke(examples, fleet, "packages", "--remove-tree", "--apply")
    assert not fleet.commands


@pytest.mark.parametrize("downgrade", [False, True])
async def test_literal_pin_mismatch_routes_deliberately(examples, fleet, downgrade):
    for host in fleet.hosts.values():
        host.packages["tree"] = ["2.2-1.el9"]
    args = ("--version", "2.1-1.el9", "--apply")
    if downgrade:
        args += ("--allow-downgrade",)
    await invoke(examples, fleet, "versions", *args)
    wanted = dnf.DnfDowngradeCommand if downgrade else dnf.DnfInstallCommand
    assert all(isinstance(cmd, wanted) for _, cmd in fleet.commands)
    assert all("tree-2.1-1.el9" in cmd.shell() for _, cmd in fleet.commands)
    assert all(
        ("--allowerasing" in cmd.shell()) is downgrade for _, cmd in fleet.commands
    )
    fleet.commands.clear()
    await invoke(examples, fleet, "versions", *args)
    assert not fleet.commands


async def test_matching_glob_pin_does_not_upgrade(examples, fleet):
    for host in fleet.hosts.values():
        host.packages["tree"] = ["2.1-1.el9"]
    await invoke(examples, fleet, "versions", "--version", "2.*", "--apply")
    assert not fleet.commands


@pytest.mark.parametrize("erase", [False, True])
async def test_group_removal_contract(examples, fleet, erase):
    await invoke(examples, fleet, "groups", "--apply")
    assert all(cmd.groups == ("mandatory", "default") for _, cmd in fleet.commands)
    fleet.commands.clear()
    args = ("--remove",) + (("--remove-packages",) if erase else ())
    await invoke(examples, fleet, "groups", *args)
    assert not fleet.commands
    await invoke(examples, fleet, "groups", *args, "--apply")
    wanted = dnf.DnfGroupRemoveCommand if erase else dnf.DnfGroupMarkRemoveCommand
    assert all(isinstance(cmd, wanted) for _, cmd in fleet.commands)
    for host in fleet.hosts.values():
        assert "Development Tools" not in host.installed_groups
        assert ("gcc" in host.packages) is not erase
    fleet.commands.clear()
    await invoke(examples, fleet, "groups", *args, "--apply")
    assert not fleet.commands


async def test_repo_scopes_exclusions_and_bootstrap_order(examples, fleet):
    await invoke(examples, fleet, "repositories", "--apply")
    for host in fleet.hosts.values():
        sent = [cmd for name, cmd in fleet.commands if name == host.name]
        assert sent[0].packages == ("epel-release",)
        assert sent[1].packages == ("htop", "sysstat")
        assert sent[1].enable_repos == ("epel", "crb")
        assert sent[1].exclude == ("htop-debuginfo",)
        assert sent[1].repos == ()
        assert "--disablerepo" not in sent[1].shell()
        assert "--enablerepo=epel" in sent[1].shell()
        assert "--exclude=htop-debuginfo" in sent[1].shell()


async def test_vendor_file_is_disabled_and_removal_preserves_other_repos(
    examples, fleet
):
    path = "/etc/yum.repos.d/reemote-article-docker.repo"
    other = "/etc/yum.repos.d/unmanaged.repo"
    for host in fleet.hosts.values():
        host.remote_files[other] = b"[unmanaged]\nname=Keep me\nenabled=1\n"
    await invoke(examples, fleet, "repositories", "--mode", "vendor", "--apply")
    for host in fleet.hosts.values():
        text = host.remote_files[path].decode()
        assert "enabled=0" in text and "gpgcheck=1" in text
        assert (
            "https://download.docker.com/linux/centos/$releasever/$basearch/stable"
            in text
        )
    fleet.commands.clear()
    await invoke(examples, fleet, "repositories", "--mode", "remove-vendor")
    assert not fleet.commands
    await invoke(examples, fleet, "repositories", "--mode", "remove-vendor", "--apply")
    assert all(
        path not in host.remote_files and other in host.remote_files
        for host in fleet.hosts.values()
    )
    fleet.commands.clear()
    await invoke(examples, fleet, "repositories", "--mode", "remove-vendor", "--apply")
    assert not fleet.commands


async def test_latest_reads_pending_updates_and_leaves_unselected_packages(
    examples, fleet
):
    for host in fleet.hosts.values():
        host.packages.update({"openssl": ["3.0-1"], "unrelated": ["1.0-1"]})
        host.dnf_upgradable = [
            {"name": "openssl", "installed": "3.0-1", "candidate": "3.0-2"},
            {"name": "unrelated", "installed": "1.0-1", "candidate": "2.0-1"},
        ]
    await invoke(examples, fleet, "maintenance", "--apply")
    for host in fleet.hosts.values():
        assert host.packages["openssl"] == ["3.0-2"]
        assert host.packages["unrelated"] == ["1.0-1"]
        assert "ca-certificates" in host.packages
    fleet.commands.clear()
    await invoke(examples, fleet, "maintenance", "--apply")
    assert not fleet.commands


@pytest.mark.parametrize(
    ("mode", "kind"),
    [
        ("refresh", dnf.DnfMakecacheCommand),
        ("clean", dnf.DnfCleanCommand),
        ("upgrade", dnf.DnfUpdateCommand),
    ],
)
async def test_maintenance_is_stateless_and_scoped(examples, fleet, mode, kind):
    await invoke(examples, fleet, "maintenance", "--mode", mode)
    assert not fleet.commands
    for _ in range(2):
        report = await invoke(
            examples,
            fleet,
            "maintenance",
            "--mode",
            mode,
            "--apply",
            "--confirm-system-upgrade",
        )
        assert all(entry.changed for entry in report.log)
        assert len(fleet.commands) == len(fleet.hosts)
        assert all(isinstance(cmd, kind) for _, cmd in fleet.commands)
        for _, cmd in fleet.commands:
            if mode == "refresh":
                assert cmd.repos == ("baseos", "appstream")
                assert "--disablerepo=*" in cmd.shell()
            elif mode == "clean":
                assert cmd.what == "packages"
            else:
                assert not cmd.packages
        fleet.commands.clear()


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("maintenance", ("--mode", "upgrade", "--apply")),
        ("groups", ("--remove-packages", "--apply")),
        ("versions", ("--apply",)),
    ],
)
async def test_unsafe_or_incomplete_cli_rejected_before_hosts(
    examples, fleet, name, args
):
    with pytest.raises(SystemExit) as exc:
        await invoke(examples, fleet, name, *args)
    assert exc.value.code == 2
    assert not fleet.commands and not fleet.calls


@pytest.mark.parametrize("source", ["local", "url"])
async def test_rpm_sources_stage_binary_before_install_and_converge(
    examples, fleet, source
):
    args = (
        ("--rpm-file", str(fleet.artifact)) if source == "local" else ("--url", RPM_URL)
    )
    args += ("--sha256", RPM_DIGEST, "--package", "myapp", "--dependency", "libgcc")
    await invoke(examples, fleet, "rpm", *args)
    assert not fleet.commands
    assert all(not host.rpm_files for host in fleet.hosts.values())
    await invoke(examples, fleet, "rpm", *args, "--apply")
    for host in fleet.hosts.values():
        assert host.remote_files[examples["rpm"].RPM_PATH] == RPM_DATA
        assert host.rpm_packages["myapp"] == "1.0-1"
        sent = [cmd for name, cmd in fleet.commands if name == host.name]
        assert isinstance(sent[0], dnf.DnfInstallCommand)
        assert isinstance(sent[-1], dnf.RpmInstallCommand)
        assert sent[-1].shell() == "rpm -i /tmp/reemote-dnf-article.rpm"
        assert any(isinstance(cmd, InstallValidateCommand) for cmd in sent[:-1])
    fleet.commands.clear()
    await invoke(examples, fleet, "rpm", *args, "--apply")
    assert not fleet.commands
    assert bool(fleet.fetched) is (source == "url")


@pytest.mark.parametrize("source", ["local", "url"])
async def test_rpm_bad_checksum_never_stages_or_installs(examples, fleet, source):
    args = (
        ("--rpm-file", str(fleet.artifact)) if source == "local" else ("--url", RPM_URL)
    )
    error = SystemExit if source == "local" else ValueError
    with pytest.raises(error):
        await invoke(
            examples,
            fleet,
            "rpm",
            *args,
            "--sha256",
            "0" * 64,
            "--package",
            "myapp",
            "--apply",
        )
    assert not fleet.commands
    assert all(
        not host.rpm_packages and not host.remote_files for host in fleet.hosts.values()
    )


@pytest.mark.parametrize("source", ["local", "url"])
async def test_failed_rpm_validation_preserves_existing_artifact(
    examples, fleet, source
):
    path = examples["rpm"].RPM_PATH
    for host in fleet.hosts.values():
        host.remote_files[path] = b"previous artifact"
    fleet.reject.update(fleet.hosts)
    args = (
        ("--rpm-file", str(fleet.artifact)) if source == "local" else ("--url", RPM_URL)
    )
    with pytest.raises(CommandError, match="RPM validation failed"):
        await invoke(
            examples,
            fleet,
            "rpm",
            *args,
            "--sha256",
            RPM_DIGEST,
            "--package",
            "myapp",
            "--apply",
        )
    assert not any(isinstance(cmd, dnf.RpmInstallCommand) for _, cmd in fleet.commands)
    assert all(
        host.remote_files[path] == b"previous artifact" for host in fleet.hosts.values()
    )


async def test_rpm_rejects_unpinned_or_insecure_sources(examples, fleet):
    for args in (
        ("--url", RPM_URL),
        ("--url", "http://example.test/myapp.rpm", "--sha256", RPM_DIGEST),
        ("--url", RPM_URL, "--sha256", "bad"),
    ):
        with pytest.raises(SystemExit) as exc:
            await invoke(examples, fleet, "rpm", *args, "--package", "myapp")
        assert exc.value.code == 2
    assert not fleet.calls and not fleet.fetched


async def test_bare_invocations_preview_instead_of_exiting(examples, fleet, capsys):
    """A sweep runs these rows with no arguments, so they must still speak.

    ``versions`` previews the article's own demo pin; only ``--apply`` demands an
    explicit ``--version``. ``rpm`` needs a source, a digest and a package name
    before it can plan anything, so bare it names what is missing and never
    reaches an inventory or a host.
    """
    assert await invoke(examples, fleet, "versions") is None
    assert fleet.calls and all(dry for dry, _ in fleet.calls)
    assert not fleet.commands
    assert "Ensure tree=2.*" in capsys.readouterr().out
    before = len(fleet.calls)
    assert await invoke(examples, fleet, "rpm") is None
    assert len(fleet.calls) == before and not fleet.fetched
    assert "No --rpm-file or --url given" in capsys.readouterr().out


async def test_streams_skip_el10_and_install_after_enable(examples, fleet, capsys):
    await invoke(examples, fleet, "streams", "--apply")
    assert "alma10: skip module streams" in capsys.readouterr().out
    assert not fleet.hosts["alma10"].enabled_modules
    assert not fleet.hosts["alma10"].packages
    sent = [cmd for name, cmd in fleet.commands if name == "centos9"]
    assert isinstance(sent[0], dnf.DnfModuleEnableCommand)
    assert sent[0].stream == "20"
    assert isinstance(sent[1], dnf.DnfInstallCommand)
    assert fleet.hosts["centos9"].enabled_modules == {"nodejs": "20"}


async def test_stream_conflict_aborts_without_reset(examples, fleet):
    fleet.hosts["centos9"].enabled_modules["nodejs"] = "18"
    with pytest.raises(ValueError, match="separate migration"):
        await invoke(examples, fleet, "streams", "--apply")
    assert not fleet.commands and not fleet.calls
    assert all(host.aclose.await_count >= 1 for host in fleet.hosts.values())


async def test_no_eligible_stream_hosts_is_explicit_noop(examples, fleet, capsys):
    fleet.hosts["centos9"].linux_distribution = {
        "major": 43,
        "release_meta": {"ID": "fedora"},
    }
    await invoke(examples, fleet, "streams", "--apply")
    assert not fleet.commands and not fleet.calls
    assert "No eligible RedHat hosts" in capsys.readouterr().out


async def test_web_server_packages_precede_service_and_converge(examples, fleet):
    await invoke(examples, fleet, "server", "--apply")
    for host in fleet.hosts.values():
        sent = [cmd for name, cmd in fleet.commands if name == host.name]
        assert all(isinstance(cmd, dnf.DnfInstallCommand) for cmd in sent[:2])
        assert [cmd.action for cmd in sent[2:]] == ["start", "enable"]
        assert host.services["nginx.service"] == "active"
        assert "nginx.service" in host.enabled_services
    fleet.commands.clear()
    await invoke(examples, fleet, "server", "--apply")
    assert not fleet.commands


async def test_inspection_returns_all_fact_shapes_and_closes(examples, fleet):
    await invoke(examples, fleet, "packages", "--apply")
    fleet.commands.clear()
    for host in fleet.hosts.values():
        host.repo_list = [{"repoid": "crb", "name": "CRB", "status": "disabled"}]
    result = await invoke(examples, fleet, "inspect")
    assert set(result) == set(fleet.hosts)
    for row in result.values():
        assert set(row) == {
            "distribution",
            "packages",
            "repositories",
            "runtime_repositories",
            "installed_groups",
            "available_groups",
            "updates",
        }
        assert any(package["name"] == "nginx" for package in row["packages"])
        assert row["runtime_repositories"][0]["status"] == "disabled"
        assert {"name": "Development Tools"} in row["available_groups"]
    assert not fleet.commands
    assert all(host.aclose.await_count >= 1 for host in fleet.hosts.values())


@pytest.mark.parametrize("name", ["common", "inspect"])
async def test_fact_connections_close_on_failure(examples, fleet, monkeypatch, name):
    monkeypatch.setattr(
        examples[name],
        "gather_fact",
        AsyncMock(side_effect=RuntimeError("offline failure")),
    )
    with pytest.raises(RuntimeError, match="offline failure"):
        if name == "common":
            await examples[name].read_fact(fleet.inventory, dnf.DnfPackages)
        else:
            await invoke(examples, fleet, "inspect")
    assert all(host.aclose.await_count == 1 for host in fleet.hosts.values())
    assert not fleet.commands


async def test_empty_selection_is_a_noop(examples, fleet, capsys):
    fleet.path.write_text(
        json.dumps([{"host": "other", "family": "Alpine", "connection": {}}])
    )
    await invoke(examples, fleet, "packages", "--apply")
    assert not fleet.commands and not fleet.calls
    assert "No eligible RedHat hosts" in capsys.readouterr().out


async def test_documented_convergence_workflow(examples, fleet):
    tail = ARTICLE.read_text().split("<!-- convergence-workflow -->", 1)[1]
    block = re.search(r"```bash\n(.*?)\n```", tail, re.DOTALL)[1]
    for index, line in enumerate(block.splitlines()):
        command = shlex.split(line)
        assert command[:3] == ["uv", "run", "python"]
        name = Path(command[3]).stem.removeprefix("dnf_article_")
        fleet.commands.clear()
        await invoke(examples, fleet, name, *command[4:])
        if index >= 2:
            assert not fleet.commands
    assert all("tree" in host.packages for host in fleet.hosts.values())
