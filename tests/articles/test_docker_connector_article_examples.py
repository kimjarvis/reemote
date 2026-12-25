# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Execute the article's inline programs through the real Docker transport.

Only the local CLI subprocess boundary is replaced. The small, strict runtime
model retains files by container ID, copies actual upload bytes, and rejects
unknown shell commands. No SSH connection, container runtime or network is used.
"""

import ast
import copy
import json
import re
import shlex
import types
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from reemote import (
    DockerHost,
    Host,
    HostConnectionError,
    InventoryError,
    run,
    run_waves,
)
from tests.navigation import nav_entries

ROOT = Path(__file__).resolve().parents[2]
ARTICLE = ROOT / "docs/articles/docker_connector.md"
TEXT = ARTICLE.read_text(encoding="utf-8")
FENCES = re.findall(r"^```(\w+)\n(.*?)\n```", TEXT, re.MULTILINE | re.DOTALL)
PYTHON = [source for language, source in FENCES if language == "python"]
BASH = [source for language, source in FENCES if language == "bash"]
TRANSCRIPTS = [source for language, source in FENCES if language == "text"]
HEADING = "## Try the canonical example first"
BRIDGE = (
    "Unlike the throwaway-container quickstart, the second example below reuses "
    "the same named Alpine containers, so repeated runs demonstrate convergence "
    "against persistent container state. The real Ubuntu SSH inventory is "
    "introduced for comparison; these container examples do not connect to it."
)
IMAGES = (
    "almalinux:10",
    "quay.io/centos/centos:stream9",
    "ubuntu:26.04",
    "ubuntu:24.04",
    "ubuntu:22.04",
    "alpine:3.25",
    "alpine:3.19",
)


def result(stdout="", status=0, stderr=""):
    return types.SimpleNamespace(exit_status=status, stdout=stdout, stderr=stderr)


def program(index):
    """Load a complete fence, deferring only its final asyncio.run(main())."""
    tree = ast.parse(PYTHON[index])
    assert ast.unparse(tree.body.pop()) == "asyncio.run(main())"
    module = types.ModuleType(f"docker_article_{index}")
    exec(compile(tree, str(ARTICLE), "exec"), module.__dict__)  # noqa: S102
    return module


def persistent_program():
    module = program(0)
    exec(compile(PYTHON[1], str(ARTICLE), "exec"), module.__dict__)  # noqa: S102
    return module


@dataclass
class Container:
    running: bool = True
    files: dict[str, bytes] = field(default_factory=dict)
    modes: dict[str, int] = field(default_factory=dict)
    directories: set[str] = field(default_factory=lambda: {"/", "/tmp"})


class ContainerCli:
    """Model only the runtime and shell grammar used by the article's fences."""

    def __init__(self):
        self.calls = []
        self.containers = {}
        self.images = {}
        self.writes = []
        self.serial = 0

    async def invoke(self, argv):
        self.calls.append(list(argv))
        assert argv[0] in ("podman", "docker")
        verb = argv[1]
        if verb == "container":
            container = self.containers.get(argv[3])
            if argv[2] == "inspect":
                if container is None:
                    return result(status=1, stderr="No such container")
                return result(json.dumps([{"State": {"Running": container.running}}]))
            assert argv[2] == "start" and container is not None
            container.running = True
            return result(argv[3] + "\n")
        if verb == "run":
            return self.create(argv)
        if verb == "commit":
            image_id = f"{len(self.images) + 1:012x}"
            self.images[image_id] = copy.deepcopy(self.containers[argv[2]])
            return result(f"sha256:{image_id}{'a' * 52}\n")
        if verb == "rm":
            assert argv[2] == "-f"
            for identifier in argv[3:]:
                self.containers.pop(identifier)
            return result()
        if verb == "cp":
            identifier, path = argv[3].split(":", 1)
            container = self.containers[identifier]
            assert str(Path(path).parent) in container.directories
            container.files[path] = Path(argv[2]).read_bytes()
            self.writes.append((identifier, "upload", path))
            return result()
        assert verb == "exec", argv
        assert argv[2] == "-i"
        tail = argv[3:]
        if tail[0] == "--user":
            tail = tail[2:]
        identifier, shell, flag, command = tail
        assert (shell, flag) == ("sh", "-c")
        assert self.containers[identifier].running
        return self.execute(identifier, command)

    def create(self, argv):
        assert argv[2] == "-d"
        args = argv[3:]
        name = None
        if args[0] == "--name":
            name, args = args[1], args[2:]
        if args[0] == "--platform":
            args = args[2:]
        image, *keepalive = args
        assert keepalive == ["tail", "-f", "/dev/null"]
        allowed = {*IMAGES, "alpine:3.20"}
        allowed |= {f"docker.io/library/{image}" for image in allowed if "/" not in image}
        if image not in allowed:
            return result(status=125, stderr="short-name did not resolve")
        self.serial += 1
        identifier = name or f"container-{self.serial}"
        assert identifier not in self.containers
        self.containers[identifier] = Container()
        return result(identifier + "\n")

    def execute(self, identifier, command):
        container = self.containers[identifier]
        words = shlex.split(command)
        if words[:2] == ["mkdir", "-p"]:
            assert len(words) == 3
            container.directories.add(words[2])
            self.writes.append((identifier, "mkdir", words[2]))
            return result()
        if command.startswith("if [ -e /tmp ];"):
            assert '#reemote-path-hidden' in command
            return result()  # /tmp is traversable even when the file is absent.
        assert words[:2] == ["sh", "-c"] and len(words) == 3, command
        inner = shlex.split(words[2])
        if inner[:2] == ["test", "-e"]:
            path = inner[2]
            assert inner[3:6] == ["&&", "{", "printf"]
            assert inner[6] == "#reemote-filecontents\\n;"
            assert inner[7:10] == ["cat", "--", path]
            data = container.files.get(path)
            return result("" if data is None else "#reemote-filecontents\n" + data.decode())
        mkdir, cp, chmod, remove = [shlex.split(step) for step in words[2].split(" && ")]
        assert mkdir[:2] == ["mkdir", "-p"]
        assert cp[0] == "cp" and len(cp) == 3
        assert chmod[0] == "chmod" and chmod[2] == cp[2]
        assert remove == ["rm", "-rf", str(Path(cp[1]).parent)]
        container.directories.add(mkdir[2])
        container.files[cp[2]] = container.files.pop(cp[1])
        container.modes[cp[2]] = int(chmod[1], 8)
        container.directories.remove(remove[2])
        self.writes.append((identifier, "install", cp[2]))
        return result()


@pytest.fixture
def cli(monkeypatch):
    runtime = ContainerCli()

    async def invoke(host, argv):
        return await runtime.invoke(argv)

    async def forbid_ssh(host):
        pytest.fail("An inline container example attempted an SSH connection")

    monkeypatch.setattr(DockerHost, "_run_local", invoke)
    monkeypatch.setattr(Host, "connect", forbid_ssh)
    return runtime


def capture_runs(module, cli, monkeypatch):
    calls = []

    async def driver(inventory, deploy, *, dry=False):
        before = list(cli.writes)
        outcome = await run(inventory, deploy, dry=dry)
        if dry:
            assert cli.writes == before
        calls.append((dry, outcome))
        return outcome

    monkeypatch.setattr(module, "run", driver)
    return calls


def assert_pair(container, host_name):
    assert container.files == {
        "/tmp/reemote-hello.txt": b"Hello from reemote!\n",
        "/tmp/reemote-host.txt": f"written on {host_name}\n".encode(),
    }
    assert container.modes == dict.fromkeys(container.files, 0o644)
    assert container.directories == {"/", "/tmp"}


def section(text, heading):
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


def test_article_structure_and_canonical_section_are_preserved():
    alpine = (ROOT / "docs/articles/alpine.md").read_text(encoding="utf-8")
    assert section(TEXT, HEADING) == section(alpine, HEADING) + "\n" + BRIDGE + "\n"
    assert TEXT.split("\n## ")[1].startswith("Try the canonical example first")
    intro = TEXT.split("\n\n")[1]
    assert all(term in intro for term in ("Reemote", "SSH connector", "Docker connector"))
    assert TEXT.index("## Inventory for real SSH hosts") < TEXT.index("## Inline example index")
    assert TEXT.rsplit("\n## ", 1)[1].startswith("References")
    assert ("Docker connector", "articles/docker_connector.md") in nav_entries()
    assert not (ROOT / "examples/articles/docker_connector").exists()
    assert len(PYTHON) == 4 and len(BASH) == 8 and len(TRANSCRIPTS) == 2
    assert {language for language, _ in FENCES} == {"python", "json", "bash", "text"}


@pytest.mark.parametrize("source", PYTHON, ids=("canonical", "named-inventory", "ubuntu", "waves"))
def test_every_python_fence_compiles(source):
    compile(source, str(ARTICLE), "exec")


def test_real_ssh_inventory_is_valid_but_separate_from_the_examples():
    blocks = [source for language, source in FENCES if language == "json"]
    assert len(blocks) == 1
    inventory = json.loads(blocks[0])
    hosts = [Host.from_inventory(entry) for entry in inventory]
    assert [(host.name, host.family) for host in hosts] == [
        ("ubuntu26", "Ubuntu"), ("ubuntu24", "Ubuntu")
    ]
    assert all(type(host) is Host for host in hosts)
    assert all(entry["connection"]["connector"] == "ssh" for entry in inventory)
    assert all("known_hosts" not in entry["connection"] for entry in inventory)
    for module in (program(0), persistent_program(), program(2), program(3)):
        assert all(type(Host.from_inventory(entry)) is DockerHost for entry in module.INVENTORY)
        assert all(entry["host"] not in {host.name for host in hosts} for entry in module.INVENTORY)


def test_ubuntu_is_the_canonical_program_with_only_an_inventory_change():
    def body_without_inventory(source):
        tree = ast.parse(source)
        tree.body = [node for node in tree.body if not isinstance(node, ast.Assign)]
        return ast.dump(tree)

    assert body_without_inventory(PYTHON[0]) == body_without_inventory(PYTHON[2])
    ubuntu = program(2)
    assert [entry["family"] for entry in ubuntu.INVENTORY] == ["Ubuntu", "Ubuntu"]
    assert {entry["connection"]["identifier"] for entry in ubuntu.INVENTORY} == {
        "docker.io/library/ubuntu:26.04"
    }


@pytest.mark.parametrize("index", (0, 2), ids=("alpine", "ubuntu"))
async def test_image_programs_preview_apply_and_start_fresh(cli, monkeypatch, capsys, index):
    module = program(index)
    calls = capture_runs(module, cli, monkeypatch)
    for _ in range(2):
        await module.main()
        assert capsys.readouterr().out.strip() == TRANSCRIPTS[0]
    assert [dry for dry, _ in calls] == [True, False, True, False]
    assert not cli.containers
    assert len(cli.images) == 8
    for dry, (plans, report, hosts) in calls:
        assert all(planned.changed for operations in plans.values() for planned in operations)
        assert (report is None) is dry
        for host in hosts:
            assert host.image_id is not None
            snapshot = cli.images[host.image_id]
            if dry:
                assert not snapshot.files
            else:
                assert_pair(snapshot, host.name)
        if not dry:
            assert [(entry.host, entry.name) for entry in report.log] == [
                ("demo0", "Write a greeting"), ("demo1", "Write a greeting"),
                ("demo0", "Record the host name"), ("demo1", "Record the host name"),
            ]
            assert all(entry.changed for entry in report.log)
    assert sum(argv[1:3] == ["container", "inspect"] for argv in cli.calls) == 8
    assert sum(argv[1] == "run" for argv in cli.calls) == 8
    assert sum(argv[1] == "commit" for argv in cli.calls) == 8
    assert sum(argv[1] == "rm" for argv in cli.calls) == 8
    assert all(not Path(argv[2]).exists() for argv in cli.calls if argv[1] == "cp")


@pytest.mark.parametrize("stopped", (False, True), ids=("running", "stopped"))
async def test_named_example_converges_and_cleanup_is_explicit(cli, monkeypatch, capsys, stopped):
    for line in BASH[1].splitlines():
        await cli.invoke(shlex.split(line))
    for container in cli.containers.values():
        container.running = not stopped
    module = persistent_program()
    identifiers = [entry["connection"]["identifier"] for entry in module.INVENTORY]
    assert identifiers == ["reemote-demo0", "reemote-demo1"]
    assert set(identifiers) == set(cli.containers)
    calls = capture_runs(module, cli, monkeypatch)
    await module.main()
    assert capsys.readouterr().out.strip() == TRANSCRIPTS[0]
    writes = list(cli.writes)
    await module.main()
    assert capsys.readouterr().out.strip() == TRANSCRIPTS[1]
    assert cli.writes == writes
    assert [dry for dry, _ in calls] == [True, False, True, False]
    assert all(entry.changed for entry in calls[1][1][1].log)
    assert all(not entry.changed and not entry.commands for entry in calls[3][1][1].log)
    assert all(not planned.changed for operations in calls[2][1][0].values() for planned in operations)
    assert all(host.image_id is None for _, (_, _, hosts) in calls for host in hosts)
    assert not cli.images
    for entry in module.INVENTORY:
        container = cli.containers[entry["connection"]["identifier"]]
        assert container.running
        assert_pair(container, entry["host"])
    assert sum(argv[1:3] == ["container", "start"] for argv in cli.calls) == (2 if stopped else 0)
    assert not any(argv[1] in ("commit", "rm") for argv in cli.calls)
    await cli.invoke(shlex.split(BASH[3]))
    assert not cli.containers


async def test_missing_named_container_has_the_documented_hint(cli):
    host = Host.from_inventory(persistent_program().INVENTORY[0])
    with pytest.raises(HostConnectionError) as error:
        await host.connect()
    assert "podman run -d --name reemote-demo0" in error.value.hint
    assert cli.calls == [
        ["podman", "container", "inspect", "reemote-demo0"],
        ["podman", "run", "-d", "reemote-demo0", "tail", "-f", "/dev/null"],
    ]


@pytest.mark.parametrize("key", ("address", "port", "volumes", "restart", "docker_architecture"))
def test_documented_connection_options_are_closed(key):
    entry = program(2).INVENTORY[0]
    entry["connection"][key] = "unsupported"
    with pytest.raises(InventoryError, match=key):
        Host.from_inventory(entry)


@pytest.mark.parametrize("key", ("identifier", "docker_cmd"))
def test_documented_required_options_have_no_default(key):
    entry = program(2).INVENTORY[0]
    del entry["connection"][key]
    with pytest.raises(InventoryError, match=key):
        Host.from_inventory(entry)


async def test_wave_program_converges_only_inside_each_call(cli, monkeypatch, capsys):
    module = program(3)
    calls = []

    async def driver(inventory, deploy):
        outcome = await run_waves(inventory, deploy)
        calls.append(outcome)
        return outcome

    monkeypatch.setattr(module, "run_waves", driver)
    for _ in range(2):
        await module.main()
        output = capsys.readouterr().out
        assert output.count("[changed:") == 1
        assert output.count("[no change:") == 1
        report, hosts = calls[-1]
        assert [entry.changed for entry in report.merged().log] == [True, False]
        assert not report.merged().log[1].commands
        assert f"Committed image: {hosts[0].image_id}" in output
        assert cli.images[hosts[0].image_id].files == {
            "/tmp/reemote-hello.txt": b"Hello from reemote!\n"
        }
    assert len(cli.images) == 2 and not cli.containers
    assert sum(argv[1] == "run" for argv in cli.calls) == 2
    assert sum(argv[1] == "commit" for argv in cli.calls) == 2
    assert sum(argv[1] == "cp" for argv in cli.calls) == 2
    assert sum(argv[1:3] == ["container", "inspect"] for argv in cli.calls) == 2


async def test_wave_preview_reads_but_does_not_apply_earlier_steps(cli):
    module = program(3)
    report, hosts = await run_waves(module.INVENTORY, module.deploy, dry=True)
    assert not cli.writes
    assert not report.merged().log
    assert [record.planned.changed for record in report.records] == [True, True]
    assert len(cli.images) == 1 and not cli.containers
    assert not cli.images[hosts[0].image_id].files


@pytest.mark.parametrize("existing", (False, True), ids=("image", "existing"))
async def test_platform_only_affects_creation_and_user_reaches_fact_reads(cli, existing):
    module = persistent_program() if existing else program(2)
    if existing:
        await cli.invoke(shlex.split(BASH[1].splitlines()[0]))
    entry = module.INVENTORY[0]
    entry["connection"].update(platform="linux/amd64", user="root")
    _, report, hosts = await run([entry], module.deploy, dry=True)
    assert report is None and not cli.writes
    runs = [argv for argv in cli.calls if argv[1] == "run"]
    assert len(runs) == 1
    assert ("--platform" in runs[0]) is not existing
    execs = [argv for argv in cli.calls if argv[1] == "exec"]
    assert execs and all(argv[2:5] == ["-i", "--user", "root"] for argv in execs)
    assert (hosts[0].image_id is None) is existing


def test_all_shell_fences_have_a_checked_purpose():
    commands = [[shlex.split(line) for line in block.splitlines()] for block in BASH]
    assert commands[0] == [
        ["uv", "venv", ".venv"], ["source", ".venv/bin/activate"],
        ["uv", "pip", "install", "reemote"],
    ]
    assert commands[1] == [
        ["podman", "run", "-d", "--name", f"reemote-demo{index}",
         "docker.io/library/alpine:3.20", "tail", "-f", "/dev/null"]
        for index in (0, 1)
    ]
    assert commands[2] == [["python", "hello.py"], ["python", "hello.py"]]
    assert commands[3] == [["podman", "rm", "-f", "reemote-demo0", "reemote-demo1"]]
    assert commands[4] == [["docker", "pull", image] for image in IMAGES]
    assert commands[5] == [["python", "ubuntu_hello.py"]]
    assert commands[6] == [["python", "container_waves.py"]]
    assert commands[7] == [[
        "uv", "run", "pytest", "-q",
        "tests/articles/test_docker_connector_article_examples.py",
    ]]


def test_relative_links_anchors_and_background_references_resolve():
    headings = re.findall(r"^#{1,6} (.+)$", TEXT, re.MULTILINE)
    anchors = {re.sub(r"[^\w\s-]", "", heading.lower()).replace(" ", "-") for heading in headings}
    for target in re.findall(r"\]\(([^)]+)\)", TEXT):
        if target.startswith("https://"):
            continue
        if target.startswith("#"):
            assert target[1:] in anchors
        else:
            assert (ARTICLE.parent / target).resolve().is_file()
    references = section(TEXT, "## References")
    for domain in ("docs.docker.com", "docs.podman.io", "reemote.org", "github.com/kimjarvis/reemote", "discord.gg"):
        assert domain in references
    assert "pip install reemote" in references and "EPL-2.0" in references
