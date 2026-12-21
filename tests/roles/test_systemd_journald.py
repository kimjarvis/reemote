# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``systemd_journald`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
systemd_journald``) and replayed against ``SimulatedHost`` through the real
wave driver: ``run_waves(inventory, systemd_journald(v), host_factory=...)``.
The factory is plain (non-``async``) -- every input is a resolved variable or
a frozen constant -- so it is called, not awaited.

Two assertions carry the migration's claims.

* **the stream is three waves on a fresh host, two once converged** -- the
  package/service/directory requests closed by the ``act(Shell,
  "systemd-tmpfiles --create …")`` barrier, then the drop-in request closed by
  ``checkpoint("configure done")``, then the handler. A converged pass
  notifies nobody, the handler wave has no records, and it is not appended.
* **the notification is exactly the drop-in write** (D4/D5) -- the checkpoint's
  report is filtered to :data:`CONFIGURE_NAME`, so the package install, the
  unit enabler and both directory tasks (which change on the first pass) do
  *not* queue the restart, and the restart covers both services at the end of
  the run instead of the config op's own journald-only restart.

**No between-pass bridge is needed**: the simulation's own mutators maintain
every seam the second pass reads. ``put_file``/``install_file`` record the
drop-in text and its ``0644`` stat row (and the journald arm re-answers the
``_JournaldDropin`` read straight from ``remote_files``), ``make_directory``
plus ``chmod_path``/``chown_path`` maintain the directory rows, and the
``systemctl`` arms leave the two already-active units active.

Seeding choices, none of them a bridge:

* ``apt_packages``/``packages`` both carry ``systemd`` at its install level,
  because every Ubuntu and RHEL host ships it -- the package request is then
  the fact-gated no-op the role's docstring claims, on both passes.
* ``services``/``enabled_services`` already hold both units: each is *static*
  (which counts as enabled) and ``systemd-journal-flush.service`` is a
  ``Type=oneshot`` with ``RemainAfterExit=yes`` (which stays ``active``), so
  the two state requests converge on a normal host from the very first pass.
* Both tmpfiles shells (volatile *and* persistent prefix) are seeded because
  the barrier is a real read on every pass and the exact rendered string --
  ``"sudo systemd-tmpfiles …"`` -- is the only key the seam answers.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.roles import JournaldVars, systemd_journald
from reemote.roles.systemd_journald import (
    CONFIGURE_NAME,
    DROPIN_DIR,
    DROPIN_NAME,
    PACKAGES,
    SERVICES,
    dropin_settings,
    journal_dir,
    tmpfiles_command,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import ActionRequest, CheckpointRequest
from tests.simulated_host import SimulatedHost

#: The request names of wave 0, in body order.
PACKAGE_NAME = "Ensure required packages are installed"
SERVICE_NAMES = tuple(f"Ensure {service} is running and enabled" for service in SERVICES)
VOLATILE_DIR_NAMES = (
    "Create journald configuration drop-in directory",
    "Ensure volatile log store exists",
)
PERSISTENT_DIR_NAMES = (
    "Create journald configuration drop-in directory",
    "Ensure persistent log store exists",
)
#: ``restart_handler``'s default label template, both units.
HANDLER_NAMES = tuple(f"Restart {service} (handler)" for service in SERVICES)

DROPIN_PATH = f"{DROPIN_DIR}/{DROPIN_NAME}"
VOLATILE_TMPFILES = (
    "sudo systemd-tmpfiles --create --prefix=/run/log/journal "
    "/usr/lib/tmpfiles.d/systemd.conf"
)
PERSISTENT_TMPFILES = VOLATILE_TMPFILES.replace("/run/log", "/var/log")


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A three-host inventory: Ubuntu and RedHat targets, one Alpine host to skip.

    The role variables ride on the entry's ``roles`` mapping under
    ``"journald"``, written with the model's bare field names, which is what
    ``resolve_vars(JournaldVars, "journald", inventory)`` binds. The *same*
    mapping object is given to all three hosts, so a silent off-target host
    proves the family guard rather than an absent configuration.
    """
    mapping = dict(overrides)
    return [
        {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {
                "address": "192.0.2.10",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "roles": {"journald": mapping},
        },
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {"address": "192.0.2.11", "username": "admin"},
            "roles": {"journald": mapping},
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.12", "username": "root"},
            "roles": {"journald": mapping},
        },
    ]


def seed(host: SimulatedHost) -> None:
    """Pre-state: a stock systemd machine whose journal is not yet configured.

    See the module docstring for why nothing here is a between-pass bridge.
    Neither managed directory nor the drop-in exists yet; the units and the
    package are already where the role would find them on a normal host.
    """
    host.apt_packages = {"systemd": ["255-1ubuntu1"]}
    host.packages = {"systemd": ["255-1.el9"]}
    host.remote_files = {}
    host.existing_files = set()
    host.file_stats = {}
    host.directory_stats = {}
    host.services = {
        "systemd-journald.service": "active",
        "systemd-journal-flush.service": "active",
    }
    host.enabled_services = {"systemd-journald.service", "systemd-journal-flush.service"}
    host.shell_results[VOLATILE_TMPFILES] = {
        "exit_status": 0,
        "stdout": "",
        "stderr": "",
    }
    host.shell_results[PERSISTENT_TMPFILES] = {
        "exit_status": 0,
        "stdout": "",
        "stderr": "",
    }


def make_hosts(
    inventory: list[dict[str, Any]],
    *,
    tmpfiles_exit: int = 0,
    tmpfiles_stderr: str = "",
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets.

    Only the Ubuntu and RedHat entries are seeded, so an accidental request on
    the Alpine host is caught by the untouched-store assertions. The two
    arguments steer the tmpfiles barrier -- its exit is the body's fail gate.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") in ("Ubuntu", "RedHat"):
            seed(host)
            for key in (VOLATILE_TMPFILES, PERSISTENT_TMPFILES):
                host.shell_results[key] = {
                    "exit_status": tmpfiles_exit,
                    "stdout": "",
                    "stderr": tmpfiles_stderr if tmpfiles_exit else "",
                }
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts.

    The same ``Host`` objects come back for every entry, so state survives from
    one pass to the next -- which is the whole point of the second run.
    """
    v = resolve_vars(JournaldVars, "journald", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, systemd_journald(v), host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_named(report: Any, name: str, host: str = "ubuntu") -> Any:
    """The one log entry with *name* on *host*."""
    return next(
        entry
        for entry in report.merged().log
        if entry.name == name and entry.host == host
    )


def names(report: Any, host: str = "ubuntu") -> list[str]:
    """*host*'s log entry names of one pass, in order."""
    return [entry.name for entry in report.merged().log if entry.host == host]


def host_records(report: Any, host: str) -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


def barriers(report: Any, host: str = "ubuntu") -> list[Any]:
    """The barrier objects *host* parked on, in wave order."""
    return [record.barrier for record in host_records(report, host) if record.barrier]


def waves(report: Any, host: str = "ubuntu") -> list[int]:
    """The distinct wave numbers *host* emitted records in."""
    return sorted({record.wave for record in host_records(report, host)})


def request_kwargs(report: Any, name: str, host: str = "ubuntu") -> dict:
    """The forwarded keyword arguments of the one planned request called *name*."""
    record = next(
        record
        for record in report.records
        if record.host == host
        and record.planned is not None
        and record.planned.request.name == name
    )
    return record.planned.request.kwargs


def planned_wave(report: Any, name: str, host: str = "ubuntu") -> int:
    """The wave number that carried the one planned request called *name*."""
    return next(
        record.wave
        for record in report.records
        if record.host == host
        and record.planned is not None
        and record.planned.request.name == name
    )


def text(host: SimulatedHost, path: str) -> str:
    """What the role wrote into the remote file at *path*."""
    return host.remote_files[path].decode("utf-8")


# --- the stream shape ---------------------------------------------------------


async def test_stream_is_three_waves_fresh_two_converged():
    """Install/configure, tmpfiles barrier, drop-in, checkpoint, handler.

    Wave 0 is the package, the two units and the two directories, closed by
    the ``act(Shell)`` tmpfiles barrier; wave 1 is the drop-in, closed by
    ``checkpoint("configure done")`` -- the role's ``notify:`` line; wave 2 is
    the handler, which a fresh host enters because the drop-in changed.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert [type(b).__name__ for b in barriers(report)] == [
        "ActionRequest",
        "CheckpointRequest",
    ]
    assert isinstance(barriers(report)[0], ActionRequest)
    assert barriers(report)[0].name == "Apply tmpfiles.d snippet on the log store"
    assert isinstance(barriers(report)[1], CheckpointRequest)
    assert barriers(report)[1].name == "configure done"
    assert waves(report) == [0, 1, 2]
    assert names(report) == [
        PACKAGE_NAME,
        *SERVICE_NAMES,
        *VOLATILE_DIR_NAMES,
        CONFIGURE_NAME,
        *HANDLER_NAMES,
    ]


async def test_both_families_run_the_identical_stream():
    """The RedHat host differs only in which package manager the wave names."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert names(report, "web1") == names(report, "ubuntu")
    assert request_kwargs(report, PACKAGE_NAME, "web1")["packages"] == PACKAGES
    assert request_kwargs(report, PACKAGE_NAME)["packages"] == PACKAGES


# --- the first pass really deploys the role -----------------------------------


async def test_first_pass_writes_directories_and_dropin():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # Both directories are created with the role's exact metadata: the drop-in
    # directory plain 0755 root:root, the volatile store setgid 2755 with the
    # journal group.
    assert host.directory_stats[DROPIN_DIR] == {
        "mode": 755,
        "user": "root",
        "group": "root",
    }
    assert host.directory_stats["/run/log/journal"] == {
        "mode": 2755,
        "user": "root",
        "group": "systemd-journal",
    }

    # The drop-in is the default vars' ``[Journal]`` section, sorted (D4),
    # installed 0644 root:root.
    assert text(host, DROPIN_PATH) == (
        "[Journal]\n"
        "Compress=yes\n"
        "ForwardToSyslog=no\n"
        "RateLimitBurst=10000\n"
        "RateLimitIntervalSec=30s\n"
        "Storage=volatile\n"
    )
    assert host.file_stats[DROPIN_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 420,  # the install seam's int(0o644)
        "size": len(host.remote_files[DROPIN_PATH]),
    }

    # The units were already running/enabled (static + oneshot remain), the
    # package was already installed: only the directories, the drop-in and the
    # stateless restarts report a change.
    changed = {entry.name for entry in changed_entries(report) if entry.host == "ubuntu"}
    assert changed == {*VOLATILE_DIR_NAMES, CONFIGURE_NAME, *HANDLER_NAMES}
    assert host.services["systemd-journald.service"] == "active"
    assert host.enabled_services == {
        "systemd-journald.service",
        "systemd-journal-flush.service",
    }
    assert host.ran_shells == [VOLATILE_TMPFILES]


async def test_handler_restarts_both_services_only_where_notified():
    """The sole notifying request is the drop-in write; the handler takes both units.

    ``restarted=False`` on the config request (D5) means journald is *not*
    restarted inside wave 1 -- the restart is wave 2's two
    ``systemd.service(restarted=True)`` requests, the Ansible play-end flush.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, CONFIGURE_NAME)["restarted"] is False
    assert planned_wave(report, CONFIGURE_NAME) == 1
    for name in HANDLER_NAMES:
        assert planned_wave(report, name) == 2
        assert request_kwargs(report, name)["restarted"] is True
        assert entry_named(report, name).changed
    assert [name for name in names(report, "web1") if name in HANDLER_NAMES] == list(
        HANDLER_NAMES
    )


# --- convergence --------------------------------------------------------------


async def test_second_pass_changes_nothing():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    # The handler wave is the one that disappears: nothing notified, no records.
    assert waves(second) == [0, 1]
    assert [name for name in names(second) if name in HANDLER_NAMES] == []
    assert "configure done → 0 hosts notified" in second.tree(show_commands=True)
    # The tmpfiles barrier is a real read, not a cached plan value: it runs
    # again, and again changes nothing in the report (it is not a request).
    assert hosts["ubuntu"].ran_shells == [VOLATILE_TMPFILES, VOLATILE_TMPFILES]


async def test_a_hand_edited_dropin_notifies_again():
    """Only the drop-in write re-queues the restart; the wave-0 tasks stay converged."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    hosts["ubuntu"].remote_files[DROPIN_PATH] = b"[Journal]\nStorage=volatile\n"

    third = await run_role(inventory, hosts)
    changed = {entry.name for entry in changed_entries(third)}
    assert CONFIGURE_NAME in changed
    assert HANDLER_NAMES[0] in changed
    # web1 was untouched: no drop-in change, no handler on that host.
    assert [name for name in names(third, "web1") if name in HANDLER_NAMES] == []
    assert {name for name in changed if name.startswith("Restart")} == set(HANDLER_NAMES)
    assert text(hosts["ubuntu"], DROPIN_PATH).startswith("[Journal]\nCompress=yes\n")


# --- the branches and the guards -----------------------------------------------


async def test_persistent_branch_switches_paths_names_and_setting_lines():
    """``persistent=true``: the other directory, the other request name, System* keys."""
    inventory = make_inventory(
        persistent=True,
        max_disk_size=1024,
        max_files=100,
        max_file_size=128,
        per_user=True,
        sync_interval=5,
        keep_free=512,
        max_retention=1440,
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert VOLATILE_DIR_NAMES[1] not in names(report)
    assert PERSISTENT_DIR_NAMES[1] in names(report)
    assert host.ran_shells == [PERSISTENT_TMPFILES]
    assert host.directory_stats["/var/log/journal"] == {
        "mode": 2755,
        "user": "root",
        "group": "systemd-journal",
    }
    assert "/run/log/journal" not in host.directory_stats
    assert text(host, DROPIN_PATH) == (
        "[Journal]\n"
        "Compress=yes\n"
        "ForwardToSyslog=no\n"
        "MaxRetentionSec=1440m\n"
        "RateLimitBurst=10000\n"
        "RateLimitIntervalSec=30s\n"
        "SplitMode=uid\n"
        "Storage=persistent\n"
        "SyncIntervalSec=5m\n"
        "SystemKeepFree=512M\n"
        "SystemMaxFileSize=128M\n"
        "SystemMaxFiles=100\n"
        "SystemMaxUse=1024M\n"
    )

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_family_guard_hosts_are_completely_silent():
    """The Alpine host emits no requests, no barriers, no log lines (D1)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["db1"]

    assert host_records(report, "db1") == []
    assert host.ran_shells == []
    assert host.apt_packages == {}
    assert host.packages == {}
    assert host.remote_files == {}
    assert host.directory_stats == {}
    assert host.services == {}


async def test_tmpfiles_failure_fails_the_body_after_the_directory_wave():
    """A barrier never raises on a non-zero exit -- the Result is data -- so the
    body's own gate does, exactly where Ansible's ``command:`` task failed the
    play: after the directories applied, before the drop-in was built."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, tmpfiles_exit=1, tmpfiles_stderr="No such file")

    with pytest.raises(ValueError, match="systemd-tmpfiles failed"):
        await run_role(inventory, hosts)

    host = hosts["ubuntu"]
    assert host.directory_stats[DROPIN_DIR] == {
        "mode": 755,
        "user": "root",
        "group": "root",
    }
    assert DROPIN_PATH not in host.remote_files
    assert host.ran_shells == [VOLATILE_TMPFILES]


async def test_dry_preview_stops_at_the_tmpfiles_barrier():
    """``dry`` is a one-wave preview: it plans, parks, and never runs a barrier."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]

    report = await run_role(inventory, hosts, dry=True)

    assert report.merged().log == []
    assert host.ran_shells == []
    assert host.directory_stats == {}
    assert DROPIN_PATH not in host.remote_files
    assert planned_wave(report, PACKAGE_NAME) == 0
    assert planned_wave(report, VOLATILE_DIR_NAMES[1]) == 0
    assert not [
        record
        for record in report.records
        if record.planned is not None
        and record.planned.request.name == CONFIGURE_NAME
    ]


# --- the variables -------------------------------------------------------------


def test_negative_sizes_reject_like_the_role_asserts():
    """The eight ``assert_role_vars.yml`` gates are ``Field(ge=0)`` constraints."""
    for field, value in (
        ("max_disk_size", -1),
        ("max_files", -1),
        ("sync_interval", -1),
        ("rate_limit_burst", -1),
        ("keep_free", -5),
        ("max_retention", -1),
    ):
        with pytest.raises(ValidationError, match=field):
            JournaldVars(**{field: value})


def test_misspelled_inventory_key_fails_loudly():
    inventory = make_inventory(persisten=True)
    with pytest.raises(RoleVarsError, match="persisten"):
        resolve_vars(JournaldVars, "journald", inventory)


async def test_transactional_update_var_binds_and_stays_inert():
    """D2: the reboot gate's variable still binds, and changes nothing."""
    inventory = make_inventory(transactional_update_reboot_ok=True)
    hosts = make_hosts(inventory)
    v = resolve_vars(JournaldVars, "journald", inventory)
    assert v.for_host(hosts["ubuntu"]).transactional_update_reboot_ok is True

    report = await run_role(inventory, hosts)
    assert waves(report) == [0, 1, 2]
    assert names(report) == [
        PACKAGE_NAME,
        *SERVICE_NAMES,
        *VOLATILE_DIR_NAMES,
        CONFIGURE_NAME,
        *HANDLER_NAMES,
    ]


# --- the pure half, unit-tested directly ---------------------------------------


def test_journal_dir_and_tmpfiles_command_follow_the_branch():
    volatile = JournaldVars()
    assert journal_dir(volatile) == "/run/log/journal"
    assert tmpfiles_command(volatile) == (
        "systemd-tmpfiles --create --prefix=/run/log/journal "
        "/usr/lib/tmpfiles.d/systemd.conf"
    )
    persistent = JournaldVars(persistent=True)
    assert journal_dir(persistent) == "/var/log/journal"
    assert "--prefix=/var/log/journal" in tmpfiles_command(persistent)


def test_dropin_settings_volatile_default_lines():
    """The template's always-rendered four plus ``Storage``, zero-gates silent."""
    assert dropin_settings(JournaldVars()) == (
        ("Storage", "volatile"),
        ("Compress", "yes"),
        ("ForwardToSyslog", "no"),
        ("RateLimitIntervalSec", "30s"),
        ("RateLimitBurst", "10000"),
    )


def test_dropin_settings_volatile_uses_runtime_names_without_split_or_sync():
    hv = JournaldVars(
        max_disk_size=64,
        max_files=8,
        max_file_size=16,
        per_user=True,
        sync_interval=5,
        keep_free=32,
        compression=False,
        forward_to_syslog=True,
        rate_limit_interval_sec=60,
        rate_limit_burst=1000,
        max_retention=90,
    )
    settings = dict(dropin_settings(hv))
    assert settings["Storage"] == "volatile"
    assert settings["RuntimeMaxUse"] == "64M"
    assert settings["RuntimeMaxFiles"] == "8"
    assert settings["RuntimeMaxFileSize"] == "16M"
    assert settings["RuntimeKeepFree"] == "32M"
    assert settings["Compress"] == "no"
    assert settings["ForwardToSyslog"] == "yes"
    assert settings["RateLimitIntervalSec"] == "60s"
    assert settings["RateLimitBurst"] == "1000"
    assert settings["MaxRetentionSec"] == "90m"
    # D6's kept gate: SplitMode and SyncIntervalSec are persistent-branch lines
    # only -- a volatile run silently ignores both variables.
    assert "SplitMode" not in settings
    assert "SyncIntervalSec" not in settings
    assert "SystemMaxUse" not in settings


def test_dropin_settings_persistent_orders_like_the_template():
    hv = JournaldVars(
        persistent=True,
        max_disk_size=1024,
        max_files=100,
        max_file_size=128,
        sync_interval=5,
        keep_free=512,
    )
    assert dropin_settings(hv) == (
        ("Storage", "persistent"),
        ("SystemMaxUse", "1024M"),
        ("SystemMaxFiles", "100"),
        ("SystemMaxFileSize", "128M"),
        ("SplitMode", "none"),
        ("SyncIntervalSec", "5m"),
        ("SystemKeepFree", "512M"),
        ("Compress", "yes"),
        ("ForwardToSyslog", "no"),
        ("RateLimitIntervalSec", "30s"),
        ("RateLimitBurst", "10000"),
    )
