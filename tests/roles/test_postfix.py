# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``postfix`` role (design doc §17.7).

The role is library code, so it is imported (``from reemote.roles import
postfix``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, postfix(v), host_factory=...)``. There is no harness of
its own -- the ``checkpoint("configure done")`` barrier inside the body *is* the
play's end-of-play handler flush, and the driver runs it.

Both target families run: the Ubuntu path (``apt-get install postfix``) and the
RedHat path (``dnf install -y postfix``). An Alpine host proves the family guard
-- upstream has no Alpine support at all, in the role or in its CI.

Three assertions carry the migration's claims:

* **convergence** -- run the role, then run it again against the same persistent
  hosts, and the second pass reports no change anywhere. The rerun re-derives the
  notification set through the checkpoint rather than reusing a frozen plan.
* **the notification channel** -- the ``Restart postfix (handler)`` line exists
  only on a pass whose wave held a change by one of :func:`notifying_names`: a
  directive edit, or the mode companion. The install changing on its own, with
  the config already converged, does *not* restart -- upstream's install task
  carries no ``notify`` either.
* **the shape** -- **two waves fresh, one converged**, identical on both
  families, and exactly one barrier in the whole role: no ``fact`` and no ``act``
  in the stream, because the play reads nothing between its three tasks. Every
  host's ``ran_shells`` stays empty on every pass, which is that claim made
  against the transport rather than against the report.

Seeding choices, none of them a bridge:

* the simulated package managers install *names*, not payloads, so each family's
  packaged ``/etc/postfix/main.cf`` is seeded directly as the content its postinst
  leaves behind (the standing convention, as in ``tests/roles/test_clamav.py``);
  the transforms then maintain it. The Ubuntu seed is the Debian ``Local only``
  debconf answer (``inet_interfaces = loopback-only``, which the role rewrites and
  ``inet_protocols = all``, which it does not); the RedHat seed keeps
  ``inet_interfaces`` commented out in its tuning block -- the upstream ``regexp``
  is anchored, so that directive is appended, not uncommented -- and carries
  ``inet_protocols = ipv4``, the value upstream's own CI sets on RedHat (D8).
* ``main.cf`` is seeded at mode ``644``, so the mode companion is a no-op in the
  golden path; the drift test drops it to ``600`` to prove D3's notifying
  companion on its own.
* no between-pass bridge is needed. Every store the role touches (package rows,
  file content and stats, systemd unit state) is maintained by the simulation's
  own mutators, which is why the second pass converges.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.modules import apt, dnf, files, systemd
from reemote.roles import PostfixVars, postfix
from reemote.roles.postfix import (
    CONFIG_FILE,
    DAEMON,
    DIRECTIVES,
    FAMILIES,
    INSTALL_NAME,
    MODE_NAME,
    SERVICE_NAME,
    config_name,
    configure_plan,
    directive_line,
    directive_regexp,
    lineinfile_transform,
    notifying_names,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import ActionRequest, CheckpointRequest, FactRequest
from tests.simulated_host import SimulatedHost

#: The handler request name ``restart_handler`` generates for the unit.
HANDLER_NAME = "Restart postfix (handler)"

#: The Ubuntu ``main.cf`` as the Debian ``Local only`` postinst leaves it: an
#: active ``inet_interfaces`` the role rewrites, an ``inet_protocols`` that
#: already holds the role's default.
UBUNTU_SEED = (
    b"# See /usr/share/postfix/main.cf.dist for a commented, more complete version\n"
    b"smtpd_banner = $myhostname ESMTP $mail_name (Ubuntu)\n"
    b"biff = no\n"
    b"compatibility_level = 3.6\n"
    b"myhostname = ubuntu.example.com\n"
    b"inet_interfaces = loopback-only\n"
    b"inet_protocols = all\n"
)

#: What those two lines converge on -- one edited, one untouched.
UBUNTU_CONVERGED = UBUNTU_SEED.replace(b"loopback-only", b"localhost")

#: The RedHat ``main.cf``: ``inet_interfaces`` only commented out in the tuning
#: block (the anchored ``regexp`` cannot match it, so the directive is appended),
#: and ``inet_protocols = ipv4`` -- the value upstream's ``converge.yml`` sets on
#: RedHat, which the role's own ``all`` default overwrites (D8).
REDHAT_SEED = (
    b"# The default is host-only, see the Postfix Basic Configuration\n"
    b"#inet_interfaces = localhost\n"
    b"inet_protocols = ipv4\n"
    b"myhostname = web1.example.com\n"
)

#: The append (``inet_interfaces``) and the replacement (``inet_protocols``).
REDHAT_CONVERGED = (
    b"# The default is host-only, see the Postfix Basic Configuration\n"
    b"#inet_interfaces = localhost\n"
    b"inet_protocols = all\n"
    b"myhostname = web1.example.com\n"
    b"inet_interfaces = localhost\n"
)

#: What the two transforms write when the file is not there at all (D4).
CREATED = b"inet_interfaces = localhost\ninet_protocols = all\n"


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A three-host inventory: one Ubuntu, one RedHat, one Alpine to be skipped.

    The role variables ride on each entry's ``roles`` mapping under
    ``"postfix"``, written with the model's bare field names, which is what
    ``resolve_vars(PostfixVars, "postfix", inventory)`` binds, so a test changes a
    variable exactly the way an operator does. The base entries exercise the
    defaults path; upstream has no Alpine support, so Alpine is the off-target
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
            "group": "ubuntu",
            "roles": {"postfix": dict(roles)},
        },
        {
            "host": "rocky",
            "family": "RedHat",
            "connection": {
                "address": "192.0.2.11",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "group": "centos",
            "roles": {"postfix": dict(roles)},
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {
                "address": "192.0.2.12",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "group": "alpine",
        },
    ]


def seed(
    host: SimulatedHost,
    *,
    content: bytes,
    mode: int = 644,
    installed: bool = False,
) -> None:
    """Pre-state: a stock machine whose postfix may or may not be installed.

    The config file is seeded as the package's post-install state (the
    simulation installs names, not payloads), at the mode the role asserts
    unless a test asks for drift.
    """
    host.remote_files = {CONFIG_FILE: content}
    host.existing_files = {CONFIG_FILE}
    host.file_stats = {
        CONFIG_FILE: {
            "user": "root",
            "group": "root",
            "mode": mode,
            "size": len(content),
        }
    }
    host.apt_packages = {DAEMON: []} if installed else {}
    host.packages = {DAEMON: []} if installed else {}
    host.rpm_provides = []
    host.services = {}
    host.enabled_services = set()
    host.shell_results = {}
    host.ran_shells = []


def make_hosts(
    inventory: list[dict[str, Any]],
    *,
    mode: int = 644,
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
            seed(host, content=UBUNTU_SEED, mode=mode, installed=installed)
        elif entry["family"] == "RedHat":
            seed(host, content=REDHAT_SEED, mode=mode, installed=installed)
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
    v = resolve_vars(PostfixVars, "postfix", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, postfix(v), host_factory=factory, dry=dry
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


def main_cf(host: SimulatedHost) -> bytes:
    """What the role left in ``/etc/postfix/main.cf``."""
    return host.remote_files[CONFIG_FILE]


# --- the pure lineinfile mapping (D3) -----------------------------------------


def test_directive_regexp_is_the_upstream_pattern():
    """``regexp: \"^{{ item.name }} =\"`` and ``line: \"{{ item.name }} = ...\"``."""
    assert directive_regexp("inet_interfaces") == "^inet_interfaces ="
    assert directive_line("inet_protocols", "ipv4") == "inet_protocols = ipv4"


def test_transform_replaces_the_last_match_only():
    """Ansible keeps the LAST regexp match, so earlier ones survive.

    ``lineinfile``'s ``present`` branch scans every line and overwrites its index
    for each match (it breaks early only under ``first_match_only``), so exactly
    one line is rewritten -- the last one.
    """
    transform = lineinfile_transform(
        directive_regexp("inet_interfaces"), "inet_interfaces = localhost"
    )
    text = "inet_interfaces = all\ninet_interfaces = loopback-only\nbiff = no\n"
    assert transform(text) == (
        "inet_interfaces = all\ninet_interfaces = localhost\nbiff = no\n"
    )


def test_transform_leaves_a_commented_directive_alone():
    """The anchored ``regexp`` cannot match ``#inet_interfaces = ...``.

    Neither directive is active in the file, so both are appended -- which is
    what the RedHat packaging leaves the role to do.
    """
    transform = lineinfile_transform(
        directive_regexp("inet_interfaces"), "inet_interfaces = localhost"
    )
    assert transform("#inet_interfaces = localhost\nmyhostname = x\n") == (
        "#inet_interfaces = localhost\nmyhostname = x\ninet_interfaces = localhost\n"
    )


def test_transform_of_an_absent_file_produces_the_line():
    """``transform(None)`` -- the file is not there (D4 relies on the install)."""
    transform = lineinfile_transform(
        directive_regexp("inet_protocols"), "inet_protocols = all"
    )
    assert transform(None) == "inet_protocols = all\n"


def test_transform_is_a_fixpoint():
    """The contract ``files.transform`` requires: applying it twice changes nothing."""
    for directive, value in zip(DIRECTIVES, ("localhost", "all"), strict=True):
        transform = lineinfile_transform(
            directive_regexp(directive), directive_line(directive, value)
        )
        for text in (
            "",
            "#inet_interfaces = localhost\n",
            "inet_interfaces = loopback-only\nbiff = no\n",
            "inet_interfaces = all\ninet_interfaces = loopback-only",
        ):
            once = transform(text)
            assert transform(once) == once, (directive, text)


def test_transform_writes_nothing_when_already_set():
    """The exact-line case: text returned verbatim, no trailing-newline churn.

    This is the module's own idempotence (it compares the matched line before
    replacing), and it is what keeps a converged host's second pass silent.
    """
    transform = lineinfile_transform(
        directive_regexp("inet_interfaces"), "inet_interfaces = localhost"
    )
    assert transform("inet_interfaces = localhost") == "inet_interfaces = localhost"
    assert transform("inet_interfaces = localhost\n") == "inet_interfaces = localhost\n"


def test_config_names_are_per_directive_and_notifying():
    """D3's naming: each loop item is named for the directive it edits."""
    assert [config_name(directive) for directive in DIRECTIVES] == [
        "Update Postfix configuration (inet_interfaces).",
        "Update Postfix configuration (inet_protocols).",
    ]
    plan = configure_plan(PostfixVars(), "Ubuntu")
    # The two edits and their mode companion; the install and service names stay
    # out (D6) -- upstream gives neither task a ``notify``.
    assert notifying_names(plan) == (
        "Update Postfix configuration (inet_interfaces).",
        "Update Postfix configuration (inet_protocols).",
        MODE_NAME,
    )
    assert INSTALL_NAME not in notifying_names(plan)
    assert SERVICE_NAME not in notifying_names(plan)


# --- the variables ------------------------------------------------------------


def test_vars_defaults_are_upstream_defaults():
    """``defaults/main.yml``, verbatim (D8: ``all`` on both families)."""
    v = PostfixVars()
    assert v.config_file == "/etc/postfix/main.cf"
    assert v.service_state == "started"
    assert v.service_enabled is True
    assert v.inet_interfaces == "localhost"
    assert v.inet_protocols == "all"


def test_vars_reject_an_unknown_field():
    """``extra=\"forbid\"``: a typoed role-mapping key fails, never silences."""
    with pytest.raises(ValidationError):
        PostfixVars(inet_interface="localhost")


def test_vars_reject_an_unknown_service_state():
    with pytest.raises(ValidationError):
        PostfixVars(service_state="running")


def test_vars_are_frozen():
    v = PostfixVars()
    with pytest.raises(ValidationError):
        v.inet_interfaces = "all"


def test_resolve_vars_binds_the_postfix_mapping_per_host():
    """An operator override reaches exactly the host that carries it."""
    inventory = make_inventory()
    inventory[1]["roles"]["postfix"] = {"inet_protocols": "ipv4"}
    v = resolve_vars(PostfixVars, "postfix", inventory)

    assert v.for_host(_host(inventory[0])).inet_protocols == "all"
    assert v.for_host(_host(inventory[1])).inet_protocols == "ipv4"


def _host(entry: dict[str, Any]) -> SimulatedHost:
    """One simulated host, unbuilt stores and all."""
    return SimulatedHost.from_inventory(entry)


def test_resolve_vars_rejects_a_typoed_role_key():
    inventory = make_inventory(neta_interfaces="localhost")
    with pytest.raises(RoleVarsError):
        resolve_vars(PostfixVars, "postfix", inventory)


# --- the family table (D1, D2) -------------------------------------------------


def test_families_are_exactly_the_two_upstream_runs():
    """Ubuntu and RedHat -- and reemote has no ``Debian`` family to add (D1)."""
    assert tuple(FAMILIES) == ("Ubuntu", "RedHat")


def test_plan_picks_the_family_manager_and_the_same_targets():
    ubuntu = configure_plan(PostfixVars(), "Ubuntu")
    rocky = configure_plan(PostfixVars(), "RedHat")

    assert ubuntu.installer is apt.packages
    assert rocky.installer is dnf.packages
    # Everything else is family-neutral upstream: same file, same unit, same edits.
    assert ubuntu.config_file == rocky.config_file == CONFIG_FILE
    assert ubuntu.daemon == rocky.daemon == DAEMON
    assert [directive for directive, _ in ubuntu.edits] == list(DIRECTIVES)
    assert [directive for directive, _ in rocky.edits] == list(DIRECTIVES)


def test_plan_transforms_pair_their_directive():
    """Each item's transform touches its own directive and nothing else.

    Two distinct callables -- so two distinct requests, one per ``with_items``
    element -- each anchored at its own directive name.
    """
    plan = configure_plan(PostfixVars(), "Ubuntu")
    (interfaces, interfaces_transform), (protocols, protocols_transform) = plan.edits
    text = "inet_interfaces = all\ninet_protocols = all\n"

    assert interfaces == "inet_interfaces"
    assert protocols == "inet_protocols"
    assert interfaces_transform is not protocols_transform
    assert interfaces_transform(text) == (
        "inet_interfaces = localhost\ninet_protocols = all\n"
    )
    assert protocols_transform(text) == text


# --- the fresh stream ---------------------------------------------------------


async def test_first_pass_installs_configures_and_notifies():
    """The golden path: five requests, one checkpoint, one restart."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert request_names(report, "ubuntu") == [
        INSTALL_NAME,
        "Update Postfix configuration (inet_interfaces).",
        "Update Postfix configuration (inet_protocols).",
        MODE_NAME,
        SERVICE_NAME,
        HANDLER_NAME,
    ]
    assert waves(report, "ubuntu") == [0, 1]
    assert barrier_kinds(report, "ubuntu") == ["checkpoint:configure done"]

    # The Debian answer: ``inet_interfaces`` rewritten, ``inet_protocols`` already
    # right, so only one of the two transforms writes.
    assert DAEMON in host.apt_packages
    assert main_cf(host) == UBUNTU_CONVERGED
    assert host.file_stats[CONFIG_FILE]["mode"] == 644
    assert host.services["postfix.service"] == "active"
    assert host.enabled_services == {"postfix.service"}

    # The mode companion did not need to chmod, the protocols line did not need
    # to be written, and the install was unchanged on Rocky's second directive.
    assert not entry_named(report, MODE_NAME).changed
    assert not entry_named(
        report, "Update Postfix configuration (inet_protocols)."
    ).changed
    assert [entry.name for entry in changed_entries(report) if entry.host == "ubuntu"] == [
        INSTALL_NAME,
        "Update Postfix configuration (inet_interfaces).",
        SERVICE_NAME,
        HANDLER_NAME,
    ]


async def test_redhat_host_takes_the_dnf_branch_and_the_same_shape():
    """One RedHat host: ``dnf`` for the package, the EL config file appended."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    assert request(report, INSTALL_NAME, "rocky").func is dnf.packages
    assert request(report, INSTALL_NAME, "rocky").kwargs == {"packages": ("postfix",)}
    assert DAEMON in host.packages

    # Both directives land: the anchored ``regexp`` missed the commented
    # ``inet_interfaces``, so it is appended; ``inet_protocols = ipv4`` is the
    # last (only) active match, so it is replaced by the default ``all`` (D8).
    assert main_cf(host) == REDHAT_CONVERGED
    assert waves(report, "rocky") == [0, 1]
    assert barrier_kinds(report, "rocky") == ["checkpoint:configure done"]
    assert has_entry(report, HANDLER_NAME, "rocky")


async def test_every_request_elevates_and_names_the_one_file():
    """``sudo`` on all five, and the config path/``0644`` the task asserted."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    for name in (INSTALL_NAME, MODE_NAME, SERVICE_NAME):
        assert request(report, name).sudo
    assert request(report, INSTALL_NAME).func is apt.packages
    assert request(report, SERVICE_NAME).func is systemd.service

    for directive in DIRECTIVES:
        edit = request(report, f"Update Postfix configuration ({directive}).")
        assert edit.func is files.transform
        assert edit.sudo
        assert edit.kwargs["path"] == CONFIG_FILE
        assert edit.kwargs["mode"] == "0644"

    mode = request(report, MODE_NAME)
    assert mode.func is files.file
    assert mode.kwargs["path"] == CONFIG_FILE
    assert mode.kwargs["mode"] == "0644"


async def test_service_request_maps_the_state_variable():
    """``started``/``enabled`` become ``running``/``enabled`` on the unit (D5)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    kwargs = request(report, SERVICE_NAME).kwargs

    assert kwargs["service"] == DAEMON
    assert kwargs["running"] is True
    assert kwargs["enabled"] is True
    assert kwargs["restarted"] is False
    assert kwargs["reloaded"] is False


async def test_enabled_false_still_starts_but_stops_boot():
    inventory = make_inventory(service_enabled=False)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request(report, SERVICE_NAME).kwargs["enabled"] is False
    assert hosts["ubuntu"].enabled_services == set()


async def test_restarted_state_uses_the_stateless_verb():
    """``state: restarted`` is ``restarted=True``, and it always reports changed."""
    inventory = make_inventory(service_state="restarted")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request(report, SERVICE_NAME).kwargs["restarted"] is True
    assert entry_named(report, SERVICE_NAME).changed

    second = await run_role(inventory, hosts)
    # Ansible's service module reports a restart as changed every time, so the
    # restart request survives the rerun -- but it never notifies, so no handler.
    assert entry_named(second, SERVICE_NAME).changed
    assert not has_entry(second, HANDLER_NAME)


async def test_stopped_state_halts_the_service_and_the_handler_still_runs():
    """No ``when:`` guards upstream's handler, so ``stopped`` restarts it (D6).

    The play's handler ran after the service task too, and ``systemctl restart``
    on an inactive unit starts it -- so the first pass ends with postfix running
    even though the task list asked for ``stopped``. The rerun stops it, and the
    third pass is the converged one.
    """
    inventory = make_inventory(service_state="stopped")
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)

    assert request(first, SERVICE_NAME).kwargs["running"] is False
    assert has_entry(first, HANDLER_NAME)
    assert hosts["ubuntu"].services["postfix.service"] == "active"

    second = await run_role(inventory, hosts)
    assert entry_named(second, SERVICE_NAME).changed
    assert not has_entry(second, HANDLER_NAME)
    assert hosts["ubuntu"].services["postfix.service"] == "inactive"

    third = await run_role(inventory, hosts)
    assert changed_entries(third) == []
    assert waves(third, "ubuntu") == [0]


async def test_alpine_host_emits_nothing_at_all():
    """D1's guard: no requests, no barriers, no log lines, no untouched-store drift."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_names(report, "db1") == []
    assert barrier_kinds(report, "db1") == []
    assert waves(report, "db1") == []
    assert not has_entry(report, INSTALL_NAME, "db1")
    assert not has_entry(report, HANDLER_NAME, "db1")

    host = hosts["db1"]
    assert host.apt_packages == {}
    assert host.packages == {}
    assert host.remote_files == {}
    assert host.services == {}
    assert host.ran_shells == []


# --- the notification channel (D6) -------------------------------------------


async def test_install_change_alone_does_not_restart():
    """Upstream's package task has no ``notify``, so an install-only pass is quiet.

    The config file is already at the fixpoint, so nothing notifies -- not even
    the fact that a package landed. (Ansible's ``apt``/``dnf`` tasks had no
    ``notify`` to give, and reemote's install is not a notifying name either.)
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory, installed=False)
    hosts["ubuntu"].remote_files[CONFIG_FILE] = UBUNTU_CONVERGED
    hosts["rocky"].remote_files[CONFIG_FILE] = REDHAT_SEED.replace(
        b"inet_protocols = ipv4", b"inet_protocols = all"
    ) + b"inet_interfaces = localhost\n"
    hosts["rocky"].file_stats[CONFIG_FILE]["mode"] = 644

    report = await run_role(inventory, hosts)
    assert entry_named(report, INSTALL_NAME).changed
    assert not has_entry(report, HANDLER_NAME)
    assert not has_entry(report, HANDLER_NAME, "rocky")


async def test_mode_drift_alone_notifies_and_converges():
    """The paired ``files.file`` request: content stays, mode converges (D3).

    A mode-only drift is not a content change, so no transform writes -- but the
    Ansible task asserted ``mode: 0644``, and its ``check_file_attrs`` counted
    this as ``changed`` and queued the handler. That is why the companion is a
    notifying name.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory, mode=600)
    hosts["ubuntu"].remote_files[CONFIG_FILE] = UBUNTU_CONVERGED
    hosts["rocky"].remote_files[CONFIG_FILE] = REDHAT_CONVERGED

    report = await run_role(inventory, hosts)
    assert entry_named(report, MODE_NAME).changed
    assert hosts["ubuntu"].file_stats[CONFIG_FILE]["mode"] == 644
    assert [entry.name for entry in changed_entries(report) if entry.host == "ubuntu"] == [
        INSTALL_NAME,
        MODE_NAME,
        SERVICE_NAME,
        HANDLER_NAME,
    ]

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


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
        assert not has_entry(second, HANDLER_NAME, name), name
    assert changed_entries(second) == []
    assert main_cf(hosts["ubuntu"]) == UBUNTU_CONVERGED
    assert main_cf(hosts["rocky"]) == REDHAT_CONVERGED


async def test_the_role_runs_no_shell_command_at_all():
    """Zero ``act`` barriers, proven against the transport rather than the report.

    Postfix's play holds no probe, so the role's stream has no ``fact`` and no
    ``act`` either -- the checkpoint is its only barrier, and it needs no host
    contact at all.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    await run_role(inventory, hosts)

    assert hosts["ubuntu"].ran_shells == []
    assert hosts["rocky"].ran_shells == []
    assert hosts["db1"].ran_shells == []


async def test_dry_preview_parks_at_the_checkpoint():
    """One wave deep: the five requests are planned, nothing is applied."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    tree = report.tree()
    assert "barrier: configure done → unknown until run" in tree
    assert waves(report, "ubuntu") == [0]
    assert request_names(report, "ubuntu") == [
        INSTALL_NAME,
        "Update Postfix configuration (inet_interfaces).",
        "Update Postfix configuration (inet_protocols).",
        MODE_NAME,
        SERVICE_NAME,
    ]
    # Preview only: no package installed, no file rewritten, no unit started.
    assert hosts["ubuntu"].apt_packages == {}
    assert main_cf(hosts["ubuntu"]) == UBUNTU_SEED
    assert hosts["ubuntu"].services == {}
    assert not has_entry(report, HANDLER_NAME)


# --- the documented deviations -------------------------------------------------


async def test_missing_main_cf_is_created_with_both_directives():
    """D4: the role writes where ``lineinfile``'s ``create: no`` would have skipped."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, installed=True)
    for name in ("ubuntu", "rocky"):
        hosts[name].remote_files = {}
        hosts[name].existing_files = set()
        hosts[name].file_stats = {}

    report = await run_role(inventory, hosts)
    interfaces = request(report, "Update Postfix configuration (inet_interfaces).")
    protocols = request(report, "Update Postfix configuration (inet_protocols).")

    assert interfaces.kwargs["transform"](None) == "inet_interfaces = localhost\n"
    assert protocols.kwargs["transform"](None) == "inet_protocols = all\n"
    assert main_cf(hosts["ubuntu"]) == CREATED
    assert main_cf(hosts["rocky"]) == CREATED
    assert hosts["ubuntu"].file_stats[CONFIG_FILE]["mode"] == 644

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_inet_protocols_override_is_the_ci_combination():
    """D8: a RedHat site sets ``inet_protocols: ipv4`` in its own inventory.

    With the override the EL seed is already at the fixpoint, so RedHat writes
    one directive where the default writes two -- and Ubuntu, which upstream's
    CI leaves alone, is untouched.
    """
    inventory = make_inventory(inet_protocols="ipv4")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert main_cf(hosts["rocky"]) == (
        REDHAT_SEED + b"inet_interfaces = localhost\n"
    )
    assert not entry_named(
        report, "Update Postfix configuration (inet_protocols).", "rocky"
    ).changed
    assert main_cf(hosts["ubuntu"]) == UBUNTU_SEED.replace(
        b"loopback-only", b"localhost"
    ).replace(b"inet_protocols = all", b"inet_protocols = ipv4")


async def test_config_file_override_relocates_every_edit():
    """D7: ``postfix_config_file`` is a real knob, not a per-family constant."""
    alternative = "/etc/postfix/alternative.cf"
    inventory = make_inventory(config_file=alternative)
    hosts = make_hosts(inventory)
    hosts["ubuntu"].remote_files[alternative] = UBUNTU_SEED
    hosts["ubuntu"].existing_files.add(alternative)
    hosts["ubuntu"].file_stats[alternative] = {
        "user": "root",
        "group": "root",
        "mode": 600,
        "size": len(UBUNTU_SEED),
    }

    report = await run_role(inventory, hosts)

    assert request(report, MODE_NAME).kwargs["path"] == alternative
    assert main_cf(hosts["ubuntu"]) == UBUNTU_SEED  # the default path untouched
    assert hosts["ubuntu"].remote_files[alternative] == UBUNTU_CONVERGED
    assert hosts["ubuntu"].file_stats[alternative]["mode"] == 644


async def test_directive_values_are_not_validated_by_the_role():
    """Free-form values ride straight into the file, exactly as upstream's do."""
    inventory = make_inventory(inet_interfaces="192.0.2.10, localhost")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    assert b"inet_interfaces = 192.0.2.10, localhost\n" in main_cf(hosts["ubuntu"])


async def test_every_log_name_the_role_emits_is_upstreams():
    """The tree reads as the play did: three task names, one handler name."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    names = {entry.name for entry in report.merged().log if entry.host == "ubuntu"}

    assert names == {
        INSTALL_NAME,
        "Update Postfix configuration (inet_interfaces).",
        "Update Postfix configuration (inet_protocols).",
        MODE_NAME,
        SERVICE_NAME,
        HANDLER_NAME,
    }
    assert INSTALL_NAME == "Ensure postfix is installed."
    assert SERVICE_NAME == "Ensure postfix is started and enabled at boot."


# --- the pinned trees ---------------------------------------------------------

# Captured verbatim from a real simulated run of this module's own harness, on a
# one-host inventory (``docs/roles/postfix.md`` §7 quotes them). Two waves fresh:
# the five requests plus their checkpoint, then the handler the checkpoint
# selected. One wave converged: the checkpoint reports nobody, so the handler
# request is never built and the wave is never appended.
UBUNTU_FIRST_PASS_TREE = """(root)
  wave 0
    ubuntu: Ensure postfix is installed. [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install postfix
    ubuntu: Update Postfix configuration (inet_interfaces). [changed: content /etc/postfix/main.cf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-5e9ec2de88d0040a/content
        $ sudo sh -c 'mkdir -p /etc/postfix && cp /tmp/reemote-install-5e9ec2de88d0040a/content /etc/postfix/main.cf && chmod 644 /etc/postfix/main.cf && rm -rf /tmp/reemote-install-5e9ec2de88d0040a'
    ubuntu: Update Postfix configuration (inet_protocols). [no change: content already up to date (/etc/postfix/main.cf)]
    ubuntu: Ensure postfix configuration mode. [no change: file /etc/postfix/main.cf already exists]
    ubuntu: Ensure postfix is started and enabled at boot. [changed: postfix.service not running (None), will start; postfix.service not enabled, will enable]
        $ sudo systemctl start postfix.service
        $ sudo systemctl enable postfix.service
    barrier: configure done \u2192 1 host notified
  wave 1
    ubuntu: Restart postfix (handler) [changed: postfix.service already running; postfix.service will restart]
        $ sudo systemctl restart postfix.service"""

UBUNTU_CONVERGED_TREE = """(root)
  wave 0
    ubuntu: Ensure postfix is installed. [no change: all packages present]
    ubuntu: Update Postfix configuration (inet_interfaces). [no change: content already up to date (/etc/postfix/main.cf)]
    ubuntu: Update Postfix configuration (inet_protocols). [no change: content already up to date (/etc/postfix/main.cf)]
    ubuntu: Ensure postfix configuration mode. [no change: file /etc/postfix/main.cf already exists]
    ubuntu: Ensure postfix is started and enabled at boot. [no change: postfix.service already running; postfix.service already enabled]
    barrier: configure done \u2192 0 hosts notified"""

ROCKY_FIRST_PASS_TREE = """(root)
  wave 0
    rocky: Ensure postfix is installed. [changed: 1 package(s) to install]
        $ sudo dnf install -y postfix
    rocky: Update Postfix configuration (inet_interfaces). [changed: content /etc/postfix/main.cf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-5e9ec2de88d0040a/content
        $ sudo sh -c 'mkdir -p /etc/postfix && cp /tmp/reemote-install-5e9ec2de88d0040a/content /etc/postfix/main.cf && chmod 644 /etc/postfix/main.cf && rm -rf /tmp/reemote-install-5e9ec2de88d0040a'
    rocky: Update Postfix configuration (inet_protocols). [changed: content /etc/postfix/main.cf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-5e9ec2de88d0040a/content
        $ sudo sh -c 'mkdir -p /etc/postfix && cp /tmp/reemote-install-5e9ec2de88d0040a/content /etc/postfix/main.cf && chmod 644 /etc/postfix/main.cf && rm -rf /tmp/reemote-install-5e9ec2de88d0040a'
    rocky: Ensure postfix configuration mode. [no change: file /etc/postfix/main.cf already exists]
    rocky: Ensure postfix is started and enabled at boot. [changed: postfix.service not running (None), will start; postfix.service not enabled, will enable]
        $ sudo systemctl start postfix.service
        $ sudo systemctl enable postfix.service
    barrier: configure done \u2192 1 host notified
  wave 1
    rocky: Restart postfix (handler) [changed: postfix.service already running; postfix.service will restart]
        $ sudo systemctl restart postfix.service"""

ROCKY_CONVERGED_TREE = """(root)
  wave 0
    rocky: Ensure postfix is installed. [no change: all packages present]
    rocky: Update Postfix configuration (inet_interfaces). [no change: content already up to date (/etc/postfix/main.cf)]
    rocky: Update Postfix configuration (inet_protocols). [no change: content already up to date (/etc/postfix/main.cf)]
    rocky: Ensure postfix configuration mode. [no change: file /etc/postfix/main.cf already exists]
    rocky: Ensure postfix is started and enabled at boot. [no change: postfix.service already running; postfix.service already enabled]
    barrier: configure done \u2192 0 hosts notified"""


def _single_host(host: str) -> tuple[list[dict[str, Any]], dict[str, SimulatedHost]]:
    """One family's inventory entry, so the tree prints one host's lines."""
    inventory = [entry for entry in make_inventory() if entry["host"] == host]
    return inventory, make_hosts(inventory)


async def test_ubuntu_tree_snapshot():
    """The Ubuntu stream, pinned: five requests, one checkpoint, one restart."""
    inventory, hosts = _single_host("ubuntu")
    first = await run_role(inventory, hosts)

    assert first.tree() == UBUNTU_FIRST_PASS_TREE
    assert waves(first, "ubuntu") == [0, 1]

    second = await run_role(inventory, hosts)
    assert second.tree() == UBUNTU_CONVERGED_TREE
    assert waves(second, "ubuntu") == [0]
    assert changed_entries(second) == []


async def test_rocky_tree_snapshot():
    """The RedHat stream: the same shape, ``dnf`` and both directives written."""
    inventory, hosts = _single_host("rocky")
    first = await run_role(inventory, hosts)

    assert first.tree() == ROCKY_FIRST_PASS_TREE
    assert waves(first, "rocky") == [0, 1]

    second = await run_role(inventory, hosts)
    assert second.tree() == ROCKY_CONVERGED_TREE
    assert waves(second, "rocky") == [0]
    assert changed_entries(second) == []
