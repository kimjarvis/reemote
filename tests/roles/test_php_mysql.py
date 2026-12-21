# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``php_mysql`` role.

The role is library code, so it is imported (``from reemote.roles import
php_mysql``) and replayed against ``SimulatedHost`` through the real wave
driver: ``run_waves(inventory, php_mysql(v), host_factory=...)``. There is no
harness of its own -- the distribution fact and the ``install done`` checkpoint
are barriers *inside* the body and the driver runs them, so a test only runs
the role (the ``tests/roles/test_apache.py`` precedent).

Two assertions carry the migration's claims:

* **convergence** -- run the role, then run it again against the same
  persistent hosts, and the second pass reports no change anywhere. Because
  the rerun re-derives the version resolution through the distribution
  barrier, the package name is re-planned from scratch rather than reused.
* **handler gating** -- the ``Restart <daemon> (handler)`` lines exist only on
  the pass whose ``checkpoint("install done")`` found the install request
  changed. The converged pass has no handler wave at all, and each upstream
  gate (``enable_webserver``, ``enable_php_fpm`` + ``fpm_state``) removes
  exactly its own line.

Seeding choices, none of them a bridge:

* the Ubuntu host is seeded as Ubuntu 24.04, so :func:`php_version` resolves
  ``8.3`` and the package line reads ``php8.3-mysql`` -- the same version the
  shipped ``php`` role installs there (deviation D3). The RedHat seed's
  distribution values are inert; the barrier still runs, because the body
  yields it uniformly on both families.
* the package stores are the family's own: ``apt_packages`` on Ubuntu,
  ``packages`` on RedHat. Each section asserts the *other* store stayed
  empty, so the apt/dnf switch provably does not leak between families.
* the service units start unknown (``services == {}``), so the handler's
  first-pass line is ``systemctl start`` -- faithful to Ansible's
  ``state: restarted`` on a stopped unit -- and the restart verb is what the
  ``reloaded``/``started`` gate tests read.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.core import Privilege
from reemote.roles import PhpMySqlVars, php_mysql
from reemote.roles.php_mysql import (
    NOTIFYING,
    REDHAT_PACKAGE,
    split_enablerepo,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import scoped
from tests.simulated_host import SimulatedHost

INSTALL_DEBIAN = "Install PHP MySQL dependencies (Debian)"
INSTALL_REDHAT = "Install PHP MySQL dependencies (RedHat)"
WEBSERVER_HANDLER = "Restart apache2 (handler)"
FPM_HANDLER = "Restart php8.3-fpm (handler)"
REDHAT_WEBSERVER_HANDLER = "Restart httpd (handler)"
REDHAT_FPM_HANDLER = "Restart php-fpm (handler)"


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one Ubuntu target, one Alpine host to be skipped.

    Both ``"Ubuntu"`` and ``"RedHat"`` are target families (the RedHat section
    below runs one), so only a third family proves the guard. The role
    variables ride on the entry's ``roles`` mapping under ``"php_mysql"``,
    written with the model's bare field names, which is what
    ``resolve_vars(PhpMySqlVars, "php_mysql", inventory)`` binds, so a test
    changes a variable exactly the way an operator does. The base entry keeps
    the role's defaults so the pinned trees below hold; parametrized
    overrides exercise the branches.
    """
    entry: dict[str, Any] = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"php_mysql": {}},
    }
    entry["roles"]["php_mysql"].update(overrides)
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
        },
    ]


def seed(host: SimulatedHost) -> None:
    """Pre-state: a stock Ubuntu 24.04 machine with no php-mysql yet.

    Everything empty except the distribution answer: the role installs the
    package and (re)starts units itself, and the simulation's mutators carry
    every store from there.
    """
    host.linux_distribution = {
        "name": "Ubuntu",
        "family": "Debian",
        "major": 24,
        "minor": 0,
        "release_meta": {},
    }
    host.apt_packages = {}
    host.services = {}
    host.enabled_services = set()


def make_hosts(
    inventory: list[dict[str, Any]], *, seed_target: bool = True
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded target.

    Only family-target entries are seeded when ``seed_target`` is on, so the
    Alpine host keeps its stock empty stores and an accidental request on it
    is caught by the untouched-store assertions.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if seed_target and entry.get("family") == "Ubuntu":
            seed(host)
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
    v = resolve_vars(PhpMySqlVars, "php_mysql", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, php_mysql(v), host_factory=factory, dry=dry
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


def request_record(report: Any, name: str):
    """The one planning record whose request is called *name*."""
    return next(
        record
        for record in report.records
        if record.planned is not None and record.planned.request.name == name
    )


def request_kwargs(report: Any, name: str) -> dict:
    """The forwarded keyword arguments of the one planned request called *name*."""
    return request_record(report, name).planned.request.kwargs


# --- the first pass really deploys the role -----------------------------------


async def test_first_pass_installs_the_package_and_runs_the_handler():
    """Install, checkpoint, webserver restart: the whole upstream play in one pass."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # The version-resolved package landed in the apt store, elevated.
    assert "php8.3-mysql" in host.apt_packages
    assert request_kwargs(report, INSTALL_DEBIAN)["packages"] == ("php8.3-mysql",)
    assert request_record(report, INSTALL_DEBIAN).planned.request.sudo is Privilege.ON

    # The install changed, so the checkpoint notified and the webserver handler ran.
    assert entry_named(report, INSTALL_DEBIAN).changed
    assert entry_named(report, WEBSERVER_HANDLER).changed
    assert host.services["apache2.service"] == "active"
    assert [e.name for e in changed_entries(report)] == [
        INSTALL_DEBIAN,
        WEBSERVER_HANDLER,
    ]


async def test_one_stream_is_three_waves_with_two_barriers():
    """Distribution read, install, checkpoint, handler -- the migration's shape.

    Ansible ran ``include_vars``, one task and a play-end handler. Here the
    stream carries exactly three waves closed by two barriers, and the log
    order is the task order.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert [type(b).__name__ for b in barriers(report)] == [
        "FactRequest",
        "CheckpointRequest",
    ]
    assert waves(report) == [0, 1, 2]
    ordered = [entry.name for entry in report.merged().log if entry.host == "ubuntu"]
    assert ordered == [INSTALL_DEBIAN, WEBSERVER_HANDLER]


# --- the Ubuntu version resolution (deviation D3) -----------------------------


async def test_package_name_follows_the_distribution_version():
    """Ubuntu 22.04 resolves 8.1 through the same table the php role uses."""
    inventory = make_inventory(enable_php_fpm=True)
    hosts = make_hosts(inventory)
    hosts["ubuntu"].linux_distribution = {
        "name": "Ubuntu",
        "family": "Debian",
        "major": 22,
        "minor": 4,
        "release_meta": {},
    }
    report = await run_role(inventory, hosts)

    assert "php8.1-mysql" in hosts["ubuntu"].apt_packages
    assert request_kwargs(report, INSTALL_DEBIAN)["packages"] == ("php8.1-mysql",)
    # The FPM default is derived from the *same* resolved version (D2).
    assert entry_named(report, "Restart php8.1-fpm (handler)").changed


async def test_default_version_override_beats_the_table():
    """``php_default_version_debian`` wins exactly as in the dependency role."""
    inventory = make_inventory(default_version_debian="8.2")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_DEBIAN)["packages"] == ("php8.2-mysql",)


async def test_package_override_skips_the_resolution():
    """``php_mysql_package`` is taken verbatim -- the README's shell of an override."""
    inventory = make_inventory(package="php8.2-mysql", enable_webserver=False)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    # Ubuntu 24.04 would resolve 8.3; the verbatim override wins instead.
    assert request_kwargs(report, INSTALL_DEBIAN)["packages"] == ("php8.2-mysql",)
    # The override changed on a fresh host, so the checkpoint notified...
    assert entry_named(report, INSTALL_DEBIAN).changed
    # ...but the webserver gate closed, so no handler line exists at all.
    assert [e.name for e in report.merged().log if e.name.endswith("(handler)")] == []


# --- the family guard ---------------------------------------------------------


async def test_alpine_host_emits_nothing():
    """The family guard is the body's opening ``if``, not a ``when`` on each op.

    Alpine has no upstream path at all -- the role ships no ``vars/Alpine.yml``
    and neither install task would run -- so it stays outside the target
    families: the host returns before its first ``yield`` and records no
    request and no barrier.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    skipped = hosts["web1"]
    assert host_records(report, "web1") == []
    assert [e for e in report.merged().log if e.host == "web1"] == []
    assert skipped.apt_packages == {}
    assert skipped.services == {}
    assert skipped.ran_shells == []


# --- the RedHat family --------------------------------------------------------


def make_redhat_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A one-host RedHat inventory mirroring the Ubuntu entry's branches.

    Upstream tests this family (the CI matrix runs rockylinux9) and its
    ``vars/RedHat.yml`` is a static package name, so the only per-host
    difference is the module: ``dnf.packages`` with ``enable_repos``.
    """
    entry: dict[str, Any] = {
        "host": "rocky",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"php_mysql": {}},
    }
    entry["roles"]["php_mysql"].update(overrides)
    return [entry]


def make_redhat_hosts(inventory: list[dict[str, Any]]) -> dict[str, SimulatedHost]:
    """Materialize the RedHat entry as a stock RHEL 9 machine, php-mysqlnd absent.

    The same seeding shape as the Ubuntu host plus the dnf-side store
    (``packages``; the apt-side ``apt_packages`` stays empty and is asserted
    so -- the family switch must not leak between the two package managers).
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        seed(host)
        # The Rocky answer: inert for the role (static RedHat names), but it
        # is what the barrier line of the pinned trees carries.
        host.linux_distribution = {
            "name": "Rocky",
            "family": "RedHat",
            "major": 9,
            "minor": 0,
            "release_meta": {},
        }
        host.packages = {}
        host.apt_packages = {}
        hosts[host.name] = host
    return hosts


async def test_redhat_first_pass_installs_the_package_with_dnf():
    """The same stream and checkpoint shape -- only the module and names differ."""
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    # The static vars/RedHat.yml name lands in the dnf store; apt is untouched.
    assert REDHAT_PACKAGE in host.packages
    assert host.apt_packages == {}
    kwargs = request_kwargs(report, INSTALL_REDHAT)
    assert kwargs["packages"] == (REDHAT_PACKAGE,)
    assert kwargs["enable_repos"] == ()
    assert request_record(report, INSTALL_REDHAT).planned.request.sudo is Privilege.ON

    # The dependency role's RedHat daemon defaults (D2) drive the handler.
    assert host.services["httpd.service"] == "active"
    assert entry_named(report, REDHAT_WEBSERVER_HANDLER, "rocky").changed
    ordered = [entry.name for entry in report.merged().log if entry.host == "rocky"]
    assert ordered == [INSTALL_REDHAT, REDHAT_WEBSERVER_HANDLER]
    assert waves(report, "rocky") == [0, 1, 2]


async def test_redhat_enablerepo_becomes_dnf_enable_repos():
    """``php_enablerepo: "remi,epel"`` -> one ``--enablerepo`` flag per id (D5).

    This is the exact Ansible ``yum: enablerepo=`` spelling; the default
    empty string instead renders no flag at all (asserted by the pinned
    ``sudo dnf install -y php-mysqlnd`` line in the RedHat tree below).
    """
    inventory = make_redhat_inventory(enablerepo="remi,epel")
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_REDHAT)["enable_repos"] == ("remi", "epel")
    assert "--enablerepo=remi --enablerepo=epel" in report.tree(show_commands=True)


async def test_enablerepo_is_inert_on_ubuntu():
    """The upstream role only reads ``php_enablerepo`` on the yum task (D5)."""
    inventory = make_inventory(enablerepo="remi")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert "enable_repos" not in request_kwargs(report, INSTALL_DEBIAN)
    assert "remi" not in report.tree(show_commands=True)


async def test_redhat_second_pass_changes_nothing():
    """Convergence rides the dnf package store."""
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the RedHat first pass must deploy something too"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert second.tree(show_commands=True) == RH_CONVERGED_TREE


# --- the handler gates --------------------------------------------------------


async def test_fpm_handler_chains_after_the_webserver_restart():
    """``enable_php_fpm`` adds the chained handler, upstream-first (D4).

    Ansible notified ``restart webserver``, whose completion notified
    ``restart php-fpm``; the documented chain recipe collapses to ordering the
    requests webserver-before-FPM on the same host, which is what the log
    shows.
    """
    inventory = make_inventory(enable_php_fpm=True)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    ordered = [entry.name for entry in report.merged().log if entry.host == "ubuntu"]
    assert ordered == [INSTALL_DEBIAN, WEBSERVER_HANDLER, FPM_HANDLER]
    assert hosts["ubuntu"].services["php8.3-fpm.service"] == "active"
    assert request_kwargs(report, FPM_HANDLER)["restarted"] is True


async def test_fpm_gate_closes_without_enable_php_fpm():
    """The default mirrors the dependency's default: no FPM handler runs."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert FPM_HANDLER not in [e.name for e in report.merged().log]


async def test_stopped_fpm_service_skips_the_fpm_handler():
    """The upstream ``when: php_fpm_state == 'started'`` gate is carried (D2).

    Restarting the FPM unit of a deliberately stopped service is not what the
    play would do, so an ``fpm_state: stopped`` host gets no FPM line even
    with the feature enabled.
    """
    inventory = make_inventory(enable_php_fpm=True, fpm_state="stopped")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    ordered = [entry.name for entry in report.merged().log if entry.host == "ubuntu"]
    assert ordered == [INSTALL_DEBIAN, WEBSERVER_HANDLER]


async def test_fpm_handler_state_selects_the_reload_verb():
    """``php_fpm_handler_state: reloaded`` maps through FPM_HANDLER_ACTIONS."""
    inventory = make_inventory(enable_php_fpm=True, fpm_handler_state="reloaded")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    reload_entry = entry_named(report, "Reload php8.3-fpm (handler)")
    assert reload_entry.changed
    assert request_kwargs(report, "Reload php8.3-fpm (handler)")["reloaded"] is True


async def test_only_a_changed_notifying_request_queues_the_handlers():
    """Drift one installed package away and only the install pass restarts.

    ``apt.packages`` is content-idempotent, so on the drifted pass only the
    install reports a change -- yet that name is in :data:`NOTIFYING`, so
    both handlers fire; the following pass names nobody and the handler wave
    is not appended at all.
    """
    inventory = make_inventory(enable_php_fpm=True)
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]
    del host.apt_packages["php8.3-mysql"]

    report = await run_role(inventory, hosts)
    assert entry_named(report, INSTALL_DEBIAN).changed
    assert "install done → 1 host notified" in report.tree(show_commands=True)

    third = await run_role(inventory, hosts)
    assert changed_entries(third) == []
    assert "install done → 0 hosts notified" in third.tree(show_commands=True)


async def test_converged_host_gets_no_handler_record():
    """No changed notifying entry means the handler wave holds nothing.

    ``service_handler`` yields no request for a host outside the notified
    set, so the wave is not even appended: the converged stream is two
    waves, not three.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    second = await run_role(inventory, hosts)

    assert [type(b).__name__ for b in barriers(second)] == [
        "FactRequest",
        "CheckpointRequest",
    ]
    assert waves(second) == [0, 1]
    assert [e.name for e in second.merged().log if e.name.endswith("(handler)")] == []


# --- convergence and the dry preview ------------------------------------------


async def test_second_pass_changes_nothing():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert second.tree(show_commands=True) == CONVERGED_TREE
    # The distribution barrier is a real read on every pass, not a cached plan.
    assert [type(b).__name__ for b in barriers(second)] == [
        "FactRequest",
        "CheckpointRequest",
    ]


async def test_dry_preview_stops_at_the_distribution_barrier():
    """``dry`` is a one-wave preview: the body parks at its very first barrier.

    Nothing is gathered or planned -- the role's first item is the
    ``LinuxDistribution`` barrier, so the preview shows the parked barrier and
    no request line at all. A converged rerun is the honest preview (§16.6).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]

    report = await run_role(inventory, hosts, dry=True)

    assert report.merged().log == []
    assert host.apt_packages == {}
    assert host.services == {}
    assert report.tree(show_commands=True) == DRY_PREVIEW_TREE


# --- the variables model ------------------------------------------------------


def test_split_enablerepo_shape():
    assert split_enablerepo("") == ()
    assert split_enablerepo("remi,epel") == ("remi", "epel")
    # Whitespace and blank parts (a trailing comma) are dropped.
    assert split_enablerepo(" remi , , epel,") == ("remi", "epel")


def test_vars_reject_a_malformed_version():
    with pytest.raises(ValidationError, match="dotted digits"):
        PhpMySqlVars(default_version_debian="8.x")


def test_vars_reject_bad_literal_values():
    with pytest.raises(ValidationError, match="fpm_state"):
        PhpMySqlVars(fpm_state="enabled")
    with pytest.raises(ValidationError, match="fpm_handler_state"):
        PhpMySqlVars(fpm_handler_state="rebooted")


def test_vars_are_frozen_and_reject_unknown_fields():
    v = PhpMySqlVars()
    with pytest.raises(ValidationError):
        v.enablerepo = "remi"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        # The prefixed inventory spelling is not a field name.
        PhpMySqlVars(php_enablerepo="remi")


def test_inventory_binds_the_prefixed_variables():
    v = resolve_vars(PhpMySqlVars, "php_mysql", make_inventory(enablerepo="remi"))

    assert v["ubuntu"].enablerepo == "remi"
    # The other role's host keeps the defaults: no php_mysql keys, nothing bound.
    assert v["web1"] == PhpMySqlVars()


def test_typoed_role_variable_is_reported_not_ignored():
    inventory = make_inventory(pakcage="php8.3-mysql")

    with pytest.raises(RoleVarsError, match="pakcage"):
        resolve_vars(PhpMySqlVars, "php_mysql", inventory)


def test_notifying_names_match_the_requests():
    # The exact task names of both install branches, and nothing else.
    assert NOTIFYING == frozenset({INSTALL_DEBIAN, INSTALL_REDHAT})


# --- composition --------------------------------------------------------------


async def test_composing_role_captures_no_outputs():
    """``yield from scoped(...)`` returns ``None`` on both paths.

    The role publishes no outputs -- but it still has to *return* on every
    path, the skipped host included, because a composing role reads a return
    value, not a log (design doc section 18.2).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    v = resolve_vars(PhpMySqlVars, "php_mysql", inventory)
    captured: dict[str, Any] = {}

    def parent(host):
        outputs = yield from scoped("php_mysql", php_mysql(v))(host)
        captured[host.name] = outputs

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(inventory, parent, host_factory=factory)

    assert captured == {"ubuntu": None, "web1": None}
    # The scope label reaches the report tree, the log names do not change.
    assert "php_mysql" in report.tree(show_commands=True)
    assert entry_named(report, WEBSERVER_HANDLER).changed


# --- the wave tree (design doc section 7.2) -----------------------------------

# Pinned from a real simulated run (the scratch-probe output, pasted verbatim).
# The barrier lines carry the fact answer as a raw dict and the checkpoint's
# notification count; the handler line is padded like every tree request.
FIRST_PASS_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PHP MySQL dependencies (Debian) [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php8.3-mysql
    barrier: install done → 1 host notified
  wave 2
    ubuntu: Restart apache2 (handler) [changed: apache2.service not running (None), will start]
        $ sudo systemctl start apache2.service"""

CONVERGED_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PHP MySQL dependencies (Debian) [no change: all packages present]
    barrier: install done → 0 hosts notified"""

DRY_PREVIEW_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → unknown until run"""

RH_FIRST_PASS_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 0, 'release_meta': {}}
  wave 1
    rocky: Install PHP MySQL dependencies (RedHat) [changed: 1 package(s) to install]
        $ sudo dnf install -y php-mysqlnd
    barrier: install done → 1 host notified
  wave 2
    rocky: Restart httpd (handler)  [changed: httpd.service not running (None), will start]
        $ sudo systemctl start httpd.service"""

RH_CONVERGED_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 0, 'release_meta': {}}
  wave 1
    rocky: Install PHP MySQL dependencies (RedHat) [no change: all packages present]
    barrier: install done → 0 hosts notified"""


async def test_tree_snapshot():
    """The whole run as one tree on both families: fact, install, checkpoint, handler.

    The second tree on each family is what a rerun prints -- one wave fewer,
    the handler wave gone -- and it is the preview ``dry`` deliberately
    refuses to fake (§16.6).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert first.tree(show_commands=True) == FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == CONVERGED_TREE

    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert first.tree(show_commands=True) == RH_FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == RH_CONVERGED_TREE
