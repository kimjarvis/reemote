# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``backup`` role (design doc §17.5).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, backup(v), host_factory=...)``. The factory is a plain
(non-``async``) function, and the body carries **no barrier at all** -- the
role has no ``handlers/main.yml``, reads nothing between its tasks and needs no
fact to resolve its variables -- so every pass is exactly one wave.

Both target families run and their streams are *identical* (the upstream role
has no family dispatch); the only per-host difference is the login user the
derived defaults interpolate and whose crontab the entry lands in. The Alpine
host is the off-target guard proof.

The load-bearing assertion is the migration's idempotence claim: run the role,
then run it *again* against the same persistent hosts, and the second pass must
report no change anywhere -- the directory, both files and their attribute
companions match, and the cron entry is already in the table. Drift tests cover
the two halves separately: content drift re-installs, mode/owner drift is
caught by the ``files.file`` companion (deviation D4).

The two template renders are pinned to what Ansible's Jinja2 produces: the
expected strings were captured by rendering ``templates/backup.sh.j2`` and
``templates/backup-exclude.txt.j2`` with jinja2 (``trim_blocks=True``, Ansible's
default) and the upstream defaults, with only ``{{ ansible_managed }}`` set to
the reemote provenance line (deviation D3).
"""

from dataclasses import FrozenInstanceError
from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.core import Privilege
from reemote.roles import BackupVars, backup
from reemote.roles.backup import (
    CRON_NAME,
    CRON_TASK_NAME,
    DIRECTORY_MODE,
    DIRECTORY_NAME,
    EXCLUDE_ATTRS_NAME,
    EXCLUDE_FILE,
    EXCLUDE_MODE,
    EXCLUDE_NAME,
    KNOWN_HOSTS_MODE,
    KNOWN_HOSTS_NAME,
    KNOWN_HOSTS_PATH,
    MANAGED_HEADER,
    SCRIPT_ATTRS_NAME,
    SCRIPT_FILE,
    SCRIPT_MODE,
    SCRIPT_NAME,
    TARGET_FAMILIES,
    BackupPlan,
    backup_plan,
    cron_privilege,
    known_hosts_transform,
    login_user,
    render_backup_script,
    render_exclude_file,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from tests.simulated_host import SimulatedHost

UBUNTU_USER = "supervisor"
ROCKY_USER = "admin"
UBUNTU_HOME = f"/home/{UBUNTU_USER}"
ROCKY_HOME = f"/home/{ROCKY_USER}"
UBUNTU_PATH = f"{UBUNTU_HOME}/backups"
ROOT_PATH = "/home/root/backups"
ROCKY_PATH = f"{ROCKY_HOME}/backups"
SCRIPT_PATH = f"{UBUNTU_PATH}/{SCRIPT_FILE}"
EXCLUDE_PATH = f"{UBUNTU_PATH}/{EXCLUDE_FILE}"
JOB = SCRIPT_PATH

HOST_NAME = "backups.example.com"
HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOqTbackup"

# ``backup_directories``' upstream default: two siblings of ``backups``, both
# under the resolved user's home (deviation D9), spelled out as the plan holds
# them.
DEFAULT_DIRS = (f"{UBUNTU_HOME}/domains", f"{UBUNTU_HOME}/repositories")
DEFAULT_EXCLUDES = (".DS_Store", "cache", "tmp")


def home_dirs(user: str) -> tuple[str, ...]:
    """The ``backup_directories`` default for one user.

    Upstream interpolates ``/home/{{ backup_user }}/...`` with no special case,
    so even ``root`` gets ``/home/root`` (deviation D9 keeps that literal).
    """
    return (f"/home/{user}/domains", f"/home/{user}/repositories")


def script_text(
    path: str = UBUNTU_PATH,
    directories: tuple[str, ...] = DEFAULT_DIRS,
    *,
    options: str = "",
    base_path: str = "~/backups",
    identifier: str = "id_here",
    remote: str = "user@backup.example.com",
) -> str:
    """``templates/backup.sh.j2`` rendered by Ansible's Jinja2 (verified by the
    parity probe), for the given scheme."""
    lines = [
        "#!/bin/bash",
        "#",
        f"# {MANAGED_HEADER}",
        "#",
        "# Backup for simple servers - shell script.",
        "#",
        "# @author Jeff Geerling, 2014, 2017",
        "",
        "# Common variables.",
        f'REMOTE="{remote}"',
        "RSYNC=/usr/bin/rsync",
        "",
        "# Backup individual directories.",
    ]
    lines.extend(
        f"$RSYNC -aqz -e 'ssh {options}' --delete "
        f"--exclude-from '{path}/{EXCLUDE_FILE}' {directory} "
        f"$REMOTE:{base_path}/{identifier}"
        for directory in directories
    )
    lines.append("")
    return "\n".join(lines) + "\n"


def excludes_text(items: tuple[str, ...] = DEFAULT_EXCLUDES) -> str:
    """``templates/backup-exclude.txt.j2`` rendered by Ansible's Jinja2."""
    return "\n".join([f"# {MANAGED_HEADER}", *items]) + "\n"


EXPECTED_CRON = f"# reemote-name={CRON_NAME}\n00 3 * * * {JOB}\n"


def make_inventory(
    *, drop: tuple[str, ...] = (), **overrides: Any
) -> list[dict[str, Any]]:
    """A three-host inventory: an Ubuntu and a Rocky target, one Alpine skip.

    The role variables ride in each target entry's ``roles`` mapping under
    ``"backup"``, bound by ``resolve_vars`` with bare field names (``hour``
    there is Ansible's ``backup_hour``); the same overrides apply to both
    targets so the family paths run side by side. ``drop`` removes entries so a
    tree snapshot can carry exactly one target.
    """
    entries: list[dict[str, Any]] = [
        {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {
                "address": "192.0.2.10",
                "username": UBUNTU_USER,
                "key_path": "~/.ssh/id_ed25519",
            },
            "tags": ["ubuntu_host", "apt_package_manager"],
            "roles": {"backup": dict(overrides)},
        },
        {
            "host": "rocky",
            "family": "RedHat",
            "connection": {"address": "192.0.2.11", "username": ROCKY_USER},
            "tags": ["rocky_host", "dnf_package_manager"],
            "roles": {"backup": dict(overrides)},
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.12", "username": "root"},
        },
    ]
    return [entry for entry in entries if entry["host"] not in drop]


def make_hosts(
    inventory: list[dict[str, Any]],
    *,
    cron: str = "",
    elevated_cron: str = "",
    known_hosts: str | None = None,
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets.

    Each target is a stock machine: no files, no directories, an empty crontab
    in *both* tables and no ``/etc/ssh/ssh_known_hosts`` unless a test passes
    one, so every request of the first pass is a real change. ``cron`` seeds the
    connecting user's table (whose entry the unprivileged request edits, D5).
    The Alpine host is deliberately left unseeded: it must never be consulted.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") not in TARGET_FAMILIES:
            hosts[host.name] = host
            continue
        host.apt_packages = {}
        host.packages = {}
        host.crontab_text = cron
        host.elevated_crontab_text = elevated_cron
        host.directory_stats = {}
        host.file_stats = {}
        host.remote_files = {}
        host.existing_files = set()
        if known_hosts is not None:
            host.remote_files[KNOWN_HOSTS_PATH] = known_hosts.encode()
            host.existing_files.add(KNOWN_HOSTS_PATH)
            host.file_stats[KNOWN_HOSTS_PATH] = {
                "mode": 644,
                "user": "root",
                "group": "root",
            }
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(BackupVars, "backup", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        # The *same* host object every pass, so state survives the wave.
        return hosts[entry["host"]]

    # A plain (non-async) factory: called, not awaited.
    deploy = backup(v)
    report, _hosts = await run_waves(
        inventory, deploy, host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def host_log(report: Any, host: str) -> dict[str, Any]:
    """One host's log entries of one pass, keyed by request name."""
    return {entry.name: entry for entry in report.merged().log if entry.host == host}


def request_names(report: Any, host: str) -> list[str]:
    """One host's applied request names, in wave/issue order."""
    return [
        record.log.name
        for record in report.records
        if record.host == host and record.log is not None
    ]


def request_kwargs(report: Any, host: str, name: str) -> dict:
    """The forwarded keyword arguments of the planned request *name* on *host*."""
    record = next(
        record
        for record in report.records
        if record.host == host
        and record.planned is not None
        and record.planned.request.name == name
    )
    return record.planned.request.kwargs


def waves_with_requests(report: Any, host: str) -> set[int]:
    """The wave numbers that carried at least one applied request for *host*."""
    return {
        record.wave
        for record in report.records
        if record.host == host and record.log is not None
    }


# --- the first pass lays down the whole scheme --------------------------------


async def test_ubuntu_first_pass_creates_directory_files_and_cron():
    """The five file requests plus the cron entry, at the upstream attributes."""
    inventory = make_inventory(drop=("rocky",))
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # "Ensure backup folder exists.": 0775, owned by backup_user (D2's login).
    assert host.directory_stats[UBUNTU_PATH]["mode"] == 775
    assert host.directory_stats[UBUNTU_PATH]["user"] == UBUNTU_USER
    assert host.directory_stats[UBUNTU_PATH]["group"] == UBUNTU_USER

    # Both templates landed, byte for byte (D3), at the task's modes.
    assert host.remote_files[SCRIPT_PATH] == script_text().encode()
    assert host.file_stats[SCRIPT_PATH]["mode"] == 744
    assert host.remote_files[EXCLUDE_PATH] == excludes_text().encode()
    assert host.file_stats[EXCLUDE_PATH]["mode"] == 644
    for path in (SCRIPT_PATH, EXCLUDE_PATH):
        assert host.file_stats[path]["user"] == UBUNTU_USER
        assert host.file_stats[path]["group"] == UBUNTU_USER

    # The cron entry, in the *login* user's table (D5): the upstream default
    # backup_user is the connecting user, so the request stays unprivileged.
    assert host.crontab_text == EXPECTED_CRON
    assert host.elevated_crontab_text == ""

    assert set(host_log(report, "ubuntu")) == {
        DIRECTORY_NAME,
        SCRIPT_NAME,
        SCRIPT_ATTRS_NAME,
        EXCLUDE_NAME,
        EXCLUDE_ATTRS_NAME,
        "Configure backup cron job.",
    }
    assert changed_entries(report)


async def test_redhat_first_pass_runs_the_identical_stream():
    """No family dispatch upstream, so Rocky gets the same six requests (D2)."""
    inventory = make_inventory(drop=("ubuntu",))
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    assert host.directory_stats[f"{ROCKY_PATH}"]["mode"] == 775
    assert host.remote_files[f"{ROCKY_PATH}/{SCRIPT_FILE}"] == script_text(
        ROCKY_PATH, home_dirs(ROCKY_USER)
    ).encode()
    assert host.crontab_text == EXPECTED_CRON.replace(UBUNTU_PATH, ROCKY_PATH)
    assert request_names(report, "rocky") == [
        DIRECTORY_NAME,
        SCRIPT_NAME,
        SCRIPT_ATTRS_NAME,
        EXCLUDE_NAME,
        EXCLUDE_ATTRS_NAME,
        "Configure backup cron job.",
    ]


async def test_the_whole_role_is_one_wave_with_no_barriers():
    """No handler, no read: the body yields requests only, all in wave 0."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    for host in ("ubuntu", "rocky"):
        assert waves_with_requests(report, host) == {0}
    assert {record.wave for record in report.records} == {0}


async def test_every_file_request_elevates():
    """D1: the play's become is a per-request ``sudo=True`` on every write."""
    inventory = make_inventory(
        drop=("rocky",), remote_host_name=HOST_NAME, remote_host_key=HOST_KEY
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    privileged = {
        record.planned.request.name: record.planned.request.sudo
        for record in report.records
        if record.host == "ubuntu" and record.planned is not None
    }
    for name in (
        DIRECTORY_NAME,
        SCRIPT_NAME,
        SCRIPT_ATTRS_NAME,
        EXCLUDE_NAME,
        EXCLUDE_ATTRS_NAME,
        KNOWN_HOSTS_NAME,
    ):
        assert privileged[name] is Privilege.ON, name
    # The cron request is the one the *user* decides, not the writes (D5).
    assert privileged["Configure backup cron job."] is Privilege.OFF


async def test_custom_variables_reach_the_script_and_the_cron():
    """The README's example playbook shape: dirs, schedule and options."""
    inventory = make_inventory(
        drop=("rocky",),
        hour="1",
        minute="15",
        identifier="web01",
        remote_connection="rsync@backups.example.org",
        remote_base_path="/volume1/backups",
        remote_connection_ssh_options="-p 2222",
        directories=["/etc/myapp", "/var/myapp/data", "/home/myuser"],
        exclude_items=["node_modules", ".git"],
    )
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]
    path = UBUNTU_PATH

    assert host.directory_stats[path]["mode"] == 775
    assert host.remote_files[f"{path}/{SCRIPT_FILE}"] == script_text(
        path,
        ("/etc/myapp", "/var/myapp/data", "/home/myuser"),
        options="-p 2222",
        base_path="/volume1/backups",
        identifier="web01",
        remote="rsync@backups.example.org",
    ).encode()
    assert host.remote_files[f"{path}/{EXCLUDE_FILE}"] == excludes_text(
        ("node_modules", ".git")
    ).encode()
    assert host.crontab_text == (
        f"# reemote-name={CRON_NAME}\n15 1 * * * {path}/{SCRIPT_FILE}\n"
    )


async def test_a_third_backup_user_raises_before_anything_is_applied():
    """``backup_user`` may name the login user or root, nobody else (D5).

    The raise happens inside ``backup_plan``, i.e. ahead of the body's first
    ``yield``, so the run dies without a single request reaching the host.
    """
    inventory = make_inventory(drop=("rocky",), user="backupuser")
    hosts = make_hosts(inventory)
    with pytest.raises(ValueError, match="third user"):
        await run_role(inventory, hosts)

    assert hosts["ubuntu"].directory_stats == {}
    assert hosts["ubuntu"].remote_files == {}
    assert hosts["ubuntu"].crontab_text == ""


# --- the cron entry's two gates -----------------------------------------------


async def test_root_backup_user_targets_the_elevated_table():
    """``backup_user: root`` is the one elevated cron request (D5)."""
    inventory = make_inventory(drop=("rocky",), user="root")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert host.elevated_crontab_text == EXPECTED_CRON.replace(UBUNTU_PATH, ROOT_PATH)
    assert host.crontab_text == ""
    # Upstream's ``/home/{{ backup_user }}`` has no root special case, and
    # neither does the plan (D9).
    assert host.directory_stats[ROOT_PATH]["user"] == "root"


async def test_absent_state_removes_the_managed_entry():
    """``backup_cron_job_state: absent`` is ``present=False`` (D6)."""
    inventory = make_inventory(drop=("rocky",), cron_job_state="absent")
    hosts = make_hosts(inventory, cron=EXPECTED_CRON)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert host.crontab_text == ""
    log = host_log(report, "ubuntu")
    assert log["Configure backup cron job."].changed
    # The files stay exactly where they were -- the state variable only gates
    # the cron task upstream, and nothing else.
    assert host.remote_files[SCRIPT_PATH] == script_text().encode()


# --- the host key (the role's two when clauses) -------------------------------


async def test_host_key_pair_adds_the_known_hosts_request():
    """Both halves set: the sixth request edits the system-wide file."""
    inventory = make_inventory(
        drop=("rocky",), remote_host_name=HOST_NAME, remote_host_key=HOST_KEY
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert host.remote_files[KNOWN_HOSTS_PATH] == f"{HOST_NAME} {HOST_KEY}\n".encode()
    assert KNOWN_HOSTS_NAME in host_log(report, "ubuntu")
    assert request_names(report, "ubuntu")[-1] == KNOWN_HOSTS_NAME


async def test_one_half_alone_is_the_upstream_no_op():
    """Ansible needed both variables non-empty; setting one emits nothing."""
    for partial in ({"remote_host_name": HOST_NAME}, {"remote_host_key": HOST_KEY}):
        inventory = make_inventory(drop=("rocky",), **partial)
        hosts = make_hosts(inventory)
        report = await run_role(inventory, hosts)

        assert KNOWN_HOSTS_NAME not in host_log(report, "ubuntu")
        assert KNOWN_HOSTS_PATH not in hosts["ubuntu"].remote_files


async def test_host_key_replaces_a_stale_entry_for_that_host():
    """A key rotation edits the host's own line and keeps every other line."""
    stale = f"{HOST_NAME} ssh-rsa AAAAOLD\nother.host ssh-ed25519 AAAAOTHER\n"
    inventory = make_inventory(
        drop=("rocky",), remote_host_name=HOST_NAME, remote_host_key=HOST_KEY
    )
    hosts = make_hosts(inventory, known_hosts=stale)
    await run_role(inventory, hosts)
    text = hosts["ubuntu"].remote_files[KNOWN_HOSTS_PATH].decode()

    assert text == f"{HOST_NAME} {HOST_KEY}\nother.host ssh-ed25519 AAAAOTHER\n"


# --- idempotence and drift -----------------------------------------------------


async def test_second_pass_changes_nothing_on_either_family():
    """The migration's central claim: a converged host re-runs with no change."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first)

    second = await run_role(inventory, hosts)
    assert not changed_entries(second)
    assert waves_with_requests(second, "ubuntu") == {0}
    # The table is not rewritten and neither file is re-uploaded.
    assert hosts["ubuntu"].crontab_text == EXPECTED_CRON
    assert hosts["ubuntu"].remote_files[SCRIPT_PATH] == script_text().encode()
    assert hosts["rocky"].crontab_text == EXPECTED_CRON.replace(
        UBUNTU_PATH, ROCKY_PATH
    )


async def test_converged_host_key_reports_no_change():
    """The transform is a fixpoint, so the sixth request converges too."""
    inventory = make_inventory(
        drop=("rocky",), remote_host_name=HOST_NAME, remote_host_key=HOST_KEY
    )
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    second = await run_role(inventory, hosts)

    assert not changed_entries(second)
    assert second.tree(show_commands=True) == KNOWN_HOSTS_CONVERGED_TREE


async def test_mode_drift_is_converged_by_the_companion():
    """Why D4 pairs each install with ``files.file``: install compares content."""
    inventory = make_inventory(drop=("rocky",))
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    hosts["ubuntu"].file_stats[SCRIPT_PATH]["mode"] = 600

    report = await run_role(inventory, hosts)
    log = host_log(report, "ubuntu")
    assert log[SCRIPT_ATTRS_NAME].changed
    assert "chmod" in log[SCRIPT_ATTRS_NAME].reason
    # The install itself still reports no change -- content matched all along.
    assert not log[SCRIPT_NAME].changed
    assert hosts["ubuntu"].file_stats[SCRIPT_PATH]["mode"] == 744


async def test_owner_drift_is_converged_by_the_companion():
    """The upstream task enforces owner and group too, on every run."""
    inventory = make_inventory(drop=("rocky",))
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    hosts["ubuntu"].file_stats[EXCLUDE_PATH]["user"] = "root"

    report = await run_role(inventory, hosts)
    log = host_log(report, "ubuntu")
    assert log[EXCLUDE_ATTRS_NAME].changed
    assert hosts["ubuntu"].file_stats[EXCLUDE_PATH]["user"] == UBUNTU_USER


async def test_content_drift_is_reinstalled():
    """An edited script is overwritten, exactly as a changed template re-runs."""
    inventory = make_inventory(drop=("rocky",))
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    hosts["ubuntu"].remote_files[EXCLUDE_PATH] = b"# hand edited\n"

    report = await run_role(inventory, hosts)
    log = host_log(report, "ubuntu")
    assert log[EXCLUDE_NAME].changed
    assert hosts["ubuntu"].remote_files[EXCLUDE_PATH] == excludes_text().encode()


# --- the off-target guard -------------------------------------------------------


async def test_alpine_host_emits_nothing_at_all():
    """The guard is the body's opening ``if``: no request, no log line."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_names(report, "db1") == []
    assert "db1" not in report.tree(show_commands=True)
    assert hosts["db1"].directory_stats == {}
    assert hosts["db1"].crontab_text == ""


# --- the pinned wave trees -------------------------------------------------------
#
# Captured verbatim from the simulated runs above (one wave, six requests, no
# barrier line anywhere -- the role reads nothing between its tasks).

UBUNTU_FIRST_PASS_TREE = """(root)
  wave 0
    ubuntu: Ensure backup folder exists. [changed: /home/supervisor/backups missing, will create]
        $ sudo mkdir -p /home/supervisor/backups
        $ sudo chmod 775 /home/supervisor/backups
        $ sudo chown supervisor:supervisor /home/supervisor/backups
    ubuntu: Copy backup script to server. [changed: content /home/supervisor/backups/backup.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-1a5bf4cbdcc4df28/content
        $ sudo sh -c 'mkdir -p /home/supervisor/backups && cp /tmp/reemote-install-1a5bf4cbdcc4df28/content /home/supervisor/backups/backup.sh && chown supervisor:supervisor /home/supervisor/backups/backup.sh && chmod 744 /home/supervisor/backups/backup.sh && rm -rf /tmp/reemote-install-1a5bf4cbdcc4df28'
    ubuntu: Set backup.sh attributes. [no change: file /home/supervisor/backups/backup.sh already exists]
    ubuntu: Copy excludes file to server. [changed: content /home/supervisor/backups/backup-exclude.txt is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-eaeda1acf46e6f39/content
        $ sudo sh -c 'mkdir -p /home/supervisor/backups && cp /tmp/reemote-install-eaeda1acf46e6f39/content /home/supervisor/backups/backup-exclude.txt && chown supervisor:supervisor /home/supervisor/backups/backup-exclude.txt && chmod 644 /home/supervisor/backups/backup-exclude.txt && rm -rf /tmp/reemote-install-eaeda1acf46e6f39'
    ubuntu: Set backup-exclude.txt attributes. [no change: file /home/supervisor/backups/backup-exclude.txt already exists]
    ubuntu: Configure backup cron job. [changed: crontab entry /home/supervisor/backups/backup.sh absent, will add]
        $ scp <crontab> -> /tmp/reemote-crontab-c0327c0df1d0bb98/crontab
        $ sh -c 'crontab /tmp/reemote-crontab-c0327c0df1d0bb98/crontab && rm -rf /tmp/reemote-crontab-c0327c0df1d0bb98'"""

UBUNTU_CONVERGED_TREE = """(root)
  wave 0
    ubuntu: Ensure backup folder exists. [no change: directory /home/supervisor/backups already exists]
    ubuntu: Copy backup script to server. [no change: content already up to date (/home/supervisor/backups/backup.sh)]
    ubuntu: Set backup.sh attributes. [no change: file /home/supervisor/backups/backup.sh already exists]
    ubuntu: Copy excludes file to server. [no change: content already up to date (/home/supervisor/backups/backup-exclude.txt)]
    ubuntu: Set backup-exclude.txt attributes. [no change: file /home/supervisor/backups/backup-exclude.txt already exists]
    ubuntu: Configure backup cron job. [no change: crontab entry /home/supervisor/backups/backup.sh already up to date]"""

ROCKY_FIRST_PASS_TREE = """(root)
  wave 0
    rocky: Ensure backup folder exists. [changed: /home/admin/backups missing, will create]
        $ sudo mkdir -p /home/admin/backups
        $ sudo chmod 775 /home/admin/backups
        $ sudo chown admin:admin /home/admin/backups
    rocky: Copy backup script to server. [changed: content /home/admin/backups/backup.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-f9147c8e8d77c909/content
        $ sudo sh -c 'mkdir -p /home/admin/backups && cp /tmp/reemote-install-f9147c8e8d77c909/content /home/admin/backups/backup.sh && chown admin:admin /home/admin/backups/backup.sh && chmod 744 /home/admin/backups/backup.sh && rm -rf /tmp/reemote-install-f9147c8e8d77c909'
    rocky: Set backup.sh attributes. [no change: file /home/admin/backups/backup.sh already exists]
    rocky: Copy excludes file to server. [changed: content /home/admin/backups/backup-exclude.txt is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-9249538335735309/content
        $ sudo sh -c 'mkdir -p /home/admin/backups && cp /tmp/reemote-install-9249538335735309/content /home/admin/backups/backup-exclude.txt && chown admin:admin /home/admin/backups/backup-exclude.txt && chmod 644 /home/admin/backups/backup-exclude.txt && rm -rf /tmp/reemote-install-9249538335735309'
    rocky: Set backup-exclude.txt attributes. [no change: file /home/admin/backups/backup-exclude.txt already exists]
    rocky: Configure backup cron job. [changed: crontab entry /home/admin/backups/backup.sh absent, will add]
        $ scp <crontab> -> /tmp/reemote-crontab-ef54d10448f5b842/crontab
        $ sh -c 'crontab /tmp/reemote-crontab-ef54d10448f5b842/crontab && rm -rf /tmp/reemote-crontab-ef54d10448f5b842'"""

ROCKY_CONVERGED_TREE = """(root)
  wave 0
    rocky: Ensure backup folder exists. [no change: directory /home/admin/backups already exists]
    rocky: Copy backup script to server. [no change: content already up to date (/home/admin/backups/backup.sh)]
    rocky: Set backup.sh attributes. [no change: file /home/admin/backups/backup.sh already exists]
    rocky: Copy excludes file to server. [no change: content already up to date (/home/admin/backups/backup-exclude.txt)]
    rocky: Set backup-exclude.txt attributes. [no change: file /home/admin/backups/backup-exclude.txt already exists]
    rocky: Configure backup cron job. [no change: crontab entry /home/admin/backups/backup.sh already up to date]"""

KNOWN_HOSTS_FIRST_PASS_TREE = """(root)
  wave 0
    ubuntu: Ensure backup folder exists. [changed: /home/supervisor/backups missing, will create]
        $ sudo mkdir -p /home/supervisor/backups
        $ sudo chmod 775 /home/supervisor/backups
        $ sudo chown supervisor:supervisor /home/supervisor/backups
    ubuntu: Copy backup script to server. [changed: content /home/supervisor/backups/backup.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-1a5bf4cbdcc4df28/content
        $ sudo sh -c 'mkdir -p /home/supervisor/backups && cp /tmp/reemote-install-1a5bf4cbdcc4df28/content /home/supervisor/backups/backup.sh && chown supervisor:supervisor /home/supervisor/backups/backup.sh && chmod 744 /home/supervisor/backups/backup.sh && rm -rf /tmp/reemote-install-1a5bf4cbdcc4df28'
    ubuntu: Set backup.sh attributes. [no change: file /home/supervisor/backups/backup.sh already exists]
    ubuntu: Copy excludes file to server. [changed: content /home/supervisor/backups/backup-exclude.txt is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-eaeda1acf46e6f39/content
        $ sudo sh -c 'mkdir -p /home/supervisor/backups && cp /tmp/reemote-install-eaeda1acf46e6f39/content /home/supervisor/backups/backup-exclude.txt && chown supervisor:supervisor /home/supervisor/backups/backup-exclude.txt && chmod 644 /home/supervisor/backups/backup-exclude.txt && rm -rf /tmp/reemote-install-eaeda1acf46e6f39'
    ubuntu: Set backup-exclude.txt attributes. [no change: file /home/supervisor/backups/backup-exclude.txt already exists]
    ubuntu: Configure backup cron job. [changed: crontab entry /home/supervisor/backups/backup.sh absent, will add]
        $ scp <crontab> -> /tmp/reemote-crontab-c0327c0df1d0bb98/crontab
        $ sh -c 'crontab /tmp/reemote-crontab-c0327c0df1d0bb98/crontab && rm -rf /tmp/reemote-crontab-c0327c0df1d0bb98'
    ubuntu: Add backup remote host key to server. [changed: content /etc/ssh/ssh_known_hosts is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-25411d48901064e2/content
        $ sudo sh -c 'mkdir -p /etc/ssh && cp /tmp/reemote-install-25411d48901064e2/content /etc/ssh/ssh_known_hosts && chmod 644 /etc/ssh/ssh_known_hosts && rm -rf /tmp/reemote-install-25411d48901064e2'"""

KNOWN_HOSTS_CONVERGED_TREE = """(root)
  wave 0
    ubuntu: Ensure backup folder exists. [no change: directory /home/supervisor/backups already exists]
    ubuntu: Copy backup script to server. [no change: content already up to date (/home/supervisor/backups/backup.sh)]
    ubuntu: Set backup.sh attributes. [no change: file /home/supervisor/backups/backup.sh already exists]
    ubuntu: Copy excludes file to server. [no change: content already up to date (/home/supervisor/backups/backup-exclude.txt)]
    ubuntu: Set backup-exclude.txt attributes. [no change: file /home/supervisor/backups/backup-exclude.txt already exists]
    ubuntu: Configure backup cron job. [no change: crontab entry /home/supervisor/backups/backup.sh already up to date]
    ubuntu: Add backup remote host key to server. [no change: content already up to date (/etc/ssh/ssh_known_hosts)]"""

ROOT_USER_FIRST_PASS_TREE = """(root)
  wave 0
    ubuntu: Ensure backup folder exists. [changed: /home/root/backups missing, will create]
        $ sudo mkdir -p /home/root/backups
        $ sudo chmod 775 /home/root/backups
        $ sudo chown root:root /home/root/backups
    ubuntu: Copy backup script to server. [changed: content /home/root/backups/backup.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-25ac0bba6c77ff58/content
        $ sudo sh -c 'mkdir -p /home/root/backups && cp /tmp/reemote-install-25ac0bba6c77ff58/content /home/root/backups/backup.sh && chown root:root /home/root/backups/backup.sh && chmod 744 /home/root/backups/backup.sh && rm -rf /tmp/reemote-install-25ac0bba6c77ff58'
    ubuntu: Set backup.sh attributes. [no change: file /home/root/backups/backup.sh already exists]
    ubuntu: Copy excludes file to server. [changed: content /home/root/backups/backup-exclude.txt is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-1d80106fd7173eeb/content
        $ sudo sh -c 'mkdir -p /home/root/backups && cp /tmp/reemote-install-1d80106fd7173eeb/content /home/root/backups/backup-exclude.txt && chown root:root /home/root/backups/backup-exclude.txt && chmod 644 /home/root/backups/backup-exclude.txt && rm -rf /tmp/reemote-install-1d80106fd7173eeb'
    ubuntu: Set backup-exclude.txt attributes. [no change: file /home/root/backups/backup-exclude.txt already exists]
    ubuntu: Configure backup cron job. [changed: crontab entry /home/root/backups/backup.sh absent, will add]
        $ scp <crontab> -> /tmp/reemote-crontab-bc08498b9aafaeb7/crontab
        $ sudo sh -c 'crontab /tmp/reemote-crontab-bc08498b9aafaeb7/crontab && rm -rf /tmp/reemote-crontab-bc08498b9aafaeb7'"""

DRY_PREVIEW_TREE = """(root)
  wave 0
    ubuntu: Ensure backup folder exists. [changed: /home/supervisor/backups missing, will create]
    ubuntu: Copy backup script to server. [changed: content /home/supervisor/backups/backup.sh is absent, will install]
    ubuntu: Set backup.sh attributes. [changed: /home/supervisor/backups/backup.sh missing, will create; parent /home/supervisor/backups missing, will create]
    ubuntu: Copy excludes file to server. [changed: content /home/supervisor/backups/backup-exclude.txt is absent, will install]
    ubuntu: Set backup-exclude.txt attributes. [changed: /home/supervisor/backups/backup-exclude.txt missing, will create; parent /home/supervisor/backups missing, will create]
    ubuntu: Configure backup cron job. [changed: crontab entry /home/supervisor/backups/backup.sh absent, will add]"""


async def test_tree_snapshot_ubuntu():
    """The Ubuntu stream as one tree, first pass and converged: a single wave."""
    inventory = make_inventory(drop=("rocky",))
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert first.tree(show_commands=True) == UBUNTU_FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == UBUNTU_CONVERGED_TREE
    assert not changed_entries(second)


async def test_tree_snapshot_redhat():
    """The Rocky stream: the same tree with its own host name and paths."""
    inventory = make_inventory(drop=("ubuntu",))
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert first.tree(show_commands=True) == ROCKY_FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == ROCKY_CONVERGED_TREE
    assert not changed_entries(second)


async def test_tree_snapshot_host_key():
    """With both host-key halves the wave gains the known-hosts line."""
    inventory = make_inventory(
        drop=("rocky",), remote_host_name=HOST_NAME, remote_host_key=HOST_KEY
    )
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert first.tree(show_commands=True) == KNOWN_HOSTS_FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == KNOWN_HOSTS_CONVERGED_TREE


async def test_tree_snapshot_root_backup_user():
    """``backup_user: root`` moves the cron line only -- same six requests."""
    inventory = make_inventory(drop=("rocky",), user="root")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    assert report.tree(show_commands=True) == ROOT_USER_FIRST_PASS_TREE


async def test_tree_snapshot_dry_preview():
    """No barriers, so the dry pass previews the entire wave without applying."""
    inventory = make_inventory(drop=("rocky",))
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    assert report.tree(show_commands=True) == DRY_PREVIEW_TREE
    # Every request is *planned* and none is applied: the dry pass carries no
    # log entries at all, which is why the tree's lines are the planned reasons.
    assert not changed_entries(report)
    assert request_names(report, "ubuntu") == []
    planned = [record.planned.request.name for record in report.records if record.planned]
    assert planned == [
        DIRECTORY_NAME,
        SCRIPT_NAME,
        SCRIPT_ATTRS_NAME,
        EXCLUDE_NAME,
        EXCLUDE_ATTRS_NAME,
        CRON_TASK_NAME,
    ]
    assert {record.wave for record in report.records} == {0}
    # Nothing was applied anywhere.
    assert hosts["ubuntu"].directory_stats == {}
    assert hosts["ubuntu"].remote_files == {}
    assert hosts["ubuntu"].crontab_text == ""


# --- variables ------------------------------------------------------------------


def test_defaults_are_upstreams_defaults():
    """Every field carries ``defaults/main.yml``'s value (D2/D9 aside)."""
    v = BackupVars()
    assert v.cron_job_state == "present"
    assert (v.hour, v.minute) == ("3", "00")
    assert v.user == "" and v.path == "" and v.directories == ()
    assert v.exclude_items == DEFAULT_EXCLUDES
    assert v.identifier == "id_here"
    assert v.remote_connection == "user@backup.example.com"
    assert v.remote_base_path == "~/backups"
    assert v.remote_connection_ssh_options == ""
    assert v.remote_host_name == "" and v.remote_host_key == ""
    assert v.mysql is False


def test_inventory_binds_bare_field_names_under_the_role_prefix():
    """``backup_hour`` in the inventory is :attr:`BackupVars.hour`."""
    inventory = make_inventory(drop=("rocky",), hour="5", minute="45")
    v = resolve_vars(BackupVars, "backup", inventory)
    hv = v.for_host(SimulatedHost.from_inventory(inventory[0]))
    assert (hv.hour, hv.minute) == ("5", "45")


def test_lists_normalize_to_tuples():
    """YAML lists arrive as lists and freeze as tuples (hashability)."""
    v = BackupVars(
        directories=["/etc/a", "/var/b"], exclude_items=["cache"], mysql=False
    )
    assert v.directories == ("/etc/a", "/var/b")
    assert v.exclude_items == ("cache",)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"cron_job_state": "started"}, "backup_cron_job_state"),
        ({"mysql": True}, "backup_mysql is scoped out"),
    ],
)
def test_invalid_variables_are_rejected(kwargs: dict, match: str):
    """D6's state list and D7's MySQL branch, both at resolution."""
    with pytest.raises(ValidationError, match=match):
        BackupVars(**kwargs)


def test_unknown_inventory_key_is_a_role_vars_error():
    """A misspelt ``backup_hour`` is a typo, not a silent default."""
    inventory = make_inventory(drop=("rocky",), backup_hourr="5")
    with pytest.raises(RoleVarsError, match="backup_hourr"):
        resolve_vars(BackupVars, "backup", inventory)


async def test_mysql_branch_raises_before_any_host_is_contacted():
    """The rejection is at resolution: no request is ever built (D7)."""
    inventory = make_inventory(mysql=True)
    hosts = make_hosts(inventory)
    with pytest.raises(ValidationError, match="backup_mysql is scoped out"):
        await run_role(inventory, hosts)
    assert hosts["ubuntu"].directory_stats == {}
    assert hosts["rocky"].crontab_text == ""


# --- pure helpers -----------------------------------------------------------------


def test_login_user_reads_username_then_the_user_alias():
    assert login_user(SimulatedHost.from_inventory(make_inventory()[0])) == UBUNTU_USER
    aliased = {"host": "x", "family": "Ubuntu", "connection": {"user": "deploy"}}
    assert login_user(SimulatedHost.from_inventory(aliased)) == "deploy"
    bare = {"host": "x", "family": "Ubuntu", "connection": {"address": "192.0.2.20"}}
    assert login_user(SimulatedHost.from_inventory(bare)) == ""


def test_cron_privilege_mapping():
    """D5: the login user is unprivileged, root elevates, anyone else raises."""
    assert cron_privilege("root", UBUNTU_USER) is True
    assert cron_privilege(UBUNTU_USER, UBUNTU_USER) is False
    with pytest.raises(ValueError, match="third user"):
        cron_privilege("backupuser", UBUNTU_USER)


def test_cron_privilege_rejects_a_third_user_before_anything_is_applied():
    """The raise is in ``backup_plan``, i.e. ahead of the first ``yield``."""
    host = SimulatedHost.from_inventory(make_inventory()[0])
    with pytest.raises(ValueError, match="third user"):
        backup_plan(BackupVars(user="someoneelse"), host)


def test_backup_user_without_a_login_name_raises():
    """Neither the variable nor the inventory can answer the user: a clear error."""
    entry = {
        "host": "oddjob",
        "family": "Ubuntu",
        "connection": {"address": "192.0.2.21"},
    }
    with pytest.raises(ValueError, match="cannot derive backup_user"):
        backup_plan(BackupVars(), SimulatedHost.from_inventory(entry))


def test_derived_defaults_interpolate_the_resolved_user():
    """D9: the path and the two directories follow ``backup_user``."""
    host = SimulatedHost.from_inventory(make_inventory()[0])
    plan = backup_plan(BackupVars(), host)
    assert plan.path == UBUNTU_PATH
    assert plan.directories == DEFAULT_DIRS
    assert plan.script_path == SCRIPT_PATH
    assert plan.exclude_path == EXCLUDE_PATH
    assert plan.job == SCRIPT_PATH
    assert plan.cron_present is True
    assert plan.cron_sudo is False

    overridden = backup_plan(BackupVars(user="root", minute="15"), host)
    assert overridden.path == ROOT_PATH
    assert overridden.directories == home_dirs("root")
    assert overridden.cron_sudo is True


def test_explicit_path_does_not_move_the_directories():
    """Upstream's two defaults are independent of each other; so are these."""
    host = SimulatedHost.from_inventory(make_inventory()[0])
    plan = backup_plan(BackupVars(path="/srv/backup"), host)
    assert plan.path == "/srv/backup"
    assert plan.directories == DEFAULT_DIRS
    assert plan.script_path == "/srv/backup/backup.sh"


def test_renders_match_the_ansible_jinja_output():
    """D3: the f-string render is byte-identical to the template's render."""
    host = SimulatedHost.from_inventory(make_inventory()[0])
    plan = backup_plan(BackupVars(), host)
    assert render_backup_script(plan) == script_text()
    assert render_exclude_file(plan) == excludes_text()


def test_ssh_options_keep_the_templates_spacing():
    """``-e 'ssh {{ opts }}'`` leaves a trailing space when the options are empty."""
    host = SimulatedHost.from_inventory(make_inventory()[0])
    plan = backup_plan(BackupVars(remote_connection_ssh_options="-p 2222"), host)
    assert "-e 'ssh -p 2222'" in render_backup_script(plan)
    assert "-e 'ssh '" in render_backup_script(backup_plan(BackupVars(), host))


def test_known_hosts_transform_is_a_fixpoint():
    """D8's three cases -- create, append, replace -- all converge in one edit."""
    transform = known_hosts_transform(HOST_NAME, HOST_KEY)
    created = transform(None)
    assert created == f"{HOST_NAME} {HOST_KEY}\n"
    assert transform(created) == created

    appended = transform("other.host ssh-rsa AAAA\n")
    assert appended == f"other.host ssh-rsa AAAA\n{HOST_NAME} {HOST_KEY}\n"
    assert transform(appended) == appended

    replaced = transform(f"{HOST_NAME} ssh-rsa AAAAOLD\nkept x y\n")
    assert replaced == f"{HOST_NAME} {HOST_KEY}\nkept x y\n"
    assert transform(replaced) == replaced


def test_known_hosts_transform_normalizes_a_file_without_a_trailing_newline():
    """The rebuild always ends in exactly one newline, then holds still."""
    transform = known_hosts_transform(HOST_NAME, HOST_KEY)
    once = transform("other.host ssh-rsa AAAA")
    assert once.endswith(f"{HOST_NAME} {HOST_KEY}\n")
    assert not once.endswith("\n\n")
    assert transform(once) == once


def test_mode_and_name_constants_match_the_upstream_tasks():
    """The task names and the three modes are the YAML's, verbatim."""
    assert DIRECTORY_NAME == "Ensure backup folder exists."
    assert SCRIPT_NAME == "Copy backup script to server."
    assert EXCLUDE_NAME == "Copy excludes file to server."
    assert KNOWN_HOSTS_NAME == "Add backup remote host key to server."
    assert CRON_NAME == "Backup cron job"
    assert (DIRECTORY_MODE, SCRIPT_MODE, EXCLUDE_MODE, KNOWN_HOSTS_MODE) == (
        "0775",
        "0744",
        "0644",
        "0644",
    )
    assert (SCRIPT_FILE, EXCLUDE_FILE) == ("backup.sh", "backup-exclude.txt")


def test_plan_dataclass_is_hashable_frozen_shape():
    """The plan is closed over by the sub-deploys; it must stay frozen."""
    host = SimulatedHost.from_inventory(make_inventory()[0])
    plan = backup_plan(BackupVars(), host)
    with pytest.raises(FrozenInstanceError):
        plan.path = "/nope"  # type: ignore[misc]
    assert BackupPlan.__dataclass_params__.frozen is True
