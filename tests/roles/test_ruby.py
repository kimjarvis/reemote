# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``ruby`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, ruby(v), host_factory=...)``. The factory is plain
(non-``async``) -- the one barrier it yields needs no factory IO -- so it is
called, not awaited.

The load-bearing assertions are the migration's shape claim and its two claims:
**one ``FileExists`` barrier and up to two request waves, on both families**
(wave 0 provisions the family's packages -- and the package group on the dnf half
-- plus the profile script, the barrier reads for ``gem``, wave 1 is the gem
loop); *convergence* (run the role to a settled host state, then run it again and
the second pass reports no change anywhere); and the family guard (a host outside
:data:`~reemote.roles.ruby.FAMILIES` records nothing).

The RedHat half is what the widening was for, so it gets its own assertions
rather than a shared one: ``setup-RedHat.yml``'s one ``yum`` task renders as
``dnf install -y ruby ruby-devel``, ``dnf install -y rubygems`` and
``dnf group install -y --setopt=group_package_types=mandatory 'Development
Tools'``, no apt command appears on that host, and the group request converges
through the ``DnfGroups`` installed-names seam (``host.installed_groups``) --
the gate ``dnf.packages`` could not provide for a group name. :data:`GEM_BIN` is
shared because both families' rubygems package ships the binary there.

Because there is a barrier, ``dry=True`` parks the way the pip test observes:
it plans wave 0 on both targets, then stops at ``barrier: FileExists → unknown
until run`` without reading anything.

One simulation bridge is needed (D9's offline face): the package mutators record
package *names* only -- the simulation materializes no payload files -- so the
``/usr/bin/gem`` the barrier probes on a real host after wave 0 has to be seeded
between passes (``host.existing_files.add(GEM_BIN)``). The converged seeds
therefore include the binary by default; the fresh-provisioning pass excludes it
with ``gem_bin_present=False`` and asserts exactly what pass 1 does before the
bridge: the installs + script, with the gem loop deferred (the live double-run
stands in for the bridge).
"""

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.modules import apt, dnf, files
from reemote.roles import GemSpec, RubyVars, ruby
from reemote.roles.ruby import (
    APT_CACHE_VALID_TIME,
    FAMILIES,
    GEM_BIN,
    REDHAT_DEVELOPMENT_GROUP,
    REDHAT_RUBY_PACKAGES,
    REDHAT_RUBYGEMS_PACKAGE,
    RUBYGEMS_PROFILE_PATH,
    RUBYGEMS_PROFILE_SH,
    UBUNTU_RUBY_PACKAGES,
    UBUNTU_RUBYGEMS_PACKAGE,
    development_group_for,
    gem_spec,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import CheckpointRequest, FactRequest
from tests.simulated_host import SimulatedHost

# The targets' install_gems, the same shape the inventory carries as a
# ``ruby_install_gems`` key: a version-pinned system gem and a bare user-scope
# gem (the Ansible module's default scope, D6/D7).
INSTALL_GEMS = [
    {"name": "rake", "version": "13.2.1", "user_install": False},
    "colorize",
]

# The Ubuntu target's requests, in stream order (D6: one request per loop item).
REQUEST_NAMES = (
    "Install ruby and other required dependencies.",
    "Install rubygems.",
    "Add user installed RubyGems bin directory to global $PATH.",
    "Install Bundler.",
    "Ensure gem rake is installed.",
    "Ensure gem colorize is installed.",
)

# The RedHat target's: the same names, with the package group the family's
# ``vars`` file leads with inserted into wave 0 (D11).
GROUP_NAME = f"Install the {REDHAT_DEVELOPMENT_GROUP} package group."
REDHAT_REQUEST_NAMES = (
    REQUEST_NAMES[0],
    REQUEST_NAMES[1],
    GROUP_NAME,
    *REQUEST_NAMES[2:],
)

# Everything before the ``GEM_BIN`` barrier is wave 0 (D9); the gem loop rides
# wave 1 on either family.
WAVE0_NAMES = REQUEST_NAMES[:3]
REDHAT_WAVE0_NAMES = REDHAT_REQUEST_NAMES[:4]

# The one barrier either family yields, in the wave it closes (D9).
GEM_BARRIER = (0, ("fact", files.FileExists))


def _regular_file(host: SimulatedHost, path: str, data: bytes = b"", mode: int = 644) -> None:
    """Seed an existing regular file: content, existence and stat metadata."""
    host.remote_files[path] = data
    host.existing_files.add(path)
    host.file_stats[path] = {
        "user": "root",
        "group": "root",
        "mode": mode,
        "size": len(data),
    }


def make_inventory(**overrides: Any) -> list[dict[str, Any]]:
    """A three-host inventory: Ubuntu and RedHat targets, one Alpine host to skip.

    The role variables ride in the entries' ``roles`` mapping under ``"ruby"``,
    written with the model's bare field names, which is what
    ``resolve_vars(RubyVars, "ruby", inventory)`` binds -- and they ride on *one
    shared* mapping object, so a test's override binds on both families and the
    per-family difference under test is the profile, never the variables. The
    Alpine entry carries the same mapping: it is the guard that silences that
    host, not an absence of variables.
    """
    mapping: dict[str, Any] = {"install_gems": INSTALL_GEMS}
    mapping.update(overrides)
    return [
        {
            "host": "web1",
            "family": "Ubuntu",
            "connection": {
                "address": "192.0.2.10",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "group": "ubuntu",
            "roles": {"ruby": mapping},
        },
        {
            "host": "centos",
            "family": "RedHat",
            "connection": {
                "address": "192.0.2.12",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "group": "centos",
            "roles": {"ruby": mapping},
        },
        {
            "host": "db1",
            "family": "Alpine",
            "connection": {
                "address": "192.0.2.13",
                "username": "supervisor",
                "key_path": "~/.ssh/id_ed25519",
            },
            "group": "alpine",
            "roles": {"ruby": mapping},
        },
    ]


def make_hosts(
    inventory: list[dict[str, Any]],
    *,
    packages_installed: bool = False,
    cache_fresh: bool = False,
    group_installed: bool = False,
    script_present: bool = False,
    gems_installed: bool = False,
    gem_bin_present: bool = True,
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets.

    Only the two target families get the ruby seeding: the Alpine entry keeps its
    stock simulated state, so a role that reached it would be caught by the
    untouched-store assertions. The family's package store (``apt_packages`` /
    ``packages``), the apt cache stamp, the installed-groups store, the profile
    script and the scoped gem store seed the converged state the rerun must
    observe; ``gem_bin_present`` seeds (or withholds) the ``/usr/bin/gem`` the D9
    barrier reads -- the package mutators create no payload files, so a
    provisioning pass withholds it and the test bridges it by hand.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        family = entry.get("family")
        if family in ("Ubuntu", "RedHat"):
            if gem_bin_present:
                host.existing_files.add(GEM_BIN)
            if packages_installed:
                if family == "Ubuntu":
                    names = (*UBUNTU_RUBY_PACKAGES, UBUNTU_RUBYGEMS_PACKAGE)
                    for name in names:
                        host.apt_packages[name] = [""]
                else:
                    for name in (*REDHAT_RUBY_PACKAGES, REDHAT_RUBYGEMS_PACKAGE):
                        host.packages[name] = [""]
            if cache_fresh and family == "Ubuntu":
                host.apt_update_stamp = datetime.now(UTC).replace(tzinfo=None)
            if group_installed and family == "RedHat":
                host.installed_groups.add(REDHAT_DEVELOPMENT_GROUP)
            if script_present:
                _regular_file(host, RUBYGEMS_PROFILE_PATH, RUBYGEMS_PROFILE_SH.encode())
            if gems_installed:
                host.gem_packages = {
                    "system": {"bundler": ["2.5.23"], "rake": ["13.2.1"]},
                    "user-install": {"colorize": ["1.1.0"]},
                }
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts."""
    v = resolve_vars(RubyVars, "ruby", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, ruby(v), host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_named(report: Any, name: str, host: str = "web1") -> Any:
    """The one log entry with *name* on *host*."""
    return next(
        entry for entry in report.merged().log if entry.name == name and entry.host == host
    )


def host_records(report: Any, host: str) -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


def host_shells(report: Any, host: str) -> list[str]:
    """Every rendered command line *host* ran.

    A spool upload's steps are ``TransferCommand``s, which the tree renders in
    its own protocol instead of ``shell()``, so the profile script's two lines
    are deliberately absent here -- this is the manager-command sweep.
    """
    return [
        command.shell()
        for entry in report.merged().log
        if entry.host == host
        for command in entry.commands
        if hasattr(command, "shell")
    ]


def _kind(barrier: Any) -> tuple:
    """Classify one barrier record so a speculatively-added barrier shows up as
    a distinct label and breaks the shape test rather than hiding (the ``git``
    harness precedent)."""
    if isinstance(barrier, FactRequest):
        return ("fact", barrier.fact_cls)
    if isinstance(barrier, CheckpointRequest):
        return ("checkpoint", barrier.name)
    return ("other", type(barrier).__name__)


def barrier_shape(report: Any, host: str = "web1") -> list:
    """One host's ordered ``(wave, kind)`` barrier list for a pass."""
    return [
        (r.wave, _kind(r.barrier))
        for r in host_records(report, host)
        if r.barrier is not None
    ]


def request_waves(report: Any, host: str = "web1") -> set[int]:
    """The wave numbers that carried at least one applied *host* request."""
    return {r.wave for r in host_records(report, host) if r.log is not None}


def planned_waves(report: Any, host: str = "web1") -> set[int]:
    """The wave numbers that carried at least one *planned* web1 request.

    Dry mode plans but never applies, so ``log`` is ``None`` while ``planned``
    is set -- the dry analogue of :func:`request_waves`.
    """
    return {
        r.wave for r in host_records(report, host) if r.planned is not None
    }


# --- the stream shape (the D9 barrier) -----------------------------------------


async def test_one_barrier_splits_the_gem_loop_into_a_second_wave():
    """The shape claim, on both families: wave 0 provisions, the barrier gates.

    The RedHat stream carries one extra wave-0 request -- the package group --
    but the same single ``FileExists`` barrier and the same two waves, which is
    what lets a composing role read one stream shape for either half (D9/D11).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert barrier_shape(report) == [GEM_BARRIER]
    assert barrier_shape(report, "centos") == [GEM_BARRIER]
    assert request_waves(report) == {0, 1}
    assert request_waves(report, "centos") == {0, 1}

    ordered = [entry.name for entry in report.merged().log if entry.host == "web1"]
    assert ordered == list(REQUEST_NAMES)
    redhat_ordered = [
        entry.name for entry in report.merged().log if entry.host == "centos"
    ]
    assert redhat_ordered == list(REDHAT_REQUEST_NAMES)

    second = await run_role(inventory, hosts)
    assert barrier_shape(second) == [GEM_BARRIER]
    assert barrier_shape(second, "centos") == [GEM_BARRIER]
    assert request_waves(second) == {0, 1}


async def test_missing_gem_bin_defers_the_loop_to_the_next_invocation():
    """D9 offline face: barrier ``no`` -> wave 0 only, and nothing is dropped.

    The simulation's package mutators create no payload files on either family,
    so a truly fresh host's first pass ends at the barrier; bridging
    ``/usr/bin/gem`` (what the live install does, since both families' rubygems
    package ships the binary there) lets the next invocation run the loop.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory, gem_bin_present=False)
    host = hosts["web1"]
    redhat = hosts["centos"]

    first = await run_role(inventory, hosts)
    assert [entry.name for entry in first.merged().log if entry.host == "web1"] == (
        list(WAVE0_NAMES)
    )
    assert [entry.name for entry in first.merged().log if entry.host == "centos"] == (
        list(REDHAT_WAVE0_NAMES)
    )
    assert barrier_shape(first) == [GEM_BARRIER]
    assert request_waves(first) == {0}
    assert host.gem_packages == {}
    # Wave 0 still landed everything it owned.
    for name in (*UBUNTU_RUBY_PACKAGES, UBUNTU_RUBYGEMS_PACKAGE):
        assert name in host.apt_packages, name
    assert host.remote_files[RUBYGEMS_PROFILE_PATH] == RUBYGEMS_PROFILE_SH.encode()

    # The bridge the live driver gets for free: apt has now shipped the binary.
    host.existing_files.add(GEM_BIN)
    second = await run_role(inventory, hosts)
    gem_names = [entry.name for entry in second.merged().log if entry.host == "web1"]
    assert gem_names == list(REQUEST_NAMES)
    assert request_waves(second) == {0, 1}
    assert changed_entries(second), "the deferred loop must actually run once unblocked"
    assert "bundler" in host.gem_packages["system"]
    # The dnf half is bridged the same way and defers the same way.
    assert redhat.gem_packages == {}
    redhat.existing_files.add(GEM_BIN)
    third = await run_role(inventory, hosts)
    assert [entry.name for entry in third.merged().log if entry.host == "centos"] == (
        list(REDHAT_REQUEST_NAMES)
    )
    assert request_waves(third, "centos") == {0, 1}
    assert "bundler" in redhat.gem_packages["system"]


# --- the first pass really installs ruby ---------------------------------------


async def test_first_pass_installs_ruby():
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["web1"]
    report = await run_role(inventory, hosts)

    # Every request ran and reported a change on a fresh host.
    for name in REQUEST_NAMES:
        assert entry_named(report, name).changed, name

    # The apt packages, the profile script and both gem scopes all landed.
    for name in (*UBUNTU_RUBY_PACKAGES, UBUNTU_RUBYGEMS_PACKAGE):
        assert name in host.apt_packages, name
    assert host.remote_files[RUBYGEMS_PROFILE_PATH] == RUBYGEMS_PROFILE_SH.encode()
    system = host.gem_packages["system"]
    assert "bundler" in system
    assert system["rake"] == ["13.2.1"]  # the pin rode the install token
    assert "colorize" in host.gem_packages["user-install"]


async def test_first_pass_installs_ruby_on_redhat():
    """The widening: ``setup-RedHat.yml`` renders as dnf requests, never apt.

    The one Ansible ``yum`` task (whose list led with the ``@development tools``
    group) becomes two ``dnf.packages`` requests plus the ``dnf.group`` request
    D11 carves out, and the profile script is shared with the apt half.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["centos"]
    report = await run_role(inventory, hosts)

    for name in REDHAT_REQUEST_NAMES:
        assert entry_named(report, name, "centos").changed, name

    # The family's own package names, and no apt command anywhere on the host.
    # (``shell()`` renders the command itself; the tree's ``sudo`` prefix comes
    # from the request's privilege flag, asserted alongside.)
    deps = entry_named(report, REQUEST_NAMES[0], "centos")
    rubygems = entry_named(report, "Install rubygems.", "centos")
    group = entry_named(report, GROUP_NAME, "centos")
    assert [c.shell() for c in deps.commands] == ["dnf install -y ruby ruby-devel"]
    assert [c.shell() for c in rubygems.commands] == ["dnf install -y rubygems"]
    assert [c.shell() for c in group.commands] == [
        (
            f"dnf group install -y --setopt=group_package_types=mandatory "
            f"'{REDHAT_DEVELOPMENT_GROUP}'"
        )
    ]
    assert deps.sudo and rubygems.sudo and group.sudo
    assert not [shell for shell in host_shells(report, "centos") if "apt" in shell]

    # The stores the requests write: the dnf package names, the installed group
    # the next pass reads back, and the same profile script as the apt half.
    for name in (*REDHAT_RUBY_PACKAGES, REDHAT_RUBYGEMS_PACKAGE):
        assert name in host.packages, name
    assert REDHAT_DEVELOPMENT_GROUP in host.installed_groups
    assert host.apt_packages == {}
    assert host.remote_files[RUBYGEMS_PROFILE_PATH] == RUBYGEMS_PROFILE_SH.encode()
    assert "bundler" in host.gem_packages["system"]
    assert "colorize" in host.gem_packages["user-install"]


async def test_off_target_host_emits_nothing():
    """The family guard is the body's opening ``if``, not a ``when`` on each op.

    ``db1`` is Alpine -- a family the upstream role never supported -- and it
    carries the same role mapping as the targets, so it is the guard alone that
    keeps it silent: no record, no log line, no store touched.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    skipped = hosts["db1"]
    assert host_records(report, "db1") == []
    assert [e for e in report.merged().log if e.host == "db1"] == []
    assert skipped.gem_packages == {}
    assert skipped.apt_packages == {}
    assert skipped.packages == {}
    assert skipped.installed_groups == set()
    assert RUBYGEMS_PROFILE_PATH not in skipped.remote_files


# --- the second pass is a no-op -------------------------------------------------


async def test_second_pass_changes_nothing():
    """Convergence on both halves of the widened inventory."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_converged_host_is_a_full_noop():
    """Packages + group + fresh cache + script + gems all already in place.

    The group line is the interesting one: ``dnf.packages`` cannot have answered
    for a group name, so the RedHat half's idempotence rests on the
    ``DnfGroups`` installed-names fact, which the request reads back here.
    """
    inventory = make_inventory()
    hosts = make_hosts(
        inventory,
        packages_installed=True,
        cache_fresh=True,
        group_installed=True,
        script_present=True,
        gems_installed=True,
    )
    report = await run_role(inventory, hosts)

    assert changed_entries(report) == []
    assert [e.name for e in report.merged().log if e.host == "web1"] == list(
        REQUEST_NAMES
    )
    assert [e.name for e in report.merged().log if e.host == "centos"] == list(
        REDHAT_REQUEST_NAMES
    )
    group_entry = entry_named(report, GROUP_NAME, "centos")
    assert not group_entry.changed
    assert group_entry.reason == (
        f"dnf group {REDHAT_DEVELOPMENT_GROUP} is already installed"
    )


async def test_dry_preview_parks_at_the_barrier():
    """``dry`` stops at the first barrier: wave 0 planned, gem loop unseen.

    Both targets plan, so the tree carries one ``unknown until run`` line per
    host and neither store moves.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory, gem_bin_present=False)
    host = hosts["web1"]
    redhat = hosts["centos"]

    report = await run_role(inventory, hosts, dry=True)

    assert barrier_shape(report) == [GEM_BARRIER]
    assert barrier_shape(report, "centos") == [GEM_BARRIER]
    assert planned_waves(report) == {0}
    assert planned_waves(report, "centos") == {0}
    assert request_waves(report) == set()
    assert report.tree().count("barrier: FileExists → unknown until run") == 2
    assert changed_entries(report) == []
    assert host.apt_packages.get("ruby-full") is None
    assert host.gem_packages == {}
    assert RUBYGEMS_PROFILE_PATH not in host.remote_files
    assert redhat.packages == {}
    assert redhat.installed_groups == set()
    assert RUBYGEMS_PROFILE_PATH not in redhat.remote_files


# --- the gem loop's per-item knobs ----------------------------------------------


async def test_bundler_gate_skips_the_request():
    """``install_bundler: false`` drops the Bundler line from the stream."""
    inventory = make_inventory(install_bundler=False)
    hosts = make_hosts(inventory, gems_installed=False)
    report = await run_role(inventory, hosts)

    names = [entry.name for entry in report.merged().log if entry.host == "web1"]
    assert "Install Bundler." not in names
    assert "bundler" not in hosts["web1"].gem_packages.get("system", {})


async def test_gem_scope_selects_flags_and_privilege():
    """D6/D7: user_install drives the scope flag; privilege follows the scope."""
    inventory = make_inventory(
        install_bundler=False,
        install_gems=[
            {"name": "sass", "user_install": False},
            {"name": "colorize", "bindir": "/usr/local/bin"},
        ],
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    system = entry_named(report, "Ensure gem sass is installed.")
    user = entry_named(report, "Ensure gem colorize is installed.")
    assert system.changed and user.changed

    # The system install elevates and names gem's --no-user-install flag; the
    # user install rides the login connection and --user-install, and renders
    # its bindir knob.
    system_shell = system.commands[0].shell()
    user_shell = user.commands[0].shell()
    assert "gem install --norc --no-user-install --no-document sass" == system_shell
    assert user_shell == (
        "gem install --norc --user-install --bindir /usr/local/bin "
        "--no-document colorize"
    )
    assert system.sudo is True
    assert user.sudo is False
    # Each scope mutated its own store.
    assert "sass" in hosts["web1"].gem_packages["system"]
    assert "colorize" in hosts["web1"].gem_packages["user-install"]


async def test_pinned_gem_at_another_version_reinstalls():
    """The pin is exact: rake 13.2.1 requested against 13.0.6 is a change."""
    inventory = make_inventory(
        install_bundler=False,
        install_gems=[{"name": "rake", "version": "13.2.1", "user_install": False}],
    )
    hosts = make_hosts(inventory)
    hosts["web1"].gem_packages = {"system": {"rake": ["13.0.6"]}}

    report = await run_role(inventory, hosts)

    assert entry_named(report, "Ensure gem rake is installed.").changed
    assert sorted(hosts["web1"].gem_packages["system"]["rake"]) == ["13.0.6", "13.2.1"]

    # With the exact version present, the same request is a no-op.
    second = await run_role(inventory, hosts)
    assert not entry_named(second, "Ensure gem rake is installed.").changed


async def test_profile_script_content_only_idempotence():
    """D5: a differing script re-installs; the exact bytes do not."""
    inventory = make_inventory(install_bundler=False, install_gems=[])
    hosts = make_hosts(inventory, packages_installed=True, cache_fresh=True)
    host = hosts["web1"]
    _regular_file(host, RUBYGEMS_PROFILE_PATH, b"# stale\n")

    report = await run_role(inventory, hosts)
    assert entry_named(report, "Add user installed RubyGems bin directory to global $PATH.").changed
    assert host.remote_files[RUBYGEMS_PROFILE_PATH] == RUBYGEMS_PROFILE_SH.encode()

    second = await run_role(inventory, hosts)
    assert not entry_named(second, "Add user installed RubyGems bin directory to global $PATH.").changed


# --- the RedHat package group (D11) ----------------------------------------------


async def test_development_group_empty_drops_the_request():
    """An empty override is how an operator used to edit the entry out of the list.

    Dropping the group must drop only the group request: the packages, the
    script and the barrier are untouched on either family.
    """
    inventory = make_inventory(development_group="")
    hosts = make_hosts(inventory, gem_bin_present=False)
    report = await run_role(inventory, hosts)

    centos_names = [e.name for e in report.merged().log if e.host == "centos"]
    assert GROUP_NAME not in centos_names
    assert centos_names == list(REQUEST_NAMES[:3])
    assert hosts["centos"].installed_groups == set()
    assert [e.name for e in report.merged().log if e.host == "web1"] == list(
        REQUEST_NAMES[:3]
    )


async def test_development_group_name_overrides_the_family_default():
    """A name installs that group instead -- spelled exactly as dnf prints it."""
    inventory = make_inventory(development_group="RPM Development Tools")
    hosts = make_hosts(inventory, gem_bin_present=False)
    report = await run_role(inventory, hosts)

    entry = next(
        e
        for e in report.merged().log
        if e.host == "centos" and e.name == "Install the RPM Development Tools package group."
    )
    assert entry.changed
    assert [c.shell() for c in entry.commands] == [
        (
            "dnf group install -y --setopt=group_package_types=mandatory"
            " 'RPM Development Tools'"
        )
    ]
    assert "RPM Development Tools" in hosts["centos"].installed_groups
    assert REDHAT_DEVELOPMENT_GROUP not in hosts["centos"].installed_groups


async def test_development_group_is_inert_on_ubuntu():
    """The apt half has no group concept, so the variable cannot reach its stream."""
    inventory = make_inventory(development_group="RPM Development Tools")
    hosts = make_hosts(inventory, gem_bin_present=False)
    report = await run_role(inventory, hosts)

    web1_names = [e.name for e in report.merged().log if e.host == "web1"]
    assert GROUP_NAME not in web1_names
    assert not [n for n in web1_names if "package group" in n]
    assert hosts["web1"].installed_groups == set()


# --- the pure half, unit-tested directly -----------------------------------------


def test_gem_spec():
    assert gem_spec(GemSpec(name="rails")) == "rails"
    assert gem_spec(GemSpec(name="rake", version="13.2.1")) == "rake=13.2.1"


def test_model_defaults_defer_to_the_family_table():
    """D2: the model carries no family -- ``None`` means take the profile's entry."""
    hv = RubyVars()

    assert hv.packages is None
    assert hv.rubygems_package is None
    assert hv.development_group is None
    assert hv.install_bundler is True
    assert hv.install_gems == ()
    assert hv.install_from_source is False
    assert hash(hv)  # frozen and hashable, as a VarsSet payload must be
    assert APT_CACHE_VALID_TIME == 86400


def test_family_table_holds_each_family_answer():
    """The two migrated ``vars/*.yml`` files, plus the manager each branch drives."""
    assert sorted(FAMILIES) == ["RedHat", "Ubuntu"]

    ubuntu = FAMILIES["Ubuntu"]
    assert ubuntu.packages == UBUNTU_RUBY_PACKAGES
    assert ubuntu.rubygems_package == UBUNTU_RUBYGEMS_PACKAGE
    assert ubuntu.installer is apt.packages
    assert ubuntu.refresh_cache is True  # D1: the cache refresh is an apt knob
    assert ubuntu.development_group is None  # D11: no group on the apt half

    redhat = FAMILIES["RedHat"]
    assert redhat.packages == REDHAT_RUBY_PACKAGES
    assert redhat.rubygems_package == REDHAT_RUBYGEMS_PACKAGE  # D3
    assert redhat.installer is dnf.packages
    assert redhat.refresh_cache is False
    assert redhat.development_group == REDHAT_DEVELOPMENT_GROUP


def test_development_group_for():
    """The three-way rule: family default, name override, empty means skip."""
    ubuntu = FAMILIES["Ubuntu"]
    redhat = FAMILIES["RedHat"]

    assert development_group_for(RubyVars(), ubuntu) is None
    assert development_group_for(RubyVars(), redhat) == REDHAT_DEVELOPMENT_GROUP
    assert development_group_for(RubyVars(development_group=""), redhat) is None
    assert development_group_for(
        RubyVars(development_group="RPM Development Tools"), redhat
    ) == "RPM Development Tools"
    # Inert on the family that owns no group, whatever the variable says.
    assert development_group_for(
        RubyVars(development_group="RPM Development Tools"), ubuntu
    ) is None
    assert development_group_for(RubyVars(development_group=""), ubuntu) is None


def test_bare_string_item_is_coerced_to_a_name():
    v = RubyVars.model_validate({"install_gems": ["colorize", {"name": "rake"}]})

    assert v.install_gems == (
        GemSpec(name="colorize"),
        GemSpec(name="rake"),
    )
    # The Ansible gem module's user_install default carries into the model (D6).
    assert v.install_gems[0].user_install is True


def test_inventory_binds_the_prefixed_variables():
    """One mapping binds on every host; only the profile differs per family.

    The override channel is the same on both targets -- what makes the RedHat
    half a different deploy is :data:`FAMILIES`, not a different variable set.
    """
    inventory = make_inventory(packages=["ruby-full"], rubygems_package="rubygems")
    v = resolve_vars(RubyVars, "ruby", inventory)

    assert v["web1"].packages == ("ruby-full",)
    assert v["web1"].rubygems_package == "rubygems"  # the field keeps the override channel
    assert v["centos"] == v["web1"]
    # The skipped host binds the same variables; the guard, not the vars, drops it.
    assert v["db1"] == v["web1"]


def test_vars_reject_bad_values():
    with pytest.raises(ValidationError, match="non-empty"):
        RubyVars(rubygems_package="")
    with pytest.raises(ValidationError, match="non-empty"):
        RubyVars(packages=["ruby-full", ""])
    with pytest.raises(ValidationError, match="non-empty"):
        GemSpec(name="")
    with pytest.raises(ValidationError, match="non-empty"):
        GemSpec(name="rake", version="")
    with pytest.raises(ValidationError, match="non-empty"):
        GemSpec(name="rake", bindir="")
    # ``""`` legitimately means "install no group"; whitespace alone is a typo.
    with pytest.raises(ValidationError, match="group name"):
        RubyVars(development_group="   ")


def test_vars_are_frozen_and_reject_unknown_fields():
    v = RubyVars()
    with pytest.raises(ValidationError):
        v.install_bundler = False  # type: ignore[misc]
    with pytest.raises(ValidationError):
        RubyVars(ruby_packages=list(UBUNTU_RUBY_PACKAGES))  # the Ansible name, not the field


def test_install_from_source_fails_at_resolution():
    """D8: the scoped-out source branch is rejected before any host contact."""
    inventory = make_inventory(install_from_source=True)
    with pytest.raises(ValueError, match="scoped out"):
        resolve_vars(RubyVars, "ruby", inventory)


def test_source_knobs_are_not_fields():
    """D8: ``ruby_version``/``workspace`` and friends are not variables to bind.

    A role mapping that sets one is a spelling mistake against this
    migration's contract, so ``RoleVarsError`` names the valid fields instead
    of silently ignoring the knob.
    """
    for key in ("version", "download_url", "workspace", "gems_user"):
        inventory = make_inventory()
        inventory[0]["roles"]["ruby"][key] = "whatever"
        with pytest.raises(RoleVarsError, match=key):
            resolve_vars(RubyVars, "ruby", inventory)


# --- the wave tree (design doc section 7.2) --------------------------------------

# Pinned from real simulated runs. The wave engine interleaves the two targets
# per request, so both families' lines appear in each wave: the apt half leads
# (it is the first inventory entry) and the dnf half carries its extra group
# line. The provisioning pass ends at the two barriers' ``False`` (the package
# mutators ship no payload file); after the bridge the loop runs in wave 1; the
# converged rerun reports no change anywhere. The Alpine host never appears.
PROVISION_TREE = """(root)
  wave 0
    web1: Install ruby and other required dependencies. [changed: apt update; 6 package(s) to install]
        $ sudo apt-get update
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install ruby-full ruby-dev build-essential autogen autoconf libtool
    centos: Install ruby and other required dependencies. [changed: 2 package(s) to install]
        $ sudo dnf install -y ruby ruby-devel
    web1: Install rubygems.        [changed: 1 package(s) to install]
        $ sudo DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" install ruby-rubygems
    centos: Install rubygems.        [changed: 1 package(s) to install]
        $ sudo dnf install -y rubygems
    web1: Add user installed RubyGems bin directory to global $PATH. [changed: content /etc/profile.d/rubygems.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-df1e80eae4cae341/content
        $ sudo sh -c 'mkdir -p /etc/profile.d && cp /tmp/reemote-install-df1e80eae4cae341/content /etc/profile.d/rubygems.sh && chmod 644 /etc/profile.d/rubygems.sh && rm -rf /tmp/reemote-install-df1e80eae4cae341'
    centos: Install the Development Tools package group. [changed: dnf group Development Tools not installed, will install]
        $ sudo dnf group install -y --setopt=group_package_types=mandatory 'Development Tools'
    centos: Add user installed RubyGems bin directory to global $PATH. [changed: content /etc/profile.d/rubygems.sh is absent, will install]
        $ scp <files install> -> /tmp/reemote-install-df1e80eae4cae341/content
        $ sudo sh -c 'mkdir -p /etc/profile.d && cp /tmp/reemote-install-df1e80eae4cae341/content /etc/profile.d/rubygems.sh && chmod 644 /etc/profile.d/rubygems.sh && rm -rf /tmp/reemote-install-df1e80eae4cae341'
    barrier: FileExists → False
    barrier: FileExists → False"""

GEM_PASS_TREE = """(root)
  wave 0
    web1: Install ruby and other required dependencies. [no change: apt update skipped, cache is fresh; all packages present]
    centos: Install ruby and other required dependencies. [no change: all packages present]
    web1: Install rubygems.        [no change: all packages present]
    centos: Install rubygems.        [no change: all packages present]
    web1: Add user installed RubyGems bin directory to global $PATH. [no change: content already up to date (/etc/profile.d/rubygems.sh)]
    centos: Install the Development Tools package group. [no change: dnf group Development Tools is already installed]
    centos: Add user installed RubyGems bin directory to global $PATH. [no change: content already up to date (/etc/profile.d/rubygems.sh)]
    barrier: FileExists → True
    barrier: FileExists → True
  wave 1
    web1: Install Bundler.         [changed: 1 package(s) to install]
        $ sudo gem install --norc --no-user-install --no-document bundler
    centos: Install Bundler.         [changed: 1 package(s) to install]
        $ sudo gem install --norc --no-user-install --no-document bundler
    web1: Ensure gem rake is installed. [changed: 1 package(s) to install]
        $ sudo gem install --norc --no-user-install --no-document rake:13.2.1
    centos: Ensure gem rake is installed. [changed: 1 package(s) to install]
        $ sudo gem install --norc --no-user-install --no-document rake:13.2.1
    web1: Ensure gem colorize is installed. [changed: 1 package(s) to install]
        $ gem install --norc --user-install --no-document colorize
    centos: Ensure gem colorize is installed. [changed: 1 package(s) to install]
        $ gem install --norc --user-install --no-document colorize"""

CONVERGED_TREE = """(root)
  wave 0
    web1: Install ruby and other required dependencies. [no change: apt update skipped, cache is fresh; all packages present]
    centos: Install ruby and other required dependencies. [no change: all packages present]
    web1: Install rubygems.        [no change: all packages present]
    centos: Install rubygems.        [no change: all packages present]
    web1: Add user installed RubyGems bin directory to global $PATH. [no change: content already up to date (/etc/profile.d/rubygems.sh)]
    centos: Install the Development Tools package group. [no change: dnf group Development Tools is already installed]
    centos: Add user installed RubyGems bin directory to global $PATH. [no change: content already up to date (/etc/profile.d/rubygems.sh)]
    barrier: FileExists → True
    barrier: FileExists → True
  wave 1
    web1: Install Bundler.         [no change: all packages present]
    centos: Install Bundler.         [no change: all packages present]
    web1: Ensure gem rake is installed. [no change: all packages present]
    centos: Ensure gem rake is installed. [no change: all packages present]
    web1: Ensure gem colorize is installed. [no change: all packages present]
    centos: Ensure gem colorize is installed. [no change: all packages present]"""


async def test_tree_snapshot():
    """The run as trees on both families: provision, bridge + loop, converged."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, gem_bin_present=False)

    first = await run_role(inventory, hosts)
    assert first.tree() == PROVISION_TREE

    for name in ("web1", "centos"):
        hosts[name].existing_files.add(GEM_BIN)
    second = await run_role(inventory, hosts)
    assert second.tree() == GEM_PASS_TREE

    third = await run_role(inventory, hosts)
    assert third.tree() == CONVERGED_TREE
