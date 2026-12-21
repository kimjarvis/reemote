# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``fail2ban`` role.

Like ``tests/roles/test_apache.py``, the role is imported as library code and
replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, fail2ban(v), host_factory=...)``. The two claims the
migration makes, pinned here:

* **convergence** -- a second pass over the same persistent hosts reports no
  change anywhere: the ini writes are content-idempotent, the paired
  ``files.file`` requests find mode 0640 already set, the service task finds
  fail2ban active and enabled, and the checkpoint therefore notifies nobody,
  so the handler wave holds nothing.
* **handler gating** -- ``Restart fail2ban (handler)`` exists only on the pass
  whose ``checkpoint("configure done")`` found a changed notifying request.
  The auth-log request and the service task carry no ``notify`` in the role,
  so a mode drift on ``/var/log/auth.log`` changes the host but does *not*
  queue the restart (D6).

The barrier shape is the other half of the picture: with the default
``sender`` the body parks on one ``fact(Fqdn)`` barrier before any request
(D2), so a first pass runs three waves; with ``sender`` set the fact barrier
disappears and the stream is two waves. ``dry`` previews park on the first
barrier they meet and apply nothing.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.roles import ActionSetting, Fail2banVars, IniSetting, fail2ban
from reemote.roles.fail2ban import (
    ACTION_DIR,
    AUTH_LOG,
    FAIL2BAN_LOCAL,
    JAIL_LOCAL,
    REDHAT_PACKAGES,
    SERVICE,
    UBUNTU_PACKAGES,
    Fail2banPlan,
    IniWrite,
    configure_plan,
    ini_name,
    mode_name,
    notifying_names,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from tests.simulated_host import SimulatedHost

#: The sender the simulated host's ``os_fqdn`` seam answers with, and the
#: sender string the role derives from it when none is configured (D2).
FQDN = "my-host.net"
DERIVED_SENDER = f"root@{FQDN}"

INI_NAMES = (
    f"Configure {FAIL2BAN_LOCAL} [Definition] loglevel",
    f"Configure {FAIL2BAN_LOCAL} [Definition] logtarget",
    f"Configure {JAIL_LOCAL} [DEFAULT] ignoreself",
    f"Configure {JAIL_LOCAL} [DEFAULT] ignoreip",
    f"Configure {JAIL_LOCAL} [DEFAULT] bantime",
    f"Configure {JAIL_LOCAL} [DEFAULT] findtime",
    f"Configure {JAIL_LOCAL} [DEFAULT] maxretry",
    f"Configure {JAIL_LOCAL} [DEFAULT] destemail",
    f"Configure {JAIL_LOCAL} [DEFAULT] sender",
)
MODE_NAMES = (
    f"Set {FAIL2BAN_LOCAL} mode",
    f"Set {JAIL_LOCAL} mode",
)
#: The full request stream of a default-vars pass, in the role's task order.
#: The auth-log and service tasks are in the stream but notify nothing, so
#: their names are deliberately *not* in ``notifying_names``.
CONFIGURE_NAMES = (*INI_NAMES, *MODE_NAMES, "Ensure auth log file")
SERVICE_NAME = "Ensure fail2ban is started and enabled"
HANDLER_NAME = "Restart fail2ban (handler)"

#: The exact ``fail2ban.local`` body of a default-vars host, spaced like
#: Ansible's ``ini_file`` renders it (``ini_option``'s default).
FAIL2BAN_LOCAL_TEXT = (
    "[Definition]\n"
    "loglevel = INFO\n"
    "logtarget = /var/log/fail2ban.log\n"
)
JAIL_LOCAL_TEXT = (
    "[DEFAULT]\n"
    "ignoreself = true\n"
    "ignoreip = 127.0.0.1/8 ::1\n"
    "bantime = 600\n"
    "findtime = 600\n"
    "maxretry = 5\n"
    "destemail = root@localhost\n"
    f"sender = {DERIVED_SENDER}\n"
)


def make_inventory(family: str = "Ubuntu", **overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one *family* target, one Alpine host to be skipped.

    Role variables ride on the entry's ``roles`` mapping under ``"fail2ban"``
    with the model's bare field names, which is what
    ``resolve_vars(Fail2banVars, "fail2ban", inventory)`` binds. The base entry
    carries no overrides at all -- the defaults are the role's interesting
    path -- and the skipped host is Alpine, the third family.
    """
    entry: dict[str, Any] = {
        "host": family.lower(),
        "family": family,
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"fail2ban": dict(overrides)},
    }
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
        },
    ]


def make_hosts(inventory: list[dict[str, Any]]) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts.

    No seeding: the role's default path starts from a machine where fail2ban
    is not installed, so every file it manages is created by the run, and an
    untouched store on the Alpine host is what proves the family guard.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts."""
    v = resolve_vars(Fail2banVars, "fail2ban", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, fail2ban(v), host_factory=factory, dry=dry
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
        if record.planned is not None
        and record.planned.request.name == name
        and record.host == host
    )
    return record.planned.request.kwargs


def text(host: SimulatedHost, path: str) -> str:
    """What the role wrote into one managed file."""
    return host.remote_files[path].decode("utf-8")


# --- the variables ------------------------------------------------------------


def test_vars_defaults_match_the_role_defaults():
    """Every ``defaults/main.yml`` value is the model's default (D7)."""
    v = Fail2banVars()
    assert v.loglevel == "INFO"
    assert v.logtarget == "/var/log/fail2ban.log"
    assert v.ignoreself == "true"
    assert v.ignoreip == ("127.0.0.1/8", "::1")
    assert v.bantime == 600
    assert v.findtime == 600
    assert v.maxretry == 5
    assert v.destemail == "root@localhost"
    assert v.sender is None
    assert v.packages is None
    assert v.filterd_path is None


@pytest.mark.parametrize("field", ["loglevel", "ignoreself"])
def test_literal_fields_reject_values_outside_the_assert_sets(field):
    """``assert.yml``'s ``in [...]`` gates became :data:`~typing.Literal` (D8)."""
    bad = "VERBOSE" if field == "loglevel" else "yes"
    with pytest.raises(ValidationError):
        Fail2banVars(**{field: bad})


@pytest.mark.parametrize("bantime", [0, -2])
def test_bantime_rejects_zero_and_below_minus_one(bantime):
    with pytest.raises(ValidationError, match="bantime must be at least -1"):
        Fail2banVars(bantime=bantime)


def test_bantime_accepts_minus_one():
    """``-1`` is fail2ban's infinite ban -- the assert's lower bound."""
    assert Fail2banVars(bantime=-1).bantime == -1


@pytest.mark.parametrize(("field", "value"), [("findtime", 0), ("maxretry", 0)])
def test_findtime_and_maxretry_must_be_positive(field, value):
    with pytest.raises(ValidationError, match="greater than 0"):
        Fail2banVars(**{field: value})


def test_ini_setting_requires_nonempty_section_and_option():
    with pytest.raises(ValidationError, match="non-empty section and option"):
        IniSetting(section="", option="x", value="y")
    with pytest.raises(ValidationError, match="non-empty section and option"):
        IniSetting(section="s", option="", value="y")


def test_action_setting_requires_an_action_name():
    with pytest.raises(ValidationError, match="needs an action name"):
        ActionSetting(section="Init", option="action", action="")


def test_models_are_frozen_and_extra_keys_are_forbidden():
    v = Fail2banVars()
    with pytest.raises(ValidationError):
        v.bantime = 30
    with pytest.raises(ValidationError):
        IniSetting(section="s", option="o", value="v", state="present")


async def test_unknown_role_var_raises_before_any_host_is_contacted():
    """The assert playbook's job happens at inventory resolution (D8)."""
    inventory = make_inventory(bantime="six hundred")
    hosts = make_hosts(inventory)
    with pytest.raises((ValidationError, RoleVarsError)):
        resolve_vars(Fail2banVars, "fail2ban", inventory)
    assert hosts["ubuntu"].ran_shells == []
    assert hosts["ubuntu"].apt_packages == {}


async def test_unknown_var_name_raises_rolevarserror():
    """``extra="forbid"`` turns a mistyped inventory key into an error."""
    inventory = make_inventory(bantimee=600)
    with pytest.raises(RoleVarsError, match="bantimee"):
        resolve_vars(Fail2banVars, "fail2ban", inventory)


async def test_filterd_path_binds_and_does_nothing():
    """The scoped-out copy branch stays inert but still resolves (D9)."""
    inventory = make_inventory(filterd_path="./filters")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)  # no error, no extra requests

    v = resolve_vars(Fail2banVars, "fail2ban", inventory)
    assert v.for_host(hosts["ubuntu"]).filterd_path == "./filters"


# --- the pure helpers ----------------------------------------------------------


def test_configure_plan_orders_base_then_user_and_joins_values():
    """``base + user`` loop order, Jinja renderings done (D3, D7)."""
    v = Fail2banVars(
        configuration=(IniSetting(section="Definition", option="backend", value="polling"),),
        jail_configuration=(IniSetting(section="sshd", option="port", value="2222"),),
        action_configurations=(
            ActionSetting(
                section="Init",
                option="action",
                value="firewallcmd-ipset",
                action="firewallcmd-multiport",
            ),
        ),
    )
    plan = configure_plan(v, DERIVED_SENDER)

    by_path: dict[str, list[tuple[str, str, str]]] = {}
    for write in plan.settings:
        by_path.setdefault(write.path, []).append((write.section, write.option, write.value))

    assert by_path[FAIL2BAN_LOCAL] == [
        ("Definition", "loglevel", "INFO"),
        ("Definition", "logtarget", "/var/log/fail2ban.log"),
        ("Definition", "backend", "polling"),
    ]
    assert by_path[JAIL_LOCAL][:2] == [
        ("DEFAULT", "ignoreself", "true"),
        ("DEFAULT", "ignoreip", "127.0.0.1/8 ::1"),
    ]
    assert ("DEFAULT", "bantime", "600") in by_path[JAIL_LOCAL]
    assert ("DEFAULT", "sender", DERIVED_SENDER) in by_path[JAIL_LOCAL]
    assert by_path[JAIL_LOCAL][-1] == ("sshd", "port", "2222")
    assert by_path[f"{ACTION_DIR}/firewallcmd-multiport.local"] == [
        ("Init", "action", "firewallcmd-ipset")
    ]
    assert plan.paths == (FAIL2BAN_LOCAL, JAIL_LOCAL, f"{ACTION_DIR}/firewallcmd-multiport.local")


def test_configure_plan_last_write_wins_repeated_option():
    """A user item repeating a base option appends after it, as the role's loops did."""
    v = Fail2banVars(
        configuration=(IniSetting(section="Definition", option="loglevel", value="DEBUG"),),
    )
    plan = configure_plan(v, "root@example.net")
    loglevels = [w for w in plan.settings if w.option == "loglevel"]
    assert [(w.section, w.value) for w in loglevels] == [("Definition", "INFO"), ("Definition", "DEBUG")]


def test_notifying_names_cover_ini_and_mode_but_not_install_auth_or_service():
    """The handler gate mirrors the role's ``notify:`` fields (D4, D6)."""
    plan = configure_plan(Fail2banVars(), DERIVED_SENDER)
    names = notifying_names(plan)
    assert set(INI_NAMES) <= set(names)
    assert set(MODE_NAMES) <= set(names)
    assert "Install fail2ban" not in names
    assert "Ensure auth log file" not in names
    assert SERVICE_NAME not in names
    assert HANDLER_NAME not in names
    assert len(names) == len(plan.settings) + len(plan.paths)


def test_ini_and_mode_names_are_stable_per_write():
    """The request names are the notification channel; they must not drift."""
    write = IniWrite(FAIL2BAN_LOCAL, "Definition", "loglevel", "INFO")
    assert ini_name(write) == f"Configure {FAIL2BAN_LOCAL} [Definition] loglevel"
    assert mode_name(JAIL_LOCAL) == f"Set {JAIL_LOCAL} mode"
    assert Fail2banPlan(settings=(), paths=()).paths == ()


# --- the first pass deploys the role -------------------------------------------


async def test_first_pass_installs_configures_and_restarts():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert request_kwargs(report, "Install fail2ban")["packages"] == UBUNTU_PACKAGES
    assert "fail2ban" in host.apt_packages

    # The two managed files carry the base lists, spaced like ini_file renders,
    # at the role's 0640.
    assert text(host, FAIL2BAN_LOCAL) == FAIL2BAN_LOCAL_TEXT
    assert text(host, JAIL_LOCAL) == JAIL_LOCAL_TEXT
    assert host.file_stats[FAIL2BAN_LOCAL]["mode"] == 640
    assert host.file_stats[JAIL_LOCAL]["mode"] == 640

    # The touch-if-absent became a fact-gated file request (D5).
    assert AUTH_LOG in host.existing_files
    assert host.file_stats[AUTH_LOG]["mode"] == 640

    # The service task started and enabled the unit; the handler restarted it.
    assert host.services[f"{SERVICE}.service"] == "active"
    assert f"{SERVICE}.service" in host.enabled_services
    assert entry_named(report, HANDLER_NAME).changed

    ordered = [entry.name for entry in report.merged().log if entry.host == "ubuntu"]
    assert ordered == [
        "Install fail2ban",
        *INI_NAMES[:2],
        MODE_NAMES[0],
        *INI_NAMES[2:],
        MODE_NAMES[1],
        "Ensure auth log file",
        SERVICE_NAME,
        HANDLER_NAME,
    ]


async def test_one_stream_is_the_fact_wave_then_the_requests_wave_then_the_handler():
    """With the default sender the fact barrier closes a wave of its own (D2)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert [type(b).__name__ for b in barriers(report)] == [
        "FactRequest",
        "CheckpointRequest",
    ]
    assert waves(report) == [0, 1, 2]

    records = host_records(report, "ubuntu")
    fact_record = next(record for record in records if record.barrier is not None)
    assert fact_record.wave == 0
    install_waves = {
        record.wave
        for record in records
        if record.planned is not None and record.planned.request.name == "Install fail2ban"
    }
    assert install_waves == {1}


async def test_explicit_sender_removes_the_fact_barrier():
    """A set ``sender`` costs no wave -- the stream is requests + checkpoint (D2)."""
    inventory = make_inventory(sender="root@example.net")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert [type(b).__name__ for b in barriers(report)] == ["CheckpointRequest"]
    assert waves(report) == [0, 1]
    assert "sender = root@example.net" in text(hosts["ubuntu"], JAIL_LOCAL)
    # The fqdn probe never ran.
    assert hosts["ubuntu"].ran_shells == []


async def test_empty_fqdn_falls_back_to_root_at_localhost():
    """Both spellings failing yields the role's *usable* default (D2)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    hosts["ubuntu"].os_fqdn = ""
    await run_role(inventory, hosts)

    assert "sender = root@localhost\n" in text(hosts["ubuntu"], JAIL_LOCAL)


# --- the families ---------------------------------------------------------------


async def test_off_target_host_emits_nothing():
    """The family guard is the body's opening ``if`` (D1)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    skipped = hosts["web1"]
    assert host_records(report, "web1") == []
    assert [e for e in report.merged().log if e.host == "web1"] == []
    assert skipped.remote_files == {}
    assert skipped.packages == {}
    assert skipped.apt_packages == {}
    assert skipped.services == {}
    assert skipped.ran_shells == []


async def test_redhat_uses_dnf_and_the_firewalld_integration():
    """The EL10 default package pair (D10) arrives through ``dnf.packages``."""
    inventory = make_inventory(family="RedHat")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, "Install fail2ban", host="redhat")["packages"] == (
        REDHAT_PACKAGES
    )
    assert set(REDHAT_PACKAGES) <= set(hosts["redhat"].packages)
    assert request_kwargs(report, SERVICE_NAME, host="redhat")["service"] == SERVICE
    assert hosts["redhat"].services[f"{SERVICE}.service"] == "active"


async def test_packages_variable_replaces_the_family_table():
    inventory = make_inventory(packages=["fail2ban-server"])
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, "Install fail2ban")["packages"] == ("fail2ban-server",)
    assert "fail2ban-server" in hosts["ubuntu"].apt_packages


# --- the action.d branch ---------------------------------------------------------


async def test_action_configurations_write_per_action_files():
    """``{{ item.action }}.local`` in ``action.d``, with their own mode pair."""
    inventory = make_inventory(
        action_configurations=[
            {
                "action": "firewallcmd-multiport",
                "section": "Init",
                "option": "action",
                "value": "firewallcmd-ipset",
            },
        ],
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    path = f"{ACTION_DIR}/firewallcmd-multiport.local"
    assert text(hosts["ubuntu"], path) == "[Init]\naction = firewallcmd-ipset\n"
    assert hosts["ubuntu"].file_stats[path]["mode"] == 640
    assert entry_named(report, f"Configure {path} [Init] action").changed
    # The ini write created the file at 0640, so the paired convergence no-ops
    # (files.file reports drift against an *existing* file, D4).
    assert not entry_named(report, f"Set {path} mode").changed

    # Drift the action file's mode alone: the paired request notifies, like any
    # other managed file's convergence half.
    hosts["ubuntu"].file_stats[path]["mode"] = 644
    second = await run_role(inventory, hosts)
    assert entry_named(second, f"Set {path} mode").changed
    assert hosts["ubuntu"].file_stats[path]["mode"] == 640
    assert entry_named(second, HANDLER_NAME).changed

    third = await run_role(inventory, hosts)
    assert changed_entries(third) == []


# --- convergence and the handler gate ---------------------------------------------


async def test_second_pass_changes_nothing():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    # The fqdn barrier is a real read, re-run every pass, not a cached value.
    assert [type(b).__name__ for b in barriers(second)] == [
        "FactRequest",
        "CheckpointRequest",
    ]
    assert waves(second) == [0, 1]
    assert [e.name for e in second.merged().log if e.name.endswith("(handler)")] == []
    assert "configure done → 0 hosts notified" in second.tree(show_commands=True)


async def test_mode_drift_alone_still_notifies():
    """Content matches but the mode drifted: the paired chmod changes, the handler fires (D4)."""
    inventory = make_inventory(sender="root@example.net")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    host = hosts["ubuntu"]
    host.file_stats[JAIL_LOCAL]["mode"] = 644

    report = await run_role(inventory, hosts)
    assert not entry_named(report, f"Configure {JAIL_LOCAL} [DEFAULT] maxretry").changed
    assert entry_named(report, f"Set {JAIL_LOCAL} mode").changed
    assert host.file_stats[JAIL_LOCAL]["mode"] == 640
    assert entry_named(report, HANDLER_NAME).changed
    assert "configure done → 1 host notified" in report.tree(show_commands=True)

    third = await run_role(inventory, hosts)
    assert changed_entries(third) == []


async def test_auth_log_drift_changes_the_host_but_notifies_nobody():
    """The touch task carries no ``notify``, so its name is outside the gate (D5, D6)."""
    inventory = make_inventory(sender="root@example.net")
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    host = hosts["ubuntu"]
    host.file_stats[AUTH_LOG]["mode"] = 644

    report = await run_role(inventory, hosts)
    assert entry_named(report, "Ensure auth log file").changed
    assert host.file_stats[AUTH_LOG]["mode"] == 640
    # The wave *did* change a host (the tree line counts any change), but the
    # changed name is outside the notifying set, so no handler request follows.
    assert "configure done → 1 host notified" in report.tree(show_commands=True)
    assert [e.name for e in report.merged().log if e.name.endswith("(handler)")] == []


async def test_changing_a_variable_reruns_and_renotifies():
    """A re-resolved variable is a real change: config lands, handler restarts."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    inventory[0]["roles"]["fail2ban"]["bantime"] = 1200
    report = await run_role(inventory, hosts)

    assert entry_named(report, f"Configure {JAIL_LOCAL} [DEFAULT] bantime").changed
    assert "bantime = 1200" in text(hosts["ubuntu"], JAIL_LOCAL)
    assert entry_named(report, HANDLER_NAME).changed


# --- the dry preview ---------------------------------------------------------------


async def test_dry_preview_stops_at_the_fqdn_barrier():
    """The default stream parks on the fact barrier before any request (D2)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]

    report = await run_role(inventory, hosts, dry=True)

    assert report.merged().log == []
    assert host.apt_packages == {}
    assert host.remote_files == {}
    assert host.services == {}
    assert host.ran_shells == []


async def test_dry_preview_with_sender_plans_but_applies_nothing():
    """Without the fact barrier the preview plans the whole request wave, dry."""
    inventory = make_inventory(sender="root@example.net")
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]

    report = await run_role(inventory, hosts, dry=True)

    assert report.merged().log == []
    assert host.apt_packages == {}
    assert FAIL2BAN_LOCAL not in host.remote_files
    assert host.services == {}
    assert "Install fail2ban" in report.tree(show_commands=True)
    assert "configure done → unknown until run" in report.tree(show_commands=True)


# --- plan-tree snapshot -------------------------------------------------------

# Pinned from a real simulated run, the convention tests/roles/test_apache.py
# established: the install spool directories are content-addressed, so the
# hashes are stable. The fact barrier line is wave 0 alone -- the default
# sender reads the fqdn before any request -- and the dry preview refuses to
# fake it (§16.6).
FIRST_PASS_TREE = """(root)
  wave 0
    barrier: Fqdn → my-host.net
  wave 1
    ubuntu: Install fail2ban         [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install fail2ban
    ubuntu: Configure /etc/fail2ban/fail2ban.local [Definition] loglevel [changed: content /etc/fail2ban/fail2ban.local is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-3b538d36f3a29155/content
        $ sudo sh -c 'mkdir -p /etc/fail2ban && cp /tmp/reemote-install-3b538d36f3a29155/content /etc/fail2ban/fail2ban.local && chmod 640 /etc/fail2ban/fail2ban.local && rm -rf /tmp/reemote-install-3b538d36f3a29155'
    ubuntu: Configure /etc/fail2ban/fail2ban.local [Definition] logtarget [changed: content /etc/fail2ban/fail2ban.local differs, will install]
        $ scp <files install> -> /tmp/reemote-install-3b538d36f3a29155/content
        $ sudo sh -c 'mkdir -p /etc/fail2ban && cp /tmp/reemote-install-3b538d36f3a29155/content /etc/fail2ban/fail2ban.local && chmod 640 /etc/fail2ban/fail2ban.local && rm -rf /tmp/reemote-install-3b538d36f3a29155'
    ubuntu: Set /etc/fail2ban/fail2ban.local mode [no change: file /etc/fail2ban/fail2ban.local already exists]
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] ignoreself [changed: content /etc/fail2ban/jail.local is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-0efded36b57546fd/content
        $ sudo sh -c 'mkdir -p /etc/fail2ban && cp /tmp/reemote-install-0efded36b57546fd/content /etc/fail2ban/jail.local && chmod 640 /etc/fail2ban/jail.local && rm -rf /tmp/reemote-install-0efded36b57546fd'
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] ignoreip [changed: content /etc/fail2ban/jail.local differs, will install]
        $ scp <files install> -> /tmp/reemote-install-0efded36b57546fd/content
        $ sudo sh -c 'mkdir -p /etc/fail2ban && cp /tmp/reemote-install-0efded36b57546fd/content /etc/fail2ban/jail.local && chmod 640 /etc/fail2ban/jail.local && rm -rf /tmp/reemote-install-0efded36b57546fd'
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] bantime [changed: content /etc/fail2ban/jail.local differs, will install]
        $ scp <files install> -> /tmp/reemote-install-0efded36b57546fd/content
        $ sudo sh -c 'mkdir -p /etc/fail2ban && cp /tmp/reemote-install-0efded36b57546fd/content /etc/fail2ban/jail.local && chmod 640 /etc/fail2ban/jail.local && rm -rf /tmp/reemote-install-0efded36b57546fd'
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] findtime [changed: content /etc/fail2ban/jail.local differs, will install]
        $ scp <files install> -> /tmp/reemote-install-0efded36b57546fd/content
        $ sudo sh -c 'mkdir -p /etc/fail2ban && cp /tmp/reemote-install-0efded36b57546fd/content /etc/fail2ban/jail.local && chmod 640 /etc/fail2ban/jail.local && rm -rf /tmp/reemote-install-0efded36b57546fd'
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] maxretry [changed: content /etc/fail2ban/jail.local differs, will install]
        $ scp <files install> -> /tmp/reemote-install-0efded36b57546fd/content
        $ sudo sh -c 'mkdir -p /etc/fail2ban && cp /tmp/reemote-install-0efded36b57546fd/content /etc/fail2ban/jail.local && chmod 640 /etc/fail2ban/jail.local && rm -rf /tmp/reemote-install-0efded36b57546fd'
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] destemail [changed: content /etc/fail2ban/jail.local differs, will install]
        $ scp <files install> -> /tmp/reemote-install-0efded36b57546fd/content
        $ sudo sh -c 'mkdir -p /etc/fail2ban && cp /tmp/reemote-install-0efded36b57546fd/content /etc/fail2ban/jail.local && chmod 640 /etc/fail2ban/jail.local && rm -rf /tmp/reemote-install-0efded36b57546fd'
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] sender [changed: content /etc/fail2ban/jail.local differs, will install]
        $ scp <files install> -> /tmp/reemote-install-0efded36b57546fd/content
        $ sudo sh -c 'mkdir -p /etc/fail2ban && cp /tmp/reemote-install-0efded36b57546fd/content /etc/fail2ban/jail.local && chmod 640 /etc/fail2ban/jail.local && rm -rf /tmp/reemote-install-0efded36b57546fd'
    ubuntu: Set /etc/fail2ban/jail.local mode [no change: file /etc/fail2ban/jail.local already exists]
    ubuntu: Ensure auth log file     [changed: /var/log/auth.log missing, will create; parent /var/log missing, will create]
        $ sudo mkdir -p /var/log
        $ sudo touch /var/log/auth.log
        $ sudo chmod 640 /var/log/auth.log
    ubuntu: Ensure fail2ban is started and enabled [changed: fail2ban.service not running (None), will start; fail2ban.service not enabled, will enable]
        $ sudo systemctl start fail2ban.service
        $ sudo systemctl enable fail2ban.service
    barrier: configure done → 1 host notified
  wave 2
    ubuntu: Restart fail2ban (handler) [changed: fail2ban.service already running; fail2ban.service will restart]
        $ sudo systemctl restart fail2ban.service"""

CONVERGED_TREE = """(root)
  wave 0
    barrier: Fqdn → my-host.net
  wave 1
    ubuntu: Install fail2ban         [no change: all packages present]
    ubuntu: Configure /etc/fail2ban/fail2ban.local [Definition] loglevel [no change: content already up to date (/etc/fail2ban/fail2ban.local)]
    ubuntu: Configure /etc/fail2ban/fail2ban.local [Definition] logtarget [no change: content already up to date (/etc/fail2ban/fail2ban.local)]
    ubuntu: Set /etc/fail2ban/fail2ban.local mode [no change: file /etc/fail2ban/fail2ban.local already exists]
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] ignoreself [no change: content already up to date (/etc/fail2ban/jail.local)]
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] ignoreip [no change: content already up to date (/etc/fail2ban/jail.local)]
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] bantime [no change: content already up to date (/etc/fail2ban/jail.local)]
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] findtime [no change: content already up to date (/etc/fail2ban/jail.local)]
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] maxretry [no change: content already up to date (/etc/fail2ban/jail.local)]
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] destemail [no change: content already up to date (/etc/fail2ban/jail.local)]
    ubuntu: Configure /etc/fail2ban/jail.local [DEFAULT] sender [no change: content already up to date (/etc/fail2ban/jail.local)]
    ubuntu: Set /etc/fail2ban/jail.local mode [no change: file /etc/fail2ban/jail.local already exists]
    ubuntu: Ensure auth log file     [no change: file /var/log/auth.log already exists]
    ubuntu: Ensure fail2ban is started and enabled [no change: fail2ban.service already running; fail2ban.service already enabled]
    barrier: configure done → 0 hosts notified"""

DRY_PREVIEW_TREE = """(root)
  wave 0
    barrier: Fqdn → unknown until run"""


async def test_first_pass_tree_is_stable():
    """The whole run as one tree, then the converged rerun without the handler."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)

    assert first.tree(show_commands=True) == FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == CONVERGED_TREE


async def test_dry_preview_tree():
    """The preview parks on the fact barrier: one wave, nothing applied."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    assert report.tree(show_commands=True) == DRY_PREVIEW_TREE
