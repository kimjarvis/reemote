# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``logrotate`` role.

Like ``tests/roles/test_fail2ban.py``, the role is imported as library code and
replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, logrotate(v), host_factory=...)``. The three claims the
migration makes, pinned here:

* **vocabulary** -- every ``entry.j2`` key renders, including the nine
  :func:`~reemote.modules.logrotate.rule` does not support (D3). A kitchen-sink
  entry written by the role contains ``copy``, ``maxsize``, ``minsize``, ``su``,
  ``dateext``, ``dateformat``, ``dateyesterday`` and its ``prerotate``/
  ``postrotate`` bodies, byte for byte as the Ansible template emits them.
* **convergence** -- a second pass over the same persistent hosts reports no
  change anywhere: the packages are installed, both config files match on
  content, the unit is active and enabled, and the timer drop-in is either
  already written or already absent.
* **family dispatch** -- Ubuntu starts and enables ``logrotate.timer`` and owns
  its ``override.conf``, while RedHat and Alpine (whose frozen service is
  ``""``) emit neither the service request nor the drop-in; and the family guard
  itself, driven on a host the role does not support, yields nothing at all.

The wave shape is the other half of the picture: the role ships no handlers, no
``command:`` probe and no ``stat``, so the body holds no barrier and the whole
deploy is **one wave** of requests. ``dry`` previews that wave and applies
nothing.
"""

from typing import Any, get_args

import pytest
from pydantic import ValidationError

from reemote import InventoryEntry, run_waves
from reemote.roles import LogrotateEntry, LogrotateVars, logrotate
from reemote.roles.logrotate import (
    CONFD_DIR,
    CONFIG_MODE,
    CONFIG_PATH,
    HOURLY_DROPIN_CONTENT,
    PACKAGES,
    SERVICE_BY_FAMILY,
    TARGET_FAMILIES,
    UBUNTU_SERVICE,
    logrotate_plan,
    render_conf,
    render_entry,
)
from reemote.rolevars import RoleVarsError, VarsSet, resolve_vars
from tests.simulated_host import SimulatedHost

#: The drop-in path the role's ``ini_file``/``file`` pair manages, spelled the
#: way ``systemd.dropin`` builds it (``.conf`` appended to the ``override`` name).
HOURLY_DROPIN_PATH = "/etc/systemd/system/logrotate.timer.d/override.conf"

INSTALL_NAME = "Install logrotate"
CONF_NAME = "Configure logrotate"
SERVICE_NAME = "Start logrotate"
ENABLE_HOURLY_NAME = "Enable hourly logrotate"
DISABLE_HOURLY_NAME = "Disable hourly logrotate"

#: The text a default-vars ``/etc/logrotate.conf`` must have: weekly, root root,
#: rotate 4, ``create`` on, ``dateext`` commented out, ``compress`` on (D9 keeps
#: the template's own stale comments).
DEFAULT_CONF_TEXT = (
    "# Ansible managed\n"
    "\n"
    '# see "man logrotate" for details\n'
    "# rotate log files weekly\n"
    "weekly\n"
    "\n"
    "# use the syslog group by default, since this is the owning group\n"
    "# of /var/log/syslog.\n"
    "su root root\n"
    "\n"
    "# keep 4 weeks worth of backlogs\n"
    "rotate 4\n"
    "\n"
    "# create new (empty) log files after rotating old ones\n"
    "create\n"
    "\n"
    "#dateext\n"
    "\n"
    "compress\n"
    "\n"
    "# packages drop log rotation information into this directory\n"
    "include /etc/logrotate.d\n"
    "\n"
    "# system-specific logs may be configured here\n"
)

#: One entry with every optional ``entry.j2`` key set -- the vocabulary proof.
KITCHEN_ENTRY: dict[str, Any] = {
    "name": "kitchen",
    "path": "/var/log/example/*.log",
    "frequency": "weekly",
    "keep": 14,
    "compress": True,
    "delaycompress": True,
    "missingok": True,
    "nomissingok": False,
    "notifempty": True,
    "copylog": True,
    "copytruncate": False,
    "create": True,
    "create_mode": "0664",
    "create_user": "root",
    "create_group": "utmp",
    "maxsize": "128M",
    "minsize": "1M",
    "su": "root root",
    "sharedscripts": True,
    "dateext": True,
    "dateformat": "-%Y%m%d",
    "dateyesterday": True,
    "prerotate": ["touch /tmp/a", "touch /tmp/b"],
    "postrotate": "killall -HUP rsyslog",
}

KITCHEN_TEXT = (
    "# Ansible managed\n"
    "\n"
    "/var/log/example/*.log {\n"
    "\n"
    "    weekly\n"
    "    compress\n"
    "    delaycompress\n"
    "    rotate 14\n"
    "    maxsize 128M\n"
    "    minsize 1M\n"
    "    missingok\n"
    "    notifempty\n"
    "    copy\n"
    "    create 0664 root utmp\n"
    "    su root root\n"
    "    sharedscripts\n"
    "    dateext\n"
    "    dateformat -%Y%m%d\n"
    "    dateyesterday\n"
    "    prerotate\n"
    "        touch /tmp/a\n"
    "        touch /tmp/b\n"
    "    endscript\n"
    "    postrotate\n"
    "        killall -HUP rsyslog\n"
    "    endscript\n"
    "}\n"
)


def make_inventory(family: str = "Ubuntu", **overrides: Any) -> list[dict[str, Any]]:
    """A single-host inventory for one *family* target.

    Role variables ride on the entry's ``roles`` mapping under ``"logrotate"``
    with the model's bare field names, which is what
    ``resolve_vars(LogrotateVars, "logrotate", inventory)`` binds. The base entry
    carries no overrides at all -- the defaults are the role's interesting path.

    One host per inventory is deliberate: the three families the role targets are
    every family the inventory schema admits, so there is no off-target family to
    pair a target with -- see
    :func:`test_an_unsupported_family_emits_nothing_at_all`.
    """
    return [
        {
            "host": family.lower(),
            "family": family,
            "connection": {
                "address": "192.0.2.10",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "roles": {"logrotate": dict(overrides)},
        }
    ]


def make_hosts(inventory: list[dict[str, Any]]) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts.

    No seeding: the role's default path starts on a machine with no logrotate
    installed and no ``/etc/logrotate.conf`` of its own, so every file it
    manages is created by the run.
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
    v = resolve_vars(LogrotateVars, "logrotate", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, logrotate(v), host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def names_for(report: Any, host: str = "ubuntu") -> list[str]:
    """The request names *host* emitted, in report order."""
    return [entry.name for entry in report.merged().log if entry.host == host]


def entry_named(report: Any, name: str, host: str = "ubuntu") -> Any:
    """The one log entry with *name* on *host*."""
    return next(
        entry for entry in report.merged().log if entry.name == name and entry.host == host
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
    """The content the simulated host holds at *path*."""
    return host.remote_files[path].decode("utf-8")


def seed_file(host: SimulatedHost, path: str, content: bytes) -> None:
    """Make *path* look like a file the host already has, content and metadata.

    Three seams, because the operations read three: ``files.install`` and
    ``files.file`` compare the ``File`` fact's ``file_stats`` row, ``FileExists``
    the ``existing_files`` set, and the content read-back ``remote_files``.
    """
    host.remote_files[path] = content
    host.existing_files.add(path)
    host.file_stats[path] = {"mode": 644, "user": "root", "group": "root"}


def role_vars(inventory: list[dict[str, Any]], **entries: Any) -> list[dict[str, Any]]:
    """``inventory`` with ``entries`` merged into the target's role mapping."""
    inventory[0]["roles"]["logrotate"].update(entries)
    return inventory


# --- typed variables replace assert.yml (D2) -----------------------------------


def test_vars_defaults_match_the_role_defaults():
    """Every default is ``defaults/main.yml``, values included."""
    v = LogrotateVars()
    assert (v.frequency, v.keep) == ("weekly", 4)
    assert (v.compress, v.dateext, v.create) == (True, False, True)
    assert (v.user, v.group) == ("root", "root")
    assert (v.service_state, v.service_enabled) == ("started", True)
    assert v.entries == ()


def test_target_constants_are_the_frozen_vars_tables():
    """``vars/main.yml`` becomes constants, and three families are in scope."""
    assert TARGET_FAMILIES == ("Ubuntu", "RedHat", "Alpine")
    assert PACKAGES == ("logrotate",)
    assert (CONFIG_PATH, CONFD_DIR, CONFIG_MODE) == (
        "/etc/logrotate.conf",
        "/etc/logrotate.d",
        "0644",
    )
    assert SERVICE_BY_FAMILY == {"Ubuntu": UBUNTU_SERVICE, "RedHat": "", "Alpine": ""}


@pytest.mark.parametrize("frequency", ["yearly", "MINUTELY", "week"])
def test_global_frequency_rejects_values_outside_the_assert_set(frequency):
    with pytest.raises(ValidationError, match="frequency"):
        LogrotateVars(frequency=frequency)


@pytest.mark.parametrize("frequency", ["yearly", "always"])
def test_entry_frequency_rejects_the_same_set(frequency):
    with pytest.raises(ValidationError, match="frequency"):
        LogrotateEntry(name="e", path="/var/log/a.log", frequency=frequency)


def test_service_state_rejects_other_verbs():
    """``assert.yml``: ``service_state in ["started", "stopped"]``."""
    assert LogrotateVars(service_state="stopped").service_state == "stopped"
    with pytest.raises(ValidationError, match="service_state"):
        LogrotateVars(service_state="restarted")


@pytest.mark.parametrize(
    ("path", "paths"),
    [
        (None, None),
        ("/var/log/a.log", ("/var/log/b.log",)),
    ],
    ids=["neither", "both"],
)
def test_entry_needs_exactly_one_of_path_and_paths(path, paths):
    """The exclusivity assert, and it only gates a ``present`` entry (D2)."""
    with pytest.raises(ValidationError, match="exactly one of path or paths"):
        LogrotateEntry(name="e", path=path, paths=paths)
    assert LogrotateEntry(name="e", state="absent").path is None


def test_entry_create_keys_are_all_or_nothing():
    """The ``create_*`` assert: any one of them requires all three (D2)."""
    with pytest.raises(ValidationError, match="create_mode, create_user and"):
        LogrotateEntry(name="e", path="/var/log/a.log", create_mode="0664")
    entry = LogrotateEntry(
        name="e",
        path="/var/log/a.log",
        create_mode="0664",
        create_user="root",
        create_group="utmp",
    )
    assert entry.create_mode == "0664"


@pytest.mark.parametrize("name", ["", "log/nginx", "..", "."])
def test_entry_name_is_a_single_path_segment(name):
    """The name is concatenated into ``/etc/logrotate.d/<name>`` (D2)."""
    with pytest.raises(ValidationError, match="single, non-empty file name"):
        LogrotateEntry(name=name, path="/var/log/a.log")


@pytest.mark.parametrize("path", ["", "relative/a.log"])
def test_rule_path_must_be_absolute(path):
    """Every path the role's own examples use is absolute (D2)."""
    with pytest.raises(ValidationError, match="absolute"):
        LogrotateEntry(name="e", path=path)


@pytest.mark.parametrize("paths", [("a.log",), ("",)])
def test_each_paths_item_must_be_absolute(paths):
    with pytest.raises(ValidationError, match="paths entry"):
        LogrotateEntry(name="e", paths=paths)


@pytest.mark.parametrize("field", ["maxsize", "minsize", "su", "dateformat", "create_user"])
def test_set_string_options_must_be_non_empty(field):
    """Tightened from ``is string and is not none``: an empty value renders a
    directive logrotate rejects."""
    with pytest.raises(ValidationError, match="non-empty string"):
        LogrotateEntry(name="e", path="/var/log/a.log", **{field: ""})


def test_entry_script_sequences_must_be_non_empty():
    """``assert.yml``: a sequence script has ``length > 0`` (D2)."""
    with pytest.raises(ValidationError, match="needs a command"):
        LogrotateEntry(name="e", path="/var/log/a.log", prerotate=())
    assert LogrotateEntry(name="e", path="/var/log/a.log", postrotate="true").postrotate == "true"


def test_duplicate_entry_names_are_rejected():
    """Two items named alike would template to one destination silently."""
    with pytest.raises(ValidationError, match="repeats the name"):
        LogrotateVars(
            entries=(
                LogrotateEntry(name="dup", path="/var/log/a.log"),
                LogrotateEntry(name="dup", path="/var/log/b.log"),
            )
        )


def test_models_are_frozen_and_extra_keys_are_forbidden():
    v = LogrotateVars()
    with pytest.raises(ValidationError):
        v.keep = 8
    with pytest.raises(ValidationError):
        LogrotateEntry(name="e", path="/var/log/a.log", oldage=True)


def test_unknown_role_var_raises_before_any_host_is_contacted():
    """The assert playbook's job happens at inventory resolution (D2)."""
    inventory = make_inventory(frequency="daily", keep="four")
    hosts = make_hosts(inventory)
    with pytest.raises((ValidationError, RoleVarsError)):
        resolve_vars(LogrotateVars, "logrotate", inventory)
    assert hosts["ubuntu"].ran_shells == []
    assert hosts["ubuntu"].apt_packages == {}


def test_unknown_var_name_raises_rolevarserror():
    """``extra="forbid"`` turns a mistyped inventory key into an error."""
    inventory = make_inventory(keeep=8)
    with pytest.raises(RoleVarsError, match="keeep"):
        resolve_vars(LogrotateVars, "logrotate", inventory)


# --- the pure helpers ---------------------------------------------------------


def test_render_conf_is_the_vendored_template_output():
    assert render_conf(LogrotateVars()) == DEFAULT_CONF_TEXT
    # The three ``{% else %}`` branches comment the directive out instead.
    text = render_conf(LogrotateVars(create=False, dateext=True, compress=False))
    assert "#create\n" in text
    assert "dateext\n" in text
    assert "#compress\n" in text


def test_render_entry_omits_every_unset_key():
    """An unset field is dumped away, so it stays *undefined* for the template."""
    rendered = render_entry(LogrotateEntry(name="nginx", path="/var/log/nginx/*.log"))
    assert rendered == "# Ansible managed\n\n/var/log/nginx/*.log {\n\n}\n"


def test_render_entry_keeps_the_full_directive_vocabulary():
    """``logrotate.rule`` types only about half of these keys (D3)."""
    rendered = render_entry(LogrotateEntry(**KITCHEN_ENTRY))
    assert rendered == KITCHEN_TEXT
    for directive in (
        "copy\n",
        "maxsize 128M\n",
        "minsize 1M\n",
        "su root root\n",
        "dateext\n",
        "dateformat -%Y%m%d\n",
        "dateyesterday\n",
    ):
        assert directive in rendered, directive
    assert "nomissingok" not in rendered  # set, but falsey -> no directive
    assert "copytruncate" not in rendered


def test_render_entry_joins_multiple_paths():
    rendered = render_entry(
        LogrotateEntry(name="p", paths=("/var/log/a.log", "/var/log/b.log"))
    )
    assert rendered.splitlines()[2] == "/var/log/a.log /var/log/b.log {"


def test_plan_splits_entries_into_writes_then_removals():
    """The role's two loops stay two passes, in list order (D4)."""
    v = LogrotateVars(
        entries=(
            LogrotateEntry(name="first", path="/var/log/first/*.log"),
            LogrotateEntry(name="gone", state="absent"),
            LogrotateEntry(name="second", paths=("/var/log/b.log",)),
        )
    )
    plan = logrotate_plan(v, "Ubuntu")
    assert [d.name for d in plan.dropins] == ["first", "second"]
    assert plan.removals == ("gone",)
    assert plan.service == UBUNTU_SERVICE
    assert (plan.hourly, plan.running, plan.enabled) == (False, True, True)


@pytest.mark.parametrize(
    ("family", "service"), [("Ubuntu", UBUNTU_SERVICE), ("RedHat", ""), ("Alpine", "")]
)
def test_plan_service_freezes_the_family_lookup(family, service):
    assert logrotate_plan(LogrotateVars(), family).service == service


def test_plan_hourly_follows_the_global_frequency():
    assert logrotate_plan(LogrotateVars(frequency="hourly"), "Ubuntu").hourly is True


# --- the ubuntu stream --------------------------------------------------------


async def test_ubuntu_default_stream_writes_config_and_manages_the_timer():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert request_kwargs(report, INSTALL_NAME)["packages"] == PACKAGES
    assert "logrotate" in host.apt_packages
    assert text(host, CONFIG_PATH) == DEFAULT_CONF_TEXT
    assert host.file_stats[CONFIG_PATH]["mode"] == 644

    # The frozen service: started and enabled, never restarted (there is no handler).
    assert host.services["logrotate.timer"] == "active"
    assert "logrotate.timer" in host.enabled_services
    # weekly is not hourly, so the drop-in half of the pair is the removal.
    assert ENABLE_HOURLY_NAME not in names_for(report)
    assert DISABLE_HOURLY_NAME in names_for(report)

    assert names_for(report) == [
        INSTALL_NAME,
        CONF_NAME,
        SERVICE_NAME,
        DISABLE_HOURLY_NAME,
    ]


async def test_one_wave_and_no_barriers():
    """No handlers, no ``command:``/``stat``/``register`` -- one request wave."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert barriers(report) == []
    assert waves(report) == [0]


async def test_rerun_reports_no_change_anywhere():
    inventory = role_vars(make_inventory(), entries=[KITCHEN_ENTRY])
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    report = await run_role(inventory, hosts)
    assert changed_entries(report) == []


async def test_hourly_frequency_writes_the_timer_dropin():
    """``ini_file`` becomes ``systemd.dropin``, owning the whole fragment (D6)."""
    inventory = make_inventory(frequency="hourly")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    kwargs = request_kwargs(report, ENABLE_HOURLY_NAME)
    assert kwargs["unit"] == UBUNTU_SERVICE
    assert kwargs["content"] == HOURLY_DROPIN_CONTENT
    assert DISABLE_HOURLY_NAME not in names_for(report)
    assert text(host, HOURLY_DROPIN_PATH) == HOURLY_DROPIN_CONTENT
    # The global conf still says hourly.
    assert "hourly\n" in text(host, CONFIG_PATH)


async def test_entries_write_files_and_remove_absent_ones():
    inventory = make_inventory(
        entries=[
            {"name": "nginx", "path": "/var/log/nginx/*.log", "keep": 12},
            {"name": "stale", "state": "absent"},
        ]
    )
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    seed_file(host, f"{CONFD_DIR}/stale", b"# left by a package\n")
    report = await run_role(inventory, hosts)

    assert text(host, f"{CONFD_DIR}/nginx") == (
        "# Ansible managed\n\n/var/log/nginx/*.log {\n\n    rotate 12\n}\n"
    )
    assert f"{CONFD_DIR}/stale" not in host.remote_files
    assert f"{CONFD_DIR}/stale" not in host.file_stats
    assert entry_named(report, "Generate logrotate.d entry nginx").changed
    assert entry_named(report, "Remove logrotate.d entry stale").changed


async def test_kitchen_sink_entry_lands_verbatim():
    inventory = role_vars(
        make_inventory(),
        entries=[KITCHEN_ENTRY],
        frequency="daily",
        keep=7,
        create=False,
        group="adm",
    )
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    assert text(host, f"{CONFD_DIR}/kitchen") == KITCHEN_TEXT
    assert "su root adm\n" in text(host, CONFIG_PATH)
    assert "#create\n" in text(host, CONFIG_PATH)


async def test_stopped_and_disabled_service_state_passes_through():
    inventory = make_inventory(service_state="stopped", service_enabled=False)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    kwargs = request_kwargs(report, SERVICE_NAME)
    assert kwargs["running"] is False
    assert kwargs["enabled"] is False


# --- the other two families ---------------------------------------------------


async def test_redhat_installs_with_dnf_and_never_touches_a_unit():
    """``_logrotate_service['RedHat']`` is ``""`` for every major version (D1)."""
    inventory = make_inventory("RedHat", frequency="hourly")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["redhat"]

    assert request_kwargs(report, INSTALL_NAME, "redhat")["packages"] == PACKAGES
    assert "logrotate" in host.packages
    # hourly is what would ask for a timer drop-in, and RedHat gets none.
    assert "hourly\n" in text(host, CONFIG_PATH)
    assert names_for(report, "redhat") == [INSTALL_NAME, CONF_NAME]
    assert host.services == {}
    assert host.enabled_services == set()
    assert HOURLY_DROPIN_PATH not in host.remote_files


async def test_alpine_installs_with_apk_and_has_no_timer():
    inventory = make_inventory("Alpine")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["alpine"]

    assert request_kwargs(report, INSTALL_NAME, "alpine")["packages"] == PACKAGES
    assert "logrotate" in host.apk_packages
    assert names_for(report, "alpine") == [INSTALL_NAME, CONF_NAME]


def test_an_unsupported_family_emits_nothing_at_all():
    """The guard is the body's opening ``if`` (D1), so a foreign family is silent.

    ``Debian`` -- the one family the frozen ``_logrotate_group`` table would have
    answered ``adm`` for, and which the migration scopes out -- cannot be an
    inventory entry, so the body is driven directly with such a host: it returns
    before its first ``yield``, emitting no request and no barrier.
    """
    host = SimulatedHost(name="deb1", family="Debian")
    v = VarsSet("logrotate", {"deb1": LogrotateVars()})

    assert list(logrotate(v)(host)) == []
    assert host.apt_packages == {}
    assert CONFIG_PATH not in host.remote_files


def test_every_inventory_family_is_a_target():
    """The guard is defensive today: the three targets are all the families.

    Pinned so that adding a family to the inventory schema is a deliberate act --
    the role then either supports it or skips it, and the line below says which.
    """
    admitted = get_args(InventoryEntry.model_fields["family"].annotation)
    assert sorted(TARGET_FAMILIES) == sorted(admitted) == sorted(
        ("Ubuntu", "RedHat", "Alpine")
    )


async def test_dry_preview_plans_the_wave_and_applies_nothing():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    assert "Install logrotate" in report.tree(show_commands=True)
    assert CONFIG_PATH not in hosts["ubuntu"].remote_files
    assert hosts["ubuntu"].apt_packages == {}


# --- plan-tree snapshot -------------------------------------------------------

# Pinned from a real simulated run, the convention tests/roles/test_apache.py
# established. There is no barrier line anywhere: the role's whole task list is
# one wave of requests, and the spool directory is named after the content it
# carries, so the hash is part of the plan.
FIRST_PASS_TREE = """(root)
  wave 0
    ubuntu: Install logrotate        [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install logrotate
    ubuntu: Configure logrotate      [changed: content /etc/logrotate.conf is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-c7411a82d7d13a34/content
        $ sudo sh -c 'mkdir -p /etc && cp /tmp/reemote-install-c7411a82d7d13a34/content /etc/logrotate.conf && chown root:root /etc/logrotate.conf && chmod 644 /etc/logrotate.conf && rm -rf /tmp/reemote-install-c7411a82d7d13a34'
    ubuntu: Start logrotate          [changed: logrotate.timer not running (None), will start; logrotate.timer not enabled, will enable]
        $ sudo systemctl start logrotate.timer
        $ sudo systemctl enable logrotate.timer
    ubuntu: Disable hourly logrotate [no change: drop-in already absent (/etc/systemd/system/logrotate.timer.d/override.conf)]"""

RERUN_TREE = """(root)
  wave 0
    ubuntu: Install logrotate        [no change: all packages present]
    ubuntu: Configure logrotate      [no change: content already up to date (/etc/logrotate.conf)]
    ubuntu: Start logrotate          [no change: logrotate.timer already running; logrotate.timer already enabled]
    ubuntu: Disable hourly logrotate [no change: drop-in already absent (/etc/systemd/system/logrotate.timer.d/override.conf)]"""


async def test_first_pass_tree_is_stable():
    """The whole run as one tree, then the converged rerun of the same wave."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)

    assert first.tree(show_commands=True) == FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == RERUN_TREE
