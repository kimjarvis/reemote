# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``dotfiles`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, dotfiles(v), host_factory=...)``. The factory is plain
(non-``async``) -- every input is a resolved variable or a frozen constant --
so it is called, not awaited.

The load-bearing assertion is the migration's shape claim, and it is the same
on **both** families because the role has no OS dispatch at all: the stream is
**two waves on either pass**, wave 0 being the single ``fact(server.Home)``
read (D2) and wave 1 the clone plus one ``files.link`` per dotfile name. There
is no handler upstream, hence no checkpoint and no handler wave to drop; the
converged rerun keeps both waves and simply reports ``no change`` everywhere.
The RedHat trees are byte-identical to the Ubuntu ones modulo the host name --
pinned separately anyway, because that equality *is* the family-neutral claim.

Two seams need the documented test-side bridge. ``clone_repo`` records the
repository, its ``.git`` directory, ``origin`` and branch, but deliberately
not the commit SHAs, so the second pass would re-fire the pull; the tests seed
equal ``git_local_commits``/``git_remote_commits`` tips after the first pass
(the simulation's limit, not a role defect -- a real clone can resolve them).
The links need no bridge: ``make_link`` records ``link_stats`` rows, so the
``Link`` read inside ``files.link`` converges on its own. The ``force=True``
replacement (D3) is exercised by planting a regular file where a link belongs,
and the ``create_remote_dir`` half by a nested ``.config/git/config`` name.
"""

from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.modules.server import Home
from reemote.roles import DotfilesVars, dotfiles
from reemote.roles.dotfiles import (
    DEFAULT_FILES,
    DEFAULT_REPO,
    DEFAULT_REPO_DESTINATION,
    DEFAULT_REPO_VERSION,
    TARGET_FAMILIES,
    DotfilesPlan,
    dotfiles_plan,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import FactRequest, scoped
from tests.simulated_host import SimulatedHost

#: The login home the ``fact(server.Home)`` barrier resolves to on every seed.
HOME = "/home/dev"

#: The default checkout destination once ``~/Documents/dotfiles`` is expanded.
DEST = HOME + "/Documents/dotfiles"

#: A 40-hex commit SHA for the ``skip_pull`` bridge (the git tests' convention).
SHA = "a" * 40

#: The clone request name, and the link names in ``files`` order.
CLONE_NAME = "Ensure dotfiles repository is cloned locally"
LINK_NAMES = tuple(f"Ensure {name} is linked" for name in DEFAULT_FILES)


def make_inventory(**overrides) -> list[dict]:
    """A two-host inventory: one Ubuntu target, one Alpine host that must be skipped.

    The role variables ride in the entry's ``roles`` mapping under ``"dotfiles"``,
    bound by ``resolve_vars``. With no overrides every ``defaults/main.yml``
    value applies. The skipped host is Alpine -- outside the two CI families the
    role targets (D1); the RedHat target gets its own inventory
    (``make_redhat_inventory``) so each family's global "nothing changed"
    assertion stays trivially host-scoped.
    """
    entry = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "dev",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["ubuntu_host"],
        "roles": {"dotfiles": {}},
    }
    entry["roles"]["dotfiles"].update(overrides)
    return [
        entry,
        {
            "host": "web1",
            "family": "Alpine",
            "connection": {"address": "192.0.2.11", "username": "dev"},
        },
    ]


def make_redhat_inventory(**overrides) -> list[dict]:
    """A one-host inventory: a single declared-RedHat target.

    Same bare-field role mapping as :func:`make_inventory`, so an override
    binds exactly the way an operator writes it, and a lone target host keeps
    the RedHat pass assertions host-global.
    """
    entry = {
        "host": "rocky",
        "family": "RedHat",
        "connection": {
            "address": "192.0.2.12",
            "username": "dev",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"dotfiles": {}},
    }
    entry["roles"]["dotfiles"].update(overrides)
    return [entry]


def seed(host: SimulatedHost, *, home: bool = True) -> None:
    """Pre-state: a stock machine whose login user has a home and nothing else.

    The home directory itself exists (so the default links need no ``mkdir``)
    and resolves through the ``Home`` fact's seam unless ``home=False`` withholds
    it; no checkout, no links, no git state.
    """
    host.home_directories = {"": HOME} if home else {}
    host.directory_stats = {"/home": {"mode": 755}, HOME: {"mode": 700}}
    host.existing_files = set(host.directory_stats)
    host.file_stats = {}
    host.links = {}
    host.link_stats = {}


def make_hosts(inventory: list[dict], **kwargs: Any) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets.

    Both target families get the same seed -- the role is family-neutral, so
    there is nothing per-family to prepare; an Alpine entry keeps its untouched
    default state, so a role that reached it would be caught by the
    never-touched assertions.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") in TARGET_FAMILIES:
            seed(host, **kwargs)
        hosts[host.name] = host
    return hosts


def bridge(hosts: dict[str, SimulatedHost]) -> None:
    """Seed equal local/remote commit tips so the second pass skips the pull.

    ``clone_repo`` deliberately records no SHAs, so ``git.repo``'s
    ``skip_pull`` comparison can only resolve once the test injects the tip
    pair a real ``git`` would report (the module-level simulation limit the
    git operation tests document).
    """
    for host in hosts.values():
        host.git_local_commits[DEST] = {"master": SHA}
        host.git_remote_commits[DEST] = {"origin": {"master": SHA}}


async def run_role(
    inventory: list[dict], hosts: dict[str, SimulatedHost], *, dry: bool = False
):
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(DotfilesVars, "dotfiles", inventory)

    def factory(entry: dict) -> SimulatedHost:
        # The *same* host object every pass, so state survives the barriers.
        return hosts[entry["host"]]

    deploy = dotfiles(v)
    report, _hosts = await run_waves(inventory, deploy, host_factory=factory, dry=dry)
    return report


def changed_entries(report) -> list:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def host_names(report, host: str) -> list[str]:
    """*host*'s log entry names of one pass, in stream order."""
    return [entry.name for entry in report.merged().log if entry.host == host]


def host_log(report, host: str) -> dict[str, object]:
    """*host*'s log entries of one pass, keyed by name."""
    return {entry.name: entry for entry in report.merged().log if entry.host == host}


def _barrier_shape(report, host: str) -> list:
    """*host*'s ordered ``(wave, kind)`` barrier list for one pass."""
    entries = [r for r in report.records if r.host == host]
    return [
        (r.wave, ("fact", r.barrier.fact_cls))
        for r in entries
        if isinstance(r.barrier, FactRequest)
    ]


def _request_waves(report, host: str) -> set[int]:
    """The set of wave numbers that carried at least one *host* request."""
    return {r.wave for r in report.records if r.host == host and r.log is not None}


# --- the stream shape (both families, one wave pair) --------------------------


async def test_stream_is_one_fact_barrier_and_one_request_wave():
    """The D2 role's shape: home read closing wave 0, everything else in wave 1.

    Exactly one barrier -- ``fact(server.Home)`` -- then the clone and four
    links in a single request wave. A speculatively-added barrier (an OS read,
    a checkpoint) or a split of clone and link into separate waves breaks it,
    and the claim holds unchanged across both target families.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report, "ubuntu") == [(0, ("fact", Home))]
    assert _request_waves(report, "ubuntu") == {1}

    second = await run_role(inventory, hosts)
    assert _barrier_shape(second, "ubuntu") == _barrier_shape(report, "ubuntu")
    # Converged: the shape is stable -- no handler wave appears or disappears,
    # because there is no handler.
    assert _request_waves(second, "ubuntu") == {1}

    rh_inventory = make_redhat_inventory()
    rh_hosts = make_hosts(rh_inventory)
    rh_report = await run_role(rh_inventory, rh_hosts)
    assert _barrier_shape(rh_report, "rocky") == [(0, ("fact", Home))]
    assert _request_waves(rh_report, "rocky") == {1}


async def test_request_order_matches_the_role():
    """``tasks/main.yml`` order: clone first, then one link per name, in order."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert host_names(report, "ubuntu") == [CLONE_NAME, *LINK_NAMES]


# --- the first pass really deploys the role -----------------------------------


async def test_first_pass_clones_and_links_every_name():
    """The clone lands and every default name is symlinked into the home (D3)."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    # The checkout: repository, ``.git`` directory, origin URL and branch, all
    # recorded by the simulated clone the ``git.repo`` request drove.
    assert DEST in host.git_repos
    assert host.directory_stats[DEST + "/.git"]
    assert host.git_configs[DEST]["remote.origin.url"] == [DEFAULT_REPO]
    assert host.git_branches[DEST] == DEFAULT_REPO_VERSION

    # The links: every default name points from the home into the checkout.
    for name in DEFAULT_FILES:
        assert host.links[HOME + "/" + name] == DEST + "/" + name
        assert host.link_stats[HOME + "/" + name]["link_target"] == DEST + "/" + name

    # Everything is unprivileged (D6): the play never elevated, neither here
    # nor in any command the sim rendered.
    assert host.ran_shells == []
    assert all(entry.changed for entry in report.merged().log if entry.host == "ubuntu")


async def test_second_pass_is_a_noop():
    """The migration's idempotence claim: repo up to date, every link in place."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"
    bridge(hosts)

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    assert host_names(second, "ubuntu") == [CLONE_NAME, *LINK_NAMES]
    assert hosts["ubuntu"].ran_shells == []


# --- the guards and the skip paths ---------------------------------------------


async def test_off_target_alpine_host_is_never_touched():
    """The family guard returns before the first yield: Alpine sees no wave at all."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    skipped = hosts["web1"]

    assert not any(entry.host == "web1" for entry in report.merged().log)
    assert not any(r.host == "web1" for r in report.records)
    assert skipped.home_directories == {}
    assert skipped.links == {}
    assert skipped.git_repos == set()


async def test_unresolvable_home_skips_after_the_barrier():
    """D2's skip path: ``Home`` answers ``None`` -> no clone, no links, no crash."""
    inventory = make_inventory()
    hosts = make_hosts(inventory, home=False)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    # The barrier still ran (it is the body's first item); nothing followed it.
    assert _barrier_shape(report, "ubuntu") == [(0, ("fact", Home))]
    assert _request_waves(report, "ubuntu") == set()
    assert not any(entry.host == "ubuntu" for entry in report.merged().log)
    assert host.git_repos == set()
    assert host.links == {}


async def test_dry_preview_parks_at_the_home_barrier():
    """``dry=True`` stops before the first barrier, so it plans no request.

    The clone destination and every link path are built from the resolved
    home, so the honest preview is exactly one parked barrier -- no faked
    wave 1 (design doc section 6).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts, dry=True)

    assert host.git_repos == set()
    assert host.links == {}
    assert changed_entries(report) == []
    assert _barrier_shape(report, "ubuntu") == [(0, ("fact", Home))]
    assert _request_waves(report, "ubuntu") == set()


# --- the link quartet's two remaining faces (D3) --------------------------------


async def test_nested_name_creates_the_missing_parent_folder():
    """The play's ``state: directory`` task lives on as ``create_remote_dir``.

    A checkout-relative name with directories in it (``.config/git/config``)
    makes the one link request ``mkdir -p`` the link's parent, then link into
    it -- and the rerun is silent, parent included.
    """
    inventory = [
        {
            "host": "ubuntu",
            "family": "Ubuntu",
            "connection": {"address": "192.0.2.10", "username": "dev"},
            "roles": {"dotfiles": {"files": [".zshrc", ".config/git/config"]}},
        }
    ]
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    assert "/home/dev/.config/git" in host.directory_stats
    assert host.links["/home/dev/.config/git/config"] == DEST + "/.config/git/config"
    log = host_log(report, "ubuntu")
    assert "parent /home/dev/.config/git missing, will create" in log[
        "Ensure config is linked"
    ].reason

    bridge(hosts)
    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_regular_file_in_place_of_a_link_is_replaced():
    """The play's ``ls -F`` probe + ``state: absent`` pair lives on as ``force``.

    A regular file standing where the symlink belongs is removed and replaced
    in the same request -- the reason names both halves.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    vim = HOME + "/.vimrc"
    host.file_stats[vim] = {"mode": 644, "user": "dev", "group": "dev", "size": 4}
    host.existing_files.add(vim)
    # The seam's wrong-type marker: the path exists but is not a symlink.
    host.link_stats[vim] = False

    report = await run_role(inventory, hosts)
    log = host_log(report, "ubuntu")
    assert ".vimrc is not a link, will remove first" in log["Ensure .vimrc is linked"].reason
    assert host.links[vim] == DEST + "/.vimrc"


# --- the variables model ---------------------------------------------------------


def test_defaults_mirror_defaults_main_yml():
    v = DotfilesVars()
    assert v.repo == DEFAULT_REPO
    assert v.repo_version == DEFAULT_REPO_VERSION
    assert v.repo_accept_hostkey is False
    assert v.repo_local_destination == DEFAULT_REPO_DESTINATION
    assert v.home == "~"
    assert v.files == (".zshrc", ".gitignore", ".inputrc", ".vimrc")


def test_target_families_are_two():
    assert TARGET_FAMILIES == ("Ubuntu", "RedHat")


def test_files_normalizes_a_list_to_a_tuple():
    assert DotfilesVars(files=[".zshrc", ".vimrc"]).files == (".zshrc", ".vimrc")


def test_vars_reject_an_empty_entry():
    with pytest.raises(ValidationError, match="non-empty dotfile names"):
        DotfilesVars(files=[""])


def test_vars_reject_a_path_instead_of_a_checkout_relative_name():
    with pytest.raises(ValidationError, match="repo-relative names, not paths"):
        DotfilesVars(files=["/etc/vimrc"])
    with pytest.raises(ValidationError, match="repo-relative names, not paths"):
        DotfilesVars(files=["~/.vimrc"])


def test_vars_are_frozen_and_reject_unknown_fields():
    v = DotfilesVars()
    with pytest.raises(ValidationError):
        v.files = (".zshrc",)  # type: ignore[misc]
    with pytest.raises(ValidationError):
        # The prefixed inventory spelling is not a field name.
        DotfilesVars(dotfiles_repo=DEFAULT_REPO)


def test_inventory_binds_the_prefixed_variables():
    v = resolve_vars(DotfilesVars, "dotfiles", make_inventory(repo="https://example.invalid/dots.git"))

    assert v["ubuntu"].repo == "https://example.invalid/dots.git"
    # The Alpine host carries no dotfiles keys, so it keeps the defaults.
    assert v["web1"] == DotfilesVars()


def test_typoed_role_variable_is_reported_not_ignored():
    inventory = make_inventory(repo_destinatzion="~/dots")
    with pytest.raises(RoleVarsError, match="repo_destinatzion"):
        resolve_vars(DotfilesVars, "dotfiles", inventory)


# --- the pure half: tilde expansion and the plan ---------------------------------


def test_expand_tilde_matches_the_play_semantics():
    plan = dotfiles_plan(DotfilesVars(), HOME)
    assert plan == DotfilesPlan(
        repo=DEFAULT_REPO,
        dest=DEST,
        version=DEFAULT_REPO_VERSION,
        links=tuple(
            (HOME + "/" + name, DEST + "/" + name) for name in DEFAULT_FILES
        ),
    )


def test_absolute_and_relative_paths_pass_through():
    """Only ``~`` and ``~/`` expand; a caller's own paths are honoured verbatim."""
    plan = dotfiles_plan(
        DotfilesVars(repo_local_destination="/srv/dots", home="/etc/skel"),
        HOME,
    )
    assert plan.dest == "/srv/dots"
    assert plan.links[0] == ("/etc/skel/.zshrc", "/srv/dots/.zshrc")

    relative = dotfiles_plan(DotfilesVars(repo_local_destination="dots"), HOME)
    assert relative.dest == "dots"


def test_home_itself_expands_to_the_resolved_home():
    assert dotfiles_plan(DotfilesVars(), HOME).links[0][0].startswith(HOME + "/")
    nested = dotfiles_plan(DotfilesVars(home="~/projects"), HOME)
    assert nested.links[0][0] == HOME + "/projects/.zshrc"


# --- composition ------------------------------------------------------------------


async def test_composing_role_captures_no_outputs():
    """``yield from scoped(...)`` returns ``None`` on both paths.

    The role publishes no outputs -- but it still has to *return* on every
    path, the skipped host included, because a composing role reads a return
    value, not a log (design doc section 18.2).
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    v = resolve_vars(DotfilesVars, "dotfiles", inventory)
    captured: dict[str, Any] = {}

    def parent(host):
        outputs = yield from scoped("dotfiles", dotfiles(v))(host)
        captured[host.name] = outputs

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(inventory, parent, host_factory=factory)

    assert captured == {"ubuntu": None, "web1": None}
    assert "dotfiles" in report.tree(show_commands=True)
    assert host_log(report, "ubuntu")[CLONE_NAME].changed


# --- the wave tree (design doc section 7.2) ---------------------------------------

# Pinned from a real simulated run (``dist/df_probe.py``, pasted verbatim). The
# ``Home`` barrier line carries the resolved home; the rerun differs from the
# first pass only in every status word, and the dry preview is the bare parked
# barrier -- the honest face of a body whose every path is built from the read.
UBUNTU_FIRST_PASS_TREE = """(root)
  wave 0
    barrier: Home → /home/dev
  wave 1
    ubuntu: Ensure dotfiles repository is cloned locally [changed: /home/dev/Documents/dotfiles is not a repository, will clone from https://github.com/geerlingguy/dotfiles.git]
        $ git clone https://github.com/geerlingguy/dotfiles.git --branch master /home/dev/Documents/dotfiles
    ubuntu: Ensure .zshrc is linked  [changed: /home/dev/.zshrc missing, will create]
        $ ln -s /home/dev/Documents/dotfiles/.zshrc /home/dev/.zshrc
    ubuntu: Ensure .gitignore is linked [changed: /home/dev/.gitignore missing, will create]
        $ ln -s /home/dev/Documents/dotfiles/.gitignore /home/dev/.gitignore
    ubuntu: Ensure .inputrc is linked [changed: /home/dev/.inputrc missing, will create]
        $ ln -s /home/dev/Documents/dotfiles/.inputrc /home/dev/.inputrc
    ubuntu: Ensure .vimrc is linked  [changed: /home/dev/.vimrc missing, will create]
        $ ln -s /home/dev/Documents/dotfiles/.vimrc /home/dev/.vimrc"""

UBUNTU_CONVERGED_TREE = """(root)
  wave 0
    barrier: Home → /home/dev
  wave 1
    ubuntu: Ensure dotfiles repository is cloned locally [no change: git repository /home/dev/Documents/dotfiles is already up to date]
    ubuntu: Ensure .zshrc is linked  [no change: link /home/dev/.zshrc already exists]
    ubuntu: Ensure .gitignore is linked [no change: link /home/dev/.gitignore already exists]
    ubuntu: Ensure .inputrc is linked [no change: link /home/dev/.inputrc already exists]
    ubuntu: Ensure .vimrc is linked  [no change: link /home/dev/.vimrc already exists]"""

ROCKY_FIRST_PASS_TREE = """(root)
  wave 0
    barrier: Home → /home/dev
  wave 1
    rocky: Ensure dotfiles repository is cloned locally [changed: /home/dev/Documents/dotfiles is not a repository, will clone from https://github.com/geerlingguy/dotfiles.git]
        $ git clone https://github.com/geerlingguy/dotfiles.git --branch master /home/dev/Documents/dotfiles
    rocky: Ensure .zshrc is linked  [changed: /home/dev/.zshrc missing, will create]
        $ ln -s /home/dev/Documents/dotfiles/.zshrc /home/dev/.zshrc
    rocky: Ensure .gitignore is linked [changed: /home/dev/.gitignore missing, will create]
        $ ln -s /home/dev/Documents/dotfiles/.gitignore /home/dev/.gitignore
    rocky: Ensure .inputrc is linked [changed: /home/dev/.inputrc missing, will create]
        $ ln -s /home/dev/Documents/dotfiles/.inputrc /home/dev/.inputrc
    rocky: Ensure .vimrc is linked  [changed: /home/dev/.vimrc missing, will create]
        $ ln -s /home/dev/Documents/dotfiles/.vimrc /home/dev/.vimrc"""

ROCKY_CONVERGED_TREE = """(root)
  wave 0
    barrier: Home → /home/dev
  wave 1
    rocky: Ensure dotfiles repository is cloned locally [no change: git repository /home/dev/Documents/dotfiles is already up to date]
    rocky: Ensure .zshrc is linked  [no change: link /home/dev/.zshrc already exists]
    rocky: Ensure .gitignore is linked [no change: link /home/dev/.gitignore already exists]
    rocky: Ensure .inputrc is linked [no change: link /home/dev/.inputrc already exists]
    rocky: Ensure .vimrc is linked  [no change: link /home/dev/.vimrc already exists]"""

DRY_PREVIEW_TREE = """(root)
  wave 0
    barrier: Home → unknown until run"""


async def test_tree_snapshot_both_families():
    """The whole run as one tree on each family, first pass and converged.

    Both families render the same two waves -- the role has no OS dispatch --
    and the converged tree keeps the same shape with every status flipped to
    ``no change``. There is no third wave anywhere: no handler to drop back in.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert first.tree(show_commands=True) == UBUNTU_FIRST_PASS_TREE

    bridge(hosts)
    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == UBUNTU_CONVERGED_TREE

    rh_inventory = make_redhat_inventory()
    rh_hosts = make_hosts(rh_inventory)
    rh_first = await run_role(rh_inventory, rh_hosts)
    assert rh_first.tree(show_commands=True) == ROCKY_FIRST_PASS_TREE

    bridge(rh_hosts)
    rh_second = await run_role(rh_inventory, rh_hosts)
    assert rh_second.tree(show_commands=True) == ROCKY_CONVERGED_TREE


async def test_tree_snapshot_dry_preview():
    """The dry pass stops *at* the home read: the tree is the bare barrier."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts, dry=True)

    assert report.tree(show_commands=True) == DRY_PREVIEW_TREE
    # The Alpine host published nothing on any pass, dry included.
    assert "web1" not in report.tree(show_commands=True)
