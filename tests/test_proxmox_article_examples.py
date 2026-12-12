# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline coverage for every runnable example and Python fence in proxmox.md.

The two read-only programs under ``scripts/`` are imported by their real names
and driven through ``SimulatedHost``; the excerpts are checked against the
scripts they name, character for character; and the inventory fence is compared
with the dict every one of the five scripts carries. No SSH connection is
opened, no Proxmox node is touched.
"""

import ast
import importlib
import json
import re
import sys
from pathlib import Path

import pytest

from tests.simulated_host import SimulatedHost

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
ARTICLE = REPO_ROOT / "docs" / "articles" / "proxmox.md"

PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
# A fence that is a whole file: ``# qm_inventory.py``.
WHOLE_SCRIPT = re.compile(r"^# (?P<name>[A-Za-z_][A-Za-z0-9_]*)\.py$")
# A fence that quotes part of one: ``# initilize_templates.py: import_disks``.
EXCERPT = re.compile(
    r"^# (?P<name>[A-Za-z_][A-Za-z0-9_]*)\.py: (?P<what>[^\n]+)$"
)
TITLE = "# Manage Proxmox with Python\n"
NAV = r"^\s+- Manage Proxmox with Python: articles/proxmox\.md$"

#: The two programs this article adds, shown whole.
NEW_SCRIPTS = ("qm_inventory", "qm_guest_report")
#: The three programs that already existed, quoted in excerpts.
CARRIED_SCRIPTS = (
    "initilize_templates",
    "reinitilize_hosts",
    "reinitilize_dev_hosts",
)
ALL_SCRIPTS = NEW_SCRIPTS + CARRIED_SCRIPTS

SECTIONS = (
    "## Try the canonical example first",
    "## What qm does on a Proxmox node",
    "## The Reemote qm module",
    "## Inventory for a real Proxmox node",
    "## Runnable example index",
    "## Build the templates from the cloud images",
    "## Clone the templates into a fleet",
    "## Read the cluster before you touch it",
    "## Check that the test fleet is up",
    "## Build the test environment end to end",
    "## Test the examples",
    "## Further information",
    "## References",
    "## Implementation summary",
)


@pytest.fixture(scope="module")
def scripts():
    """Import the five scripts by the names a reader would give them."""
    names = tuple(ALL_SCRIPTS)
    previous = {name: sys.modules.pop(name, None) for name in names}
    sys.path.insert(0, str(SCRIPTS))
    try:
        return {name: importlib.import_module(name) for name in ALL_SCRIPTS}
    finally:
        sys.path.remove(str(SCRIPTS))
        for name in names:
            sys.modules.pop(name, None)
        for name, module in previous.items():
            if module is not None:
                sys.modules[name] = module


@pytest.fixture
def host() -> SimulatedHost:
    return SimulatedHost(name="proxmox", family="Ubuntu")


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


def block_after(text: str, marker: str) -> str:
    """The prose and fences between one marker and the next level-2 heading."""
    return text.split(marker, 1)[1].split("\n## ", 1)[0]


def seed_cluster(
    host: SimulatedHost,
    *,
    local: str = "proxmox",
    next_vmid: int = 100,
) -> None:
    """A two-node cluster: one local guest and one that lives elsewhere."""
    host.qemu_local_node = local
    host.qemu_next_vm_id = next_vmid
    host.qemu_vms = {
        119: {
            "node": local,
            "name": "dev-alpine325",
            "status": "running",
            "mem_mib": 8196.0,
            "bootdisk_gib": 32.0,
        },
        500: {
            "node": "other",
            "name": "web",
            "status": "running",
            "mem_mib": 2048.0,
            "bootdisk_gib": 8.0,
        },
    }


def seed_guest(
    host: SimulatedHost,
    vmid: int = 119,
    *,
    status: str = "running",
    lock: str | None = None,
    drive: str | None = "local-lvm:vm-119-disk-0,size=32G",
    snapshots: tuple[str, ...] = (),
) -> None:
    """Seed the four per-node fact seams for one guest."""
    config = {"cores": "2", "memory": "8196"}
    if drive is not None:
        config["scsi0"] = drive
    config["net0"] = "virtio=BC:24:11:00:01:19,bridge=vmbr0"
    host.qemu_vm_status[vmid] = status
    host.qemu_vm_config[vmid] = config
    host.qemu_vm_snapshots[vmid] = list(snapshots)
    if lock:
        host.qemu_vm_lock[vmid] = lock
    else:
        host.qemu_vm_lock.pop(vmid, None)


# --- the article's own shape -------------------------------------------------


def test_the_article_opens_with_its_title():
    assert ARTICLE.read_text(encoding="utf-8").startswith(TITLE)


def test_the_introduction_names_qm_then_reemote():
    paragraphs = ARTICLE.read_text(encoding="utf-8").split("\n\n")
    assert paragraphs[0] == "# Manage Proxmox with Python"
    assert paragraphs[1].startswith("`qm` is Proxmox VE's")
    assert "Reemote" not in paragraphs[1]
    assert "pure-Python configuration-management library" in paragraphs[2]
    assert "qm" in paragraphs[2]


def test_the_article_credits_no_other_author_or_article():
    """The examples stand on their own: only Reemote's own sources are named."""
    text = ARTICLE.read_text(encoding="utf-8")
    for marker in ("dev.to", "gist.github.com", "sebos", "zidenis"):
        assert marker not in text, marker


def test_the_further_information_section_names_the_background_notes():
    text = ARTICLE.read_text(encoding="utf-8")
    section = text.split("## Further information", 1)[1].split("\n## ", 1)[0]
    background = "https://www.stephane-robert.info/en/docs/proxmox/fundamentals/"
    assert background in section
    assert "https://reemote.org/modules/qm/" in section


def test_sections_run_in_execution_order():
    text = ARTICLE.read_text(encoding="utf-8")
    positions = [text.index(heading) for heading in SECTIONS]
    assert positions == sorted(positions)


def test_the_inventory_section_introduces_the_real_node():
    text = ARTICLE.read_text(encoding="utf-8")
    section = text.split("## Inventory for a real Proxmox node", 1)[1].split(
        "\n## ", 1
    )[0]
    assert "192.168.0.20" in section
    assert "standalone" in section
    assert "known_hosts" in section
    assert "`SUDO = True`" in section


def test_the_example_index_lists_every_script():
    text = ARTICLE.read_text(encoding="utf-8")
    index = text.split("## Runnable example index", 1)[1].split("\n## ", 1)[0]
    for name in ALL_SCRIPTS:
        assert f"`scripts/{name}.py`" in index
    assert "uv sync --group dev" in index


def test_the_workflow_sequences_are_the_three_commands():
    text = ARTICLE.read_text(encoding="utf-8")
    initial = block_after(text, "<!-- initial-workflow -->")
    converged = block_after(text, "<!-- converged-workflow -->")

    build = "uv run python scripts/initilize_templates.py --apply"
    fleet = "uv run python scripts/reinitilize_hosts.py --apply"
    check = "uv run python scripts/qm_guest_report.py --check"
    assert initial.index(build) < initial.index(fleet) < initial.index(check)

    # the rebuild is destructive, so it is deliberately absent from the repeat
    assert build in converged
    assert check in converged
    assert fleet not in converged


# --- every Python fence is a real file or a real extract ---------------------


def test_every_python_fence_is_a_script_or_a_named_excerpt():
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))
    assert blocks

    # The first fence is the canonical container example, which lives nowhere
    # in this repository's scripts/; it is pinned to the Alpine walkthrough.
    canonical = block_after(
        ARTICLE.read_text(encoding="utf-8"), "## Try the canonical example first"
    )
    assert blocks[0] in canonical
    assert blocks[0].startswith("# hello.py\n")

    whole = {}
    excerpts = 0
    for block in blocks[1:]:
        ast.parse(block)
        first_line, _, body = block.partition("\n")
        match = WHOLE_SCRIPT.match(first_line)
        if match is not None:
            whole[match["name"]] = block
            continue
        match = EXCERPT.match(first_line)
        assert match, first_line
        assert match["name"] in CARRIED_SCRIPTS, first_line
        source = (SCRIPTS / f"{match['name']}.py").read_text(encoding="utf-8")
        assert body in source, first_line
        excerpts += 1

    assert set(whole) == set(NEW_SCRIPTS)
    assert excerpts >= 6
    for name, block in whole.items():
        actual = without_module_docstring(
            (SCRIPTS / f"{name}.py").read_text(encoding="utf-8")
        )
        documented = without_module_docstring(block)
        assert ast.dump(actual) == ast.dump(documented), name


def test_the_new_scripts_call_no_operations(scripts):
    """A fact-only program cannot change the node: it never imports ``op``."""
    for name in NEW_SCRIPTS:
        assert "op" not in vars(scripts[name])
        assert "run" not in vars(scripts[name])
        source = (SCRIPTS / f"{name}.py").read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name):
                assert func.id not in {"op", "run", "run_waves"}, (name, func.id)
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                assert func.value.id != "qm", (name, func.attr)
        assert "validate_inventory" in vars(scripts[name])


def test_the_inventory_fence_is_the_dict_every_script_carries(scripts):
    text = ARTICLE.read_text(encoding="utf-8")
    documented = json.loads(JSON_FENCE.findall(text)[0])
    for name in ALL_SCRIPTS:
        module = scripts[name]
        assert module.INVENTORY == documented, name
        assert module.INVENTORY == [module.NODE], name
        assert (module.SUDO, module.SU, module.DOAS) == (False, False, False), name
    assert documented == [
        {
            "host": "proxmox",
            "family": "Ubuntu",
            "connection": {
                "address": "192.168.0.20",
                "username": "root",
                "known_hosts": None,
                "key_path": "~/.ssh/id_ed25519",
            },
        }
    ]


def test_navigation_registers_the_article():
    nav = (REPO_ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    assert re.search(NAV, nav, re.MULTILINE)


# --- qm_inventory.py, offline ------------------------------------------------


async def test_inventory_script_splits_local_from_remote(scripts, host):
    seed_cluster(host)
    module = scripts["qm_inventory"]

    cluster = await module.collect(host)

    assert cluster.node == "proxmox"
    assert cluster.next_vmid == 100
    assert sorted(cluster.local) == [119]
    assert sorted(cluster.remote) == [500]
    document = module.as_document(cluster)
    assert [row["vmid"] for row in document] == [119, 500]
    assert document[0] == {
        "vmid": 119,
        "node": "proxmox",
        "name": "dev-alpine325",
        "status": "running",
        "mem_mib": 8196.0,
        "bootdisk_gib": 32.0,
    }
    rendered = module.render(cluster)
    assert "== node proxmox: 1 local guest(s), 1 on another node ==" in rendered
    assert "mem= 8196.0MiB" in rendered
    assert "total: 10244.0MiB memory, 40.00GiB boot disk" in rendered
    assert "next free VMID: 100" in rendered


async def test_inventory_script_renders_an_empty_cluster(scripts, host):
    module = scripts["qm_inventory"]

    cluster = await module.collect(host)

    assert cluster.vms == {}
    assert module.as_document(cluster) == []
    rendered = module.render(cluster)
    assert "the cluster holds no guests" in rendered
    assert "total:" not in rendered
    assert "next free VMID: 100" in rendered


async def test_inventory_script_reads_the_next_id_from_the_cluster(scripts, host):
    seed_cluster(host, next_vmid=1001)
    cluster = await scripts["qm_inventory"].collect(host)
    assert cluster.next_vmid == 1001


def test_inventory_parser_offers_json(scripts, monkeypatch):
    module = scripts["qm_inventory"]
    monkeypatch.setattr(sys, "argv", ["qm_inventory.py"])
    assert module.parser().parse_args().json is False
    monkeypatch.setattr(sys, "argv", ["qm_inventory.py", "--json"])
    assert module.parser().parse_args().json is True


# --- qm_guest_report.py, offline ---------------------------------------------


async def test_guest_report_reads_only_local_guests(scripts, host):
    seed_cluster(host)
    seed_guest(host, 119)
    module = scripts["qm_guest_report"]

    reports = await module.collect(host, (119, 500, 999))
    by_vmid = {report.vmid: report for report in reports}

    assert set(by_vmid) == {119, 500, 999}
    assert by_vmid[119].node == "proxmox"
    assert by_vmid[119].status == "running"
    assert by_vmid[119].config["scsi0"] == "local-lvm:vm-119-disk-0,size=32G"
    assert by_vmid[119].problems == ()

    # A guest the cluster lists elsewhere is reported and never read: the
    # status seeded for it is not what the report shows.
    assert by_vmid[500].node == "other"
    assert by_vmid[500].status is None
    assert by_vmid[500].problems == (
        "VM 500 lives on node other, which this host cannot read",
    )
    assert "which this host cannot read" in by_vmid[500].render()

    assert by_vmid[999].node is None
    assert by_vmid[999].problems == ("VM 999 is not in the cluster inventory",)
    assert "not in the cluster inventory" in by_vmid[999].render()


async def test_guest_report_defaults_to_the_dev_fleet(scripts, host):
    module = scripts["qm_guest_report"]
    assert module.VMIDS == (119, 120, 121)

    seed_cluster(host)
    host.qemu_vms[120] = dict(host.qemu_vms[119], name="dev-ubuntu26")
    host.qemu_vms[121] = dict(host.qemu_vms[119], name="dev-alma10")
    for vmid in module.VMIDS:
        seed_guest(host, vmid)

    reports = await module.collect(host)

    assert [report.name for report in reports] == [
        "dev-alpine325",
        "dev-ubuntu26",
        "dev-alma10",
    ]
    assert module.check(reports) == 0


async def test_check_names_every_problem_and_exits_nonzero(scripts, host, capsys):
    seed_cluster(host)
    seed_guest(host, 119, status="stopped", lock="backup", drive=None)
    module = scripts["qm_guest_report"]

    reports = await module.collect(host, (119, 500, 999))
    assert module.check(reports) == 1

    printed = capsys.readouterr().out
    assert "FAIL: dev-alpine325 (VM 119): status is stopped rather than running" in (
        printed
    )
    assert "FAIL: dev-alpine325 (VM 119): holds the backup lock" in printed
    assert "FAIL: dev-alpine325 (VM 119): has no scsi0 drive" in printed
    assert "FAIL: web (VM 500)" in printed
    assert "FAIL: VM 999 (VM 999)" in printed
    assert "3 guest(s) checked, 5 problem(s)" in printed


async def test_guest_report_renders_the_drive_and_snapshots(scripts, host):
    seed_cluster(host)
    seed_guest(host, 119, snapshots=("base", "patched"))
    module = scripts["qm_guest_report"]

    reports = await module.collect(host, (119,))

    rendered = module.render(reports)
    assert "== VM 119 (dev-alpine325) ==" in rendered
    assert "status:    running" in rendered
    assert "cpu:       2 core(s), 8196MiB" in rendered
    assert "scsi0:     local-lvm:vm-119-disk-0,size=32G" in rendered
    assert "net0:      virtio=BC:24:11:00:01:19,bridge=vmbr0" in rendered
    assert "snapshots: base, patched" in rendered


def test_guest_report_parser_reads_vmid_and_check(scripts, monkeypatch):
    module = scripts["qm_guest_report"]
    monkeypatch.setattr(sys, "argv", ["qm_guest_report.py"])
    args = module.parser().parse_args()
    assert (args.check, args.vmids) == (False, None)

    monkeypatch.setattr(
        sys, "argv", ["qm_guest_report.py", "--check", "--vmid", "111"]
    )
    args = module.parser().parse_args()
    assert (args.check, args.vmids) == (True, [111])
