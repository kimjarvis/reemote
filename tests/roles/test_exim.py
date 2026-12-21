# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``exim`` role (design doc §17.7).

The role is library code, so it is imported (``from reemote.roles import exim``)
and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, exim(v), host_factory=...)``. There is no harness of its
own -- the ``checkpoint("configure done")`` barrier inside the body *is* the
play's end-of-play handler flush, and the driver runs it.

Both target families run: the Ubuntu path (``apt-get install exim4``, the
``dc_*`` edits in ``/etc/exim4/update-exim4.conf.conf``) and the RedHat path
(``dnf install -y exim``, no ``dc_*`` edit at all). An Alpine host proves the
family guard -- upstream ships no ``vars/Alpine.yml``, so its own
``include_vars`` would fail outright there (D1).

Four assertions carry the migration's claims:

* **the family divergence** -- Ubuntu runs two waves and RedHat one, on the
  *fresh* pass. The only notifying tasks are the config edits, and the play's
  ``when: ansible_facts.os_family == 'Debian'`` means a default RedHat host has
  none: its install and unit both change, and it still restarts nothing (D5).
  Setting ``primary_hostname`` gives RedHat the third edit, its mode companion, a
  notification and a handler wave -- the two families then differ only in path,
  package and unit name.
* **convergence** -- run the role, then run it again against the same persistent
  hosts, and the second pass reports no change anywhere. The rerun re-derives the
  notification set through the checkpoint rather than reusing a frozen plan.
* **the notification channel** -- ``Restart exim4 (handler)`` exists only on a
  pass whose wave held a change by one of :func:`notifying_names`: a directive
  edit, or the shared mode companion. The install changing on its own does *not*
  restart -- upstream's install and service tasks carry no ``notify`` either. The
  tree's ``barrier:`` line counts the wave's *changed* hosts, so a fresh RedHat
  pass prints ``1 host notified`` and still runs no handler; the tests assert on
  the handler request, which is the notification itself.
* **the shape** -- exactly one barrier in the whole role: no ``fact`` and no
  ``act`` in the stream, because the play reads nothing between its tasks. Every
  host's ``ran_shells`` stays empty on every pass, which is that claim made
  against the transport rather than against the report.

Seeding choices, none of them a bridge:

* the simulated package managers install *names*, not payloads, so each family's
  packaged configuration file is seeded directly as the content its installer
  leaves behind (the standing convention, as in ``tests/roles/test_postfix.py``);
  the transforms then maintain it. The Ubuntu seed is Debian's ``local only``
  answer -- ``dc_eximconfig_configtype='local'``, which the role rewrites, and
  ``dc_localdelivery='mail_spool'``, which it does not; the RedHat seed carries
  ``primary_hostname`` commented out, which ``'^#?\\s?primary_hostname'`` *does*
  match, so setting the variable uncomments it in place rather than appending a
  second line.
* the file is seeded at mode ``644``, so the mode companion is a no-op in the
  golden path; the drift test drops it to ``600`` to prove D4's notifying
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
from reemote.roles import EximVars, exim
from reemote.roles.exim import (
    DEBIAN_DIRECTIVES,
    FAMILIES,
    INSTALL_NAME,
    MODE_NAME,
    PRIMARY_DIRECTIVE,
    PRIMARY_REGEXP,
    SERVICE_NAME,
    config_name,
    configure_plan,
    directive_line,
    directive_regexp,
    lineinfile_transform,
    notifying_names,
    primary_line,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import ActionRequest, CheckpointRequest, FactRequest
from tests.simulated_host import SimulatedHost

#: The two families' packaged paths, read from the table the role ships.
UBUNTU_CONFIG = FAMILIES["Ubuntu"].config_file
REDHAT_CONFIG = FAMILIES["RedHat"].config_file

#: The handler request names ``restart_handler`` generates per family unit.
UBUNTU_HANDLER = "Restart exim4 (handler)"
REDHAT_HANDLER = "Restart exim (handler)"

#: The Ubuntu ``update-exim4.conf.conf`` as Debian's ``local only`` answer leaves
#: it: one ``dc_*`` key the role rewrites, one that already holds its default.
UBUNTU_SEED = (
    b"# /etc/exim4/update-exim4.conf.conf\n"
    b"#\n"
    b"# Edit this file and /etc/mail/aliases if you need to. If you change this\n"
    b"# file you should run update-exim4.conf(8).\n"
    b"dc_eximconfig_configtype='local'\n"
    b"dc_other_hostnames='example.com'\n"
    b"dc_local_interfaces='127.0.0.1 ; ::1'\n"
    b"dc_readhost=''\n"
    b"dc_relay_domains=''\n"
    b"dc_minimaldns='false'\n"
    b"dc_relay_nets=''\n"
    b"dc_smarthost=''\n"
    b"CFILEMODE='644'\n"
    b"dc_use_split_config='false'\n"
    b"dc_hide_mailname=''\n"
    b"dc_mailname_in_oh='true'\n"
    b"dc_localdelivery='mail_spool'\n"
)

#: What the two transforms converge on -- one rewritten, one untouched.
UBUNTU_CONVERGED = UBUNTU_SEED.replace(
    b"dc_eximconfig_configtype='local'", b"dc_eximconfig_configtype='internet'"
)

#: The same file once ``primary_hostname`` is set: nothing in Debian's file
#: matches ``^#?\s?primary_hostname``, so the line is appended (D6).
UBUNTU_PRIMARY = UBUNTU_CONVERGED + b"primary_hostname=mail.example.com\n"

#: The RedHat ``/etc/exim/exim.conf``: ``primary_hostname`` present but
#: commented, which the task's ``^#?\s?`` pattern is written to match.
REDHAT_SEED = (
    b"# Exim configuration file for RHEL -- see /usr/share/doc/exim/README\n"
    b"# primary_hostname = web1.example.com\n"
    b"domainlist local_domains = @\n"
    b"hostlist relay_from_local_server = 127.0.0.1\n"
    b"acl_smtp_rcpt = acl_check_rcpt\n"
)

#: The one edit ``primary_hostname`` makes: the comment is replaced in place.
REDHAT_PRIMARY = REDHAT_SEED.replace(
    b"# primary_hostname = web1.example.com",
    b"primary_hostname=mail.example.com",
)


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A three-host inventory: one Ubuntu, one RedHat, one Alpine to be skipped.

    The role variables ride on each entry's ``roles`` mapping under ``"exim"``,
    written with the model's bare field names -- which is exactly upstream's
    ``exim_<field>`` shape, and what
    ``resolve_vars(EximVars, "exim", inventory)`` binds, so a test changes a
    variable the way an operator does. The base entries exercise the defaults
    path; upstream has no Alpine support, so Alpine is the off-target family (D1).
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
            "roles": {"exim": dict(roles)},
        },
        {
            "host": "rocky",
            "family": "RedHat",
            "connection": {
                "address": "192.0.2.11",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "roles": {"exim": dict(roles)},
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
    path: str,
    package: str,
    content: bytes,
    mode: int = 644,
    installed: bool = False,
) -> None:
    """Pre-state: a stock machine whose exim may or may not be installed.

    The configuration file is seeded as the package's post-install state (the
    simulation installs names, not payloads), at the mode the role asserts unless
    a test asks for drift. Both the path and the package name come from the
    caller's family row, because that is the role's own per-family data (D2).
    """
    host.remote_files = {path: content}
    host.existing_files = {path}
    host.file_stats = {
        path: {
            "user": "root",
            "group": "root",
            "mode": mode,
            "size": len(content),
        }
    }
    host.apt_packages = {package: []} if installed else {}
    host.packages = {package: []} if installed else {}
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

    The Ubuntu entry takes the Debian seed and path, the RedHat entry the EL ones,
    so an off-target Alpine host keeps its stock empty stores and an accidental
    request on it is caught by the untouched-store assertions.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        family = entry["family"]
        if family in FAMILIES:
            profile = FAMILIES[family]
            content = UBUNTU_SEED if family == "Ubuntu" else REDHAT_SEED
            seed(
                host,
                path=profile.config_file,
                package=profile.package,
                content=content,
                mode=mode,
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
    v = resolve_vars(EximVars, "exim", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(inventory, exim(v), host_factory=factory, dry=dry)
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


def config_of(host: SimulatedHost, path: str) -> bytes:
    """What the role left in the family's configuration file."""
    return host.remote_files[path]


# --- the pure lineinfile mapping (D3) -----------------------------------------


def test_regexp_and_line_are_the_upstream_patterns():
    """The two ``dc_*`` items verbatim, and the quoted Debian value form."""
    assert directive_regexp("dc_localdelivery") == "^dc_localdelivery"
    assert (
        directive_line("dc_eximconfig_configtype", "internet")
        == "dc_eximconfig_configtype='internet'"
    )
    assert PRIMARY_REGEXP == r"^#?\s?primary_hostname"
    assert primary_line("mail.example.com") == "primary_hostname=mail.example.com"


def test_transform_replaces_the_last_match_only():
    """Ansible keeps the LAST regexp match, so earlier ones survive."""
    transform = lineinfile_transform(
        directive_regexp("dc_localdelivery"), "dc_localdelivery='mail_spool'"
    )
    text = "dc_localdelivery='maildir'\nCFILEMODE='644'\ndc_localdelivery='maildir'\n"
    assert transform(text) == (
        "dc_localdelivery='maildir'\nCFILEMODE='644'\ndc_localdelivery='mail_spool'\n"
    )


def test_dc_pattern_leaves_a_commented_key_alone():
    """``^dc_...`` is anchored at the name, so a comment is not a match."""
    transform = lineinfile_transform(
        directive_regexp("dc_eximconfig_configtype"),
        "dc_eximconfig_configtype='internet'",
    )
    text = "#dc_eximconfig_configtype='local'\ndc_smarthost=''\n"
    assert transform(text) == text + "dc_eximconfig_configtype='internet'\n"


def test_primary_pattern_uncomments_the_directive_in_place():
    """``^#?\\s?primary_hostname`` matches a commented line, so it is replaced.

    This is the loose pattern's whole point -- the stock EL file ships the line
    commented out, and an append would have left Exim reading the comment.
    """
    transform = lineinfile_transform(PRIMARY_REGEXP, primary_line("mail.example.com"))
    text = "# primary_hostname = web1.example.com\ndomainlist local_domains = @\n"
    assert transform(text) == (
        "primary_hostname=mail.example.com\ndomainlist local_domains = @\n"
    )


def test_transform_of_an_absent_file_produces_the_line():
    """``transform(None)`` -- the file is not there (D7 relies on the install)."""
    transform = lineinfile_transform(
        directive_regexp("dc_localdelivery"), "dc_localdelivery='mail_spool'"
    )
    assert transform(None) == "dc_localdelivery='mail_spool'\n"


def test_transform_is_a_fixpoint():
    """The contract ``files.transform`` requires: applying it twice changes nothing."""
    cases = (
        ("", ""),
        ("# primary_hostname = x\n", "# primary_hostname = x\n"),
        ("dc_eximconfig_configtype='local'\ndc_smarthost=''\n", ""),
        ("dc_localdelivery='maildir'\ndc_localdelivery='mail_spool'", ""),
    )
    edits = (
        (directive_regexp("dc_eximconfig_configtype"), "dc_eximconfig_configtype='internet'"),
        (directive_regexp("dc_localdelivery"), "dc_localdelivery='mail_spool'"),
        (PRIMARY_REGEXP, "primary_hostname=mail.example.com"),
    )
    for regexp, line in edits:
        transform = lineinfile_transform(regexp, line)
        for text, _expected in cases:
            once = transform(text)
            assert transform(once) == once, (regexp, text)


def test_transform_writes_nothing_when_already_set():
    """The exact-line case: text returned verbatim, no trailing-newline churn."""
    transform = lineinfile_transform(
        directive_regexp("dc_eximconfig_configtype"),
        "dc_eximconfig_configtype='internet'",
    )
    assert (
        transform("dc_eximconfig_configtype='internet'")
        == "dc_eximconfig_configtype='internet'"
    )
    assert (
        transform("dc_eximconfig_configtype='internet'\n")
        == "dc_eximconfig_configtype='internet'\n"
    )


def test_config_names_are_per_directive_and_notifying():
    """D3's naming: each item is named for the directive it edits."""
    assert [config_name(directive) for directive in DEBIAN_DIRECTIVES] == [
        "Configure exim (dc_eximconfig_configtype).",
        "Configure exim (dc_localdelivery).",
    ]
    plan = configure_plan(EximVars(), "Ubuntu")
    # The two edits and their shared mode companion; the install and service
    # names stay out (D9) -- upstream gives neither task a ``notify``.
    assert notifying_names(plan) == (
        "Configure exim (dc_eximconfig_configtype).",
        "Configure exim (dc_localdelivery).",
        MODE_NAME,
    )
    assert INSTALL_NAME not in notifying_names(plan)
    assert SERVICE_NAME not in notifying_names(plan)


# --- the variables ------------------------------------------------------------


def test_vars_defaults_are_upstream_defaults():
    """``defaults/main.yml``, verbatim."""
    v = EximVars()
    assert v.dc_eximconfig_configtype == "internet"
    assert v.dc_localdelivery == "mail_spool"
    assert v.primary_hostname == ""


def test_vars_reject_an_unknown_field():
    """``extra="forbid"``: a typoed role-mapping key fails, never silences."""
    with pytest.raises(ValidationError):
        EximVars(dc_localdelvery="mail_spool")


def test_vars_hold_no_family_data():
    """D2: the package, unit and file paths are ``vars/<family>.yml``, not fields."""
    with pytest.raises(ValidationError):
        EximVars(package="exim4")
    with pytest.raises(ValidationError):
        EximVars(config_file="/etc/exim4/update-exim4.conf.conf")


def test_vars_are_frozen():
    v = EximVars()
    with pytest.raises(ValidationError):
        v.primary_hostname = "mail.example.com"


def _host(entry: dict[str, Any]) -> SimulatedHost:
    """One simulated host, unbuilt stores and all."""
    return SimulatedHost.from_inventory(entry)


def test_resolve_vars_binds_the_exim_mapping_per_host():
    """An operator override reaches exactly the host that carries it."""
    inventory = make_inventory()
    inventory[1]["roles"]["exim"] = {"primary_hostname": "mail.example.com"}
    v = resolve_vars(EximVars, "exim", inventory)

    assert v.for_host(_host(inventory[0])).primary_hostname == ""
    assert v.for_host(_host(inventory[1])).primary_hostname == "mail.example.com"


def test_resolve_vars_rejects_a_typoed_role_key():
    inventory = make_inventory(dc_eximconfig_type="internet")
    with pytest.raises(RoleVarsError):
        resolve_vars(EximVars, "exim", inventory)


# --- the family table (D1, D2, D5) --------------------------------------------


def test_families_are_exactly_the_two_upstream_runs():
    """Ubuntu and RedHat -- and reemote has no ``Debian`` family to add (D1)."""
    assert tuple(FAMILIES) == ("Ubuntu", "RedHat")


def test_plan_is_the_family_vars_file():
    """``vars/Debian.yml`` and ``vars/RedHat.yml``, frozen (D2)."""
    ubuntu = configure_plan(EximVars(), "Ubuntu")
    rocky = configure_plan(EximVars(), "RedHat")

    assert ubuntu.installer is apt.packages
    assert rocky.installer is dnf.packages
    assert (ubuntu.package, ubuntu.daemon) == ("exim4", "exim4")
    assert (rocky.package, rocky.daemon) == ("exim", "exim")
    assert ubuntu.config_file == "/etc/exim4/update-exim4.conf.conf"
    assert rocky.config_file == "/etc/exim/exim.conf"


def test_redhat_plan_has_no_dc_edits_and_nothing_notifying():
    """D5: the loop is Debian-only, so the EL plan notifies nobody by default."""
    rocky = configure_plan(EximVars(), "RedHat")
    ubuntu = configure_plan(EximVars(), "Ubuntu")

    assert [directive for directive, _ in rocky.edits] == []
    assert [directive for directive, _ in ubuntu.edits] == list(DEBIAN_DIRECTIVES)
    assert notifying_names(rocky) == ()


def test_primary_hostname_edit_follows_the_dc_pair():
    """D6: the conditional task is the third item, after the family's own pair."""
    plan = configure_plan(
        EximVars(primary_hostname="mail.example.com"), "Ubuntu"
    )
    assert [directive for directive, _ in plan.edits] == [
        *DEBIAN_DIRECTIVES,
        PRIMARY_DIRECTIVE,
    ]
    assert notifying_names(plan) == (
        "Configure exim (dc_eximconfig_configtype).",
        "Configure exim (dc_localdelivery).",
        "Configure exim (primary_hostname).",
        MODE_NAME,
    )


def test_the_primary_gate_is_emptiness_not_blankness():
    """``| length > 0``, literally: a blank-but-non-empty value still edits."""
    assert configure_plan(EximVars(primary_hostname=""), "RedHat").edits == ()
    plan = configure_plan(EximVars(primary_hostname=" "), "RedHat")
    directive, transform = plan.edits[0]
    assert directive == PRIMARY_DIRECTIVE
    assert transform("primary_hostname = web1\n") == "primary_hostname= \n"


# --- the fresh stream ---------------------------------------------------------


async def test_ubuntu_first_pass_installs_configures_and_notifies():
    """The golden path: five requests, one checkpoint, one restart."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert request_names(report, "ubuntu") == [
        INSTALL_NAME,
        "Configure exim (dc_eximconfig_configtype).",
        "Configure exim (dc_localdelivery).",
        MODE_NAME,
        SERVICE_NAME,
        UBUNTU_HANDLER,
    ]
    assert waves(report, "ubuntu") == [0, 1]
    assert barrier_kinds(report, "ubuntu") == ["checkpoint:configure done"]

    # The Debian answer: ``configtype`` rewritten, ``localdelivery`` already
    # right, so only one of the two transforms writes.
    assert "exim4" in host.apt_packages
    assert config_of(host, UBUNTU_CONFIG) == UBUNTU_CONVERGED
    assert host.file_stats[UBUNTU_CONFIG]["mode"] == 644
    assert host.services["exim4.service"] == "active"
    assert host.enabled_services == {"exim4.service"}

    assert not entry_named(report, MODE_NAME).changed
    assert not entry_named(
        report, "Configure exim (dc_localdelivery)."
    ).changed
    assert [
        entry.name for entry in changed_entries(report) if entry.host == "ubuntu"
    ] == [
        INSTALL_NAME,
        "Configure exim (dc_eximconfig_configtype).",
        SERVICE_NAME,
        UBUNTU_HANDLER,
    ]


async def test_redhat_first_pass_has_no_edit_and_no_handler_wave():
    """D5's shape claim: a fresh EL host changes two requests and restarts nothing."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    assert request_names(report, "rocky") == [INSTALL_NAME, SERVICE_NAME]
    assert waves(report, "rocky") == [0]
    assert barrier_kinds(report, "rocky") == ["checkpoint:configure done"]
    assert not has_entry(report, REDHAT_HANDLER, "rocky")
    assert request(report, INSTALL_NAME, "rocky").func is dnf.packages
    assert request(report, INSTALL_NAME, "rocky").kwargs == {"packages": ("exim",)}
    assert "exim" in host.packages

    # The stock file is untouched: no ``dc_*`` edit exists on this family.
    assert config_of(host, REDHAT_CONFIG) == REDHAT_SEED
    assert [
        entry.name for entry in changed_entries(report) if entry.host == "rocky"
    ] == [INSTALL_NAME, SERVICE_NAME]


async def test_primary_hostname_gives_red_hat_a_notifying_edit_and_a_restart():
    """The same role, two families, three paths and two unit names (D2, D6)."""
    inventory = make_inventory(primary_hostname="mail.example.com")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    assert request_names(report, "rocky") == [
        INSTALL_NAME,
        "Configure exim (primary_hostname).",
        MODE_NAME,
        SERVICE_NAME,
        REDHAT_HANDLER,
    ]
    assert waves(report, "rocky") == [0, 1]
    assert config_of(host, REDHAT_CONFIG) == REDHAT_PRIMARY
    assert host.services["exim.service"] == "active"
    assert host.enabled_services == {"exim.service"}

    # Ubuntu takes the same variable as a third line in its own file.
    assert request_names(report, "ubuntu") == [
        INSTALL_NAME,
        "Configure exim (dc_eximconfig_configtype).",
        "Configure exim (dc_localdelivery).",
        "Configure exim (primary_hostname).",
        MODE_NAME,
        SERVICE_NAME,
        UBUNTU_HANDLER,
    ]
    assert config_of(hosts["ubuntu"], UBUNTU_CONFIG) == UBUNTU_PRIMARY
    assert entry_named(report, "Configure exim (primary_hostname).").changed


async def test_every_request_elevates_and_names_the_family_file():
    """``sudo`` on every request, and the path/mode the tasks asserted."""
    inventory = make_inventory(primary_hostname="mail.example.com")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    for host, path in (("ubuntu", UBUNTU_CONFIG), ("rocky", REDHAT_CONFIG)):
        for name in (INSTALL_NAME, MODE_NAME, SERVICE_NAME):
            assert request(report, name, host).sudo, (host, name)
        edit = request(report, "Configure exim (primary_hostname).", host)
        assert edit.func is files.transform
        assert edit.sudo
        assert edit.kwargs["path"] == path
        assert edit.kwargs["mode"] == "0644"
        mode = request(report, MODE_NAME, host)
        assert mode.func is files.file
        assert mode.kwargs["path"] == path
        assert mode.kwargs["mode"] == "0644"

    assert request(report, INSTALL_NAME).func is apt.packages
    assert request(report, SERVICE_NAME).func is systemd.service


async def test_service_request_is_the_task_literals():
    """``state: started``/``enabled: True`` -- no verb flags, no invented knob (D8)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    kwargs = request(report, SERVICE_NAME).kwargs
    rocky_kwargs = request(report, SERVICE_NAME, "rocky").kwargs

    assert kwargs == {"service": "exim4", "running": True, "enabled": True}
    assert rocky_kwargs["service"] == "exim"
    assert "restarted" not in kwargs
    assert "reloaded" not in kwargs


# --- the notification channel (D4, D9) ---------------------------------------


async def test_install_change_alone_does_not_restart():
    """Upstream's package task has no ``notify``, so an install-only pass is quiet.

    The config file is already at the fixpoint, so nothing notifies -- not even
    the fact that a package landed, and not even though the checkpoint line still
    counts the install's host as changed.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory, installed=False)
    hosts["ubuntu"].remote_files[UBUNTU_CONFIG] = UBUNTU_CONVERGED
    hosts["rocky"].remote_files[REDHAT_CONFIG] = REDHAT_SEED

    report = await run_role(inventory, hosts)
    assert entry_named(report, INSTALL_NAME).changed
    assert not has_entry(report, UBUNTU_HANDLER)
    assert not has_entry(report, REDHAT_HANDLER, "rocky")


async def test_mode_drift_alone_notifies_and_converges():
    """The paired ``files.file`` request: content stays, mode converges (D4).

    A mode-only drift is not a content change, so no transform writes -- but both
    Ansible tasks asserted ``mode: 0644``, and their ``check_file_attrs`` counted
    this as ``changed`` and queued the handler. That is why the companion is a
    notifying name, and why RedHat gets one too once an edit exists.
    """
    inventory = make_inventory(primary_hostname="mail.example.com")
    hosts = make_hosts(inventory, mode=600)
    hosts["ubuntu"].remote_files[UBUNTU_CONFIG] = UBUNTU_PRIMARY
    hosts["rocky"].remote_files[REDHAT_CONFIG] = REDHAT_PRIMARY

    report = await run_role(inventory, hosts)
    assert entry_named(report, MODE_NAME).changed
    assert hosts["ubuntu"].file_stats[UBUNTU_CONFIG]["mode"] == 644
    assert hosts["rocky"].file_stats[REDHAT_CONFIG]["mode"] == 644
    assert has_entry(report, REDHAT_HANDLER, "rocky")
    assert [
        entry.name for entry in changed_entries(report) if entry.host == "ubuntu"
    ] == [INSTALL_NAME, MODE_NAME, SERVICE_NAME, UBUNTU_HANDLER]

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_second_dc_key_alone_notifies():
    """One directive moving is enough to queue the handler (D9).

    The stock file's ``configtype`` already answers ``internet``, so only
    ``dc_localdelivery`` differs -- and that single edit restarts Exim.
    """
    inventory = make_inventory(dc_localdelivery="maildir")
    hosts = make_hosts(inventory)
    hosts["ubuntu"].remote_files[UBUNTU_CONFIG] = UBUNTU_SEED.replace(
        b"dc_eximconfig_configtype='local'", b"dc_eximconfig_configtype='internet'"
    )
    report = await run_role(inventory, hosts)

    assert not entry_named(report, "Configure exim (dc_eximconfig_configtype).").changed
    assert entry_named(report, "Configure exim (dc_localdelivery).").changed
    assert has_entry(report, UBUNTU_HANDLER)
    assert config_of(hosts["ubuntu"], UBUNTU_CONFIG) == UBUNTU_CONVERGED.replace(
        b"dc_localdelivery='mail_spool'", b"dc_localdelivery='maildir'"
    )


# --- convergence and the transport surface ------------------------------------


async def test_second_pass_is_one_wave_and_changes_nothing():
    """The structural claim: 2 waves fresh, 1 converged, both families."""
    inventory = make_inventory(primary_hostname="mail.example.com")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    second = await run_role(inventory, hosts)
    for name, handler in (("ubuntu", UBUNTU_HANDLER), ("rocky", REDHAT_HANDLER)):
        assert waves(second, name) == [0], name
        assert barrier_kinds(second, name) == ["checkpoint:configure done"], name
        assert not has_entry(second, handler, name), name
    assert changed_entries(second) == []
    assert config_of(hosts["ubuntu"], UBUNTU_CONFIG) == UBUNTU_PRIMARY
    assert config_of(hosts["rocky"], REDHAT_CONFIG) == REDHAT_PRIMARY


async def test_the_role_runs_no_shell_command_at_all():
    """Zero ``act`` barriers, proven against the transport rather than the report.

    Exim's play holds no probe, so the role's stream has no ``fact`` and no
    ``act`` either -- the checkpoint is its only barrier, and it needs no host
    contact at all.
    """
    inventory = make_inventory(primary_hostname="mail.example.com")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    await run_role(inventory, hosts)

    assert hosts["ubuntu"].ran_shells == []
    assert hosts["rocky"].ran_shells == []
    assert hosts["db1"].ran_shells == []


async def test_alpine_host_emits_nothing_at_all():
    """D1's guard: no requests, no barriers, no log lines, no untouched-store drift."""
    inventory = make_inventory(primary_hostname="mail.example.com")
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


async def test_dry_preview_parks_at_the_checkpoint():
    """One wave deep per family: the planned requests, nothing applied."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    tree = report.tree(show_commands=True)
    assert "barrier: configure done → unknown until run" in tree
    assert waves(report, "ubuntu") == [0]
    assert request_names(report, "ubuntu") == [
        INSTALL_NAME,
        "Configure exim (dc_eximconfig_configtype).",
        "Configure exim (dc_localdelivery).",
        MODE_NAME,
        SERVICE_NAME,
    ]
    assert request_names(report, "rocky") == [INSTALL_NAME, SERVICE_NAME]
    # Preview only: no package installed, no file rewritten, no unit started.
    assert hosts["ubuntu"].apt_packages == {}
    assert config_of(hosts["ubuntu"], UBUNTU_CONFIG) == UBUNTU_SEED
    assert hosts["ubuntu"].services == {}
    assert not has_entry(report, UBUNTU_HANDLER)
    assert not has_entry(report, REDHAT_HANDLER, "rocky")


# --- the documented deviations -------------------------------------------------


async def test_missing_configuration_file_is_created_with_the_role_lines():
    """D7: the role writes where ``lineinfile``'s ``create: no`` would have skipped."""
    inventory = make_inventory(primary_hostname="mail.example.com")
    hosts = make_hosts(inventory, installed=True)
    for name in ("ubuntu", "rocky"):
        hosts[name].remote_files = {}
        hosts[name].existing_files = set()
        hosts[name].file_stats = {}

    report = await run_role(inventory, hosts)
    interfaces = request(report, "Configure exim (dc_eximconfig_configtype).")
    primary = request(report, "Configure exim (primary_hostname).", "rocky")

    assert interfaces.kwargs["transform"](None) == (
        "dc_eximconfig_configtype='internet'\n"
    )
    assert primary.kwargs["transform"](None) == (
        "primary_hostname=mail.example.com\n"
    )
    assert config_of(hosts["ubuntu"], UBUNTU_CONFIG) == (
        b"dc_eximconfig_configtype='internet'\n"
        b"dc_localdelivery='mail_spool'\n"
        b"primary_hostname=mail.example.com\n"
    )
    assert config_of(hosts["rocky"], REDHAT_CONFIG) == (
        b"primary_hostname=mail.example.com\n"
    )
    assert hosts["ubuntu"].file_stats[UBUNTU_CONFIG]["mode"] == 644

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_dc_variables_are_ignored_on_red_hat():
    """D5's faithful half: changing a Debian-only key moves nothing on EL."""
    inventory = make_inventory(dc_eximconfig_configtype="local")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert config_of(hosts["rocky"], REDHAT_CONFIG) == REDHAT_SEED
    assert not has_entry(report, MODE_NAME, "rocky")
    assert request_names(report, "rocky") == [INSTALL_NAME, SERVICE_NAME]
    # Ubuntu takes it as the first line's value.
    assert b"dc_eximconfig_configtype='local'\n" in config_of(
        hosts["ubuntu"], UBUNTU_CONFIG
    )


async def test_primary_hostname_reaches_the_family_file_only():
    """D6's oddity, faithfully: on Debian the line lands in ``update-exim4.conf.conf``.

    The role names one file per family, so the task writes there on both -- and
    Debian's own reader recognizes the ``dc_*`` keys, not this one. Upstream
    behaves the same way; the role reproduces the target rather than fixing it.
    """
    inventory = make_inventory(primary_hostname="mail.example.com")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    assert config_of(hosts["ubuntu"], UBUNTU_CONFIG).endswith(
        b"primary_hostname=mail.example.com\n"
    )
    assert REDHAT_PRIMARY.startswith(b"# Exim configuration file for RHEL")


async def test_every_log_name_the_role_emits_is_upstreams():
    """The tree reads as the play did: task names, per directive, plus one handler."""
    inventory = make_inventory(primary_hostname="mail.example.com")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    names = {entry.name for entry in report.merged().log if entry.host == "ubuntu"}

    assert names == {
        INSTALL_NAME,
        "Configure exim (dc_eximconfig_configtype).",
        "Configure exim (dc_localdelivery).",
        "Configure exim (primary_hostname).",
        MODE_NAME,
        SERVICE_NAME,
        UBUNTU_HANDLER,
    }
    assert INSTALL_NAME == "Ensure exim is installed."
    assert SERVICE_NAME == "Ensure exim is running."


# --- the pinned trees ---------------------------------------------------------

# Captured verbatim from a real simulated run of this module's own harness, on a
# one-host inventory (``docs/roles/exim.md`` §7 quotes them). Ubuntu is the two
# wave shape: five requests, the checkpoint, then the handler it selected. RedHat
# is the one wave shape -- the checkpoint line still counts the changed install,
# but no notifying name moved, so no handler request is ever built (D5, D9).

UBUNTU_FIRST_PASS_TREE = """(root)
  wave 0
    ubuntu: Ensure exim is installed. [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install exim4
    ubuntu: Configure exim (dc_eximconfig_configtype). [changed: content /etc/exim4/update-exim4.conf.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-7152fd3ee586c545/content
        $ sudo sh -c 'mkdir -p /etc/exim4 && cp /tmp/reemote-install-7152fd3ee586c545/content /etc/exim4/update-exim4.conf.conf && chmod 644 /etc/exim4/update-exim4.conf.conf && rm -rf /tmp/reemote-install-7152fd3ee586c545'
    ubuntu: Configure exim (dc_localdelivery). [no change: content already up to date (/etc/exim4/update-exim4.conf.conf)]
    ubuntu: Ensure exim configuration mode. [no change: file /etc/exim4/update-exim4.conf.conf already exists]
    ubuntu: Ensure exim is running.  [changed: exim4.service not running (None), will start; exim4.service not enabled, will enable]
        $ sudo systemctl start exim4.service
        $ sudo systemctl enable exim4.service
    barrier: configure done → 1 host notified
  wave 1
    ubuntu: Restart exim4 (handler)  [changed: exim4.service already running; exim4.service will restart]
        $ sudo systemctl restart exim4.service"""

UBUNTU_CONVERGED_TREE = """(root)
  wave 0
    ubuntu: Ensure exim is installed. [no change: all packages present]
    ubuntu: Configure exim (dc_eximconfig_configtype). [no change: content already up to date (/etc/exim4/update-exim4.conf.conf)]
    ubuntu: Configure exim (dc_localdelivery). [no change: content already up to date (/etc/exim4/update-exim4.conf.conf)]
    ubuntu: Ensure exim configuration mode. [no change: file /etc/exim4/update-exim4.conf.conf already exists]
    ubuntu: Ensure exim is running.  [no change: exim4.service already running; exim4.service already enabled]
    barrier: configure done → 0 hosts notified"""

ROCKY_FIRST_PASS_TREE = """(root)
  wave 0
    rocky: Ensure exim is installed. [changed: 1 package(s) to install]
        $ sudo dnf install -y exim
    rocky: Ensure exim is running.  [changed: exim.service not running (None), will start; exim.service not enabled, will enable]
        $ sudo systemctl start exim.service
        $ sudo systemctl enable exim.service
    barrier: configure done → 1 host notified"""

ROCKY_CONVERGED_TREE = """(root)
  wave 0
    rocky: Ensure exim is installed. [no change: all packages present]
    rocky: Ensure exim is running.  [no change: exim.service already running; exim.service already enabled]
    barrier: configure done → 0 hosts notified"""

ROCKY_PRIMARY_FIRST_PASS_TREE = """(root)
  wave 0
    rocky: Ensure exim is installed. [changed: 1 package(s) to install]
        $ sudo dnf install -y exim
    rocky: Configure exim (primary_hostname). [changed: content /etc/exim/exim.conf differs, will install]
        $ scp <files install> -> /tmp/reemote-install-bce03a4af93a3649/content
        $ sudo sh -c 'mkdir -p /etc/exim && cp /tmp/reemote-install-bce03a4af93a3649/content /etc/exim/exim.conf && chmod 644 /etc/exim/exim.conf && rm -rf /tmp/reemote-install-bce03a4af93a3649'
    rocky: Ensure exim configuration mode. [no change: file /etc/exim/exim.conf already exists]
    rocky: Ensure exim is running.  [changed: exim.service not running (None), will start; exim.service not enabled, will enable]
        $ sudo systemctl start exim.service
        $ sudo systemctl enable exim.service
    barrier: configure done → 1 host notified
  wave 1
    rocky: Restart exim (handler)   [changed: exim.service already running; exim.service will restart]
        $ sudo systemctl restart exim.service"""


def _single_host(host: str) -> tuple[list[dict[str, Any]], dict[str, SimulatedHost]]:
    """One family's inventory entry, so the tree prints one host's lines."""
    inventory = [entry for entry in make_inventory() if entry["host"] == host]
    return inventory, make_hosts(inventory)


async def test_ubuntu_tree_snapshot():
    """The Ubuntu stream, pinned: five requests, one checkpoint, one restart."""
    inventory, hosts = _single_host("ubuntu")
    first = await run_role(inventory, hosts)

    assert first.tree(show_commands=True) == UBUNTU_FIRST_PASS_TREE
    assert waves(first, "ubuntu") == [0, 1]

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == UBUNTU_CONVERGED_TREE
    assert waves(second, "ubuntu") == [0]
    assert changed_entries(second) == []


async def test_rocky_tree_snapshot():
    """The RedHat stream: no edit at all, so no handler wave even when fresh."""
    inventory, hosts = _single_host("rocky")
    first = await run_role(inventory, hosts)

    assert first.tree(show_commands=True) == ROCKY_FIRST_PASS_TREE
    assert waves(first, "rocky") == [0]

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == ROCKY_CONVERGED_TREE
    assert waves(second, "rocky") == [0]
    assert changed_entries(second) == []


async def test_rocky_primary_tree_snapshot():
    """``primary_hostname`` on RedHat: the edit, the mode, and the restart."""
    inventory, hosts = _single_host("rocky")
    for entry in inventory:
        entry["roles"]["exim"] = {"primary_hostname": "mail.example.com"}
    first = await run_role(inventory, hosts)

    assert first.tree(show_commands=True) == ROCKY_PRIMARY_FIRST_PASS_TREE
    assert waves(first, "rocky") == [0, 1]

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert waves(second, "rocky") == [0]
