# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline coverage for every runnable example and Python fence in proxmox.md.

The four programs under ``scripts/`` are imported by their real names; the two
read-only ones are driven through ``SimulatedHost``; the excerpts are checked
against the scripts they name, character for character; and the inventory fence
is compared with the dict every one of the four scripts carries. No SSH
connection is opened, no Proxmox node is touched.
"""

import ast
import importlib
import json
import re
import sys
from pathlib import Path

import pytest

from reemote.drivers import ApplyReport
from tests.simulated_host import SimulatedHost

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
ARTICLE = REPO_ROOT / "docs" / "articles" / "proxmox.md"

PYTHON_FENCE = re.compile(r"```python\n(.*?)\n```", re.DOTALL)
JSON_FENCE = re.compile(r"```json\n(.*?)\n```", re.DOTALL)
BASH_FENCE = re.compile(r"```bash\n(.*?)\n```", re.DOTALL)
# A fence that quotes part of one: ``# initilize_templates.py: import_disks``.
EXCERPT = re.compile(
    r"^# (?P<name>[A-Za-z_][A-Za-z0-9_]*)\.py: (?P<what>[^\n]+)$"
)
TITLE = "# Automate a Proxmox Lab with Python\n"
# The navigation label is the site's own choice; the path is what this gate
# pins, so a relabelled entry still counts as registered.
NAV = r"^\s+- [^:\n]+: articles/proxmox\.md$"

#: The two fact-only programs this article adds.
NEW_SCRIPTS = ("qm_inventory", "qm_guest_report")
#: The two programs that build and rebuild guests, quoted in excerpts.
CARRIED_SCRIPTS = ("initilize_templates", "reinitilize_dev_hosts")
ALL_SCRIPTS = NEW_SCRIPTS + CARRIED_SCRIPTS

SECTIONS = (
    "## Why templates, and why cloud images",
    "## What qm does on a Proxmox node",
    "## The Reemote qm module",
    "## Inventory for a real Proxmox node",
    "## The programs this article drives",
    "## Read the node before you touch it",
    "## Build the templates from the cloud images",
    "## Clone the templates into a test fleet",
    "## Build the test environment end to end",
    "## Test the examples",
    "## Further information",
    "## References",
    "## Implementation summary",
)

#: Detail that belongs in the body, never in the two opening paragraphs.
COMMAND_DETAIL = ("`qm create`", "`qm set`", "`pvesh get", "`qm template`")


@pytest.fixture(scope="module")
def scripts():
    """Import the four scripts by the names a reader would give them."""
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


def block_after(text: str, marker: str) -> str:
    """The prose and fences between one marker and the next level-2 heading."""
    return text.split(marker, 1)[1].split("\n## ", 1)[0]


def first_command_block_after(text: str, marker: str) -> str:
    """The one ``bash`` fence a workflow marker introduces."""
    return BASH_FENCE.search(text.split(marker, 1)[1]).group(1)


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


def test_the_opening_paragraphs_motivate_rather_than_specify():
    paragraphs = ARTICLE.read_text(encoding="utf-8").split("\n\n")
    assert paragraphs[0] == TITLE.strip()

    motivation = paragraphs[1]
    assert "Reemote" not in motivation
    assert "distribution" in motivation
    assert "test" in motivation

    hypervisor = paragraphs[2]
    assert "Proxmox VE" in hypervisor
    assert "`qm`" in hypervisor

    introduction = paragraphs[3]
    assert "pure-Python configuration-management library" in introduction
    assert "https://reemote.org/drivers/" in introduction

    # The command grammar belongs in the body, not in the opening.
    for paragraph in (motivation, hypervisor, introduction):
        for detail in COMMAND_DETAIL:
            assert detail not in paragraph, detail


def test_the_article_motivates_templates_from_cloud_images():
    text = ARTICLE.read_text(encoding="utf-8")
    section = block_after(text, "## Why templates, and why cloud images")
    assert "cloud images" in section
    assert "cloud-init" in section
    assert "template" in section
    assert "one prepared guest can become many" in section
    assert "reinitialized" in section
    assert "`pvesh`" in section


def test_the_cloud_image_table_lists_every_source_with_a_fact(scripts):
    """The sources the recipe is run against, each with one thing worth knowing."""
    text = ARTICLE.read_text(encoding="utf-8")
    section = block_after(text, "## Why templates, and why cloud images")
    rows = [line for line in section.splitlines() if line.startswith("| ")]
    assert rows[0] == "| Image | Source | Worth knowing |"

    def cells(row: str) -> list[str]:
        return [cell.strip() for cell in row.strip().strip("|").split(" | ")]

    # every image this article builds templates from is a row here
    sources = {cells(row)[1].strip("`") for row in rows[2:]}
    assert {
        template.url for template in scripts["initilize_templates"].TEMPLATES
    } <= sources

    # and the rows are grouped by family: RedHat, then Ubuntu, then Alpine
    def family(image: str) -> str:
        for name, key in (
            ("AlmaLinux", "RedHat"),
            ("CentOS", "RedHat"),
            ("Red Hat", "RedHat"),
            ("Rocky", "RedHat"),
            ("Ubuntu", "Ubuntu"),
            ("Alpine", "Alpine"),
        ):
            if name in image:
                return key
        raise AssertionError(image)

    order = {"RedHat": 0, "Ubuntu": 1, "Alpine": 2}
    groups = [family(cells(row)[0]) for row in rows[2:]]
    assert groups == sorted(groups, key=order.__getitem__)
    assert set(groups) == {"RedHat", "Ubuntu", "Alpine"}

    # and every row ends in a fact, not just a bare URL
    for row in rows[2:]:
        row_cells = cells(row)
        assert len(row_cells) == 3, row
        assert len(row_cells[2]) > 40, row

    # the distributions the same recipe is run against elsewhere
    for name in (
        "AlmaLinux 9",
        "Red Hat Enterprise Linux 9",
        "Rocky Linux 9",
    ):
        assert name in section, name

    # the oldest LTS in the fleet carries its own end-of-maintenance date
    jammy = next(line for line in rows if "jammy-server-cloudimg" in line)
    assert "31 May 2027" in jammy

    # the image has to land on the node, where import-from reads it
    assert "`/mnt/pve/nfs-data/images/`" in section
    assert "onto the Proxmox host itself" in section

    # the EL 10 row says why this image, and not RHEL 10, is the one that runs
    alma10 = next(line for line in rows if "AlmaLinux-10-GenericCloud" in line)
    assert "x86-64-v2" in alma10
    assert "RHEL 10" in alma10


def test_the_family_initialization_note_follows_the_image_table():
    """Right after the table: the one place the recipe is not uniform."""
    text = ARTICLE.read_text(encoding="utf-8")
    section = block_after(text, "## Why templates, and why cloud images")
    lines = section.splitlines()
    last_row = max(index for index, line in enumerate(lines) if line.startswith("| "))
    note = "\n".join(lines[last_row:])

    # it sits between the table and the paragraph about fetching the images
    assert note.index("ciuser") < note.index("IMAGES_PATH")

    for family in ("**Ubuntu**", "**RedHat**", "**Alpine**"):
        assert family in note, family
    assert "`--ciuser supervisor`" in note
    assert "`--ciupgrade 0 --ciuser supervisor`" in note
    # Alpine keeps the login the image ships, so --ciuser stays unset
    assert "no `--ciuser` at all" in note
    assert "`alpine`" in note


def test_the_article_credits_no_other_author_or_article():
    """The examples stand on their own: only Reemote's own sources are named."""
    text = ARTICLE.read_text(encoding="utf-8")
    for marker in ("dev.to", "gist.github.com", "sebos", "zidenis"):
        assert marker not in text, marker


def test_the_article_never_mentions_the_demo_fleet_script():
    """Only the three-guest dev fleet is built here; the seven-guest script is
    not part of this article and must not be named."""
    text = ARTICLE.read_text(encoding="utf-8")
    assert "reinitilize_hosts" not in text
    assert "reinitilize_dev_hosts" in text


def test_the_qm_module_page_is_described():
    text = ARTICLE.read_text(encoding="utf-8")
    section = block_after(text, "## The Reemote qm module")
    assert "https://reemote.org/modules/qm/" in section
    assert "QemuVms" in section
    assert "QemuLocalNode" in section
    assert "seven facts and twelve operations" in section
    assert "`qm.disk`" in section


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


def test_the_canonical_container_quickstart_is_gone():
    text = ARTICLE.read_text(encoding="utf-8")
    assert "## Try the canonical example first" not in text
    assert "hello.py" not in text


def test_the_inventory_section_introduces_the_real_node():
    text = ARTICLE.read_text(encoding="utf-8")
    section = block_after(text, "## Inventory for a real Proxmox node")
    assert "192.168.0.20" in section
    assert "standalone" in section
    assert "known_hosts" in section
    assert "`SUDO = True`" in section
    assert "all four scripts" in section


def test_the_example_index_lists_every_script():
    text = ARTICLE.read_text(encoding="utf-8")
    index = block_after(text, "## The programs this article drives")
    for name in ALL_SCRIPTS:
        assert f"`scripts/{name}.py`" in index
    assert "uv sync --group dev" in index


def test_the_example_index_links_every_script_to_github():
    text = ARTICLE.read_text(encoding="utf-8")
    index = block_after(text, "## The programs this article drives")
    for name in ALL_SCRIPTS:
        link = (
            f"[`scripts/{name}.py`]"
            f"(https://github.com/kimjarvis/reemote/blob/main/scripts/{name}.py)"
        )
        assert link in index, name


def test_the_read_only_programs_follow_the_inventory():
    """The node is introduced first, then read, and only then changed."""
    text = ARTICLE.read_text(encoding="utf-8")
    inventory = text.index("## Inventory for a real Proxmox node")
    read = text.index("## Read the node before you touch it")
    build = text.index("## Build the templates from the cloud images")
    assert inventory < read < build

    section = block_after(text, "## Read the node before you touch it")
    for name in NEW_SCRIPTS:
        assert f"scripts/{name}.py" in section
    # The whole program is not reproduced: the page quotes excerpts of it.
    assert (SCRIPTS / "qm_inventory.py").read_text(encoding="utf-8") not in section
    assert (SCRIPTS / "qm_guest_report.py").read_text(encoding="utf-8") not in section


def test_the_workflow_sequences_are_the_three_commands():
    text = ARTICLE.read_text(encoding="utf-8")
    initial = first_command_block_after(text, "<!-- initial-workflow -->")
    converged = first_command_block_after(text, "<!-- converged-workflow -->")

    build = "uv run python scripts/initilize_templates.py --apply"
    fleet = "uv run python scripts/reinitilize_dev_hosts.py --apply"
    check = "uv run python scripts/qm_guest_report.py --check"
    assert initial.index(build) < initial.index(fleet) < initial.index(check)

    # the rebuild is destructive, so it is deliberately absent from the repeat
    assert build in converged
    assert check in converged
    assert fleet not in converged


# --- every Python fence is a real extract ------------------------------------


def test_every_python_fence_is_a_named_excerpt():
    blocks = PYTHON_FENCE.findall(ARTICLE.read_text(encoding="utf-8"))
    assert blocks

    quoted = {}
    for block in blocks:
        ast.parse(block)
        first_line, _, body = block.partition("\n")
        match = EXCERPT.match(first_line)
        assert match, first_line
        assert match["name"] in ALL_SCRIPTS, first_line
        source = (SCRIPTS / f"{match['name']}.py").read_text(encoding="utf-8")
        assert body in source, first_line
        quoted.setdefault(match["name"], []).append(match["what"])

    # Every script is quoted, and no script is reproduced whole.
    assert set(quoted) == set(ALL_SCRIPTS)
    assert sum(len(names) for names in quoted.values()) >= 10
    for name in ALL_SCRIPTS:
        source = (SCRIPTS / f"{name}.py").read_text(encoding="utf-8")
        assert source not in blocks, name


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


# --- initilize_templates.py, offline ------------------------------------------


def test_the_staging_phase_downloads_on_the_node(scripts, host):
    """``files.download``, not a control-side fetch: the node runs its own
    curl/wget, so a multi-gigabyte image never crosses the connection."""
    module = scripts["initilize_templates"]
    template = module.TEMPLATES[0]

    requests = list(module.stage_images(host, templates=(template,)))

    assert requests[0].func is module.files.directory
    assert requests[0].kwargs["path"] == module.IMAGES_PATH
    download = requests[1]
    assert download.func is module.files.download
    assert download.kwargs["src"] == template.url
    assert download.kwargs["dest"] == template.path
    # Spooled beside the destination, so the install is a same-filesystem
    # rename rather than a multi-gigabyte copy out of /tmp.
    assert download.kwargs["temp_dir"] == module.IMAGES_PATH


def test_the_preview_plans_the_image_downloads(scripts, host):
    """The download phase is part of the planned flow: planning reads a fact and
    moves no bytes, so a preview shows it like any other request."""
    module = scripts["initilize_templates"]

    plan = list(module.whole_flow(module.TEMPLATES[:1], rebuild=False)(host))

    funcs = [request.func for request in plan]
    assert funcs[:2] == [module.files.directory, module.files.download]


async def test_main_previews_then_applies_each_phase(
    scripts, monkeypatch, capsys
):
    """``main`` itself, with its two IO calls replaced: a preview plans the whole
    flow (downloads included) and the apply runs one ``run()`` per phase and
    then re-reads the guest list -- the read no other offline test exercises."""
    module = scripts["initilize_templates"]
    calls: list[bool] = []

    async def survey():
        return {}

    async def fake_run(inventory, deploy, *, dry=False):
        calls.append(dry)
        return {}, ApplyReport(), None

    monkeypatch.setattr(module, "survey", survey)
    monkeypatch.setattr(module, "run", fake_run)

    monkeypatch.setattr(sys, "argv", ["initilize_templates.py"])
    await module.main()
    assert calls == [True]
    assert "Preview (dry=True; nothing is sent)" in capsys.readouterr().out

    calls.clear()
    monkeypatch.setattr(sys, "argv", ["initilize_templates.py", "--apply"])
    await module.main()
    assert calls == [False] * len(module.phases(module.TEMPLATES, rebuild=False))
    printed = capsys.readouterr().out
    assert "Staging 7 cloud image(s)" in printed
    assert "After: cluster guest inventory" in printed
