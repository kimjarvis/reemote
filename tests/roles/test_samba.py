# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``samba`` role.

The role is library code, so it is imported (``from reemote.roles import
samba``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, samba(v), host_factory=...)``. There is no harness of its
own and no ``SimulatedHost`` subclass: the two requests touch only the package
and service stores the base simulation already carries.

This is the corpus's simplest stream, and most of what these tests assert is
*absence* -- which is exactly what the migration claims:

* **one wave, zero barriers, on both families** -- the role reads nothing back
  and notifies nothing, so ``barriers(report) == []`` and
  ``waves(report) == [0]`` on the installing pass, on the converged rerun and on
  the RedHat branch too. ``git`` earns its quiet the same way: every input is a
  resolved variable or a frozen constant.
* **no checkpoint** (deviation D3) -- ``handlers/main.yml`` ships ``restart smb``
  but no task notifies it, so Ansible never runs it and the migration carries no
  notification set, no ``Restart smb (handler)`` line and no barrier to report
  it. A test asserts the handler name appears nowhere in either pass.
* **no cache refresh** (deviation D5) -- the ``apt: update_cache`` task belongs
  to ``molecule/default/converge.yml``'s ``pre_tasks``, not to the role, so the
  Ubuntu pass is two requests long and no ``apt-get update`` line exists.
* **no ``LinuxDistribution`` read** -- the split is by OS family only, which the
  inventory declares, so the same requests come out for Ubuntu 22.04 and 24.04
  and for Rocky 9 and 10 (the CI matrix's own two releases).

The two families are pinned separately rather than in one dual-family tree:
``apt_packages`` and ``packages`` are different stores, and each section asserts
the *other* one stayed empty, so the ``apt``/``package`` switch provably does not
leak. Both install lists and both unit names are pinned verbatim from upstream
``tasks/main.yml`` and ``vars/<OS>.yml`` -- ``smbd`` on Debian, ``smb`` on
RedHat, and the four-package RedHat list that the Debian one trims to two.
"""

import importlib
from typing import Any

import pytest
from pydantic import ValidationError

from reemote import roles, run_waves
from reemote.core import Privilege
from reemote.roles import SambaVars, samba
from reemote.roles.samba import (
    DAEMONS,
    DEBIAN_PACKAGES,
    INSTALL_DEBIAN,
    INSTALL_REDHAT,
    REDHAT_PACKAGES,
    SERVICE_TASK,
    TARGET_FAMILIES,
    samba_daemon,
    samba_packages,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import scoped
from tests.simulated_host import SimulatedHost

# The upstream task name of the service task, kept verbatim; the two install
# names are imported because the module freezes them as constants.
APT_INSTALL = (
    'sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef"'
    ' -o Dpkg::Options::="--force-confold" install'
)
DNF_INSTALL = "sudo dnf install -y"

#: The handler ``handlers/main.yml`` defines and no task notifies (D3): it must
#: be absent from every pass, on every family.
DEAD_HANDLER = "Restart smb (handler)"

UBUNTU_2404 = {
    "name": "Ubuntu",
    "family": "Debian",
    "major": 24,
    "minor": 0,
    "release_meta": {},
}
UBUNTU_2204 = {
    "name": "Ubuntu",
    "family": "Debian",
    "major": 22,
    "minor": 4,
    "release_meta": {},
}
ROCKY_10 = {"name": "Rocky", "family": "RedHat", "major": 10, "minor": 0, "release_meta": {}}
ROCKY_9 = {"name": "Rocky", "family": "RedHat", "major": 9, "minor": 0, "release_meta": {}}


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one Ubuntu target, one Alpine host to be skipped.

    Both ``"Ubuntu"`` and ``"RedHat"`` are target families (the RedHat section
    below runs one), so only a third family proves the guard. The role variable
    rides on the entry's ``roles`` mapping under ``"samba"``, written with the
    model's bare field name, which is what
    ``resolve_vars(SambaVars, "samba", inventory)`` binds, so a test changes the
    unit exactly the way an operator does. The base entry keeps the defaults so
    the pinned trees below hold.
    """
    entry: dict[str, Any] = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"samba": {}},
    }
    entry["roles"]["samba"].update(overrides)
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "admin"},
        },
    ]


def seed(host: SimulatedHost, distribution: dict[str, Any] | None = None) -> None:
    """Pre-state: a stock Ubuntu machine with no samba yet and no SMB unit running.

    Everything empty: the role installs the packages and starts plus enables the
    unit itself, and the simulation's mutators carry every store from pass to
    pass, which is what makes the converged rerun a real one. The distribution
    answer is seeded only because the base host object wants one; the role never
    reads it (see ``test_no_family_reads_the_distribution``).
    """
    host.linux_distribution = dict(distribution or UBUNTU_2404)
    host.apt_packages = {}
    host.packages = {}
    host.services = {}
    host.enabled_services = set()


def make_hosts(
    inventory: list[dict[str, Any]], *, seed_target: bool = True
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded target.

    Only family-target entries are seeded when ``seed_target`` is on, so the
    Alpine host keeps its stock empty stores and an accidental request on it is
    caught by the untouched-store assertions.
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
    v = resolve_vars(SambaVars, "samba", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(inventory, samba(v), host_factory=factory, dry=dry)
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


def request_record(report: Any, name: str, host: str = "ubuntu"):
    """The one planning record whose request is called *name* on *host*."""
    return next(
        record
        for record in report.records
        if record.planned is not None
        and record.planned.request.name == name
        and record.host == host
    )


def request_kwargs(report: Any, name: str, host: str = "ubuntu") -> dict:
    """The forwarded keyword arguments of the one planned request called *name*."""
    return request_record(report, name, host).planned.request.kwargs


# --- the first pass really deploys the role -----------------------------------


async def test_first_pass_installs_and_starts_the_service():
    """Both upstream tasks, in order, elevated, on one host."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["ubuntu"]

    # The vars/Debian.yml list landed in the apt store, verbatim and in order.
    assert tuple(host.apt_packages) == DEBIAN_PACKAGES
    assert request_kwargs(report, INSTALL_DEBIAN)["packages"] == DEBIAN_PACKAGES
    assert request_record(report, INSTALL_DEBIAN).planned.request.sudo is Privilege.ON

    # The unguarded service task, on the Debian unit name.
    assert request_kwargs(report, SERVICE_TASK)["service"] == "smbd"
    assert request_kwargs(report, SERVICE_TASK)["running"] is True
    assert request_kwargs(report, SERVICE_TASK)["enabled"] is True
    assert request_record(report, SERVICE_TASK).planned.request.sudo is Privilege.ON
    assert host.services["smbd.service"] == "active"
    assert "smbd.service" in host.enabled_services

    # No RedHat-only package and no dnf call on the Debian path.
    assert host.packages == {}
    assert "dnf" not in report.tree(show_commands=True)

    assert [e.name for e in changed_entries(report)] == [INSTALL_DEBIAN, SERVICE_TASK]


async def test_one_stream_is_a_single_wave_with_no_barriers():
    """The migration's shape claim: two requests, no read, no checkpoint.

    Ansible ran ``include_vars`` and two tasks and then flushed a handler that
    nobody had notified. Here the stream is one wave carrying exactly the two
    requests, and ``barriers`` is empty on both the installing pass and the
    converged rerun -- the role is barrier-free like ``git``.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert barriers(report) == []
    assert waves(report) == [0]
    ordered = [entry.name for entry in report.merged().log if entry.host == "ubuntu"]
    assert ordered == [INSTALL_DEBIAN, SERVICE_TASK]


# --- the dead handler (deviation D3) ------------------------------------------


async def test_dead_handler_appears_on_neither_pass():
    """``restart smb`` is defined upstream and notified by nothing.

    So there is no ``Restart smb (handler)`` line and no checkpoint to produce
    one: a package install that changes does not restart a running daemon in
    either implementation.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    second = await run_role(inventory, hosts)

    for report in (first, second):
        assert DEAD_HANDLER not in report.tree(show_commands=True)
        assert [e.name for e in report.merged().log if e.name.endswith("(handler)")] == []
        assert not any("notify" in str(barrier).lower() for barrier in barriers(report))


async def test_a_running_daemon_is_not_restarted_by_the_install():
    """The one case the dead handler would have covered, proven quiet.

    Packages present, unit already active and enabled: the pass changes nothing
    at all, so nothing could have been restarted.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    report = await run_role(inventory, hosts)

    assert changed_entries(report) == []
    assert hosts["ubuntu"].services == {"smbd.service": "active"}
    assert "restart" not in report.tree(show_commands=True).lower()


# --- the upstream lists and unit names (deviation D1) -------------------------


def test_package_lists_are_upstream_verbatim():
    """The Debian task names two packages, the RedHat ``package`` task four.

    ``samba-client`` and ``cifs-utils`` are RedHat-only upstream, and
    ``samba-common`` is the one name both lists carry -- pinned because a
    silently trimmed or merged list is the classic migration drop.
    """
    assert DEBIAN_PACKAGES == ("samba", "samba-common")
    assert REDHAT_PACKAGES == ("samba", "samba-client", "samba-common", "cifs-utils")
    assert samba_packages("Ubuntu") == DEBIAN_PACKAGES
    assert samba_packages("RedHat") == REDHAT_PACKAGES


def test_daemons_are_the_two_vars_files():
    """``vars/Debian.yml`` says ``smbd``, ``vars/RedHat.yml`` says ``smb``."""
    assert DAEMONS == {"Ubuntu": "smbd", "RedHat": "smb"}
    assert set(DAEMONS) == set(TARGET_FAMILIES)
    assert samba_daemon(SambaVars(), "Ubuntu") == "smbd"
    assert samba_daemon(SambaVars(), "RedHat") == "smb"
    assert samba_daemon(SambaVars(daemon="nmb"), "Ubuntu") == "nmb"


async def test_no_cache_refresh_ahead_of_the_install():
    """Deviation D5: the role has no ``apt: update_cache`` task of its own.

    The refresh seen in the upstream repository lives in
    ``molecule/default/converge.yml`` as a ``pre_task``, which is test
    scaffolding; the sibling memcached role, whose refresh *is* in
    ``tasks/main.yml``, reproduces it.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    names = [entry.name for entry in report.merged().log if entry.host == "ubuntu"]
    assert len(names) == 2
    assert "Update apt cache" not in names
    assert "apt-get update" not in report.tree(show_commands=True)


async def test_no_family_reads_the_distribution():
    """The same stream on Ubuntu 22.04 and 24.04, and on Rocky 9 and 10.

    ``vars/<OS>.yml`` is chosen by ``ansible_facts.os_family``, not by release,
    and the inventory declares the family, so no ``LinuxDistribution`` barrier
    exists (the memcached/nginx reasoning, and unlike php_redis).
    """
    for distribution in (UBUNTU_2404, UBUNTU_2204):
        inventory = make_inventory()
        hosts = make_hosts(inventory, seed_target=False)
        seed(hosts["ubuntu"], distribution)
        report = await run_role(inventory, hosts)
        assert request_kwargs(report, INSTALL_DEBIAN)["packages"] == DEBIAN_PACKAGES
        assert request_kwargs(report, SERVICE_TASK)["service"] == "smbd"
        assert barriers(report) == []

    for distribution in (ROCKY_9, ROCKY_10):
        inventory = make_redhat_inventory()
        hosts = make_redhat_hosts(inventory, distribution=distribution)
        report = await run_role(inventory, hosts)
        assert request_kwargs(report, INSTALL_REDHAT, "rocky")["packages"] == REDHAT_PACKAGES
        assert request_kwargs(report, SERVICE_TASK, "rocky")["service"] == "smb"
        assert barriers(report, "rocky") == []


# --- the daemon variable (deviation D4) ---------------------------------------


async def test_daemon_override_renames_the_unit():
    """``samba_daemon`` wins over the family table, as ``-e`` did."""
    inventory = make_inventory(daemon="nmb")
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, SERVICE_TASK)["service"] == "nmb"
    assert "smbd" not in report.tree(show_commands=True)
    assert hosts["ubuntu"].services == {"nmb.service": "active"}
    assert report.tree(show_commands=True) == DAEMON_OVERRIDE_TREE


def test_absent_role_mapping_keeps_the_family_default():
    """An entry with no ``roles`` key at all still resolves to the defaults."""
    inventory = [
        {
            "host": "bare",
            "family": "Ubuntu",
            "connection": {"address": "192.0.2.13", "username": "supervisor"},
        }
    ]
    v = resolve_vars(SambaVars, "samba", inventory)

    assert v["bare"] == SambaVars()
    assert v["bare"].daemon is None


# --- the family guard ---------------------------------------------------------


async def test_alpine_host_emits_nothing():
    """The family guard is the body's opening ``if``, not a ``when`` on each op.

    Alpine has no upstream path at all -- no ``vars/Alpine.yml`` for
    ``include_vars`` and no ``when:`` that matches, so the role would die on the
    unguarded service task's undefined ``samba_daemon``. It stays outside the
    target families: the host returns before its first ``yield`` and records no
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


def test_guard_returns_before_the_first_yield():
    """Driving the body directly shows the early return, with no request queued."""
    inventory = make_inventory()
    v = resolve_vars(SambaVars, "samba", inventory)
    alpine = SimulatedHost.from_inventory(inventory[1])

    body = samba(v)(alpine)
    with pytest.raises(StopIteration):
        next(body)
    # The generator is spent, so nothing was ever queued behind the guard.
    assert body.gi_frame is None


# --- the scoped-out Suse branch (deviation D2) --------------------------------


async def test_suse_branch_is_absent_by_construction():
    """Upstream's third install task cannot be expressed, so it is not run.

    reemote's inventory ``family`` is the closed set ``RedHat``/``Ubuntu``/
    ``Alpine`` and the corpus ships no zypper modules, so no host can reach a
    Suse path; the ``(Suse).`` task name appears nowhere.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    rh = make_redhat_inventory()
    rh_hosts = make_redhat_hosts(rh)
    redhat_report = await run_role(rh, rh_hosts)

    assert "Suse" not in report.tree(show_commands=True)
    assert "Suse" not in redhat_report.tree(show_commands=True)
    assert "Suse" not in TARGET_FAMILIES
    assert INSTALL_REDHAT == "Ensure Samba-related packages are installed (RedHat)."


# --- the RedHat family --------------------------------------------------------


def make_redhat_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A one-host RedHat inventory mirroring the Ubuntu entry's branches.

    Upstream tests this family (the CI matrix runs rockylinux10) and its
    ``vars/RedHat.yml`` carries the unit name, so the only differences from the
    Debian path are the module -- the generic ``package`` task, which resolves to
    dnf -- and the four-package list.
    """
    entry: dict[str, Any] = {
        "host": "rocky",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"samba": {}},
    }
    entry["roles"]["samba"].update(overrides)
    return [entry]


def make_redhat_hosts(
    inventory: list[dict[str, Any]], *, distribution: dict[str, Any] | None = None
) -> dict[str, SimulatedHost]:
    """Materialize the RedHat entry as a stock RHEL machine with no samba yet.

    The same seeding shape as the Ubuntu host; the dnf store is the one that
    matters here and ``apt_packages`` is asserted empty in the RedHat tests, so
    the family switch cannot leak between package managers.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        seed(host, distribution or ROCKY_10)
        hosts[host.name] = host
    return hosts


async def test_redhat_first_pass_installs_four_packages():
    """One wave, the dnf install of the whole RedHat list, then ``smb``."""
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["rocky"]

    assert sorted(host.packages) == sorted(REDHAT_PACKAGES)
    assert host.apt_packages == {}
    assert request_kwargs(report, INSTALL_REDHAT, "rocky")["packages"] == REDHAT_PACKAGES
    assert host.services["smb.service"] == "active"
    assert "smb.service" in host.enabled_services
    assert [e.name for e in changed_entries(report)] == [INSTALL_REDHAT, SERVICE_TASK]


async def test_redhat_has_no_repository_scope():
    """Unlike php_redis, nothing rides on the dnf command line (no ``enablerepo``).

    Upstream's RedHat task is a bare ``package:`` with no ``enablerepo``, so the
    transaction is ``dnf install -y`` and the request carries no repo kwargs.
    """
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)
    kwargs = request_kwargs(report, INSTALL_REDHAT, "rocky")

    assert "enable_repos" not in kwargs
    assert "repos" not in kwargs
    assert f"{DNF_INSTALL} {' '.join(REDHAT_PACKAGES)}" in report.tree(show_commands=True)


async def test_redhat_daemon_override_renames_the_unit():
    """The same variable on the other family: ``smb`` to anything else."""
    inventory = make_redhat_inventory(daemon="nmb")
    hosts = make_redhat_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert request_kwargs(report, SERVICE_TASK, "rocky")["service"] == "nmb"
    assert hosts["rocky"].services == {"nmb.service": "active"}


async def test_redhat_second_pass_changes_nothing():
    """Convergence on the dnf branch too: same one wave, every entry quiet."""
    inventory = make_redhat_inventory()
    hosts = make_redhat_hosts(inventory)
    await run_role(inventory, hosts)
    report = await run_role(inventory, hosts)

    assert changed_entries(report) == []
    assert waves(report, "rocky") == [0]
    assert barriers(report, "rocky") == []
    assert report.tree(show_commands=True) == RH_CONVERGED_TREE


# --- idempotence and the dry preview ------------------------------------------


async def test_second_pass_changes_nothing():
    """The pinned converged tree: the same two requests, both ``no change``."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    await run_role(inventory, hosts)
    report = await run_role(inventory, hosts)

    assert changed_entries(report) == []
    assert entry_named(report, INSTALL_DEBIAN).changed is False
    assert entry_named(report, SERVICE_TASK).changed is False
    assert report.tree(show_commands=True) == CONVERGED_TREE


async def test_installed_host_only_starts_the_service():
    """Packages already there: the install is quiet, the service still changes.

    This is the split the single wave gives for free -- each request reads its
    own state, so a host with samba installed but the daemon stopped converges in
    one pass without reinstalling anything.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    hosts["ubuntu"].apt_packages = {"samba": "2:4.19.5", "samba-common": "2:4.19.5"}
    report = await run_role(inventory, hosts)

    assert changed_entries(report) == [entry_named(report, SERVICE_TASK)]
    assert report.tree(show_commands=True) == INSTALLED_SERVICE_STOPPED_TREE


async def test_running_unit_without_packages_changes_only_the_install():
    """The mirror case, and the one the live host actually showed.

    Ubuntu's samba maintainer script enables and starts ``smbd.service`` while
    the package is being unpacked, so on a fresh machine the role's install
    request changes and the service request finds the unit already running and
    enabled and emits nothing. The simulation has no maintainer scripts, so this
    state is seeded rather than produced -- but the resulting tree is the live
    first pass verbatim, which is the point: the two requests gate on their own
    state, in either direction.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.services = {"smbd.service": "active", "nmb.service": "active"}
    host.enabled_services = {"smbd.service"}
    report = await run_role(inventory, hosts)

    assert changed_entries(report) == [entry_named(report, INSTALL_DEBIAN)]
    assert report.tree(show_commands=True) == POSTINST_STARTED_TREE
    # Nothing is restarted or re-enabled behind the unit's back, and the extra
    # ``nmb.service`` the packages brought up is left alone (no ``Also=``
    # management -- the role names one unit, exactly like upstream).
    assert host.services == {"smbd.service": "active", "nmb.service": "active"}
    assert host.enabled_services == {"smbd.service"}

    # And the rerun after that install converges on the ordinary second tree.
    report = await run_role(inventory, hosts)
    assert changed_entries(report) == []
    assert report.tree(show_commands=True) == CONVERGED_TREE


async def test_dry_preview_plans_both_requests_and_changes_nothing():
    """One wave, both reasons, no command lines -- and the stores stay empty.

    There is no barrier to stop at (unlike php_redis, whose preview ends at the
    distribution read), so the preview shows the whole plan.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)
    host = hosts["ubuntu"]

    assert report.tree(show_commands=True) == DRY_PREVIEW_TREE
    assert host.apt_packages == {}
    assert host.services == {}
    assert host.enabled_services == set()


# --- variables ----------------------------------------------------------------


def test_vars_defaults_match_the_undocumented_role():
    """The README says "Role Variables: None", so the model has one optional field."""
    v = SambaVars()

    assert v.daemon is None
    assert sorted(SambaVars.model_fields) == ["daemon"]


def test_vars_reject_an_empty_daemon():
    with pytest.raises(ValidationError, match="must be a non-empty string or null"):
        SambaVars(daemon="")


def test_vars_are_frozen_and_reject_unknown_fields():
    v = SambaVars()
    with pytest.raises(ValidationError):
        v.daemon = "nmb"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        # The prefixed inventory spelling is not a field name.
        SambaVars(samba_daemon="nmb")


def test_typoed_role_variable_is_reported_not_ignored():
    inventory = make_inventory(pakcage="samba")

    with pytest.raises(RoleVarsError, match="pakcage"):
        resolve_vars(SambaVars, "samba", inventory)


def test_inventory_binds_the_role_variable():
    v = resolve_vars(SambaVars, "samba", make_inventory(daemon="nmb"))

    assert v["ubuntu"].daemon == "nmb"
    # The other role's host keeps the defaults: no samba keys, nothing bound.
    assert v["web1"] == SambaVars()


# --- exports and composition --------------------------------------------------


def test_module_exports_are_the_public_api():
    module = importlib.import_module("reemote.roles.samba")

    assert sorted(module.__all__) == ["SambaVars", "samba"]
    for name in module.__all__:
        assert hasattr(roles, name)
    assert all(name in roles.__all__ for name in module.__all__)


async def test_composing_role_captures_no_outputs():
    """``yield from scoped(...)`` returns ``None`` on both paths.

    The role publishes no outputs -- but it still has to *return* on every path,
    the skipped host included, because a composing role reads a return value, not
    a log (design doc section 18.2).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    v = resolve_vars(SambaVars, "samba", inventory)
    captured: dict[str, Any] = {}

    def parent(host):
        outputs = yield from scoped("samba", samba(v))(host)
        captured[host.name] = outputs

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(inventory, parent, host_factory=factory)

    assert captured == {"ubuntu": None, "web1": None}
    # The scope label reaches the report tree, the log names do not change.
    assert "samba" in report.tree(show_commands=True)
    assert entry_named(report, SERVICE_TASK).changed


# --- the wave tree (design doc section 7.2) -----------------------------------

# Pinned from a real simulated run (dist/sm_probe.py, pasted verbatim). Both
# families stream exactly one wave on either pass, because the role has no read
# to close and no handler to notify.

FIRST_PASS_TREE = """(root)
  wave 0
    ubuntu: Ensure Samba-related packages are installed (Debian). [changed: 2 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install samba samba-common
    ubuntu: Ensure Samba is running and set to start on boot. [changed: smbd.service not running (None), will start; smbd.service not enabled, will enable]
        $ sudo systemctl start smbd.service
        $ sudo systemctl enable smbd.service"""

CONVERGED_TREE = """(root)
  wave 0
    ubuntu: Ensure Samba-related packages are installed (Debian). [no change: all packages present]
    ubuntu: Ensure Samba is running and set to start on boot. [no change: smbd.service already running; smbd.service already enabled]"""

DRY_PREVIEW_TREE = """(root)
  wave 0
    ubuntu: Ensure Samba-related packages are installed (Debian). [changed: 2 package(s) to install]
    ubuntu: Ensure Samba is running and set to start on boot. [changed: smbd.service not running (None), will start; smbd.service not enabled, will enable]"""

DAEMON_OVERRIDE_TREE = """(root)
  wave 0
    ubuntu: Ensure Samba-related packages are installed (Debian). [changed: 2 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install samba samba-common
    ubuntu: Ensure Samba is running and set to start on boot. [changed: nmb.service not running (None), will start; nmb.service not enabled, will enable]
        $ sudo systemctl start nmb.service
        $ sudo systemctl enable nmb.service"""

INSTALLED_SERVICE_STOPPED_TREE = """(root)
  wave 0
    ubuntu: Ensure Samba-related packages are installed (Debian). [no change: all packages present]
    ubuntu: Ensure Samba is running and set to start on boot. [changed: smbd.service not running (None), will start; smbd.service not enabled, will enable]
        $ sudo systemctl start smbd.service
        $ sudo systemctl enable smbd.service"""

# Pinned from dist/sm_probe3.py, and equal to what the live Ubuntu host printed
# on its first pass: the install changes, the unit needs nothing.
POSTINST_STARTED_TREE = """(root)
  wave 0
    ubuntu: Ensure Samba-related packages are installed (Debian). [changed: 2 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install samba samba-common
    ubuntu: Ensure Samba is running and set to start on boot. [no change: smbd.service already running; smbd.service already enabled]"""

RH_FIRST_PASS_TREE = """(root)
  wave 0
    rocky: Ensure Samba-related packages are installed (RedHat). [changed: 4 package(s) to install]
        $ sudo dnf install -y samba samba-client samba-common cifs-utils
    rocky: Ensure Samba is running and set to start on boot. [changed: smb.service not running (None), will start; smb.service not enabled, will enable]
        $ sudo systemctl start smb.service
        $ sudo systemctl enable smb.service"""

RH_CONVERGED_TREE = """(root)
  wave 0
    rocky: Ensure Samba-related packages are installed (RedHat). [no change: all packages present]
    rocky: Ensure Samba is running and set to start on boot. [no change: smb.service already running; smb.service already enabled]"""


async def test_tree_snapshot():
    """The whole run as one tree on both families: install, then the unit.

    The second tree on each family is what a rerun prints -- still one wave, both
    entries reporting ``no change`` -- and it is the preview ``dry`` plans without
    touching (§16.6). Both families stream one wave, which is this role's shape:
    nothing sits ahead of the install and no handler wave can follow it.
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
