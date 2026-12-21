# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``php_pgsql`` role.

The role is library code, so it is imported (``from reemote.roles import
php_pgsql``) and replayed against ``SimulatedHost`` through the real wave
driver: ``run_waves(inventory, php_pgsql(v), host_factory=...)``. There is no
harness of its own -- the distribution read and the ``install done`` checkpoint
are barriers *inside* the body and the driver runs them, so a test only runs the
role (the ``tests/roles/test_php_redis.py`` precedent). Nor does it need a
``SimulatedHost`` subclass: the role yields no ``act`` barrier and mutates no
store outside the package and service state the base simulation already carries.

Three assertions carry the migration's claims:

* **convergence** -- run the role, then run it again against the same persistent
  hosts, and the second pass reports no change anywhere. The rerun re-derives
  the package name and the handler unit through the distribution barrier rather
  than reusing a cached plan.
* **the versioned literal (deviation D4)** -- ``vars/Debian.yml`` ships the
  hardcoded name ``php8.3-pgsql``. Upstream neither interpolates
  ``php_default_version_debian`` here (as php-mysql does) nor uses the unversioned
  ``php-pgsql``/``php-redis`` spelling the other extension roles carry, so the
  release and the version variable move only the *handler* unit. That is proven
  by running the role on an Ubuntu 22.04 host and by setting the variable.
* **handler gating** -- the ``Restart <daemon> (handler)`` lines exist only on
  the pass whose ``checkpoint("install done")`` found the install request
  changed, and each upstream gate (``enable_webserver``, ``enable_php_fpm`` +
  ``fpm_state``) removes exactly its own line.

Seeding choices, none of them a bridge:

* the Ubuntu host is seeded as Ubuntu 24.04, so :func:`~reemote.roles.php.php_version`
  resolves ``8.3`` -- which coincidentally matches the hardcoded package literal,
  while the carried FPM handler unit reads ``php8.3-fpm`` (deviations D1/D2/D4).
* the Rocky host needs no ``repo_list`` and no ``shell_results``: this role has no
  repository step ahead of the install, so both families stream three waves on
  the installing pass and two on a settled host. That symmetry -- and the reason
  the RedHat stream still reads the distribution fact -- is asserted directly.
* the package stores are the family's own: ``apt_packages`` on Ubuntu,
  ``packages`` on RedHat. Each section asserts the *other* store stayed empty, so
  the apt/dnf switch provably does not leak between families.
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
from reemote.roles import PhpPgsqlVars, php_pgsql
from reemote.roles.php_pgsql import (
    DEBIAN_PACKAGE,
    DEFAULT_ENABLEREPO,
    NOTIFYING,
    REDHAT_FPM_DAEMON,
    REDHAT_PACKAGE,
    REDHAT_WEBSERVER_DAEMON,
    TARGET_FAMILIES,
    resolve_pgsql,
    split_enablerepo,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import scoped
from tests.simulated_host import SimulatedHost

INSTALL_DEBIAN = "Install PHP PostgreSQL dependencies (Debian)."
INSTALL_REDHAT = "Install PHP PostgreSQL dependencies (RedHat)."
WEBSERVER_HANDLER = "Restart apache2 (handler)"
FPM_HANDLER = "Restart php8.3-fpm (handler)"
REDHAT_WEBSERVER_HANDLER = "Restart httpd (handler)"
REDHAT_FPM_HANDLER = "Restart php-fpm (handler)"

# The two install command lines, from the probe run: apt's canonical elevated
# invocation, and dnf with no repository scope -- upstream's
# ``default(omit, true)`` on an empty ``php_enablerepo`` (D3).
APT_INSTALL = (
    'sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef"'
    ' -o Dpkg::Options::="--force-confold" install'
)
DNF_INSTALL = "sudo dnf install -y"

ROCKY = {"name": "Rocky", "family": "RedHat", "major": 9, "minor": 0, "release_meta": {}}
UBUNTU_2404 = {
    "name": "Ubuntu",
    "family": "Debian",
    "major": 24,
    "minor": 0,
    "release_meta": {},
}


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one Ubuntu target, one Alpine host to be skipped.

    Both ``"Ubuntu"`` and ``"RedHat"`` are target families (the RedHat section
    below runs one), so only a third family proves the guard. The role variables
    ride on the entry's ``roles`` mapping under ``"php_pgsql"``, written with the
    model's bare field names, which is what
    ``resolve_vars(PhpPgsqlVars, "php_pgsql", inventory)`` binds, so a test
    changes a variable exactly the way an operator does. The base entry keeps the
    role's defaults so the pinned trees below hold; parametrized overrides
    exercise the branches.
    """
    entry: dict[str, Any] = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"php_pgsql": {}},
    }
    entry["roles"]["php_pgsql"].update(overrides)
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
        },
    ]


def seed(host: SimulatedHost) -> None:
    """Pre-state: a stock Ubuntu 24.04 machine with no php8.3-pgsql yet.

    Everything empty except the distribution answer: the role installs the
    package and (re)starts units itself, and the simulation's mutators carry
    every store from there. No shell is seeded, because neither path runs one --
    this role has no repository step (contrast the sibling php_memcached D3).
    """
    host.linux_distribution = dict(UBUNTU_2404)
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
    v = resolve_vars(PhpPgsqlVars, "php_pgsql", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(inventory, php_pgsql(v), host_factory=factory, dry=dry)
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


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

    # The literal vars/Debian.yml name landed in the apt store, elevated.
    assert DEBIAN_PACKAGE in host.apt_packages
    assert request_kwargs(report, INSTALL_DEBIAN)["packages"] == (DEBIAN_PACKAGE,)
    assert request_record(report, INSTALL_DEBIAN).planned.request.sudo is Privilege.ON

    # No RedHat-only work leaked onto the Debian path (D3).
    assert host.ran_shells == []
    assert "enable_repos" not in request_kwargs(report, INSTALL_DEBIAN)
    assert host.packages == {}

    # The install changed, so the checkpoint notified and the webserver handler ran.
    assert entry_named(report, INSTALL_DEBIAN).changed
    assert f"{APT_INSTALL} {DEBIAN_PACKAGE}" in report.tree(show_commands=True)
    assert entry_named(report, WEBSERVER_HANDLER).changed
    assert host.services["apache2.service"] == "active"
    assert [e.name for e in changed_entries(report)] == [INSTALL_DEBIAN, WEBSERVER_HANDLER]


async def test_one_stream_is_three_waves_with_two_barriers():
    """Distribution read, install, checkpoint, handler -- the migration's shape.

    Ansible ran ``include_vars``, one task and a play-end handler for two
    handlers. Here the stream carries exactly three waves closed by two barriers,
    and the log order is the task order.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert [type(b).__name__ for b in barriers(report)] == ["FactRequest", "CheckpointRequest"]
    assert waves(report) == [0, 1, 2]
    ordered = [entry.name for entry in report.merged().log if entry.host == "ubuntu"]
    assert ordered == [INSTALL_DEBIAN, WEBSERVER_HANDLER]


# --- the versioned Debian literal (deviation D4) ------------------------------


async def test_debian_package_is_a_hardcoded_versioned_literal():
    """``php8.3-pgsql`` is the literal in ``vars/Debian.yml``, verbatim (D4).

    The contrast is worth pinning: :mod:`~reemote.roles.php_mysql` interpolates
    ``php{{ php_default_version_debian }}-mysql`` and the other extension roles
    use an unversioned name, so this is the one sibling whose *default* package
    carries a PHP version upstream chose by hand.
    """
    assert DEBIAN_PACKAGE == "php8.3-pgsql"
    assert REDHAT_PACKAGE == "php-pgsql"

    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert f"install {DEBIAN_PACKAGE}" in report.tree(show_commands=True)


async def test_package_name_is_static_across_ubuntu_versions():
    """Ubuntu 22.04 installs the same ``php8.3-pgsql`` as 24.04 -- no version.

    Upstream's Debian task name is the literal from ``vars/Debian.yml``, with no
    ``{{ php_default_version_debian }}`` interpolation, so the release only moves
    the *handler* unit the carried dependency defaults derive (D1/D2/D4). On a
    22.04 host the two therefore disagree -- which is upstream's own behavior, and
    why the README tells operators to set the package field.
    """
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

    assert request_kwargs(report, INSTALL_DEBIAN)["packages"] == (DEBIAN_PACKAGE,)
    assert DEBIAN_PACKAGE in hosts["ubuntu"].apt_packages
    # The FPM unit does follow the version, through the same table php uses.
    assert entry_named(report, "Restart php8.1-fpm (handler)").changed


async def test_default_version_override_only_moves_the_fpm_unit():
    """``php_default_version_debian`` reaches the handler, never the package."""
    inventory = make_inventory(default_version_debian="8.2", enable_php_fpm=True)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_DEBIAN)["packages"] == (DEBIAN_PACKAGE,)
    assert entry_named(report, "Restart php8.2-fpm (handler)").changed


async def test_package_override_wins():
    """``php_pgsql_package`` is taken verbatim -- the README's full-name override.

    This is also the escape hatch the versioned literal needs on a release whose
    default PHP is not 8.3: the pinned tree below shows the override reaching the
    apt command line while the closed webserver gate removes the whole handler
    wave.
    """
    inventory = make_inventory(package="php8.1-pgsql", enable_webserver=False)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_DEBIAN)["packages"] == ("php8.1-pgsql",)
    assert "php8.1-pgsql" in hosts["ubuntu"].apt_packages
    assert DEBIAN_PACKAGE not in hosts["ubuntu"].apt_packages
    # The override changed on a fresh host, so the checkpoint notified...
    assert entry_named(report, INSTALL_DEBIAN).changed
    # ...but the webserver gate closed, so no handler line exists at all.
    assert [e.name for e in report.merged().log if e.name.endswith("(handler)")] == []
    assert report.tree(show_commands=True) == PACKAGE_OVERRIDE_TREE


async def test_enablerepo_is_inert_on_ubuntu():
    """The upstream role only reads ``php_enablerepo`` on the yum task (D3)."""
    inventory = make_inventory(enablerepo="remi")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert "enable_repos" not in request_kwargs(report, INSTALL_DEBIAN)
    assert "remi" not in report.tree(show_commands=True)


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
    assert TARGET_FAMILIES == ("Ubuntu", "RedHat")
    assert host_records(report, "web1") == []
    assert [e for e in report.merged().log if e.host == "web1"] == []
    assert skipped.apt_packages == {}
    assert skipped.packages == {}
    assert skipped.services == {}
    assert skipped.ran_shells == []


# --- the RedHat family --------------------------------------------------------


def make_redhat_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A one-host RedHat inventory mirroring the Ubuntu entry's branches.

    Upstream supports this family (``vars/RedHat.yml``, the yum task, and
    molecule's default image is ``rockylinux9`` even though the CI matrix has that
    platform commented out), and its package name is static, so the only
    per-family difference from the Debian path is the module: ``dnf.packages``
    carrying ``enable_repos`` from ``php_enablerepo`` (D3).
    """
    entry: dict[str, Any] = {
        "host": "rocky",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"php_pgsql": {}},
    }
    entry["roles"]["php_pgsql"].update(overrides)
    return [entry]


def make_redhat_hosts(inventory: list[dict[str, Any]]) -> dict[str, SimulatedHost]:
    """Materialize the RedHat entry as a stock RHEL 9 machine, php-pgsql absent.

    The same seeding shape as the Ubuntu host plus the dnf package store (the
    apt-side ``apt_packages`` stays empty and is asserted so -- the family switch
    must not leak between the two package managers). No ``repo_list`` and no
    ``shell_results`` are seeded, because this role neither reads the repository
    listing nor shells a command: that is the difference from the sibling
    :mod:`~reemote.roles.php_memcached` role's RedHat stream.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        seed(host)
        # The Rocky answer: inert for the package name (static on both families)
        # and for the daemon names, but it is what the barrier line of the pinned
        # trees carries.
        host.linux_distribution = dict(ROCKY)
        host.packages = {}
        host.apt_packages = {}
        hosts[host.name] = host
    return hosts


async def test_redhat_first_pass_installs_with_no_repo_flag():
    """The RedHat stream is the same three waves: read, install, checkpoint, handler."""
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

    # No shell, no repository read -- and the same wave count as Ubuntu.
    assert host.ran_shells == []
    assert [type(b).__name__ for b in barriers(report, "rocky")] == [
        "FactRequest",
        "CheckpointRequest",
    ]
    assert waves(report, "rocky") == [0, 1, 2]

    # The dependency role's RedHat daemon defaults (D2) drive the handler.
    assert host.services["httpd.service"] == "active"
    assert entry_named(report, REDHAT_WEBSERVER_HANDLER, "rocky").changed
    ordered = [entry.name for entry in report.merged().log if entry.host == "rocky"]
    assert ordered == [INSTALL_REDHAT, REDHAT_WEBSERVER_HANDLER]
    assert report.tree(show_commands=True) == RH_FIRST_PASS_TREE


async def test_default_enablerepo_is_empty_so_the_flag_is_omitted():
    """``php_enablerepo: ""`` is upstream's literal here, unlike php-redis (D3).

    The sibling :mod:`~reemote.roles.php_redis` role's defaults file carries
    ``epel`` and therefore ships ``--enablerepo=epel``; this one carries the empty
    string, and ``default(omit, true)`` dropped the flag, so the default RedHat
    command is a bare install.
    """
    assert DEFAULT_ENABLEREPO == ""
    assert PhpPgsqlVars().enablerepo == ""

    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert "--enablerepo" not in report.tree(show_commands=True)
    assert f"{DNF_INSTALL} {REDHAT_PACKAGE}" in report.tree(show_commands=True)


async def test_redhat_enablerepo_renders_one_flag_per_id():
    """``php_enablerepo: "remi,epel"`` -- the exact Ansible ``yum: enablerepo=``."""
    inventory = make_redhat_inventory(enablerepo="remi,epel")
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_REDHAT)["enable_repos"] == ("remi", "epel")
    assert "--enablerepo=remi --enablerepo=epel" in report.tree(show_commands=True)


async def test_redhat_enablerepo_takes_the_molecule_value():
    """The shape the role's own converge playbook uses: ``remi,remi-php82``."""
    inventory = make_redhat_inventory(enablerepo="remi,remi-php82")
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_REDHAT)["enable_repos"] == ("remi", "remi-php82")
    assert "--enablerepo=remi --enablerepo=remi-php82 php-pgsql" in report.tree(show_commands=True)


async def test_redhat_package_override_wins():
    """A software-collections spelling is one override away, not a code change."""
    inventory = make_redhat_inventory(package="php72-php-pgsql")
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_REDHAT)["packages"] == ("php72-php-pgsql",)
    assert "php72-php-pgsql" in hosts["rocky"].packages
    assert REDHAT_PACKAGE not in hosts["rocky"].packages


async def test_distribution_read_is_inert_on_redhat():
    """The barrier still runs, but nothing it returns changes the RedHat plan.

    Both package names are static and the RedHat FPM unit is the plain
    ``php-fpm`` service, so a different major release resolves to the same three
    waves and the same command line (D1/D2).
    """
    hv = PhpPgsqlVars(enable_php_fpm=True, default_version_debian="8.3")

    assert resolve_pgsql(hv, "RedHat", ROCKY) == resolve_pgsql(
        hv, "RedHat", {**ROCKY, "major": 8}
    )
    resolved = resolve_pgsql(hv, "RedHat", ROCKY)
    assert resolved.packages == (REDHAT_PACKAGE,)
    assert resolved.enable_repos == ()
    assert (resolved.webserver_daemon, resolved.fpm_daemon) == (
        REDHAT_WEBSERVER_DAEMON,
        REDHAT_FPM_DAEMON,
    )


async def test_redhat_second_pass_changes_nothing():
    """Convergence rides the dnf package store, with no repository state to carry."""
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the RedHat first pass must deploy something too"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert hosts["rocky"].ran_shells == []
    assert second.tree(show_commands=True) == RH_CONVERGED_TREE


# --- the handler gates --------------------------------------------------------


async def test_fpm_handler_chains_after_the_webserver_restart():
    """``enable_php_fpm`` adds the chained handler, upstream-first (D2/D5).

    Ansible notified ``restart webserver``, whose completion notified
    ``restart php-fpm``; the documented chain recipe collapses to ordering the
    requests webserver-before-FPM on the same host, which is what the log shows.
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


async def test_daemon_overrides_rename_both_handlers():
    """The two carried daemon variables reach the handler unit and its name (D2)."""
    inventory = make_inventory(
        enable_php_fpm=True, webserver_daemon="nginx", fpm_daemon="php8.3-fpm"
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    ordered = [entry.name for entry in report.merged().log if entry.host == "ubuntu"]
    assert ordered == [
        INSTALL_DEBIAN,
        "Restart nginx (handler)",
        "Restart php8.3-fpm (handler)",
    ]
    assert hosts["ubuntu"].services["nginx.service"] == "active"


async def test_redhat_fpm_handler_uses_the_dependency_default():
    """On RedHat the carried defaults are ``httpd`` and ``php-fpm`` (D2)."""
    inventory = make_redhat_inventory(enable_php_fpm=True)
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    ordered = [entry.name for entry in report.merged().log if entry.host == "rocky"]
    assert ordered == [INSTALL_REDHAT, REDHAT_WEBSERVER_HANDLER, REDHAT_FPM_HANDLER]
    assert hosts["rocky"].services["php-fpm.service"] == "active"


async def test_only_a_changed_notifying_request_queues_the_handlers():
    """Drift the installed package away and only that pass restarts.

    ``apt.packages`` is content-idempotent, so on the drifted pass only the
    install reports a change -- yet that name is in :data:`NOTIFYING`, so both
    handlers fire; the following pass names nobody and the handler wave is not
    appended at all.
    """
    inventory = make_inventory(enable_php_fpm=True)
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    host = hosts["ubuntu"]
    del host.apt_packages[DEBIAN_PACKAGE]

    report = await run_role(inventory, hosts)
    assert entry_named(report, INSTALL_DEBIAN).changed
    assert "install done → 1 host notified" in report.tree(show_commands=True)

    third = await run_role(inventory, hosts)
    assert changed_entries(third) == []
    assert "install done → 0 hosts notified" in third.tree(show_commands=True)


async def test_converged_host_gets_no_handler_record():
    """No changed notifying entry means the handler wave holds nothing.

    ``service_handler`` yields no request for a host outside the notified set, so
    the wave is not even appended: the converged stream is two waves, not three.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)

    second = await run_role(inventory, hosts)

    assert [type(b).__name__ for b in barriers(second)] == ["FactRequest", "CheckpointRequest"]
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
    assert [type(b).__name__ for b in barriers(second)] == ["FactRequest", "CheckpointRequest"]


async def test_dry_preview_stops_at_the_distribution_barrier():
    """``dry`` is a one-wave preview: the body parks at its very first barrier.

    Nothing is gathered or planned -- the role's first item is the
    ``LinuxDistribution`` barrier on both families, so the preview shows the
    parked barrier and no request line at all. A converged rerun is the honest
    preview (§16.6).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]

    report = await run_role(inventory, hosts, dry=True)

    assert report.merged().log == []
    assert host.apt_packages == {}
    assert host.services == {}
    assert report.tree(show_commands=True) == DRY_PREVIEW_TREE


async def test_dry_preview_installs_nothing_on_redhat():
    """The RedHat preview stops at the same barrier, flag and all."""
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    host = hosts["rocky"]

    report = await run_role(inventory, hosts, dry=True)

    assert host.packages == {}
    assert host.ran_shells == []
    assert INSTALL_REDHAT not in report.tree(show_commands=True)


# --- the variables model ------------------------------------------------------


def test_split_enablerepo_shape():
    assert split_enablerepo("") == ()
    assert split_enablerepo("epel") == ("epel",)
    assert split_enablerepo("remi,epel") == ("remi", "epel")
    # Whitespace and blank parts (a trailing comma) are dropped.
    assert split_enablerepo(" remi , , epel,") == ("remi", "epel")


def test_resolve_pgsql_debian_side():
    """The pure half of the Ubuntu branch: literal package, versioned FPM unit."""
    hv = PhpPgsqlVars()
    resolved = resolve_pgsql(hv, "Ubuntu", UBUNTU_2404)

    assert resolved.packages == (DEBIAN_PACKAGE,)
    # apt has no transaction-scoping flag and upstream never read enablerepo here.
    assert resolved.enable_repos == ()
    assert (resolved.webserver_daemon, resolved.fpm_daemon) == ("apache2", "php8.3-fpm")


def test_resolve_pgsql_keeps_package_and_unit_independent():
    """The D4 trap, stated as a function of the resolution alone.

    A host told to run PHP 8.1 still gets the 8.3 package: the package is a
    literal, the unit is derived. Recording the mismatch is the migration's job --
    silently interpolating would be the failure this batch avoids.
    """
    hv = PhpPgsqlVars(default_version_debian="8.1", enable_php_fpm=True)
    resolved = resolve_pgsql(hv, "Ubuntu", UBUNTU_2404)

    assert resolved.packages == (DEBIAN_PACKAGE,)
    assert resolved.fpm_daemon == "php8.1-fpm"


def test_vars_reject_a_malformed_version():
    with pytest.raises(ValidationError, match="dotted digits"):
        PhpPgsqlVars(default_version_debian="8.x")


def test_vars_reject_an_empty_package():
    with pytest.raises(ValidationError, match="non-empty package name"):
        PhpPgsqlVars(package="   ")


def test_vars_reject_bad_literal_values():
    with pytest.raises(ValidationError, match="fpm_state"):
        PhpPgsqlVars(fpm_state="enabled")
    with pytest.raises(ValidationError, match="fpm_handler_state"):
        PhpPgsqlVars(fpm_handler_state="rebooted")


def test_vars_are_frozen_and_reject_unknown_fields():
    v = PhpPgsqlVars()
    with pytest.raises(ValidationError):
        v.enablerepo = "remi"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        # The prefixed inventory spelling is not a field name.
        PhpPgsqlVars(php_enablerepo="remi")


def test_inventory_binds_the_prefixed_variables():
    v = resolve_vars(PhpPgsqlVars, "php_pgsql", make_inventory(enablerepo="remi,epel"))

    assert v["ubuntu"].enablerepo == "remi,epel"
    # The other role's host keeps the defaults: no php_pgsql keys, nothing bound.
    assert v["web1"] == PhpPgsqlVars()


def test_typoed_role_variable_is_reported_not_ignored():
    inventory = make_inventory(pakcage="php8.1-pgsql")

    with pytest.raises(RoleVarsError, match="pakcage"):
        resolve_vars(PhpPgsqlVars, "php_pgsql", inventory)


def test_notifying_names_match_the_requests():
    # The exact task names of both install branches, and nothing else: the
    # upstream play has no third task that could notify.
    assert NOTIFYING == frozenset({INSTALL_DEBIAN, INSTALL_REDHAT})


# --- composition --------------------------------------------------------------


async def test_composing_role_captures_no_outputs():
    """``yield from scoped(...)`` returns ``None`` on both paths.

    The role publishes no outputs -- but it still has to *return* on every path,
    the skipped host included, because a composing role reads a return value, not
    a log (design doc section 18.2).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    v = resolve_vars(PhpPgsqlVars, "php_pgsql", inventory)
    captured: dict[str, Any] = {}

    def parent(host):
        outputs = yield from scoped("php_pgsql", php_pgsql(v))(host)
        captured[host.name] = outputs

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(inventory, parent, host_factory=factory)

    assert captured == {"ubuntu": None, "web1": None}
    # The scope label reaches the report tree, the log names do not change.
    assert "php_pgsql" in report.tree(show_commands=True)
    assert entry_named(report, WEBSERVER_HANDLER).changed


# --- the wave tree (design doc section 7.2) -----------------------------------

# Pinned from a real simulated run (dist/pg_probe.py, pasted verbatim). The
# barrier lines carry the fact answer as a raw dict and the checkpoint's
# notification count; the handler line is padded like every tree request -- the
# RedHat one carries two spaces before ``[changed:`` because ``httpd`` is shorter
# than the request-column width.
FIRST_PASS_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PHP PostgreSQL dependencies (Debian). [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php8.3-pgsql
    barrier: install done → 1 host notified
  wave 2
    ubuntu: Restart apache2 (handler) [changed: apache2.service not running (None), will start]
        $ sudo systemctl start apache2.service"""

CONVERGED_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PHP PostgreSQL dependencies (Debian). [no change: all packages present]
    barrier: install done → 0 hosts notified"""

DRY_PREVIEW_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → unknown until run"""

PACKAGE_OVERRIDE_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PHP PostgreSQL dependencies (Debian). [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php8.1-pgsql
    barrier: install done → 1 host notified"""

RH_FIRST_PASS_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 0, 'release_meta': {}}
  wave 1
    rocky: Install PHP PostgreSQL dependencies (RedHat). [changed: 1 package(s) to install]
        $ sudo dnf install -y php-pgsql
    barrier: install done → 1 host notified
  wave 2
    rocky: Restart httpd (handler)  [changed: httpd.service not running (None), will start]
        $ sudo systemctl start httpd.service"""

RH_CONVERGED_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 0, 'release_meta': {}}
  wave 1
    rocky: Install PHP PostgreSQL dependencies (RedHat). [no change: all packages present]
    barrier: install done → 0 hosts notified"""


async def test_tree_snapshot():
    """The whole run as one tree on both families: read, install, handler.

    The second tree on each family is what a rerun prints -- the handler wave
    gone, on both branches -- and it is the preview ``dry`` deliberately refuses
    to fake (§16.6). Both families stream the same three waves, which is this
    role's shape: no repository step sits ahead of the install.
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
