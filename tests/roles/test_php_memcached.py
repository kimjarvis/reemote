# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``php_memcached`` role.

The role is library code, so it is imported (``from reemote.roles import
php_memcached``) and replayed against ``SimulatedHost`` through the real wave
driver: ``run_waves(inventory, php_memcached(v), host_factory=...)``. There is no
harness of its own -- the distribution read, the repository read, the
``config-manager`` action and the ``install done`` checkpoint are barriers
*inside* the body and the driver runs them, so a test only runs the role (the
``tests/roles/test_apache.py`` precedent).

Three assertions carry the migration's claims:

* **convergence** -- run the role, then run it again against the same persistent
  hosts, and the second pass reports no change anywhere. The rerun re-derives
  the package name and the handler unit through the distribution barrier rather
  than reusing a cached plan.
* **the CRB gate (deviation D3)** -- the RedHat stream reads
  ``dnf.DnfRepoList`` and shells ``dnf config-manager --set-enabled crb`` *only*
  while that read says the repository is off. A host whose CRB is already
  enabled runs no command at all, and the converged rerun adds none either --
  which is the behaviour of the Ansible module this maps, and the reason the
  step is a gated ``act`` rather than :mod:`reemote.roles.certbot`'s
  unconditional one. The action is also absent from :data:`NOTIFYING`, so a pass
  that only enables the repository restarts nothing.
* **handler gating** -- the ``Restart <daemon> (handler)`` lines exist only on
  the pass whose ``checkpoint("install done")`` found the install request
  changed, and each upstream gate (``enable_webserver``, ``enable_php_fpm`` +
  ``fpm_state``) removes exactly its own line.

Seeding choices, none of them a bridge:

* the Ubuntu host is seeded as Ubuntu 24.04, so :func:`~reemote.roles.php.php_version`
  resolves ``8.3``: the *package* stays ``php-memcached`` (static on both
  families here, unlike the sibling :mod:`~reemote.roles.php_mysql` role) while
  the carried FPM handler unit reads ``php8.3-fpm`` (deviations D1/D2).
* the Rocky host is seeded with a real Rocky 9 ``dnf repolist --all`` answer in
  which ``crb`` is ``disabled`` -- the stock state upstream's CI image is in, and
  the reason the enable task exists. ``PhpMemcachedSimulatedHost._run_shell``
  flips that row to ``enabled`` when the command succeeds, the sanctioned
  in-stream side effect for a raw ``Shell`` action that mutates no file store
  (the :class:`tests.roles.test_certbot.CertbotSimulatedHost` precedent), so the
  second pass exercises the gate rather than replaying the first pass's state.
* the package stores are the family's own: ``apt_packages`` on Ubuntu,
  ``packages`` on RedHat. Each section asserts the *other* store stayed empty,
  so the apt/dnf switch provably does not leak between families.
* the service units start unknown (``services == {}``), so the handler's
  first-pass line is ``systemctl start`` -- faithful to Ansible's
  ``state: restarted`` on a stopped unit -- and the restart verb is what the
  ``reloaded``/``started`` gate tests read.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import CommandError, run_waves
from reemote.core import Privilege
from reemote.roles import PhpMemcachedVars, php_memcached
from reemote.roles.php_memcached import (
    CRB_ENABLE_COMMAND,
    DEBIAN_PACKAGE,
    NOTIFYING,
    REDHAT_PACKAGE,
    crb_enabled,
    split_enablerepo,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import scoped
from tests.simulated_host import SimulatedHost

INSTALL_DEBIAN = "Install PHP Memcached extension (Debian)."
INSTALL_REDHAT = "Install PHP Memcached extension (RedHat)."
CRB_TASK = "Enable CRB repository (RedHat-based systems)."
WEBSERVER_HANDLER = "Restart apache2 (handler)"
FPM_HANDLER = "Restart php8.3-fpm (handler)"
REDHAT_WEBSERVER_HANDLER = "Restart httpd (handler)"
REDHAT_FPM_HANDLER = "Restart php-fpm (handler)"

# The exact shell the CRB act barrier renders (the shell_results key): sudo is a
# bare prefix on the whole command, like every other act barrier.
CRB_SHELL = f"sudo {CRB_ENABLE_COMMAND}"
OK = {"exit_status": 0, "stdout": "", "stderr": ""}

# A stock Rocky 9 ``dnf repolist --all`` answer -- alphabetical rows, the CodeReady
# Builder repository present but off, which is exactly the state upstream's
# ``Enable CRB repository`` task exists for.
ROCKY_REPOS: list[dict[str, str]] = [
    {"repoid": "appstream", "name": "Rocky Linux 9 - AppStream", "status": "enabled"},
    {"repoid": "baseos", "name": "Rocky Linux 9 - BaseOS", "status": "enabled"},
    {"repoid": "crb", "name": "Rocky Linux 9 - CRB", "status": "disabled"},
    {"repoid": "extras", "name": "Rocky Linux 9 - Extras", "status": "enabled"},
]


class PhpMemcachedSimulatedHost(SimulatedHost):
    """``SimulatedHost`` whose successful ``config-manager`` enables ``crb``.

    The *answer* still comes from ``shell_results`` through ``super()`` -- nothing
    is faked; only the repository state the real command leaves behind is updated,
    the moment the enable exits zero. Without it the second pass would re-run the
    command forever and the D3 gate would never be exercised.
    """

    async def _run_shell(self, shell: str) -> Any:
        result = await super()._run_shell(shell)
        if shell == CRB_SHELL and result.exit_status == 0:
            for repo in self.repo_list:
                if repo.get("repoid") == "crb":
                    repo["status"] = "enabled"
        return result


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one Ubuntu target, one Alpine host to be skipped.

    Both ``"Ubuntu"`` and ``"RedHat"`` are target families (the RedHat section
    below runs one), so only a third family proves the guard. The role variables
    ride on the entry's ``roles`` mapping under ``"php_memcached"``, written with
    the model's bare field names, which is what
    ``resolve_vars(PhpMemcachedVars, "php_memcached", inventory)`` binds, so a
    test changes a variable exactly the way an operator does. The base entry keeps
    the role's defaults so the pinned trees below hold; parametrized overrides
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
        "roles": {"php_memcached": {}},
    }
    entry["roles"]["php_memcached"].update(overrides)
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
        },
    ]


def seed(host: PhpMemcachedSimulatedHost) -> None:
    """Pre-state: a stock Ubuntu 24.04 machine with no php-memcached yet.

    Everything empty except the distribution answer: the role installs the
    package and (re)starts units itself, and the simulation's mutators carry
    every store from there. No shell is seeded, because the Ubuntu path runs
    none -- the CRB read and enable are RedHat-only (D3).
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
) -> dict[str, PhpMemcachedSimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded target.

    Only family-target entries are seeded when ``seed_target`` is on, so the
    Alpine host keeps its stock empty stores and an accidental request on it
    is caught by the untouched-store assertions.
    """
    hosts: dict[str, PhpMemcachedSimulatedHost] = {}
    for entry in inventory:
        host = PhpMemcachedSimulatedHost.from_inventory(entry)
        if seed_target and entry.get("family") == "Ubuntu":
            seed(host)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, PhpMemcachedSimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts.

    The same ``Host`` objects come back for every entry, so state survives from
    one pass to the next -- which is the whole point of the second run.
    """
    v = resolve_vars(PhpMemcachedVars, "php_memcached", inventory)

    def factory(entry: dict[str, Any]) -> PhpMemcachedSimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, php_memcached(v), host_factory=factory, dry=dry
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

    # The static vars/Debian.yml name landed in the apt store, elevated.
    assert DEBIAN_PACKAGE in host.apt_packages
    assert request_kwargs(report, INSTALL_DEBIAN)["packages"] == (DEBIAN_PACKAGE,)
    assert request_record(report, INSTALL_DEBIAN).planned.request.sudo is Privilege.ON

    # No RedHat-only work leaked onto the Debian path (D3).
    assert host.ran_shells == []
    assert "enable_repos" not in request_kwargs(report, INSTALL_DEBIAN)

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


# --- the static package name (deviation D1) -----------------------------------


async def test_package_name_is_static_across_ubuntu_versions():
    """Ubuntu 22.04 installs the same ``php-memcached`` as 24.04 -- no version.

    Upstream's Debian task name is the literal ``php-memcached`` from
    ``vars/Debian.yml``, with no ``{{ php_default_version_debian }}``
    interpolation, so the release only moves the *handler* unit the carried
    dependency defaults derive (D1/D2).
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
    """``php_memcached_package`` is taken verbatim -- the README's php5 override."""
    inventory = make_inventory(package="php5-memcached", enable_webserver=False)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_DEBIAN)["packages"] == ("php5-memcached",)
    assert "php5-memcached" in hosts["ubuntu"].apt_packages
    # The override changed on a fresh host, so the checkpoint notified...
    assert entry_named(report, INSTALL_DEBIAN).changed
    # ...but the webserver gate closed, so no handler line exists at all.
    assert [e.name for e in report.merged().log if e.name.endswith("(handler)")] == []


async def test_enablerepo_is_inert_on_ubuntu():
    """The upstream role only reads ``php_enablerepo`` on the yum task (D5)."""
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
    assert host_records(report, "web1") == []
    assert [e for e in report.merged().log if e.host == "web1"] == []
    assert skipped.apt_packages == {}
    assert skipped.packages == {}
    assert skipped.services == {}
    assert skipped.ran_shells == []


# --- the RedHat family --------------------------------------------------------


def make_redhat_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A one-host RedHat inventory mirroring the Ubuntu entry's branches.

    Upstream tests this family (the CI matrix runs rockylinux9, molecule's own
    default image is Rocky 9) and its ``vars/RedHat.yml`` is a static package
    name, so the per-host differences are the module (``dnf.packages`` with
    ``enable_repos``) and the CRB repository step (D3).
    """
    entry: dict[str, Any] = {
        "host": "rocky",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"php_memcached": {}},
    }
    entry["roles"]["php_memcached"].update(overrides)
    return [entry]


def make_redhat_hosts(
    inventory: list[dict[str, Any]], *, crb: str = "disabled"
) -> dict[str, PhpMemcachedSimulatedHost]:
    """Materialize the RedHat entry as a stock RHEL 9 machine, php-pecl-memcached absent.

    The same seeding shape as the Ubuntu host plus the two dnf-side stores
    (``packages`` and the ``repo_list`` the ``DnfRepoList`` barrier reads; the
    apt-side ``apt_packages`` stays empty and is asserted so -- the family switch
    must not leak between the two package managers). ``crb`` overrides the
    repository row's status so a test can start from an already-enabled host.
    """
    hosts: dict[str, PhpMemcachedSimulatedHost] = {}
    for entry in inventory:
        host = PhpMemcachedSimulatedHost.from_inventory(entry)
        seed(host)
        # The Rocky answer: inert for the package name (static RedHat names),
        # but it is what the barrier line of the pinned trees carries.
        host.linux_distribution = {
            "name": "Rocky",
            "family": "RedHat",
            "major": 9,
            "minor": 0,
            "release_meta": {},
        }
        host.packages = {}
        host.apt_packages = {}
        host.repo_list = [dict(repo) for repo in ROCKY_REPOS]
        if crb == "enabled":
            host.repo_list[2]["status"] = "enabled"
        host.shell_results = {CRB_SHELL: dict(OK)}
        hosts[host.name] = host
    return hosts


async def test_redhat_first_pass_enables_crb_then_installs():
    """The RedHat stream: repo read, gated enable, install, checkpoint, handler."""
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

    # The repository read came first, and the command ran exactly once (D3).
    assert host.ran_shells == [CRB_SHELL]
    assert [type(b).__name__ for b in barriers(report, "rocky")] == [
        "FactRequest",
        "FactRequest",
        "ActionRequest",
        "CheckpointRequest",
    ]
    assert waves(report, "rocky") == [0, 1, 2, 3, 4]

    # The dependency role's RedHat daemon defaults (D2) drive the handler.
    assert host.services["httpd.service"] == "active"
    assert entry_named(report, REDHAT_WEBSERVER_HANDLER, "rocky").changed
    ordered = [entry.name for entry in report.merged().log if entry.host == "rocky"]
    assert ordered == [INSTALL_REDHAT, REDHAT_WEBSERVER_HANDLER]


async def test_enabled_crb_skips_the_command_entirely():
    """The gate is what makes D3 faithful: an enabled repo runs no shell.

    ``community.general.dnf_config_manager`` reports ``ok`` without touching
    anything on such a host, so the stream still carries the read but the
    action wave is never opened -- four waves, not five.
    """
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory, crb="enabled")
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    assert host.ran_shells == []
    assert [type(b).__name__ for b in barriers(report, "rocky")] == [
        "FactRequest",
        "FactRequest",
        "CheckpointRequest",
    ]
    assert waves(report, "rocky") == [0, 1, 2, 3]
    assert REDHAT_PACKAGE in host.packages


async def test_the_enable_alone_notifies_nothing():
    """The CRB task carries no ``notify`` upstream, so it cannot restart (D3/D6).

    A host that only needed the repository enabled -- the package is already
    installed -- runs the command, yet its checkpoint names nobody and the
    handler wave is not appended at all.
    """
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    host = hosts["rocky"]
    host.packages = {REDHAT_PACKAGE: ["3.2.0"]}

    report = await run_role(inventory, hosts)

    assert host.ran_shells == [CRB_SHELL]
    assert not entry_named(report, INSTALL_REDHAT, "rocky").changed
    assert "install done → 0 hosts notified" in report.tree(show_commands=True)
    assert [e.name for e in report.merged().log if e.name.endswith("(handler)")] == []
    assert waves(report, "rocky") == [0, 1, 2, 3]


async def test_failed_enable_raises_command_error():
    """An ``act`` result is data, so the body keeps the task's failure semantics."""
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    hosts["rocky"].shell_results[CRB_SHELL] = {
        "exit_status": 1,
        "stdout": "",
        "stderr": "Error: No such repo: crb",
    }

    with pytest.raises(CommandError, match="config-manager"):
        await run_role(inventory, hosts)
    # The raise happened before the install, so nothing was installed.
    assert hosts["rocky"].packages == {}


async def test_redhat_enablerepo_becomes_dnf_enable_repos():
    """``php_enablerepo: "remi,epel"`` -> one ``--enablerepo`` flag per id (D5).

    This is the exact Ansible ``yum: enablerepo=`` spelling; the default empty
    string instead renders no flag at all (asserted by the pinned
    ``sudo dnf install -y php-pecl-memcached`` line in the RedHat tree below).
    """
    inventory = make_redhat_inventory(enablerepo="remi,epel")
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_REDHAT)["enable_repos"] == ("remi", "epel")
    assert "--enablerepo=remi --enablerepo=epel" in report.tree(show_commands=True)


async def test_redhat_second_pass_changes_nothing():
    """Convergence rides the dnf package store *and* the now-enabled repository."""
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the RedHat first pass must deploy something too"

    second = await run_role(inventory, hosts)
    host = hosts["rocky"]
    assert changed_entries(second) == []
    # The enable ran once, in the first pass: the second pass reads it as on.
    assert host.ran_shells == [CRB_SHELL]
    assert host.repo_list[2]["status"] == "enabled"
    assert second.tree(show_commands=True) == RH_CONVERGED_TREE


# --- the handler gates --------------------------------------------------------


async def test_fpm_handler_chains_after_the_webserver_restart():
    """``enable_php_fpm`` adds the chained handler, upstream-first (D2/D6).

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


async def test_redhat_fpm_handler_uses_the_dependency_default():
    """On RedHat the carried defaults are ``httpd`` and ``php-fpm`` (D2)."""
    inventory = make_redhat_inventory(enable_php_fpm=True)
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    ordered = [entry.name for entry in report.merged().log if entry.host == "rocky"]
    assert ordered == [INSTALL_REDHAT, REDHAT_WEBSERVER_HANDLER, REDHAT_FPM_HANDLER]
    assert hosts["rocky"].services["php-fpm.service"] == "active"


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
    del host.apt_packages[DEBIAN_PACKAGE]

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
    ``LinuxDistribution`` barrier on both families, so the preview shows the
    parked barrier and no request line at all, and the RedHat host never reaches
    its repository read. A converged rerun is the honest preview (§16.6).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]

    report = await run_role(inventory, hosts, dry=True)

    assert report.merged().log == []
    assert host.apt_packages == {}
    assert host.services == {}
    assert report.tree(show_commands=True) == DRY_PREVIEW_TREE


async def test_dry_preview_runs_no_shell():
    """The RedHat preview stops at the same barrier: no repo read, no command."""
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    host = hosts["rocky"]

    await run_role(inventory, hosts, dry=True)

    assert host.packages == {}
    assert host.ran_shells == []
    assert host.repo_list[2]["status"] == "disabled"


# --- the variables model ------------------------------------------------------


def test_split_enablerepo_shape():
    assert split_enablerepo("") == ()
    assert split_enablerepo("remi,epel") == ("remi", "epel")
    # Whitespace and blank parts (a trailing comma) are dropped.
    assert split_enablerepo(" remi , , epel,") == ("remi", "epel")


def test_crb_enabled_reads_the_status():
    """The gate is a status read of one repoid, nothing else (D3)."""
    assert crb_enabled(ROCKY_REPOS) is False
    assert crb_enabled([{**ROCKY_REPOS[2], "status": "enabled"}]) is True
    # No crb row at all, and a listing without a status column, both read as
    # "not enabled": the command then runs and either works or raises (D4).
    assert crb_enabled([]) is False
    assert crb_enabled([{"repoid": "crb", "name": "Rocky Linux 9 - CRB"}]) is False


def test_vars_reject_a_malformed_version():
    with pytest.raises(ValidationError, match="dotted digits"):
        PhpMemcachedVars(default_version_debian="8.x")


def test_vars_reject_bad_literal_values():
    with pytest.raises(ValidationError, match="fpm_state"):
        PhpMemcachedVars(fpm_state="enabled")
    with pytest.raises(ValidationError, match="fpm_handler_state"):
        PhpMemcachedVars(fpm_handler_state="rebooted")


def test_vars_are_frozen_and_reject_unknown_fields():
    v = PhpMemcachedVars()
    with pytest.raises(ValidationError):
        v.enablerepo = "remi"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        # The prefixed inventory spelling is not a field name.
        PhpMemcachedVars(php_enablerepo="remi")


def test_inventory_binds_the_prefixed_variables():
    v = resolve_vars(PhpMemcachedVars, "php_memcached", make_inventory(enablerepo="remi"))

    assert v["ubuntu"].enablerepo == "remi"
    # The other role's host keeps the defaults: no php_memcached keys, nothing bound.
    assert v["web1"] == PhpMemcachedVars()


def test_typoed_role_variable_is_reported_not_ignored():
    inventory = make_inventory(pakcage="php5-memcached")

    with pytest.raises(RoleVarsError, match="pakcage"):
        resolve_vars(PhpMemcachedVars, "php_memcached", inventory)


def test_notifying_names_match_the_requests():
    # The exact task names of both install branches, and nothing else: the CRB
    # task is absent, because upstream notifies neither handler from it.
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
    v = resolve_vars(PhpMemcachedVars, "php_memcached", inventory)
    captured: dict[str, Any] = {}

    def parent(host):
        outputs = yield from scoped("php_memcached", php_memcached(v))(host)
        captured[host.name] = outputs

    def factory(entry: dict[str, Any]) -> PhpMemcachedSimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(inventory, parent, host_factory=factory)

    assert captured == {"ubuntu": None, "web1": None}
    # The scope label reaches the report tree, the log names do not change.
    assert "php_memcached" in report.tree(show_commands=True)
    assert entry_named(report, WEBSERVER_HANDLER).changed


# --- the wave tree (design doc section 7.2) -----------------------------------

# Pinned from a real simulated run (the scratch-probe output, pasted verbatim).
# The barrier lines carry the fact answer as a raw dict/list, the action result
# and the checkpoint's notification count; the handler line is padded like every
# tree request.
FIRST_PASS_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PHP Memcached extension (Debian). [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php-memcached
    barrier: install done → 1 host notified
  wave 2
    ubuntu: Restart apache2 (handler) [changed: apache2.service not running (None), will start]
        $ sudo systemctl start apache2.service"""

CONVERGED_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PHP Memcached extension (Debian). [no change: all packages present]
    barrier: install done → 0 hosts notified"""

DRY_PREVIEW_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → unknown until run"""

RH_FIRST_PASS_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 0, 'release_meta': {}}
  wave 1
    barrier: DnfRepoList → [{'repoid': 'appstream', 'name': 'Rocky Linux 9 - AppStream', 'status': 'enabled'}, {'repoid': 'baseos', 'name': 'Rocky Linux 9 - BaseOS', 'status': 'enabled'}, {'repoid': 'crb', 'name': 'Rocky Linux 9 - CRB', 'status': 'disabled'}, {'repoid': 'extras', 'name': 'Rocky Linux 9 - Extras', 'status': 'enabled'}]
  wave 2
    barrier: Enable CRB repository (RedHat-based systems). → {'exit_status': 0, 'stdout': '', 'stderr': ''}
  wave 3
    rocky: Install PHP Memcached extension (RedHat). [changed: 1 package(s) to install]
        $ sudo dnf install -y php-pecl-memcached
    barrier: install done → 1 host notified
  wave 4
    rocky: Restart httpd (handler)  [changed: httpd.service not running (None), will start]
        $ sudo systemctl start httpd.service"""

RH_CONVERGED_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 0, 'release_meta': {}}
  wave 1
    barrier: DnfRepoList → [{'repoid': 'appstream', 'name': 'Rocky Linux 9 - AppStream', 'status': 'enabled'}, {'repoid': 'baseos', 'name': 'Rocky Linux 9 - BaseOS', 'status': 'enabled'}, {'repoid': 'crb', 'name': 'Rocky Linux 9 - CRB', 'status': 'enabled'}, {'repoid': 'extras', 'name': 'Rocky Linux 9 - Extras', 'status': 'enabled'}]
  wave 2
    rocky: Install PHP Memcached extension (RedHat). [no change: all packages present]
    barrier: install done → 0 hosts notified"""


async def test_tree_snapshot():
    """The whole run as one tree on both families: read, enable, install, handler.

    The second tree on each family is what a rerun prints -- the handler wave
    gone, and on RedHat the action wave gone too because the repository read now
    answers ``enabled`` -- and it is the preview ``dry`` deliberately refuses to
    fake (§16.6).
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
