# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``nut_client`` role (design doc §17.7).

The role is library code, so it is imported (``from reemote.roles import
nut_client``) and replayed against ``SimulatedHost`` through the real wave
driver: ``run_waves(inventory, nut_client(v), host_factory=...)``. There is no
harness of its own -- the ``checkpoint("configure done")`` barrier inside the
body *is* the play's end-of-play handler flush, and the driver runs it.

Both target families run: the Ubuntu path (``apt-get install nut-client``,
``/etc/nut``, the ``nut-client`` unit) and the RedHat path (``dnf install -y
nut-client``, ``/etc/ups``, ``nut-monitor``). An Alpine host proves the family
guard -- upstream has no Alpine support at all, in the role or in its CI.

Three assertions carry the migration's claims:

* **convergence** -- run the role, then run it again against the same persistent
  hosts, and the second pass reports no change anywhere. The rerun re-derives the
  notification set through the checkpoint rather than reusing a frozen plan.
* **the notification channel** -- only the ``upsmon.conf`` pair notifies. Upstream
  gives ``notify: restart nut-client`` to the ``Change UPSMON configuration.``
  task and to nothing else, so a pass whose only change is the ``nut.conf`` edit
  -- or that file's mode -- restarts nothing, and an install-only pass restarts
  nothing either.
* **the shape** -- **two waves fresh, one converged**, identical on both families,
  and exactly one barrier in the whole role: no ``fact`` and no ``act`` in the
  stream, because the play reads nothing between its four tasks. Every host's
  ``ran_shells`` stays empty on every pass, which is that claim made against the
  transport rather than against the report.

Seeding choices, none of them a bridge:

* the simulated package managers install *names*, not payloads, so each family's
  packaged ``upsmon.conf``/``nut.conf`` are seeded directly as the content their
  packaging leaves behind (the standing convention, as in
  ``tests/roles/test_postfix.py``); the transforms then maintain them. Neither
  packaged file has an active directive -- the ``MONITOR`` examples are commented
  out, so ``^MONITOR.*`` misses them and the line is appended -- while
  ``nut.conf`` ships an active ``MODE=none``, which ``^MODE.+`` does match and the
  role rewrites.
* the files are seeded at the modes the packaging really uses (``upsmon.conf``
  group-readable at ``640`` because ``upsmon`` runs unprivileged, ``nut.conf`` at
  ``644``), which is why the two mode companions behave differently on a fresh
  host: one is a no-op, the other converges ``644`` to the asserted ``0640`` in
  silence (D4).
* no between-pass bridge is needed. Every store the role touches (package rows,
  file content and stats, systemd unit state) is maintained by the simulation's
  own mutators, which is why the second pass converges.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.modules import apt, dnf, files, systemd
from reemote.roles import NutClientVars, nut_client
from reemote.roles.nut_client import (
    CONFIG_MODE,
    FAMILIES,
    INSTALL_NAME,
    MODE_LINE,
    MODE_REGEXP,
    MONITOR_REGEXP,
    NUT_BASENAME,
    NUT_MODE_NAME,
    NUT_NAME,
    PACKAGE,
    POWER_BUDGET,
    SERVICE_NAME,
    UPSMON_BASENAME,
    UPSMON_MODE_NAME,
    UPSMON_NAME,
    configure_plan,
    edit_paths,
    lineinfile_transform,
    monitor_line,
    notifying_names,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import ActionRequest, CheckpointRequest, FactRequest
from tests.simulated_host import SimulatedHost

#: The handler request name ``restart_handler`` generates for each family's unit.
UBUNTU_HANDLER = "Restart nut-client (handler)"
REDHAT_HANDLER = "Restart nut-monitor (handler)"

#: The Debian/Ubuntu ``nut-client`` package's ``/etc/nut/upsmon.conf``, abridged
#: to the lines that matter. Every ``MONITOR`` example is commented, so the
#: anchored ``^MONITOR.*`` cannot match one and the role's line is appended.
UBUNTU_UPSMON = (
    b"# Example configuration for a UPS monitored over the network\n"
    b"# MONITOR myups@localhost 1 monuser pass primary\n"
    b"MINSUPPLIES 1\n"
    b'SHUTDOWNCMD "/sbin/shutdown -h +0"\n'
    b"POWERDOWNFLAG /etc/killpower\n"
)

#: What that file converges on: the appended line, the earlier one kept (the
#: module replaces the LAST match, and this one is already last).
UBUNTU_UPSMON_CONVERGED = UBUNTU_UPSMON + (
    b"MONITOR nut-server@127.0.0.1 1 observer password_here secondary\n"
)

#: ``/etc/nut/nut.conf``: an active ``MODE=none``, which ``^MODE.+`` does match.
UBUNTU_NUT = b"# MODE must be one of: none, standalone, netserver, netclient\nMODE=none\n"

#: The one directive, rewritten in place; the comment above it survives.
UBUNTU_NUT_CONVERGED = (
    b"# MODE must be one of: none, standalone, netserver, netclient\n"
    b"MODE=netclient\n"
)

#: The Fedora/RHEL ``nut-client`` package's ``/etc/ups/upsmon.conf``, abridged the
#: same way -- commented examples, so the same append happens in a new directory.
REDHAT_UPSMON = (
    b"# MONITOR ups1 localhost 1 upsmonpass pass primary\n"
    b"MINSUPPLIES 1\n"
    b'SHUTDOWNCMD "/sbin/shutdown -h +0"\n'
)

REDHAT_UPSMON_CONVERGED = REDHAT_UPSMON + (
    b"MONITOR nut-server@127.0.0.1 1 observer password_here secondary\n"
)

REDHAT_NUT = b"# Optional: none, standalone, netserver, netclient\nMODE=none\n"

REDHAT_NUT_CONVERGED = (
    b"# Optional: none, standalone, netserver, netclient\nMODE=netclient\n"
)

#: What the two transforms write when the file is not there at all (D5).
CREATED_UPSMON = b"MONITOR nut-server@127.0.0.1 1 observer password_here secondary\n"
CREATED_NUT = b"MODE=netclient\n"


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A three-host inventory: one Ubuntu, one RedHat, one Alpine to be skipped.

    The role variables ride on each entry's ``roles`` mapping under
    ``"nut_client"``, written with the model's bare field names, which is what
    ``resolve_vars(NutClientVars, "nut_client", inventory)`` binds, so a test
    changes a variable exactly the way an operator does. The base entries exercise
    the defaults path; upstream has no Alpine support, so Alpine is the off-target
    family (D1).
    """
    roles = dict(overrides)
    return [
        {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {
                "address": "192.0.2.10",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "roles": {"nut_client": dict(roles)},
        },
        {
            "host": "rocky",
            "family": "RedHat",
            "connection": {
                "address": "192.0.2.11",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "roles": {"nut_client": dict(roles)},
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {
                "address": "192.0.2.12",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
        },
    ]


def seed(
    host: SimulatedHost,
    *,
    upsmon: bytes,
    nut: bytes,
    upsmon_mode: int = 640,
    nut_mode: int = 644,
    installed: bool = False,
) -> None:
    """Pre-state: a stock machine whose nut-client may or may not be installed.

    The two config files are seeded as the package leaves them (the simulation
    installs names, not payloads), each at the mode its packaging really uses --
    which is why one mode companion is a no-op and the other changes (D4).
    """
    upsmon_path, nut_path = f"/etc/nut/{UPSMON_BASENAME}", f"/etc/nut/{NUT_BASENAME}"
    if host.family == "RedHat":
        upsmon_path, nut_path = f"/etc/ups/{UPSMON_BASENAME}", f"/etc/ups/{NUT_BASENAME}"
    host.remote_files = {upsmon_path: upsmon, nut_path: nut}
    host.existing_files = {upsmon_path, nut_path}
    host.file_stats = {
        upsmon_path: {
            "user": "root",
            "group": "nut",
            "mode": upsmon_mode,
            "size": len(upsmon),
        },
        nut_path: {
            "user": "root",
            "group": "root",
            "mode": nut_mode,
            "size": len(nut),
        },
    }
    host.apt_packages = {PACKAGE: []} if installed else {}
    host.packages = {PACKAGE: []} if installed else {}
    host.rpm_provides = []
    host.services = {}
    host.enabled_services = set()
    host.shell_results = {}
    host.ran_shells = []


def make_hosts(
    inventory: list[dict[str, Any]],
    *,
    installed: bool = False,
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded per family.

    The Ubuntu entry takes the Debian seed, the RedHat entry the EL one, so an
    off-target Alpine host keeps its stock empty stores and an accidental request
    on it is caught by the untouched-store assertions.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry["family"] == "Ubuntu":
            seed(
                host,
                upsmon=UBUNTU_UPSMON,
                nut=UBUNTU_NUT,
                installed=installed,
            )
        elif entry["family"] == "RedHat":
            seed(
                host,
                upsmon=REDHAT_UPSMON,
                nut=REDHAT_NUT,
                installed=installed,
            )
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
    v = resolve_vars(NutClientVars, "nut_client", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, nut_client(v), host_factory=factory, dry=dry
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


def has_entry(report: Any, name: str, host: str = "ubuntu") -> bool:
    """Whether any log entry with *name* exists on *host*."""
    return any(
        entry.name == name and entry.host == host for entry in report.merged().log
    )


def host_records(report: Any, host: str) -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


def request_names(report: Any, host: str) -> list[str]:
    """The planned request names for *host*, in wave order."""
    return [
        record.planned.request.name
        for record in host_records(report, host)
        if record.planned is not None
    ]


def request(report: Any, name: str, host: str = "ubuntu") -> Any:
    """The one planned request called *name* on *host*."""
    return next(
        record.planned.request
        for record in host_records(report, host)
        if record.planned is not None and record.planned.request.name == name
    )


def barrier_kinds(report: Any, host: str = "ubuntu") -> list[str]:
    """The ordered barrier shape of one host's pass."""
    kinds = []
    for record in host_records(report, host):
        barrier = record.barrier
        if barrier is None:
            continue
        if isinstance(barrier, CheckpointRequest):
            kinds.append(f"checkpoint:{barrier.name}")
        elif isinstance(barrier, ActionRequest):
            kinds.append(f"act:{barrier.name}")
        elif isinstance(barrier, FactRequest):
            kinds.append(f"fact:{barrier.func.__name__}")
        else:
            kinds.append(f"other:{type(barrier).__name__}")
    return kinds


def waves(report: Any, host: str = "ubuntu") -> list[int]:
    """The distinct wave numbers *host* emitted records in."""
    return sorted({record.wave for record in host_records(report, host)})


def config_dir(host: SimulatedHost) -> str:
    """The family's NUT directory, straight from the role's own table."""
    return FAMILIES[host.family].config_path


def upsmon_of(host: SimulatedHost) -> bytes:
    """What the role left in the family's ``upsmon.conf``."""
    return host.remote_files[f"{config_dir(host)}/{UPSMON_BASENAME}"]


def nut_of(host: SimulatedHost) -> bytes:
    """What the role left in the family's ``nut.conf``."""
    return host.remote_files[f"{config_dir(host)}/{NUT_BASENAME}"]


# --- the pure lineinfile mapping (D4) -----------------------------------------


def test_transform_replaces_the_last_match_only():
    """Ansible keeps the LAST regexp match, so earlier ones survive.

    ``lineinfile``'s ``present`` branch scans every line and overwrites its index
    for each match, so exactly one line is rewritten -- the last one -- and a file
    that matches nothing gets the line appended, which is the packaged-file case.
    """
    transform = lineinfile_transform(MONITOR_REGEXP, "MONITOR a@b 1 u p secondary")
    text = "MONITOR old@host 1 u p primary\nMONITOR a@b 1 u p secondary\n"
    assert transform(text) == text
    assert transform("MONITOR x@h 1 u p primary\nMINSUPPLIES 1\n") == (
        "MONITOR a@b 1 u p secondary\nMINSUPPLIES 1\n"
    )
    assert transform("MINSUPPLIES 1\n") == (
        "MINSUPPLIES 1\nMONITOR a@b 1 u p secondary\n"
    )


def test_transform_leaves_a_commented_directive_alone():
    """Both ``regexp``s are anchored, so ``# MONITOR``/``# MODE`` cannot match."""
    monitor = lineinfile_transform(MONITOR_REGEXP, "MONITOR a@b 1 u p secondary")
    mode = lineinfile_transform(MODE_REGEXP, MODE_LINE)

    assert monitor("# MONITOR ups@localhost 1 u p primary\n") == (
        "# MONITOR ups@localhost 1 u p primary\nMONITOR a@b 1 u p secondary\n"
    )
    assert mode("# MODE=none\n") == "# MODE=none\nMODE=netclient\n"


def test_the_two_upstream_regexps_differ_in_their_tail():
    """``'^MODE.+'`` versus ``"^MONITOR.*"`` -- the upstream asymmetry, kept.

    ``.+`` needs one character after the literal, and ``MODE=``'s equals sign
    supplies it, so an empty value is still a match and is rewritten; ``.*`` needs
    nothing at all, so even a bare ``MONITOR`` token matches. Neither matches a
    commented line, and ``.+`` cannot match a bare ``MODE``.
    """
    mode = lineinfile_transform(MODE_REGEXP, MODE_LINE)
    monitor = lineinfile_transform(MONITOR_REGEXP, "MONITOR a@b 1 u p secondary")

    assert mode("MODE=\n") == "MODE=netclient\n"
    assert mode("MODE\n") == "MODE\nMODE=netclient\n"
    assert monitor("MONITOR\n") == "MONITOR a@b 1 u p secondary\n"


def test_transform_of_an_absent_file_produces_the_line():
    """``transform(None)`` -- the file is not there (D5 relies on the install)."""
    assert lineinfile_transform(MONITOR_REGEXP, "MONITOR a@b 1 u p secondary")(None) == (
        "MONITOR a@b 1 u p secondary\n"
    )
    assert lineinfile_transform(MODE_REGEXP, MODE_LINE)(None) == "MODE=netclient\n"


def test_transform_is_a_fixpoint():
    """The contract ``files.transform`` requires: applying it twice changes nothing."""
    for plan_family in ("Ubuntu", "RedHat"):
        plan = configure_plan(NutClientVars(), plan_family)
        for edit in plan.edits:
            for text in (
                "",
                "# MONITOR ups@localhost 1 u p primary\n",
                "MODE=none\nMODE=standalone\n",
                "MONITOR a@b 1 u p secondary",
            ):
                once = edit.transform(text)
                assert edit.transform(once) == once, (plan_family, edit.name, text)


def test_transform_writes_nothing_when_already_set():
    """The exact-line case: text returned verbatim, no trailing-newline churn.

    This is the module's own idempotence, and it is what keeps a converged host's
    second pass silent.
    """
    monitor = lineinfile_transform(MONITOR_REGEXP, monitor_line(NutClientVars()))
    settled = monitor("MODE=none\n")
    assert monitor(settled) == settled
    assert monitor("MONITOR nut-server@127.0.0.1 1 observer password_here secondary") == (
        "MONITOR nut-server@127.0.0.1 1 observer password_here secondary"
    )


def test_monitor_line_is_upstreams_interpolation():
    """``MONITOR {{ ups }}@{{ server }} 1 {{ user }} {{ pass }} {{ type }}`` (D7)."""
    assert POWER_BUDGET == "1"
    assert monitor_line(NutClientVars()) == (
        "MONITOR nut-server@127.0.0.1 1 observer password_here secondary"
    )
    assert monitor_line(
        NutClientVars(ups="ups1", server="10.0.0.5", type="primary")
    ) == "MONITOR ups1@10.0.0.5 1 observer password_here primary"


def test_paths_are_per_family_directory_with_family_neutral_names():
    """``vars/`` differs only in the directory; both file names are upstream's."""
    assert UPSMON_BASENAME == "upsmon.conf"
    assert NUT_BASENAME == "nut.conf"
    assert edit_paths("/etc/nut") == ("/etc/nut/upsmon.conf", "/etc/nut/nut.conf")
    assert edit_paths("/etc/ups") == ("/etc/ups/upsmon.conf", "/etc/ups/nut.conf")


def test_notifying_names_are_the_upsmon_pair_only():
    """D9: only ``Change UPSMON configuration.`` and its mode companion notify."""
    plan = configure_plan(NutClientVars(), "Ubuntu")

    assert notifying_names(plan) == (UPSMON_NAME, UPSMON_MODE_NAME)
    assert INSTALL_NAME not in notifying_names(plan)
    assert NUT_NAME not in notifying_names(plan)
    assert NUT_MODE_NAME not in notifying_names(plan)
    assert SERVICE_NAME not in notifying_names(plan)


# --- the variables ------------------------------------------------------------


def test_vars_defaults_are_upstream_defaults():
    """``defaults/main.yml``, verbatim and unprefixed."""
    v = NutClientVars()
    assert v.ups == "nut-server"
    assert v.server == "127.0.0.1"
    assert v.username == "observer"
    assert v.password == "password_here"
    assert v.type == "secondary"
    assert v.state == "started"
    assert v.enabled is True


def test_vars_reject_an_unknown_field():
    """``extra=\"forbid\"``: a typoed role-mapping key fails, never silences."""
    with pytest.raises(ValidationError):
        NutClientVars(ups_name="nut-server")


def test_vars_reject_a_management_option_nut_does_not_know():
    with pytest.raises(ValidationError):
        NutClientVars(type="tertiary")


def test_vars_reject_an_unknown_service_state():
    with pytest.raises(ValidationError):
        NutClientVars(state="running")


@pytest.mark.parametrize("field", ["ups", "server", "username", "password"])
def test_vars_reject_a_monitor_field_that_is_not_one_token(field: str):
    """D7: ``upsmon`` re-parses the line, so a broken token is refused early."""
    with pytest.raises(ValidationError):
        NutClientVars(**{field: "two words"})
    with pytest.raises(ValidationError):
        NutClientVars(**{field: ""})
    with pytest.raises(ValidationError):
        NutClientVars(**{field: " leading"})


def test_vars_are_frozen():
    v = NutClientVars()
    with pytest.raises(ValidationError):
        v.server = "10.0.0.1"


def test_resolve_vars_binds_the_nut_client_mapping_per_host():
    """An operator override reaches exactly the host that carries it."""
    inventory = make_inventory()
    inventory[1]["roles"]["nut_client"] = {"server": "192.0.2.99", "type": "primary"}
    v = resolve_vars(NutClientVars, "nut_client", inventory)

    assert v.for_host(_host(inventory[0])).server == "127.0.0.1"
    assert v.for_host(_host(inventory[1])).server == "192.0.2.99"
    assert v.for_host(_host(inventory[1])).type == "primary"


def _host(entry: dict[str, Any]) -> SimulatedHost:
    """One simulated host, unbuilt stores and all."""
    return SimulatedHost.from_inventory(entry)


def test_resolve_vars_rejects_a_typoed_role_key():
    inventory = make_inventory(ups_name="nut-server")
    with pytest.raises(RoleVarsError):
        resolve_vars(NutClientVars, "nut_client", inventory)


# --- the family table (D1, D2, D3) --------------------------------------------


def test_families_are_exactly_the_two_upstream_runs():
    """Ubuntu and RedHat -- and reemote has no ``Debian`` family to add (D1)."""
    assert tuple(FAMILIES) == ("Ubuntu", "RedHat")


def test_plan_picks_the_family_manager_directory_and_unit():
    """``include_vars`` becomes this table (D2); the package name does not (D3)."""
    ubuntu = configure_plan(NutClientVars(), "Ubuntu")
    rocky = configure_plan(NutClientVars(), "RedHat")

    assert ubuntu.installer is apt.packages
    assert rocky.installer is dnf.packages
    assert ubuntu.config_path == "/etc/nut"
    assert rocky.config_path == "/etc/ups"
    assert ubuntu.daemon == "nut-client"
    assert rocky.daemon == "nut-monitor"
    assert [edit.path for edit in ubuntu.edits] == [
        "/etc/nut/upsmon.conf",
        "/etc/nut/nut.conf",
    ]
    assert [edit.path for edit in rocky.edits] == [
        "/etc/ups/upsmon.conf",
        "/etc/ups/nut.conf",
    ]


def test_plan_carries_the_service_variables_through():
    """``nut_client_state``/``nut_client_enabled`` are the task's own two keys."""
    plan = configure_plan(NutClientVars(state="stopped", enabled=False), "Ubuntu")

    assert plan.state == "stopped"
    assert plan.enabled is False


# --- the fresh stream ---------------------------------------------------------


async def test_first_pass_installs_configures_and_notifies():
    """The golden path: six requests, one checkpoint, one restart."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert request_names(report, "ubuntu") == [
        INSTALL_NAME,
        UPSMON_NAME,
        UPSMON_MODE_NAME,
        NUT_NAME,
        NUT_MODE_NAME,
        SERVICE_NAME,
        UBUNTU_HANDLER,
    ]
    assert waves(report, "ubuntu") == [0, 1]
    assert barrier_kinds(report, "ubuntu") == ["checkpoint:configure done"]

    assert PACKAGE in host.apt_packages
    assert upsmon_of(host) == UBUNTU_UPSMON_CONVERGED
    assert nut_of(host) == UBUNTU_NUT_CONVERGED
    assert host.services["nut-client.service"] == "active"
    assert host.enabled_services == {"nut-client.service"}

    # Neither mode companion writes on a fresh host: the transform that did write
    # carried the same ``mode``, so its install command already left the file at
    # ``0640``. The companions earn their keep on the drift passes below (D4).
    assert not entry_named(report, UPSMON_MODE_NAME).changed
    assert not entry_named(report, NUT_MODE_NAME).changed
    assert host.file_stats[f"/etc/nut/{UPSMON_BASENAME}"]["mode"] == 640
    assert host.file_stats[f"/etc/nut/{NUT_BASENAME}"]["mode"] == 640
    assert [entry.name for entry in changed_entries(report) if entry.host == "ubuntu"] == [
        INSTALL_NAME,
        UPSMON_NAME,
        NUT_NAME,
        SERVICE_NAME,
        UBUNTU_HANDLER,
    ]


async def test_redhat_host_takes_the_dnf_branch_and_the_ups_directory():
    """One RedHat host: ``dnf``, the EL directory, and the ``nut-monitor`` unit."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    assert request(report, INSTALL_NAME, "rocky").func is dnf.packages
    assert request(report, INSTALL_NAME, "rocky").kwargs == {"packages": (PACKAGE,)}
    assert PACKAGE in host.packages

    assert upsmon_of(host) == REDHAT_UPSMON_CONVERGED
    assert nut_of(host) == REDHAT_NUT_CONVERGED
    assert host.services["nut-monitor.service"] == "active"
    assert host.enabled_services == {"nut-monitor.service"}
    assert waves(report, "rocky") == [0, 1]
    assert barrier_kinds(report, "rocky") == ["checkpoint:configure done"]
    assert has_entry(report, REDHAT_HANDLER, "rocky")
    assert not has_entry(report, UBUNTU_HANDLER, "rocky")


async def test_every_request_elevates_and_asserts_the_same_mode():
    """``sudo`` on all six, and the ``mode: 0640`` both tasks carried (D4)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert CONFIG_MODE == "0640"
    for name in (
        INSTALL_NAME,
        UPSMON_NAME,
        UPSMON_MODE_NAME,
        NUT_NAME,
        NUT_MODE_NAME,
        SERVICE_NAME,
    ):
        assert request(report, name).sudo, name
    assert request(report, INSTALL_NAME).func is apt.packages
    assert request(report, SERVICE_NAME).func is systemd.service

    for edit_name, path in (
        (UPSMON_NAME, f"/etc/nut/{UPSMON_BASENAME}"),
        (NUT_NAME, f"/etc/nut/{NUT_BASENAME}"),
    ):
        edit = request(report, edit_name)
        assert edit.func is files.transform
        assert edit.kwargs["path"] == path
        assert edit.kwargs["mode"] == CONFIG_MODE

    for mode_name, path in (
        (UPSMON_MODE_NAME, f"/etc/nut/{UPSMON_BASENAME}"),
        (NUT_MODE_NAME, f"/etc/nut/{NUT_BASENAME}"),
    ):
        mode = request(report, mode_name)
        assert mode.func is files.file
        assert mode.kwargs["path"] == path
        assert mode.kwargs["mode"] == CONFIG_MODE


async def test_service_request_maps_the_state_variable():
    """``started``/``enabled`` become ``running``/``enabled`` on the unit (D6, D11)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    kwargs = request(report, SERVICE_NAME).kwargs

    assert kwargs["service"] == "nut-client"
    assert kwargs["running"] is True
    assert kwargs["enabled"] is True
    assert kwargs["restarted"] is False
    assert kwargs["reloaded"] is False
    # D11: the role resets a failed start-budget before starting, because the
    # Debian postinst auto-starts the unit before the role's config lands.
    assert kwargs["reset_failed"] is True


async def test_enabled_false_still_starts_but_stops_boot():
    inventory = make_inventory(enabled=False)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request(report, SERVICE_NAME).kwargs["enabled"] is False
    assert hosts["ubuntu"].enabled_services == set()


async def test_restarted_state_uses_the_stateless_verb():
    """``state: restarted`` is ``restarted=True``, and it always reports changed."""
    inventory = make_inventory(state="restarted")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request(report, SERVICE_NAME).kwargs["restarted"] is True
    assert entry_named(report, SERVICE_NAME).changed

    second = await run_role(inventory, hosts)
    # Ansible's service module reports a restart as changed every time, so the
    # restart request survives the rerun -- but it never notifies, so no handler.
    assert entry_named(second, SERVICE_NAME).changed
    assert not has_entry(second, UBUNTU_HANDLER)


async def test_reloaded_state_uses_the_other_stateless_verb():
    """The role's ``state`` Literal admits ``reloaded``, the operation's verb."""
    inventory = make_inventory(state="reloaded")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    kwargs = request(report, SERVICE_NAME).kwargs

    assert kwargs["reloaded"] is True
    assert kwargs["restarted"] is False
    assert entry_named(report, SERVICE_NAME).changed


async def test_stopped_state_halts_the_service_and_the_handler_still_runs():
    """No ``when:`` guards upstream's handler, so ``stopped`` restarts it (D9).

    The play's handler flushed after the service task too, and ``systemctl
    restart`` on an inactive unit starts it -- so the first pass ends with
    nut-client running even though the task list asked for ``stopped``. The rerun
    stops it, and the third pass is the converged one.
    """
    inventory = make_inventory(state="stopped")
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)

    assert request(first, SERVICE_NAME).kwargs["running"] is False
    # D11: a stopped host does not want a start, so the reset-failed is skipped.
    assert request(first, SERVICE_NAME).kwargs["reset_failed"] is False
    assert has_entry(first, UBUNTU_HANDLER)
    assert hosts["ubuntu"].services["nut-client.service"] == "active"

    second = await run_role(inventory, hosts)
    assert entry_named(second, SERVICE_NAME).changed
    assert not has_entry(second, UBUNTU_HANDLER)
    assert hosts["ubuntu"].services["nut-client.service"] == "inactive"

    third = await run_role(inventory, hosts)
    assert changed_entries(third) == []
    assert waves(third, "ubuntu") == [0]


async def test_transform_writes_the_mode_it_asserts():
    """Why the companions are quiet on a fresh host: ``transform`` chmods too.

    The request carries ``mode=0640``, and the spool-and-install command that
    lands the text ends in ``chmod 640`` -- so the paired ``files.file`` request
    finds the file already right. Only a content-free mode drift reaches it.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory, installed=True)
    report = await run_role(inventory, hosts)

    upsmon = request(report, UPSMON_NAME)
    assert upsmon.kwargs["mode"] == CONFIG_MODE
    tree = report.tree(show_commands=True)
    assert "chmod 640 /etc/nut/upsmon.conf" in tree
    assert not entry_named(report, UPSMON_MODE_NAME).changed
    assert not entry_named(report, NUT_MODE_NAME).changed


async def test_alpine_host_emits_nothing_at_all():
    """D1's guard: no requests, no barriers, no log lines, no untouched-store drift."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_names(report, "db1") == []
    assert barrier_kinds(report, "db1") == []
    assert waves(report, "db1") == []
    assert not has_entry(report, INSTALL_NAME, "db1")
    assert not has_entry(report, UBUNTU_HANDLER, "db1")

    host = hosts["db1"]
    assert host.apt_packages == {}
    assert host.packages == {}
    assert host.remote_files == {}
    assert host.services == {}
    assert host.ran_shells == []


# --- the notification channel (D9) -------------------------------------------


async def test_install_change_alone_does_not_restart():
    """Upstream's package task has no ``notify``, so an install-only pass is quiet."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, installed=False)
    hosts["ubuntu"].remote_files[f"/etc/nut/{UPSMON_BASENAME}"] = (
        UBUNTU_UPSMON_CONVERGED
    )
    hosts["ubuntu"].remote_files[f"/etc/nut/{NUT_BASENAME}"] = UBUNTU_NUT_CONVERGED
    hosts["ubuntu"].file_stats[f"/etc/nut/{NUT_BASENAME}"]["mode"] = 640

    report = await run_role(inventory, hosts)
    assert entry_named(report, INSTALL_NAME).changed
    assert not has_entry(report, UBUNTU_HANDLER)


async def test_nut_conf_change_does_not_restart():
    """The ``nut.conf`` task has no ``notify`` upstream, so its change is silent.

    A host whose only content change is ``MODE=none`` -> ``MODE=netclient`` --
    plus that file's mode -- still converges, but the handler is never queued.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory, installed=True)
    hosts["ubuntu"].remote_files[f"/etc/nut/{UPSMON_BASENAME}"] = (
        UBUNTU_UPSMON_CONVERGED
    )
    hosts["ubuntu"].file_stats[f"/etc/nut/{UPSMON_BASENAME}"]["mode"] = 640

    report = await run_role(inventory, hosts)
    assert entry_named(report, NUT_NAME).changed
    assert nut_of(hosts["ubuntu"]) == UBUNTU_NUT_CONVERGED
    assert not has_entry(report, UBUNTU_HANDLER)

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_upsmon_mode_drift_alone_notifies_and_converges():
    """The paired ``files.file`` request: content stays, mode converges (D4).

    A mode-only drift is not a content change, so no transform writes -- but the
    Ansible task asserted ``mode: 0640``, and its ``check_file_attrs`` counted
    this as ``changed`` and queued the handler. That is why the companion is a
    notifying name.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory, installed=True)
    hosts["ubuntu"].remote_files[f"/etc/nut/{UPSMON_BASENAME}"] = (
        UBUNTU_UPSMON_CONVERGED
    )
    hosts["ubuntu"].remote_files[f"/etc/nut/{NUT_BASENAME}"] = UBUNTU_NUT_CONVERGED
    hosts["ubuntu"].file_stats[f"/etc/nut/{UPSMON_BASENAME}"]["mode"] = 600
    hosts["ubuntu"].file_stats[f"/etc/nut/{NUT_BASENAME}"]["mode"] = 640

    report = await run_role(inventory, hosts)
    assert entry_named(report, UPSMON_MODE_NAME).changed
    assert not entry_named(report, UPSMON_NAME).changed
    assert hosts["ubuntu"].file_stats[f"/etc/nut/{UPSMON_BASENAME}"]["mode"] == 640
    assert has_entry(report, UBUNTU_HANDLER)

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_nut_conf_mode_drift_does_not_notify():
    """The silent companion: same mechanism, no ``notify`` to inherit."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, installed=True)
    hosts["ubuntu"].remote_files[f"/etc/nut/{UPSMON_BASENAME}"] = (
        UBUNTU_UPSMON_CONVERGED
    )
    hosts["ubuntu"].remote_files[f"/etc/nut/{NUT_BASENAME}"] = UBUNTU_NUT_CONVERGED
    hosts["ubuntu"].file_stats[f"/etc/nut/{UPSMON_BASENAME}"]["mode"] = 640
    hosts["ubuntu"].file_stats[f"/etc/nut/{NUT_BASENAME}"]["mode"] = 644

    report = await run_role(inventory, hosts)
    assert entry_named(report, NUT_MODE_NAME).changed
    assert hosts["ubuntu"].file_stats[f"/etc/nut/{NUT_BASENAME}"]["mode"] == 640
    assert not has_entry(report, UBUNTU_HANDLER)


# --- convergence and the transport surface ------------------------------------


async def test_second_pass_is_one_wave_and_changes_nothing():
    """The structural claim: 2 waves fresh, 1 converged, both families."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    second = await run_role(inventory, hosts)
    for name in ("ubuntu", "rocky"):
        assert waves(second, name) == [0], name
        assert barrier_kinds(second, name) == ["checkpoint:configure done"], name
    assert not has_entry(second, UBUNTU_HANDLER)
    assert not has_entry(second, REDHAT_HANDLER, "rocky")
    assert changed_entries(second) == []
    assert upsmon_of(hosts["ubuntu"]) == UBUNTU_UPSMON_CONVERGED
    assert nut_of(hosts["ubuntu"]) == UBUNTU_NUT_CONVERGED
    assert upsmon_of(hosts["rocky"]) == REDHAT_UPSMON_CONVERGED
    assert nut_of(hosts["rocky"]) == REDHAT_NUT_CONVERGED


async def test_the_role_runs_no_shell_command_at_all():
    """Zero ``act`` barriers, proven against the transport rather than the report.

    The play holds no probe, so the role's stream has no ``fact`` and no ``act``
    either -- the checkpoint is its only barrier, and it needs no host contact.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    await run_role(inventory, hosts)

    assert hosts["ubuntu"].ran_shells == []
    assert hosts["rocky"].ran_shells == []
    assert hosts["db1"].ran_shells == []


async def test_dry_preview_parks_at_the_checkpoint():
    """One wave deep: the six requests are planned, nothing is applied."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    tree = report.tree(show_commands=True)
    assert "barrier: configure done → unknown until run" in tree
    assert waves(report, "ubuntu") == [0]
    assert request_names(report, "ubuntu") == [
        INSTALL_NAME,
        UPSMON_NAME,
        UPSMON_MODE_NAME,
        NUT_NAME,
        NUT_MODE_NAME,
        SERVICE_NAME,
    ]
    # Preview only: no package installed, no file rewritten, no unit started.
    assert hosts["ubuntu"].apt_packages == {}
    assert upsmon_of(hosts["ubuntu"]) == UBUNTU_UPSMON
    assert hosts["ubuntu"].services == {}
    assert not has_entry(report, UBUNTU_HANDLER)


# --- the documented deviations -------------------------------------------------


async def test_missing_config_files_are_created_with_both_directives():
    """D5: the role writes where ``lineinfile``'s ``create: no`` would have skipped."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, installed=True)
    for host in hosts.values():
        host.remote_files = {}
        host.existing_files = set()
        host.file_stats = {}

    report = await run_role(inventory, hosts)
    upsmon = request(report, UPSMON_NAME)
    nut = request(report, NUT_NAME)

    assert upsmon.kwargs["transform"](None) == CREATED_UPSMON.decode()
    assert nut.kwargs["transform"](None) == MODE_LINE + "\n"
    assert upsmon_of(hosts["ubuntu"]) == CREATED_UPSMON
    assert nut_of(hosts["ubuntu"]) == CREATED_NUT
    assert upsmon_of(hosts["rocky"]) == CREATED_UPSMON
    assert hosts["ubuntu"].file_stats[f"/etc/nut/{UPSMON_BASENAME}"]["mode"] == 640

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_type_override_lands_in_the_monitor_line():
    """D7: ``nut_client_type`` is the management option, and it is a Literal."""
    inventory = make_inventory(type="primary", ups="ups1", server="192.0.2.9")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    assert upsmon_of(hosts["ubuntu"]) == UBUNTU_UPSMON + (
        b"MONITOR ups1@192.0.2.9 1 observer password_here primary\n"
    )


async def test_the_password_never_leaves_the_file_body():
    """D8: the credential rides the transform, never a name, log line or tree."""
    inventory = make_inventory(password="s3cr3t-value")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert b"MONITOR nut-server@127.0.0.1 1 observer s3cr3t-value secondary" in (
        upsmon_of(hosts["ubuntu"])
    )
    assert "s3cr3t-value" not in report.tree(show_commands=True)
    for name in request_names(report, "ubuntu"):
        assert "s3cr3t-value" not in name


async def test_service_name_override_would_change_the_unit():
    """The unit name is the family table's, not a variable -- so the plan holds it."""
    plan = configure_plan(NutClientVars(), "RedHat")
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert plan.daemon == "nut-monitor"
    assert request(report, SERVICE_NAME, "rocky").kwargs["service"] == "nut-monitor"


async def test_every_log_name_the_role_emits_is_upstreams():
    """The tree reads as the play did: four task names plus the modes, one handler."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    names = {entry.name for entry in report.merged().log if entry.host == "ubuntu"}

    assert names == {
        INSTALL_NAME,
        UPSMON_NAME,
        UPSMON_MODE_NAME,
        NUT_NAME,
        NUT_MODE_NAME,
        SERVICE_NAME,
        UBUNTU_HANDLER,
    }
    assert INSTALL_NAME == "Ensure NUT Client is installed."
    assert UPSMON_NAME == "Change UPSMON configuration."
    assert NUT_NAME == "Change NUT configuration."
    assert SERVICE_NAME == "Ensure NUT Client is running (if configured)."


# --- the pinned trees ---------------------------------------------------------

# Captured verbatim from a real simulated run of this module's own harness, on a
# one-host inventory (``docs/roles/nut_client.md`` §7 quotes them). Two waves
# fresh: the six requests plus their checkpoint, then the handler the checkpoint
# selected. One wave converged: the checkpoint reports nobody, so the handler
# request is never built and the wave is never appended.
UBUNTU_FIRST_PASS_TREE = """(root)
  wave 0
    ubuntu: Ensure NUT Client is installed. [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install nut-client
    ubuntu: Change UPSMON configuration. [changed: content /etc/nut/upsmon.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-c92dfa77c6b36cbd/content
        $ sudo sh -c 'mkdir -p /etc/nut && cp /tmp/reemote-install-c92dfa77c6b36cbd/content /etc/nut/upsmon.conf && chmod 640 /etc/nut/upsmon.conf && rm -rf /tmp/reemote-install-c92dfa77c6b36cbd'
    ubuntu: Ensure upsmon.conf mode. [no change: file /etc/nut/upsmon.conf already exists]
    ubuntu: Change NUT configuration. [changed: content /etc/nut/nut.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-7d62d462000a1dbe/content
        $ sudo sh -c 'mkdir -p /etc/nut && cp /tmp/reemote-install-7d62d462000a1dbe/content /etc/nut/nut.conf && chmod 640 /etc/nut/nut.conf && rm -rf /tmp/reemote-install-7d62d462000a1dbe'
    ubuntu: Ensure nut.conf mode.    [no change: file /etc/nut/nut.conf already exists]
    ubuntu: Ensure NUT Client is running (if configured). [changed: nut-client.service not running (None), will start; nut-client.service not enabled, will enable]
        $ sudo systemctl start nut-client.service
        $ sudo systemctl enable nut-client.service
    barrier: configure done \u2192 1 host notified
  wave 1
    ubuntu: Restart nut-client (handler) [changed: nut-client.service already running; nut-client.service will restart]
        $ sudo systemctl restart nut-client.service"""

UBUNTU_CONVERGED_TREE = """(root)
  wave 0
    ubuntu: Ensure NUT Client is installed. [no change: all packages present]
    ubuntu: Change UPSMON configuration. [no change: content already up to date (/etc/nut/upsmon.conf)]
    ubuntu: Ensure upsmon.conf mode. [no change: file /etc/nut/upsmon.conf already exists]
    ubuntu: Change NUT configuration. [no change: content already up to date (/etc/nut/nut.conf)]
    ubuntu: Ensure nut.conf mode.    [no change: file /etc/nut/nut.conf already exists]
    ubuntu: Ensure NUT Client is running (if configured). [no change: nut-client.service already running; nut-client.service already enabled]
    barrier: configure done \u2192 0 hosts notified"""

ROCKY_FIRST_PASS_TREE = """(root)
  wave 0
    rocky: Ensure NUT Client is installed. [changed: 1 package(s) to install]
        $ sudo dnf install -y nut-client
    rocky: Change UPSMON configuration. [changed: content /etc/ups/upsmon.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-208de785b88024a1/content
        $ sudo sh -c 'mkdir -p /etc/ups && cp /tmp/reemote-install-208de785b88024a1/content /etc/ups/upsmon.conf && chmod 640 /etc/ups/upsmon.conf && rm -rf /tmp/reemote-install-208de785b88024a1'
    rocky: Ensure upsmon.conf mode. [no change: file /etc/ups/upsmon.conf already exists]
    rocky: Change NUT configuration. [changed: content /etc/ups/nut.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-7af76dcad449a573/content
        $ sudo sh -c 'mkdir -p /etc/ups && cp /tmp/reemote-install-7af76dcad449a573/content /etc/ups/nut.conf && chmod 640 /etc/ups/nut.conf && rm -rf /tmp/reemote-install-7af76dcad449a573'
    rocky: Ensure nut.conf mode.    [no change: file /etc/ups/nut.conf already exists]
    rocky: Ensure NUT Client is running (if configured). [changed: nut-monitor.service not running (None), will start; nut-monitor.service not enabled, will enable]
        $ sudo systemctl start nut-monitor.service
        $ sudo systemctl enable nut-monitor.service
    barrier: configure done \u2192 1 host notified
  wave 1
    rocky: Restart nut-monitor (handler) [changed: nut-monitor.service already running; nut-monitor.service will restart]
        $ sudo systemctl restart nut-monitor.service"""

ROCKY_CONVERGED_TREE = """(root)
  wave 0
    rocky: Ensure NUT Client is installed. [no change: all packages present]
    rocky: Change UPSMON configuration. [no change: content already up to date (/etc/ups/upsmon.conf)]
    rocky: Ensure upsmon.conf mode. [no change: file /etc/ups/upsmon.conf already exists]
    rocky: Change NUT configuration. [no change: content already up to date (/etc/ups/nut.conf)]
    rocky: Ensure nut.conf mode.    [no change: file /etc/ups/nut.conf already exists]
    rocky: Ensure NUT Client is running (if configured). [no change: nut-monitor.service already running; nut-monitor.service already enabled]
    barrier: configure done \u2192 0 hosts notified"""


def _single_host(host: str) -> tuple[list[dict[str, Any]], dict[str, SimulatedHost]]:
    """One family's inventory entry, so the tree prints one host's lines."""
    inventory = [entry for entry in make_inventory() if entry["host"] == host]
    return inventory, make_hosts(inventory)


async def test_ubuntu_tree_snapshot():
    """The Ubuntu stream, pinned: six requests, one checkpoint, one restart."""
    inventory, hosts = _single_host("ubuntu")
    first = await run_role(inventory, hosts)

    assert first.tree(show_commands=True) == UBUNTU_FIRST_PASS_TREE
    assert waves(first, "ubuntu") == [0, 1]

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == UBUNTU_CONVERGED_TREE
    assert waves(second, "ubuntu") == [0]
    assert changed_entries(second) == []


async def test_rocky_tree_snapshot():
    """The RedHat stream: the same shape, ``dnf``, ``/etc/ups``, ``nut-monitor``."""
    inventory, hosts = _single_host("rocky")
    first = await run_role(inventory, hosts)

    assert first.tree(show_commands=True) == ROCKY_FIRST_PASS_TREE
    assert waves(first, "rocky") == [0, 1]

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == ROCKY_CONVERGED_TREE
    assert waves(second, "rocky") == [0]
    assert changed_entries(second) == []
