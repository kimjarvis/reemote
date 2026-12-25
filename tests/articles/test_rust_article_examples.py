# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline coverage for every runnable example and Python fence in rust.md.

The scripts are imported from ``examples/articles/rust`` and exercised against
SimulatedHost. The canonical container fence is executed directly from the
article. No SSH, Docker, package-manager or network connection is opened.
"""

import ast
import importlib
import json
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

from reemote import (
    Host,
    OperationRequest,
    apt,
    cargo,
    dnf,
    files,
    run,
    run_waves,
    rustup,
    validate_inventory,
)
from reemote.modules.files import FileExists
from reemote.roles.rustup import CARGO_BIN, RUSTUP_BIN
from reemote.stages import Barrier
from tests.navigation import nav_entries
from tests.simulated_host import SimulatedHost

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
EXAMPLE_DIR = REPO_ROOT / "examples" / "articles" / "rust"
ARTICLE = REPO_ROOT / "docs" / "articles" / "rust.md"
ALPINE_ARTICLE = REPO_ROOT / "docs" / "articles" / "alpine.md"
PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
TEXT_FENCE = re.compile(r"```text\n(.*?)\n```", re.DOTALL)
EXAMPLE_NAMES = (
    "rust_article_common",
    "hello",
    "install_rust",
    "extend_rustup",
    "install_crates",
    "run_program",
)
SCRIPT_NAMES = EXAMPLE_NAMES[1:]
BRIDGE = (
    "The canonical quickstart uses disposable Alpine containers to demonstrate "
    "Reemote's execution model. The rest of this article targets persistent Ubuntu "
    "and RedHat servers over SSH, where Rust is installed and the same operations "
    "can be rerun to prove convergence."
)


@pytest.fixture(scope="module")
def examples():
    """Import the real sibling scripts without reusing another article's modules."""
    saved = {name: sys.modules.get(name) for name in EXAMPLE_NAMES}
    for name in EXAMPLE_NAMES:
        sys.modules.pop(name, None)
    sys.path.insert(0, str(EXAMPLE_DIR))
    try:
        return {name: importlib.import_module(name) for name in EXAMPLE_NAMES}
    finally:
        sys.path.remove(str(EXAMPLE_DIR))
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module


@pytest.fixture
def ubuntu() -> SimulatedHost:
    return SimulatedHost(name="ubuntu", family="Ubuntu")


@pytest.fixture
def redhat() -> SimulatedHost:
    return SimulatedHost(name="web1", family="RedHat")


def section(text: str, heading: str) -> str:
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


def without_module_docstring(source: str) -> ast.Module:
    tree = ast.parse(source)
    if (
        tree.body
        and isinstance(tree.body[0], ast.Expr)
        and isinstance(tree.body[0].value, ast.Constant)
        and isinstance(tree.body[0].value.value, str)
    ):
        tree.body.pop(0)
    return tree


def load_article_script(source: str, name: str) -> types.ModuleType:
    """Compile a fenced script after removing only its asyncio.run entrypoint."""
    tree = ast.parse(source, filename=f"rust.md:{name}")
    tree.body = [
        node
        for node in tree.body
        if not (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and ast.unparse(node.value.func) == "asyncio.run"
        )
    ]
    ast.fix_missing_locations(tree)
    module = types.ModuleType(name)
    module.__file__ = str(ARTICLE)
    exec(compile(tree, module.__file__, "exec"), module.__dict__)  # noqa: S102
    return module


def inventory_for(host: SimulatedHost) -> list[dict]:
    return [{"host": host.name, "family": host.family, "connection": {}}]


def drain_requests(factory, host: Host) -> list[OperationRequest]:
    requests = list(factory(host))
    assert all(isinstance(request, OperationRequest) for request in requests)
    for request in requests:
        hash(request)
    return requests


def role_requests(factory, host: Host) -> list[OperationRequest]:
    requests = []
    stream = factory(host)
    while True:
        try:
            item = next(stream)
        except StopIteration:
            break
        if isinstance(item, Barrier):
            assert item.fact_cls is FileExists
            item = stream.send(True)
        assert isinstance(item, OperationRequest), item
        hash(item)
        requests.append(item)
    return requests


async def apply(host: SimulatedHost, deploy):
    _plans, report, _hosts = await run(
        inventory_for(host), deploy, host_factory=lambda _entry: host
    )
    return report


def changed(report) -> list:
    entries = report.log if hasattr(report, "log") else report.merged().log
    return [entry for entry in entries if entry.changed]


def test_title_intro_and_verbatim_canonical_section():
    text = ARTICLE.read_text(encoding="utf-8")
    heading = "## Try the canonical example first"
    canonical = section(ALPINE_ARTICLE.read_text(encoding="utf-8"), heading).strip()
    rust_section = section(text, heading).strip()

    assert text.startswith("# Manage Rust on servers with Python\n")
    intro = text.split("## Try the canonical example first", 1)[0]
    assert "Cargo" in intro and "Rustup" in intro and "Reemote" in intro
    assert rust_section == f"{canonical}\n\n{BRIDGE}"
    assert text.index(heading) < text.index("## Meet Rust on a server")


async def test_canonical_example_runs_dry_then_apply(monkeypatch, capsys):
    source = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))[0]
    module = load_article_script(source, "rust_canonical_hello")
    real_run = module.run
    calls = []

    async def simulated_run(inventory, deploy, *, dry=False):
        result = await real_run(
            inventory, deploy, host_factory=SimulatedHost.from_inventory, dry=dry
        )
        calls.append((dry, result))
        return result

    monkeypatch.setattr(module, "run", simulated_run)
    await module.main()

    assert [dry for dry, _result in calls] == [True, False]
    assert all(not host.remote_files for host in calls[0][1][2])
    for host in calls[1][1][2]:
        assert host.remote_files == {
            "/tmp/reemote-hello.txt": b"Hello from reemote!\n",
            "/tmp/reemote-host.txt": f"written on {host.name}\n".encode(),
        }
    assert capsys.readouterr().out.strip() == TEXT_FENCE.findall(
        ARTICLE.read_text(encoding="utf-8")
    )[0].strip()


def test_every_article_script_matches_its_runnable_file(examples):
    text = ARTICLE.read_text(encoding="utf-8")
    blocks = PYTHON_FENCE.findall(text)
    assert len(blocks) == 5
    for index, block in enumerate(blocks):
        ast.parse(block, filename=f"rust.md:python-{index}")

    documented = {}
    for block in blocks[1:]:
        first_line = block.splitlines()[0]
        assert first_line.startswith("# ")
        name = first_line.removeprefix("# ").removesuffix(".py")
        documented[name] = block

    assert set(documented) == set(SCRIPT_NAMES) - {"hello"}
    for name in set(documented):
        actual = without_module_docstring(
            (EXAMPLE_DIR / f"{name}.py").read_text(encoding="utf-8")
        )
        article = without_module_docstring(documented[name])
        assert ast.dump(actual) == ast.dump(article), name
        # Every script acts on the article's one shared selection, whichever
        # roster the reader has brought; whether it is empty is not this
        # test's business.
        assert examples[name].INVENTORY is examples["rust_article_common"].INVENTORY


def test_inventory_index_order_and_navigation(examples):
    text = ARTICLE.read_text(encoding="utf-8")
    inventory_heading = "## Inventory for SSH connections to Rust hosts"
    examples_heading = "## Runnable examples for the Rust inventory hosts"
    assert text.index(inventory_heading) < text.index(examples_heading)
    index = section(text, examples_heading)
    assert "git clone https://github.com/kimjarvis/reemote.git" in index
    assert "--apply" in index

    ordered = [f"{name}.py" for name in SCRIPT_NAMES]
    positions = [index.index(f"[`{name}`]") for name in ordered]
    assert positions == sorted(positions)
    for name in ordered:
        assert f"examples/articles/rust/{name}" in index

    article_inventory = json.loads(JSON_FENCE.findall(text)[0])
    validate_inventory(article_inventory)
    assert all(
        "known_hosts" not in entry["connection"] for entry in article_inventory
    )
    # The article documents only the families the examples route.
    assert {entry["family"] for entry in article_inventory} <= {"Ubuntu", "RedHat"}
    assert ("Rust", "articles/rust.md") in nav_entries()


def test_inventory_loader_filters_families_and_strips_null_known_hosts(
    examples, tmp_path, monkeypatch
):
    common = examples["rust_article_common"]
    path = tmp_path / "inventory.json"
    monkeypatch.setattr(common, "INVENTORY_PATH", path)
    path.write_text(
        json.dumps(
            [
                {
                    "host": "u1",
                    "family": "Ubuntu",
                    "connection": {"address": "192.0.2.10", "known_hosts": None},
                },
                {
                    "host": "a1",
                    "family": "Alpine",
                    "connection": {"address": "192.0.2.12"},
                },
                {
                    "host": "r1",
                    "family": "RedHat",
                    "connection": {
                        "address": "192.0.2.11",
                        "known_hosts": "~/.ssh/reemote_known_hosts",
                    },
                },
            ]
        ),
        encoding="utf-8",
    )
    assert common._load_rust_inventory() == [
        {
            "host": "u1",
            "family": "Ubuntu",
            "connection": {"address": "192.0.2.10"},
        },
        {
            "host": "r1",
            "family": "RedHat",
            "connection": {
                "address": "192.0.2.11",
                "known_hosts": "~/.ssh/reemote_known_hosts",
            },
        },
    ]
    path.write_text("[]", encoding="utf-8")
    assert common._load_rust_inventory() == []


def test_inventory_loader_preserves_host_key_verification(examples):
    common = examples["rust_article_common"]
    source = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {"address": "192.0.2.10", "known_hosts": None},
    }
    secured = common._with_host_key_verification(source)
    assert secured["connection"] == {"address": "192.0.2.10"}
    assert source["connection"]["known_hosts"] is None

    explicit = {
        "host": "web1",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.11",
            "known_hosts": "~/.ssh/reemote_known_hosts",
        },
    }
    assert common._with_host_key_verification(explicit) == explicit
    missing = {"host": "web2", "family": "RedHat", "connection": {}}
    assert common._with_host_key_verification(missing) == missing


def test_article_explains_verified_host_keys_before_apply():
    text = ARTICLE.read_text(encoding="utf-8")
    inventory = section(text, "## Inventory for SSH connections to Rust hosts")
    assert '"known_hosts": null' not in inventory
    for phrase in (
        "Keep SSH host-key verification enabled",
        "trusted channel",
        "ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub",
        "compare the fingerprint",
        "Before using `--apply`",
        "Never treat unverified `ssh-keyscan` output as proof of identity",
    ):
        assert phrase in inventory


def test_real_host_cli_examples_start_without_shadowing_stdlib():
    for name in SCRIPT_NAMES:
        completed = subprocess.run(
            [sys.executable, str(EXAMPLE_DIR / f"{name}.py"), "--help"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr
        assert "usage:" in completed.stdout


async def test_hello_writes_only_tmp_files_and_converges(examples, ubuntu):
    requests = drain_requests(examples["hello"].deploy, ubuntu)
    assert len(requests) == 2
    assert all(request.func is files.install for request in requests)
    assert all(request.kwargs["dest"].startswith("/tmp/") for request in requests)
    assert all(not request.doas.elevates() for request in requests)

    first = await apply(ubuntu, examples["hello"].deploy)
    assert len(changed(first)) == 2
    assert ubuntu.remote_files == {
        "/tmp/reemote-hello.txt": b"Hello from reemote!\n",
        "/tmp/reemote-host.txt": b"written on ubuntu\n",
    }
    second = await apply(ubuntu, examples["hello"].deploy)
    assert changed(second) == []


def test_install_rust_role_uses_packages_barrier_toolchain_and_crates(
    examples, ubuntu, redhat, monkeypatch
):
    # build_deploy() resolves the role variables over the inventory the example
    # reads, so the test supplies the two families it drives.
    monkeypatch.setattr(
        examples["install_rust"],
        "INVENTORY",
        [
            {"host": "ubuntu", "family": "Ubuntu", "connection": {}},
            {"host": "web1", "family": "RedHat", "connection": {}},
        ],
    )
    ubuntu_requests = role_requests(examples["install_rust"].build_deploy(), ubuntu)
    assert [request.name for request in ubuntu_requests] == [
        "Install Rust build requirements",
        "Install Rust packages",
        "Set default toolchain",
        "Install cargo crates",
    ]
    assert ubuntu_requests[0].func is apt.packages
    assert ubuntu_requests[1].func is apt.packages
    assert all(request.sudo.elevates() for request in ubuntu_requests[:2])
    assert ubuntu_requests[2].func is rustup.toolchains
    assert ubuntu_requests[2].kwargs == {
        "toolchains": ("stable",),
        "default": "stable",
    }
    assert ubuntu_requests[3].func is cargo.packages
    assert ubuntu_requests[3].kwargs["packages"] == ("ripgrep",)
    assert not ubuntu_requests[2].sudo.elevates()
    assert not ubuntu_requests[3].sudo.elevates()

    redhat_requests = role_requests(examples["install_rust"].build_deploy(), redhat)
    assert [request.name for request in redhat_requests] == [
        "Install Rust build requirements",
        "Install Rust packages",
        "Install cargo crates",
    ]
    assert all(request.func is dnf.packages for request in redhat_requests[:2])
    assert all(request.sudo.elevates() for request in redhat_requests[:2])
    assert redhat_requests[-1].kwargs["packages"] == ("ripgrep",)


async def test_install_rust_role_converges_on_both_families(examples, monkeypatch):
    hosts = {}
    for host in (
        SimulatedHost(name="ubuntu", family="Ubuntu"),
        SimulatedHost(name="web1", family="RedHat"),
    ):
        host.apt_packages = {}
        host.packages = {}
        host.cargo_packages = {}
        host.rustup_toolchains = {}
        host.existing_files = {RUSTUP_BIN if host.family == "Ubuntu" else CARGO_BIN}
        hosts[host.name] = host

    inventory = [
        {"host": host.name, "family": host.family, "connection": {}}
        for host in hosts.values()
    ]
    monkeypatch.setattr(examples["install_rust"], "INVENTORY", inventory)
    deploy = examples["install_rust"].build_deploy()

    def factory(entry):
        return hosts[entry["host"]]

    first, _ = await run_waves(inventory, deploy, host_factory=factory)
    assert changed(first)
    assert hosts["ubuntu"].rustup_toolchains == {
        "stable-x86_64-unknown-linux-gnu": True
    }
    for host in hosts.values():
        assert host.cargo_packages == {"ripgrep": [""]}

    second, _ = await run_waves(inventory, deploy, host_factory=factory)
    assert changed(second) == []


def test_extend_rustup_adds_only_the_ubuntu_target(examples, ubuntu, redhat):
    requests = drain_requests(examples["extend_rustup"].deploy, ubuntu)
    assert len(requests) == 1
    request = requests[0]
    assert request.func is rustup.targets
    assert request.kwargs == {
        "targets": ("wasm32-unknown-unknown",),
        "toolchain": "stable",
    }
    assert not request.sudo.elevates()
    assert drain_requests(examples["extend_rustup"].deploy, redhat) == []


async def test_extend_rustup_converges(examples, ubuntu):
    first = await apply(ubuntu, examples["extend_rustup"].deploy)
    assert len(changed(first)) == 1
    assert ubuntu.rustup_targets == {"stable": ["wasm32-unknown-unknown"]}
    second = await apply(ubuntu, examples["extend_rustup"].deploy)
    assert changed(second) == []


def test_install_crates_is_unprivileged_and_uses_cargo(examples, ubuntu, redhat):
    for host in (ubuntu, redhat):
        requests = drain_requests(examples["install_crates"].deploy, host)
        assert len(requests) == 1
        request = requests[0]
        assert request.func is cargo.packages
        assert request.kwargs["packages"] == ("fd-find", "bat")
        assert not request.sudo.elevates()


async def test_install_crates_converges(examples, ubuntu):
    first = await apply(ubuntu, examples["install_crates"].deploy)
    assert len(changed(first)) == 1
    assert ubuntu.cargo_packages == {
        "fd-find": [""],
        "bat": [""],
    }
    second = await apply(ubuntu, examples["install_crates"].deploy)
    assert changed(second) == []


def test_run_program_stages_source_and_uses_all_installed_crates(examples, ubuntu):
    requests = drain_requests(examples["run_program"].deploy, ubuntu)
    assert [request.name for request in requests] == [
        "Write Rust source",
        "Write program input",
        "Compile and run Rust program",
    ]
    assert [request.func for request in requests] == [
        files.install,
        files.install,
        examples["run_program"].compile_and_run,
    ]
    assert requests[0].kwargs["content"] == examples["run_program"].PROGRAM
    assert requests[0].kwargs["dest"] == "/tmp/reemote-rust-demo/main.rs"
    assert requests[1].kwargs["dest"] == "/tmp/reemote-rust-demo/notes.txt"
    assert requests[2].kwargs["command"] == (
        "rustc /tmp/reemote-rust-demo/main.rs -o /tmp/reemote-rust-demo/run-demo "
        "&& /tmp/reemote-rust-demo/run-demo"
    )
    assert 'bin.join("fd")' in examples["run_program"].PROGRAM
    assert 'bin.join("rg")' in examples["run_program"].PROGRAM
    assert 'bin.join("bat")' in examples["run_program"].PROGRAM
    assert all(not request.sudo.elevates() for request in requests)


async def test_run_program_executes_after_staging(examples, ubuntu, monkeypatch):
    module = examples["run_program"]
    requests = drain_requests(module.deploy, ubuntu)
    commands = []
    execute_command = ubuntu.execute_command

    def record_command(command, **kwargs):
        commands.append(getattr(command, "command", None))
        execute_command(command, **kwargs)

    monkeypatch.setattr(ubuntu, "execute_command", record_command)
    report = await apply(ubuntu, module.deploy)
    assert [entry.name for entry in report.log] == [
        "Write Rust source",
        "Write program input",
        "Compile and run Rust program",
    ]
    assert ubuntu.remote_files["/tmp/reemote-rust-demo/main.rs"] == module.PROGRAM.encode()
    assert ubuntu.remote_files["/tmp/reemote-rust-demo/notes.txt"] == (
        b"Reemote runs Rust with crates installed by Cargo.\n"
    )
    assert requests[2].kwargs["command"] in commands
    assert not ubuntu.ran_shells


# A stand-in roster, so the runner mechanics are proved whatever the reader
# happens to have in inventory.json -- including nothing at all.
STAND_IN_INVENTORY = [{"host": "rust1", "family": "Ubuntu", "connection": {}}]


async def test_shared_runner_previews_before_explicit_apply(examples, monkeypatch):
    common = examples["rust_article_common"]
    calls = []
    report = object()

    async def fake_run(inventory, deploy, dry=False):
        calls.append((inventory, deploy, dry))
        return ([], None if dry else report, [])

    monkeypatch.setattr(common, "run", fake_run)
    monkeypatch.setattr(common, "format_plan", lambda _plans: "plan")
    monkeypatch.setattr(
        common, "format_log", lambda _report, **kwargs: "log"
    )
    monkeypatch.setattr(common, "INVENTORY", STAND_IN_INVENTORY)

    def deploy(_host):
        yield from ()

    assert await common.execute(deploy, apply_changes=False) is None
    assert [call[2] for call in calls] == [True]
    calls.clear()
    assert await common.execute(deploy, apply_changes=True) is report
    assert [call[2] for call in calls] == [True, False]


async def test_shared_runner_provisions_before_planning(examples, monkeypatch):
    """The optional prerequisite runs even in preview mode.

    The read-only plan gathers its facts over SSH, so on a host that lacks the
    tool the *preview* is what fails -- before any ``--apply``. A provisioner
    therefore has to be awaited ahead of the first ``run``, with the article's
    own selected inventory.
    """
    common = examples["rust_article_common"]
    calls = []

    async def fake_run(inventory, deploy, dry=False):
        calls.append(("run", dry))
        return ([], None if dry else object(), [])

    async def fake_provision(inventory):
        calls.append(("provision", tuple(entry["host"] for entry in inventory)))

    monkeypatch.setattr(common, "run", fake_run)
    monkeypatch.setattr(common, "format_plan", lambda _plans: "plan")
    monkeypatch.setattr(common, "INVENTORY", STAND_IN_INVENTORY)

    def deploy(_host):
        yield from ()

    result = await common.execute(
        deploy, apply_changes=False, provision=fake_provision
    )
    assert result is None
    assert calls == [("provision", ("rust1",)), ("run", True)]


async def test_install_crates_awaits_the_cargo_provisioner(examples, monkeypatch):
    """The crates script reuses the cargo namespace's helper, not a private copy.

    Its deploy stays a single unprivileged ``cargo.packages`` request, so putting
    the prerequisite anywhere but in front of the runner would either break that
    shape or leave the preview failing on a host with no ``cargo`` binary.
    """
    script = examples["install_crates"]
    seen = {}

    async def fake_execute(deploy, *, apply_changes, provision=None):
        seen["provision"] = provision
        seen["apply_changes"] = apply_changes

    monkeypatch.setattr(script, "execute", fake_execute)
    monkeypatch.setattr(sys, "argv", ["install_crates.py"])
    await script.main()

    assert seen["apply_changes"] is False
    assert seen["provision"] is script.provision_cargo
    assert script.provision_cargo.__module__ == "provision_cargo"


async def test_extend_rustup_awaits_the_rustup_provisioner(examples, monkeypatch):
    """The rustup script reuses the rustup namespace's helper, Ubuntu-only.

    Its deploy skips RedHat, so the prerequisite must skip it too: handing the
    full selection to ``provision_rustup`` would newly contact the RedHat hosts
    for a tool they never query. The hook forwarded to the runner is the script's
    own Ubuntu-filtering wrapper, and the wrapper delegates to the real helper.
    """
    script = examples["extend_rustup"]
    seen = {}

    async def fake_execute(deploy, *, apply_changes, provision=None):
        seen["provision"] = provision

    async def fake_provision_rustup(inventory):
        seen["families"] = {entry["family"] for entry in inventory}

    monkeypatch.setattr(script, "execute", fake_execute)
    monkeypatch.setattr(sys, "argv", ["extend_rustup.py"])
    await script.main()

    assert seen["provision"] is script.ensure_rustup
    assert script.provision_rustup.__module__ == "provision_rustup"

    monkeypatch.setattr(script, "provision_rustup", fake_provision_rustup)
    await script.ensure_rustup(
        [
            {"host": "ubuntu", "family": "Ubuntu", "connection": {}},
            {"host": "web1", "family": "RedHat", "connection": {}},
        ]
    )
    assert seen["families"] == {"Ubuntu"}


async def test_wave_runner_previews_before_explicit_apply(examples, monkeypatch):
    common = examples["rust_article_common"]
    calls = []
    report = types.SimpleNamespace(tree=lambda **kwargs: "tree")

    async def fake_run_waves(inventory, deploy, dry=False):
        calls.append((inventory, deploy, dry))
        return report, []

    monkeypatch.setattr(common, "run_waves", fake_run_waves)
    monkeypatch.setattr(common, "INVENTORY", STAND_IN_INVENTORY)

    def factory():
        return lambda _host: iter(())

    assert await common.execute_waves(factory, apply_changes=False) is None
    assert [call[2] for call in calls] == [True]
    calls.clear()
    assert await common.execute_waves(factory, apply_changes=True) is report
    assert [call[2] for call in calls] == [True, False]


def test_apply_flag_requires_explicit_opt_in(examples, monkeypatch):
    parse_apply_flag = examples["rust_article_common"].parse_apply_flag
    monkeypatch.setattr(sys, "argv", ["example.py"])
    assert parse_apply_flag("example") is False
    monkeypatch.setattr(sys, "argv", ["example.py", "--apply"])
    assert parse_apply_flag("example") is True


def test_article_covers_required_rust_concepts_and_implementation_summary():
    text = ARTICLE.read_text(encoding="utf-8")
    required = (
        "Cargo is Rust's package manager and build tool",
        "Rustup manages Rust toolchains",
        "Install Rust with the rustup role",
        "Extend the toolchain with the rustup module",
        "Install command-line crates with the cargo module",
        "Compile and run a Rust program on the host",
        "Implementation summary",
        "run_waves",
        "FileExists",
        "fd-find",
        "ripgrep",
        "bat",
    )
    for phrase in required:
        assert phrase in text
    assert text.index("## Test the examples and check convergence") < text.index(
        "## Implementation summary"
    )
