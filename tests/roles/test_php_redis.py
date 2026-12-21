# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``php_redis`` role.

The role is library code, so it is imported (``from reemote.roles import
php_redis``) and replayed against ``SimulatedHost`` through the real wave
driver: ``run_waves(inventory, php_redis(v), host_factory=...)``. There is no
harness of its own -- the distribution read and the ``install done`` checkpoint
are barriers *inside* the body and the driver runs them, so a test only runs the
role (the ``tests/roles/test_apache.py`` precedent). Nor does it need a
``SimulatedHost`` subclass: the role yields no ``act`` barrier and mutates no
store outside the package and service state the base simulation already carries,
which is the one structural difference from the sibling
:mod:`~reemote.roles.php_memcached` tests.

Three assertions carry the migration's claims:

* **convergence** -- run the role, then run it again against the same persistent
  hosts, and the second pass reports no change anywhere. The rerun re-derives
  the package name and the handler unit through the distribution barrier rather
  than reusing a cached plan.
* **the repository default (deviation D3)** -- ``php_enablerepo`` is
  ``"epel"`` in upstream's ``defaults/main.yml``, not the empty string the
  sibling php roles use, so an EL9 install carries
  ``dnf install -y --enablerepo=epel php-pecl-redis5`` out of the box. The field
  itself defaults to ``None`` -- "the release's own answer" -- and from EL10 that
  answer is empty, because the package sits in AppStream and an unknown
  repository id would abort the transaction (D8). Setting the variable to ``""``
  drops the flag exactly as Ansible's ``default(omit, true)`` did, a
  comma-separated value renders one bare ``--enablerepo=<id>`` per id, and the
  whole variable is inert on Ubuntu, where upstream read it only on the yum task.
* **handler gating** -- the ``Restart <daemon> (handler)`` lines exist only on
  the pass whose ``checkpoint("install done")`` found the install request
  changed, and each upstream gate (``enable_webserver``, ``enable_php_fpm`` +
  ``fpm_state``) removes exactly its own line.

Seeding choices, none of them a bridge:

* the Ubuntu host is seeded as Ubuntu 24.04, so :func:`~reemote.roles.php.php_version`
  resolves ``8.3``: the *package* stays ``php-redis`` (static on both families
  here, unlike the ``php{{ version }}-mysql`` interpolation the sibling
  :mod:`~reemote.roles.php_mysql` role carries) while the carried FPM handler unit
  reads ``php8.3-fpm`` (deviations D1/D2).
* the Rocky host needs no ``repo_list`` and no ``shell_results``: this role has no
  repository step ahead of the install, so both families stream three waves on
  the installing pass and two on a settled host. That symmetry -- and the reason
  the RedHat stream still reads the distribution fact -- is asserted directly.
* the RedHat slot's distribution seam is Rocky 9 by default, and a test can pass
  :data:`ALMALINUX_10` instead: from that release the RedHat branch installs the
  PhpRedis 6 series package and drops the ``epel`` scope, because EL10 does not
  build the Redis 5 one and ships its successor in AppStream (deviation D8).
  Everything else about the stream is identical on both, so only those two
  values are asserted to differ.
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
from reemote.roles import PhpRedisVars, php_redis
from reemote.roles.php_redis import (
    DEBIAN_PACKAGE,
    DEFAULT_ENABLEREPO,
    ENABLEREPO_EL10,
    NOTIFYING,
    PHP_REDIS6_MIN_MAJOR,
    REDHAT_FPM_DAEMON,
    REDHAT_PACKAGE,
    REDHAT_PACKAGE_EL10,
    REDHAT_WEBSERVER_DAEMON,
    TARGET_FAMILIES,
    redhat_enablerepo,
    redhat_package,
    release_major,
    resolve_redis,
    split_enablerepo,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import scoped
from tests.simulated_host import SimulatedHost

INSTALL_DEBIAN = "Install PhpRedis extension (Debian)."
INSTALL_REDHAT = "Install PhpRedis extension (RedHat)."
WEBSERVER_HANDLER = "Restart apache2 (handler)"
FPM_HANDLER = "Restart php8.3-fpm (handler)"
REDHAT_WEBSERVER_HANDLER = "Restart httpd (handler)"
REDHAT_FPM_HANDLER = "Restart php-fpm (handler)"

# The two install command lines, from the probe run: apt's canonical elevated
# invocation, and dnf with the role's own default repository scope (D3).
APT_INSTALL = (
    'sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef"'
    ' -o Dpkg::Options::="--force-confold" install'
)
DNF_INSTALL = "sudo dnf install -y"

ROCKY = {"name": "Rocky", "family": "RedHat", "major": 9, "minor": 0, "release_meta": {}}
# The same RedHat family, one major up: the family guard cannot tell the two
# apart, only ``major`` can (D8).
ALMALINUX_10 = {
    "name": "AlmaLinux",
    "family": "RedHat",
    "major": PHP_REDIS6_MIN_MAJOR,
    "minor": 0,
    "release_meta": {},
}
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
    ride on the entry's ``roles`` mapping under ``"php_redis"``, written with the
    model's bare field names, which is what
    ``resolve_vars(PhpRedisVars, "php_redis", inventory)`` binds, so a test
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
        "roles": {"php_redis": {}},
    }
    entry["roles"]["php_redis"].update(overrides)
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
        },
    ]


def seed(host: SimulatedHost) -> None:
    """Pre-state: a stock Ubuntu 24.04 machine with no php-redis yet.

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
    v = resolve_vars(PhpRedisVars, "php_redis", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(inventory, php_redis(v), host_factory=factory, dry=dry)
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

    # The static vars/Debian.yml name landed in the apt store, elevated.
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


# --- the static package name (deviation D1) -----------------------------------


async def test_package_name_is_static_across_ubuntu_versions():
    """Ubuntu 22.04 installs the same ``php-redis`` as 24.04 -- no version.

    Upstream's Debian task name is the literal ``php-redis`` from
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
    """``php_redis_package`` is taken verbatim -- the README's full-name override.

    This is also the escape hatch the role's own documentation recommends (and
    what a host whose PHP comes from a third-party repository needs): the pinned
    tree below shows the override reaching the apt command line while the
    closed webserver gate removes the whole handler wave.
    """
    inventory = make_inventory(package="php8.3-redis", enable_webserver=False)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_DEBIAN)["packages"] == ("php8.3-redis",)
    assert "php8.3-redis" in hosts["ubuntu"].apt_packages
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

    Upstream tests this family (the CI matrix runs rockylinux9), so the
    per-family difference from the Debian path is the module: ``dnf.packages``
    carrying ``enable_repos`` from ``php_enablerepo`` (D3). Upstream's
    ``vars/RedHat.yml`` name only reaches that far though -- from EL10 the
    RedHat branch dispatches on the release instead (D8), which
    :func:`make_redhat_hosts` selects through the seeded distribution seam.
    """
    entry: dict[str, Any] = {
        "host": "rocky",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"php_redis": {}},
    }
    entry["roles"]["php_redis"].update(overrides)
    return [entry]


def make_redhat_hosts(
    inventory: list[dict[str, Any]], *, redhat: dict[str, Any] = ROCKY
) -> dict[str, SimulatedHost]:
    """Materialize the RedHat entry as a stock machine with the extension absent.

    The same seeding shape as the Ubuntu host plus the dnf package store (the
    apt-side ``apt_packages`` stays empty and is asserted so -- the family switch
    must not leak between the two package managers). No ``repo_list`` and no
    ``shell_results`` are seeded, because this role neither reads the repository
    listing nor shells a command: that is the difference from the sibling
    :mod:`~reemote.roles.php_memcached` role's RedHat stream.

    ``redhat`` is the host's ``LinuxDistribution`` answer -- Rocky 9 unless the
    test asks for :data:`ALMALINUX_10` -- and it is load-bearing: the RedHat arm
    reads the major version to name the package (D8).
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        seed(host)
        # The distribution answer the barrier line of the pinned trees carries,
        # and the value the package name is dispatched on.
        host.linux_distribution = dict(redhat)
        host.packages = {}
        host.apt_packages = {}
        hosts[host.name] = host
    return hosts


async def test_redhat_first_pass_installs_with_the_default_repo():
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


async def test_redhat_enablerepo_defaults_to_epel():
    """``php_enablerepo: epel`` is upstream's literal, so the EL9 flag ships on (D3).

    The sibling php roles default the same variable to ``""``; this one does not,
    and reproducing that is the point -- the *field* default is ``None``, "not
    defined", which on a release up to EL9 resolves to upstream's ``epel``, so an
    EL9 host running the role with no variables set at all gets
    ``--enablerepo=epel``.
    """
    assert DEFAULT_ENABLEREPO == "epel"
    assert PhpRedisVars().enablerepo is None

    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_REDHAT)["enable_repos"] == ("epel",)
    assert f"{DNF_INSTALL} --enablerepo=epel {REDHAT_PACKAGE}" in report.tree(show_commands=True)


async def test_redhat_empty_enablerepo_drops_the_flag():
    """``enablerepo: ""`` renders no flag, as ``default(omit, true)`` did (D3)."""
    inventory = make_redhat_inventory(enablerepo="")
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_REDHAT)["enable_repos"] == ()
    assert f"{DNF_INSTALL} {REDHAT_PACKAGE}" in report.tree(show_commands=True)
    assert "--enablerepo" not in report.tree(show_commands=True)


async def test_redhat_multi_repo_enablerepo_renders_one_flag_per_id():
    """``php_enablerepo: "remi,epel"`` -- the exact Ansible ``yum: enablerepo=``."""
    inventory = make_redhat_inventory(enablerepo="remi,epel")
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_REDHAT)["enable_repos"] == ("remi", "epel")
    assert "--enablerepo=remi --enablerepo=epel" in report.tree(show_commands=True)


async def test_el10_drops_the_repository_scope_by_default():
    """The release default, not the upstream literal, once the package is in AppStream (D8).

    On EL10 nothing needs enabling, and naming a repository id the host has not
    configured is not inert: ``dnf`` answers ``Error: Unknown repo: 'epel'`` and
    the whole transaction fails. The default therefore goes quiet on that release
    while an explicit value still reaches the command line on either.
    """
    assert ENABLEREPO_EL10 == ""

    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory, redhat=ALMALINUX_10)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_REDHAT)["enable_repos"] == ()
    assert f"{DNF_INSTALL} {REDHAT_PACKAGE_EL10}" in report.tree(show_commands=True)
    assert "--enablerepo" not in report.tree(show_commands=True)

    inventory = make_redhat_inventory(enablerepo="remi")
    hosts = make_redhat_hosts(inventory, redhat=ALMALINUX_10)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_REDHAT)["enable_repos"] == ("remi",)


async def test_redhat_package_override_wins():
    """The Redis 6 series spelling is one override away, not a code change."""
    inventory = make_redhat_inventory(package="php-pecl-redis")
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_REDHAT)["packages"] == ("php-pecl-redis",)
    assert "php-pecl-redis" in hosts["rocky"].packages
    assert REDHAT_PACKAGE not in hosts["rocky"].packages


async def test_distribution_read_names_the_redhat_package():
    """The barrier is load-bearing on RedHat: the release names the package (D8).

    The daemon names are not -- the RedHat FPM unit is the plain ``php-fpm``
    service on every release -- but EL9 and EL10 spell the extension after
    different PhpRedis series, so the resolution changes with ``major`` while the
    three-wave shape does not.
    """
    hv = PhpRedisVars(enable_php_fpm=True)

    el9 = resolve_redis(hv, "RedHat", ROCKY)
    assert el9.packages == (REDHAT_PACKAGE,)
    assert el9.enable_repos == ("epel",)
    assert (el9.webserver_daemon, el9.fpm_daemon) == (
        REDHAT_WEBSERVER_DAEMON,
        REDHAT_FPM_DAEMON,
    )

    el10 = resolve_redis(hv, "RedHat", ALMALINUX_10)
    assert el10.packages == (REDHAT_PACKAGE_EL10,)
    # The release names the package and answers for the repository scope; only
    # the two handler daemons are the same on both.
    assert el10.enable_repos == ()
    assert (el10.webserver_daemon, el10.fpm_daemon) == (
        el9.webserver_daemon,
        el9.fpm_daemon,
    )
    # An explicit package override still wins over either release's name (D1),
    # and it leaves the release's own repository scope alone.
    overridden = resolve_redis(PhpRedisVars(package=REDHAT_PACKAGE), "RedHat", ALMALINUX_10)
    assert overridden.packages == el9.packages
    assert overridden.enable_repos == el10.enable_repos


def test_release_major_and_the_two_redhat_defaults_are_the_whole_dispatch():
    """The pure helpers behind D8, including the string/int normalization.

    The fact's ``major`` may arrive as an int or a string, and the threshold is
    the boundary in both spellings: below it the Redis 5 name and upstream's
    ``epel``, from it up the 6 series and no repository scope at all.
    """
    assert release_major(ROCKY) == 9
    assert release_major({**ALMALINUX_10, "major": "10"}) == 10
    assert redhat_package(ROCKY) == REDHAT_PACKAGE
    assert redhat_package({**ROCKY, "major": 8}) == REDHAT_PACKAGE
    assert redhat_package(ALMALINUX_10) == REDHAT_PACKAGE_EL10
    assert redhat_package({**ALMALINUX_10, "major": "10"}) == REDHAT_PACKAGE_EL10
    assert redhat_enablerepo(ROCKY) == DEFAULT_ENABLEREPO
    assert redhat_enablerepo({**ROCKY, "major": 8}) == DEFAULT_ENABLEREPO
    assert redhat_enablerepo(ALMALINUX_10) == ENABLEREPO_EL10

    # Guessing would install a package the release does not ship, so a read
    # without a numeric major is a hard error instead.
    with pytest.raises(ValueError, match="major version"):
        release_major({})
    with pytest.raises(ValueError, match="major version"):
        release_major({"major": ""})


async def test_el10_redhat_host_installs_the_redis6_series():
    """An EL10 host runs the same three waves, one different name and no repo flag (D8).

    Nothing else about the RedHat stream moves: the same task name and the same
    ``httpd`` handler; the ``--enablerepo=epel`` is the one thing the release
    takes back, since its package resolves from AppStream.
    """
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory, redhat=ALMALINUX_10)
    host = hosts["rocky"]
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, INSTALL_REDHAT)["packages"] == (REDHAT_PACKAGE_EL10,)
    assert REDHAT_PACKAGE_EL10 in host.packages
    assert REDHAT_PACKAGE not in host.packages
    assert host.apt_packages == {}
    assert waves(report, "rocky") == [0, 1, 2]
    assert report.tree(show_commands=True) == RH_EL10_FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert [e.name for e in report.merged().log if e.host == "rocky"] == [
        INSTALL_REDHAT,
        REDHAT_WEBSERVER_HANDLER,
    ]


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
    assert "Install PhpRedis extension (RedHat)." not in report.tree(show_commands=True)


# --- the scoped-out build-from-source branch (deviation D4) -------------------


async def test_install_from_source_fails_before_any_host_is_contacted():
    """Rejecting beats ignoring: the opt-in branch raises during resolution."""
    inventory = make_inventory(install_from_source=True)
    hosts = make_hosts(inventory)

    with pytest.raises(ValidationError, match="scoped out"):
        await run_role(inventory, hosts)

    assert hosts["ubuntu"].apt_packages == {}
    assert hosts["ubuntu"].services == {}
    assert hosts["web1"].apt_packages == {}


def test_source_sub_knobs_are_not_fields():
    """The four ``php_redis_source_*`` variables are neither settable nor ignored.

    Keeping them off :class:`PhpRedisVars` is what makes ``extra="forbid"``
    reject them, so an operator cannot half-configure a branch the role does not
    implement (D4).
    """
    for knob in ("source_repo", "source_version", "source_clone_dir", "source_configure_command"):
        with pytest.raises(ValidationError, match=knob):
            PhpRedisVars(**{knob: "x"})


# --- the variables model ------------------------------------------------------


def test_split_enablerepo_shape():
    assert split_enablerepo("") == ()
    assert split_enablerepo("epel") == ("epel",)
    assert split_enablerepo("remi,epel") == ("remi", "epel")
    # Whitespace and blank parts (a trailing comma) are dropped.
    assert split_enablerepo(" remi , , epel,") == ("remi", "epel")


def test_resolve_redis_debian_side():
    """The pure half of the Ubuntu branch: static package, versioned FPM unit."""
    hv = PhpRedisVars()
    resolved = resolve_redis(hv, "Ubuntu", UBUNTU_2404)

    assert resolved.packages == (DEBIAN_PACKAGE,)
    # apt has no transaction-scoping flag and upstream never read enablerepo here.
    assert resolved.enable_repos == ()
    assert (resolved.webserver_daemon, resolved.fpm_daemon) == ("apache2", "php8.3-fpm")


def test_vars_reject_a_malformed_version():
    with pytest.raises(ValidationError, match="dotted digits"):
        PhpRedisVars(default_version_debian="8.x")


def test_vars_reject_an_empty_package():
    with pytest.raises(ValidationError, match="non-empty package name"):
        PhpRedisVars(package="   ")


def test_vars_reject_bad_literal_values():
    with pytest.raises(ValidationError, match="fpm_state"):
        PhpRedisVars(fpm_state="enabled")
    with pytest.raises(ValidationError, match="fpm_handler_state"):
        PhpRedisVars(fpm_handler_state="rebooted")


def test_vars_are_frozen_and_reject_unknown_fields():
    v = PhpRedisVars()
    with pytest.raises(ValidationError):
        v.enablerepo = "remi"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        # The prefixed inventory spelling is not a field name.
        PhpRedisVars(php_enablerepo="remi")


def test_inventory_binds_the_prefixed_variables():
    v = resolve_vars(PhpRedisVars, "php_redis", make_inventory(enablerepo="remi,epel"))

    assert v["ubuntu"].enablerepo == "remi,epel"
    # The other role's host keeps the defaults: no php_redis keys, nothing bound.
    assert v["web1"] == PhpRedisVars()


def test_typoed_role_variable_is_reported_not_ignored():
    inventory = make_inventory(pakcage="php8.3-redis")

    with pytest.raises(RoleVarsError, match="pakcage"):
        resolve_vars(PhpRedisVars, "php_redis", inventory)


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
    v = resolve_vars(PhpRedisVars, "php_redis", inventory)
    captured: dict[str, Any] = {}

    def parent(host):
        outputs = yield from scoped("php_redis", php_redis(v))(host)
        captured[host.name] = outputs

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(inventory, parent, host_factory=factory)

    assert captured == {"ubuntu": None, "web1": None}
    # The scope label reaches the report tree, the log names do not change.
    assert "php_redis" in report.tree(show_commands=True)
    assert entry_named(report, WEBSERVER_HANDLER).changed


# --- the wave tree (design doc section 7.2) -----------------------------------

# Pinned from a real simulated run (dist/pr_probe.py, pasted verbatim). The
# barrier lines carry the fact answer as a raw dict and the checkpoint's
# notification count; the handler line is padded like every tree request -- the
# RedHat one carries two spaces before ``[changed:`` because ``httpd`` is shorter
# than the request-column width.
FIRST_PASS_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PhpRedis extension (Debian). [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php-redis
    barrier: install done → 1 host notified
  wave 2
    ubuntu: Restart apache2 (handler) [changed: apache2.service not running (None), will start]
        $ sudo systemctl start apache2.service"""

CONVERGED_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PhpRedis extension (Debian). [no change: all packages present]
    barrier: install done → 0 hosts notified"""

DRY_PREVIEW_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → unknown until run"""

PACKAGE_OVERRIDE_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Ubuntu', 'family': 'Debian', 'major': 24, 'minor': 0, 'release_meta': {}}
  wave 1
    ubuntu: Install PhpRedis extension (Debian). [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install php8.3-redis
    barrier: install done → 1 host notified"""

RH_FIRST_PASS_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 0, 'release_meta': {}}
  wave 1
    rocky: Install PhpRedis extension (RedHat). [changed: 1 package(s) to install]
        $ sudo dnf install -y --enablerepo=epel php-pecl-redis5
    barrier: install done → 1 host notified
  wave 2
    rocky: Restart httpd (handler)  [changed: httpd.service not running (None), will start]
        $ sudo systemctl start httpd.service"""

RH_CONVERGED_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'Rocky', 'family': 'RedHat', 'major': 9, 'minor': 0, 'release_meta': {}}
  wave 1
    rocky: Install PhpRedis extension (RedHat). [no change: all packages present]
    barrier: install done → 0 hosts notified"""

RH_EL10_FIRST_PASS_TREE = """(root)
  wave 0
    barrier: LinuxDistribution → {'name': 'AlmaLinux', 'family': 'RedHat', 'major': 10, 'minor': 0, 'release_meta': {}}
  wave 1
    rocky: Install PhpRedis extension (RedHat). [changed: 1 package(s) to install]
        $ sudo dnf install -y php-pecl-redis6
    barrier: install done → 1 host notified
  wave 2
    rocky: Restart httpd (handler)  [changed: httpd.service not running (None), will start]
        $ sudo systemctl start httpd.service"""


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
