# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``github_users`` role (§17.5).

The role is library code now, so it is imported (``from reemote.roles import
...``) and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, github_users(v), host_factory=...)``. The factory is
plain (non-``async``) -- so it is called, not awaited.

The load-bearing assertion is the migration's shape claim: the three Ansible
tasks become **two request waves around one ``control`` barrier**. Wave 0 is
task 1 (the creations), the barrier is task 2's URL read -- control-side,
because reemote has no target-side fetch (deviation D3) -- and wave 1 carries
task 2's key writes *and* task 3's removals, since the driver applies each
request before pulling the next. An empty ``users`` list means nothing to
fetch, so the barrier is skipped and the removals move up into wave 0.

The ``.keys`` bodies come from the same ``files._fetch_url_bytes`` seam the
library's own download tests and ``test_repo_epel``/``test_kubectl`` patch, so
no test reaches the network. The fetch count is asserted too: idempotence is
content-only, so a converged pass re-fetches to compare (and changes nothing),
while a ``dry`` pass and an off-target host fetch nothing at all.

``SimulatedHost`` needs no bridge here beyond the usual seeds: the ``Users``/
``Groups`` rows, the ``authorized_keys`` store and the ``.ssh`` stats seams are
all maintained by the operations' own mutators across passes, so the rerun
reads back exactly what was asked for.

The role targets every family the inventory schema allows -- ``Ubuntu``,
``RedHat`` and ``Alpine`` -- because the upstream tasks carry no OS branch. The
primary inventory is the single Ubuntu host the tree snapshots pin; a RedHat
and an Alpine section each drive their own one-host inventory to prove the
widening (Alpine also carries the per-family default shell of deviation D2 and
the ``doas`` escalation of D9), and the guard is proven on a hand-built
off-schema family.
"""

from typing import Any

import pytest

from reemote import run_waves
from reemote.modules.files import files as files_module
from reemote.roles import GithubUserSpec, GithubUsersVars, github_users
from reemote.roles.github_users import (
    BECOME_METHODS,
    DEFAULT_BECOME_METHODS,
    DEFAULT_SHELLS,
    TARGET_FAMILIES,
    GithubUsersPlan,
    github_users_plan,
    parse_github_keys,
    privilege_kwargs,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from reemote.stages import ControlRequest
from tests.simulated_host import SimulatedHost

ALICE_URL = "https://github.com/alice.keys"
BOB_URL = "https://github.com/bob.keys"
ALICE_KEYS = ("ssh-ed25519 AAAAAalice alice@laptop",)
BOB_KEYS = ("ssh-rsa AAAAAbob1 bob@desktop", "ssh-ed25519 AAAAAbob2 bob@laptop")

#: The canned ``.keys`` bodies, keyed by URL (carol has none: she is deleted).
KEY_BODIES: dict[str, str] = {
    ALICE_URL: "ssh-ed25519 AAAAAalice alice@laptop\n",
    BOB_URL: "\nssh-rsa AAAAAbob1 bob@desktop\n# a stray comment\n"
    "ssh-ed25519 AAAAAbob2 bob@laptop\n\n",
}

CAROL_KEYS_FILE = "/home/carol/.ssh/authorized_keys"
ALICE_KEYS_FILE = "/home/alice/.ssh/authorized_keys"
BOB_KEYS_FILE = "/home/bob/.ssh/authorized_keys"

PRESENT_NAMES = {"GitHub user present (alice)", "GitHub user present (bob)"}
KEY_NAMES = {"GitHub authorized keys (alice)", "GitHub authorized keys (bob)"}
ABSENT_NAME = "GitHub user absent (carol)"


@pytest.fixture
def canned_keys(monkeypatch):
    """Answer every ``.keys`` fetch from :data:`KEY_BODIES`, counting the URLs.

    ``files.fetch_url`` looks ``_fetch_url_bytes`` up as a module global at call
    time, so patching it redirects the role's ``control`` barrier too. The
    returned list lets a test assert what was fetched -- and that a converged
    host re-fetches while an off-target host and a dry pass never do.
    """
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        body = KEY_BODIES.get(url)
        if body is None:
            raise AssertionError(f"unexpected fetch URL: {url}")
        return body.encode("utf-8")

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_fetch)
    return fetched


def _user_row(name: str, uid: int, **fields) -> dict:
    """A complete ``os_users`` row for seeding (every ``Users`` fact key)."""
    row = {
        "home": f"/home/{name}",
        "comment": None,
        "shell": "/bin/bash",
        "group": name,
        "groups": [],
        "uid": uid,
        "gid": uid,
        "lastlog": None,
        "login_time": None,
        "password": "",
    }
    row.update(fields)
    return row


def seed(host: SimulatedHost) -> None:
    """Pre-state: a stock target machine (any family) where the roles exist.

    ``carol`` is the deletion target -- an account, a group and an authorized
    key that the bare ``userdel`` must leave as an orphan file (upstream passes
    no ``remove``, so the home stays). ``alice`` and ``bob`` are absent, and
    ``sudo``/``dev`` are the groups a ``groups`` entry can point at.
    """
    host.os_groups = ["sudo", "dev", "carol"]
    host.os_group_details = {
        "sudo": {"gid": 27, "members": ()},
        "dev": {"gid": 1001, "members": ()},
        "carol": {"gid": 1200, "members": ()},
    }
    host.os_users = {
        "supervisor": _user_row("supervisor", 1000, groups=["sudo"]),
        "carol": _user_row("carol", 1200),
    }
    host.remote_files = {CAROL_KEYS_FILE: b"ssh-rsa AAAAAcarol carol@laptop\n"}
    host.existing_files = set(host.remote_files)
    host.file_stats = {
        CAROL_KEYS_FILE: {"user": "carol", "group": "carol", "mode": 600},
    }
    host.directory_stats = {
        "/home/carol/.ssh": {"user": "carol", "group": "carol", "mode": 700},
    }
    host.link_stats = {}
    host.links = {}
    host.authorized_keys = {CAROL_KEYS_FILE: ["ssh-rsa AAAAAcarol carol@laptop"]}
    host.ssh_key_pairs = {}


def make_inventory(
    role: str = "github_users", **overrides: Any
) -> list[dict[str, Any]]:
    """A one-host Ubuntu inventory, the target of the pinned tree snapshots.

    The role variables ride in the entry's ``roles`` mapping under
    ``"github_users"``, bound by ``resolve_vars``, written with the model's
    bare field names: the base configuration covers all three tasks with both
    item shapes the role accepts -- a bare ``"alice"`` string and a mapping
    with a comma-separated ``groups`` string -- plus one bare-string deletion.
    """
    entry: dict[str, Any] = {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {
            "address": "192.0.2.10",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "tags": ["ubuntu_host", "apt_package_manager"],
        "roles": {
            role: {
                "users": ["alice", {"name": "bob", "groups": "sudo,dev"}],
                "absent": ["carol"],
            },
        },
    }
    entry["roles"][role].update(overrides)
    return [entry]


def make_family_inventory(
    family: str, name: str, **overrides: Any
) -> list[dict[str, Any]]:
    """A one-host inventory for a non-Ubuntu target family.

    The RedHat (``web1``) and Alpine (``alpine``) sections drive the same
    stream on a host of that family; only the default login shell (deviation
    D2) and the default escalation tool (D9) differ, and both show up in the
    rendered ``useradd`` line.
    """
    entry: dict[str, Any] = {
        "host": name,
        "family": family,
        "connection": {
            "address": "192.0.2.11",
            "username": "supervisor",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"github_users": dict(overrides)},
    }
    return [entry]


def make_hosts(inventory: list[dict[str, Any]]) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts, seeded targets."""
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") in TARGET_FAMILIES:
            seed(host)
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
    preview_barriers: bool = False,
) -> Any:
    """Resolve variables, build the sync factory's deploy, and run one wave pass."""
    v = resolve_vars(GithubUsersVars, "github_users", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        # The *same* host object every pass, so state survives the barriers.
        return hosts[entry["host"]]

    # A plain (non-async) factory: called, not awaited.
    deploy = github_users(v)
    report, _hosts = await run_waves(
        inventory,
        deploy,
        host_factory=factory,
        dry=dry,
        preview_barriers=preview_barriers,
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_names(report: Any, host: str = "ubuntu") -> set[str]:
    """Every log entry name of one pass for one host."""
    return {entry.name for entry in report.merged().log if entry.host == host}


def _barrier_shape(report: Any, host: str = "ubuntu") -> list[tuple]:
    """The host's ordered ``(wave, kind)`` barrier list for one pass."""
    shape = []
    for record in report.records:
        if record.host != host or record.barrier is None:
            continue
        barrier = record.barrier
        if isinstance(barrier, ControlRequest):
            shape.append((record.wave, ("control", barrier.name)))
        else:
            shape.append((record.wave, (type(barrier).__name__, barrier.name)))
    return shape


def _request_waves(report: Any, host: str = "ubuntu") -> set[int]:
    """The set of wave numbers that carried at least one request for one host."""
    return {
        record.wave
        for record in report.records
        if record.host == host and record.log is not None
    }


# --- the stream shape (§18.11's falsifier) ------------------------------------


async def test_stream_is_two_waves_around_one_control_barrier(canned_keys):
    """Task 1, then the ``.keys`` fetch, then tasks 2 and 3 in one wave.

    The barrier is the role's only read of anything outside the inventory, and
    the removals ride the key writes' wave rather than needing a third: the
    driver applies each request before pulling the next, so the task order
    holds inside a wave.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report) == [(0, ("control", "Fetch GitHub public keys"))]
    assert _request_waves(report) == {0, 1}
    assert canned_keys == [ALICE_URL, BOB_URL]

    # The rerun keeps the shape: nothing grew a read that needs one.
    second = await run_role(inventory, hosts)
    assert _barrier_shape(second) == [(0, ("control", "Fetch GitHub public keys"))]
    assert _request_waves(second) == {0, 1}


async def test_empty_users_list_skips_the_barrier(canned_keys):
    """Nothing to fetch means no barrier, so a removal-only run is one wave."""
    inventory = make_inventory(users=[])
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report) == []
    assert _request_waves(report) == {0}
    assert canned_keys == []
    assert entry_names(report) == {ABSENT_NAME}
    assert "carol" not in hosts["ubuntu"].os_users


async def test_empty_configuration_emits_nothing(canned_keys):
    # No accounts, no deletions: the body plans no request and takes no
    # barrier, so the host contributes no records whatsoever.
    inventory = make_inventory(users=[], absent=[])
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report) == []
    assert _request_waves(report) == set()
    assert changed_entries(report) == []
    assert canned_keys == []


# --- the first pass really deploys the role -----------------------------------


async def test_first_pass_creates_users_and_authorizes_keys(canned_keys):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts)

    # alice: the bare-string item, so the family default shell and no
    # secondary groups (upstream's ``default(omit)`` leaves membership alone).
    assert host.os_users["alice"]["shell"] == "/bin/bash"
    assert host.os_users["alice"]["home"] == "/home/alice"
    assert host.os_users["alice"]["groups"] == []

    # bob: the mapping item, groups normalized from the comma-separated string.
    assert host.os_users["bob"]["groups"] == ["sudo", "dev"]
    assert host.os_users["bob"]["shell"] == "/bin/bash"

    # Each key file holds exactly the parsed body of that user's URL: the
    # blank and comment lines of bob's body are gone, both keys kept in order.
    assert host.authorized_keys[ALICE_KEYS_FILE] == list(ALICE_KEYS)
    assert host.authorized_keys[BOB_KEYS_FILE] == list(BOB_KEYS)
    assert host.remote_files[BOB_KEYS_FILE].decode() == (
        "ssh-rsa AAAAAbob1 bob@desktop\nssh-ed25519 AAAAAbob2 bob@laptop\n"
    )

    # carol: gone as an account, and the bare userdel leaves her home behind.
    assert "carol" not in host.os_users
    assert CAROL_KEYS_FILE in host.remote_files

    assert entry_names(report) == PRESENT_NAMES | KEY_NAMES | {ABSENT_NAME}
    assert changed_entries(report)


async def test_second_pass_changes_nothing(canned_keys):
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    # Deviation D3's cost, asserted: the converged pass re-fetches the bodies
    # to compare them, but the key files read back identical, so nothing moves.
    assert canned_keys == [ALICE_URL, BOB_URL, ALICE_URL, BOB_URL]


async def test_dry_preview_plans_the_creations_and_fetches_nothing(canned_keys):
    """``dry=True`` stops at the first parked barrier, so wave 1 is not planned.

    The barrier's answer feeds every key request, so the preview stops there --
    like ``ansible --check`` without the URL fetched -- and no request of wave 0
    is applied either.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    report = await run_role(inventory, hosts, dry=True)

    assert canned_keys == []
    assert changed_entries(report) == []
    assert "alice" not in host.os_users
    assert "carol" in host.os_users
    assert host.authorized_keys == {
        CAROL_KEYS_FILE: ["ssh-rsa AAAAAcarol carol@laptop"]
    }
    # Wave 0 carried the two planned creations; wave 1 was never reached.
    planned = {
        record.wave
        for record in report.records
        if record.host == "ubuntu" and record.planned is not None
    }
    assert planned == {0}
    assert _request_waves(report) == set()
    assert _barrier_shape(report) == [(0, ("control", "Fetch GitHub public keys"))]


async def test_full_preview_passes_arity_matched_key_bundles(canned_keys):
    """Audit group 4: the empty-tuple preview matches ``zip(..., strict=True)``."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]

    report = await run_role(inventory, hosts, dry=True, preview_barriers=True)

    assert canned_keys == []
    assert not any(r.truncated for r in report.records)
    assert not any(r.unknown for r in report.records)
    assert report.merged().log == []
    assert "alice" not in host.os_users
    assert "carol" in host.os_users
    assert host.authorized_keys == {
        CAROL_KEYS_FILE: ["ssh-rsa AAAAAcarol carol@laptop"]
    }

    controls = [
        r for r in report.records if isinstance(r.barrier, ControlRequest)
    ]
    assert len(controls) == 1
    assert controls[0].assumed is True
    assert controls[0].estimated is False
    assert controls[0].outcome == ((), ())
    planned = [
        (r.planned.request.name, r.estimated)
        for r in report.records
        if r.planned is not None
    ]
    assert planned == [
        ("GitHub user present (alice)", False),
        ("GitHub user present (bob)", False),
        ("GitHub authorized keys (alice)", True),
        ("GitHub authorized keys (bob)", True),
        (ABSENT_NAME, True),
    ]


# --- the two authorized_key modes ---------------------------------------------


async def test_exclusive_mode_drops_a_key_github_does_not_publish(canned_keys):
    """``github_users_authorized_keys_exclusive: true`` (the default) is D5."""
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    # An existing account with a stale local key: exclusive rewrites it away.
    host.os_users["alice"] = _user_row("alice", 1500)
    host.authorized_keys[ALICE_KEYS_FILE] = [
        "ssh-rsa AAAAAstale alice@old",
        ALICE_KEYS[0],
    ]
    host.remote_files[ALICE_KEYS_FILE] = (
        b"ssh-rsa AAAAAstale alice@old\nssh-ed25519 AAAAAalice alice@laptop\n"
    )
    host.existing_files.add(ALICE_KEYS_FILE)
    host.file_stats[ALICE_KEYS_FILE] = {
        "user": "alice",
        "group": "alice",
        "mode": 600,
    }

    await run_role(inventory, hosts)
    assert host.authorized_keys[ALICE_KEYS_FILE] == list(ALICE_KEYS)


async def test_non_exclusive_mode_appends_and_keeps_the_local_key(canned_keys):
    inventory = make_inventory(authorized_keys_exclusive=False)
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    host.os_users["alice"] = _user_row("alice", 1500)
    host.authorized_keys[ALICE_KEYS_FILE] = ["ssh-rsa AAAAAstale alice@old"]
    host.remote_files[ALICE_KEYS_FILE] = b"ssh-rsa AAAAStale alice@old\n"
    host.existing_files.add(ALICE_KEYS_FILE)
    host.file_stats[ALICE_KEYS_FILE] = {
        "user": "alice",
        "group": "alice",
        "mode": 600,
    }

    await run_role(inventory, hosts)
    assert host.authorized_keys[ALICE_KEYS_FILE] == [
        "ssh-rsa AAAAStale alice@old",
        *ALICE_KEYS,
    ]

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_a_published_empty_key_set_clears_the_file(monkeypatch):
    """D5's edge: GitHub answers 200 with no key, so exclusive clears the file."""
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        return b"\n"

    monkeypatch.setattr(files_module, "_fetch_url_bytes", fake_fetch)
    inventory = make_inventory(users=["alice"], absent=[])
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]
    # An existing account still holding a key GitHub no longer publishes.
    host.os_users["alice"] = _user_row("alice", 1500)
    host.authorized_keys[ALICE_KEYS_FILE] = ["ssh-rsa AAAAAgone alice@old"]
    host.remote_files[ALICE_KEYS_FILE] = b"ssh-rsa AAAAAgone alice@old\n"
    host.existing_files.add(ALICE_KEYS_FILE)
    host.file_stats[ALICE_KEYS_FILE] = {
        "user": "alice",
        "group": "alice",
        "mode": 600,
    }

    await run_role(inventory, hosts)
    assert fetched == [ALICE_URL]
    assert host.authorized_keys[ALICE_KEYS_FILE] == []
    # The rewrite is the whole file: no key left, only the newline that
    # separates keys in the rendered content.
    assert host.remote_files[ALICE_KEYS_FILE].strip() == b""

    # The rerun: an empty answer against an already-empty file is no delta at
    # all, so the operation plans nothing and the pass converges.
    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


# --- the family widening -------------------------------------------------------


async def test_redhat_host_runs_the_same_stream(canned_keys):
    """RedHat is a target: the same two waves, the same ``/bin/bash`` default."""
    inventory = make_family_inventory(
        "RedHat",
        "web1",
        users=["alice", {"name": "bob", "groups": "sudo,dev"}],
        absent=["carol"],
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report, "web1") == [
        (0, ("control", "Fetch GitHub public keys"))
    ]
    assert _request_waves(report, "web1") == {0, 1}
    assert hosts["web1"].os_users["alice"]["shell"] == "/bin/bash"
    assert hosts["web1"].authorized_keys[BOB_KEYS_FILE] == list(BOB_KEYS)

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


async def test_alpine_host_runs_the_same_stream(canned_keys):
    """Alpine is a target (D1), and its default shell is ``/bin/sh`` (D2).

    The simulated host answers with the shadow tooling (``useradd``), i.e. the
    BusyBox-free Alpine a stock image becomes once the ``shadow`` package is
    installed; the sibling test below covers the BusyBox default instead
    (deviation D8, resolved by issue #77).

    ``privilege_tools`` models the sudo-less image the live run used -- no
    ``sudo`` at all, only a passwordless ``doas`` -- and the rerun below is its
    second pass. What it cannot show is the tool the elevated *read* picks:
    :class:`~tests.simulated_host.SimulatedHost` answers that read from its
    seeded stats instead of running anything, so the choice itself (deviation
    D10, resolved by issue #78) is pinned by ``tests/core/test_privilege_auto.py``,
    which drives the real ``Host.privilege_method`` selection.
    """
    inventory = make_family_inventory(
        "Alpine",
        "alpine",
        users=["alice", {"name": "bob", "shell": "/bin/bash"}],
        absent=["carol"],
    )
    hosts = make_hosts(inventory)
    # A stock Alpine image: no sudo at all, only a passwordless doas (D10).
    hosts["alpine"].privilege_tools = {"doas": "usable"}
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report, "alpine") == [
        (0, ("control", "Fetch GitHub public keys"))
    ]
    assert _request_waves(report, "alpine") == {0, 1}
    # alice takes the family default; bob's explicit shell still wins.
    assert hosts["alpine"].os_users["alice"]["shell"] == DEFAULT_SHELLS["Alpine"]
    assert hosts["alpine"].os_users["bob"]["shell"] == "/bin/bash"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    # The host that just re-verified itself elevates with doas, the only tool
    # the image ships -- the choice issue #78 moved host-side.
    assert await hosts["alpine"].privilege_method() == "doas"


async def test_alpine_busybox_host_needs_no_shadow(canned_keys):
    """A stock BusyBox Alpine converges without the ``shadow`` package (D8).

    The account applets being BusyBox symlinks is the whole difference:
    :func:`~reemote.modules.server.user` probes that once -- by resolving
    ``addgroup`` to the busybox binary, not by finding the binary, which Ubuntu
    ships beside its own Perl ``adduser`` (issue #89) -- and renders the BusyBox
    applets instead (issue #77), so the same two waves of the same stream deploy
    the same end state with ``adduser``/``deluser`` and never a shadow tool.
    """
    inventory = make_family_inventory(
        "Alpine",
        "alpine",
        users=["alice", {"name": "bob", "groups": "sudo,dev"}],
        absent=["carol"],
    )
    hosts = make_hosts(inventory)
    hosts["alpine"].busybox_applets = True
    report = await run_role(inventory, hosts)

    assert _barrier_shape(report, "alpine") == [
        (0, ("control", "Fetch GitHub public keys"))
    ]
    assert _request_waves(report, "alpine") == {0, 1}

    tree = report.tree(show_commands=True)
    # Creation is one ``adduser -D`` per account; ``create_home=True`` means no
    # ``-H``, and the family default shell still lands in ``-s`` (D2).
    assert "$ doas -n adduser -D -h /home/alice -s /bin/sh alice" in tree
    assert "$ doas -n adduser -D -h /home/bob -s /bin/sh bob" in tree
    # Secondary membership is the two-argument applet form, in request order.
    assert "$ doas -n adduser bob sudo" in tree
    assert "$ doas -n adduser bob dev" in tree
    # Removal is ``deluser``, and no shadow tool is named anywhere.
    assert "$ doas -n deluser carol" in tree
    for tool in ("useradd", "usermod", "userdel", "groupadd", "groupmod"):
        assert tool not in tree

    host = hosts["alpine"]
    assert host.os_users["alice"]["shell"] == DEFAULT_SHELLS["Alpine"]
    assert host.os_users["bob"]["groups"] == ["sudo", "dev"]
    assert "carol" not in host.os_users
    assert host.authorized_keys[BOB_KEYS_FILE] == list(BOB_KEYS)

    # The rerun converges: the facts now answer for both accounts, so the
    # BusyBox backend is never even consulted for a change.
    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []


# --- the escalation tool (deviation D9) ---------------------------------------


async def test_escalation_tool_defaults_per_family(canned_keys):
    """``become: true`` asks for the family's tool, not one hard-coded sudo.

    A stock Alpine image ships no sudo at all, only a passwordless ``doas``,
    which is why the default is per family (D9). The spool upload stays
    unprefixed on every host: transfers never elevate (model rule 10).
    """
    trees = {}
    for family, name in (("Ubuntu", "u1"), ("RedHat", "r1"), ("Alpine", "a1")):
        inventory = make_family_inventory(
            family, name, users=["alice"], absent=["carol"]
        )
        hosts = make_hosts(inventory)
        report = await run_role(inventory, hosts)
        trees[family] = report.tree(show_commands=True)

    for family, tool in (
        ("Ubuntu", "sudo"),
        ("RedHat", "sudo"),
        ("Alpine", "doas -n"),
    ):
        tree = trees[family]
        shell = DEFAULT_SHELLS[family]
        assert f"$ {tool} useradd -d /home/alice -s {shell} -m alice" in tree
        assert f"$ {tool} sh -c 'mkdir -p /home/alice/.ssh" in tree
        assert f"$ {tool} userdel carol" in tree

    assert "$ sudo " not in trees["Alpine"]
    for tree in trees.values():
        assert "$ scp <authorized keys> ->" in tree


async def test_become_method_override_reaches_every_request(canned_keys):
    """An inventory ``become_method`` beats the family default, on all three tasks."""
    inventory = make_family_inventory(
        "Alpine",
        "alpine",
        users=["alice"],
        absent=["carol"],
        become_method="sudo",
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    tree = report.tree(show_commands=True)

    assert "$ sudo useradd -d /home/alice -s /bin/sh -m alice" in tree
    assert "$ sudo userdel carol" in tree
    assert "$ doas" not in tree
    # Only the tool was overridden; alice still took the family's shell.
    assert hosts["alpine"].os_users["alice"]["shell"] == "/bin/sh"


async def test_become_method_none_asks_for_no_privilege(canned_keys):
    """``none`` is Ansible's ``become: false``: every command runs bare."""
    inventory = make_family_inventory(
        "Ubuntu",
        "ubuntu",
        users=["alice"],
        absent=["carol"],
        become_method="none",
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    tree = report.tree(show_commands=True)

    assert "$ useradd -d /home/alice -s /bin/bash -m alice" in tree
    assert "$ userdel carol" in tree
    assert "$ sudo" not in tree
    assert "$ doas" not in tree


def test_off_family_host_emits_nothing():
    """The family guard is the body's opening ``if``, not a ``when`` on each op.

    The inventory schema admits only the three target families, so the guard is
    defensive: it fires for a ``Host`` built outside the schema, and the body
    returns before its first ``yield`` -- no request, no barrier.
    """
    inventory = make_inventory()
    v = resolve_vars(GithubUsersVars, "github_users", inventory)
    host = SimulatedHost(name="bsdbox", family="FreeBSD")

    with pytest.raises(StopIteration):
        next(github_users(v)(host))


async def test_a_failed_fetch_aborts_before_any_key_file(canned_keys, monkeypatch):
    """D3's failure mode: an unreachable URL raises out of the barrier.

    The creations of wave 0 have already applied -- the accounts exist -- but no
    key file is written and the removals never run, so the operator sees a
    clean abort instead of a half-authorized machine.
    """

    def failing_fetch(url: str) -> bytes:
        raise OSError(f"no egress to {url}")

    monkeypatch.setattr(files_module, "_fetch_url_bytes", failing_fetch)
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    host = hosts["ubuntu"]

    with pytest.raises(OSError, match="no egress"):
        await run_role(inventory, hosts)

    assert "alice" in host.os_users
    assert ALICE_KEYS_FILE not in host.authorized_keys
    assert "carol" in host.os_users


# --- the variables -------------------------------------------------------------


def test_bare_names_and_comma_groups_bind():
    hv = GithubUsersVars(
        users=["alice", {"name": "bob", "groups": ["sudo", "dev"]}],
        absent=["carol"],
    )
    assert hv.users[0] == GithubUserSpec(name="alice")
    assert hv.users[1].groups == ("sudo", "dev")
    assert hv.absent[0].name == "carol"
    assert hv.authorized_keys_exclusive is True
    assert hv.url == "https://github.com"


def test_vars_reject_invalid_values():
    # pydantic's ValidationError is a ValueError; every gate fails while the
    # variables resolve, before any host is contacted.
    with pytest.raises(ValueError, match="non-empty"):
        GithubUsersVars(users=[""])
    with pytest.raises(ValueError, match="non-empty"):
        GithubUsersVars(users=[{"name": "a", "shell": "  "}])
    with pytest.raises(ValueError, match="http"):
        GithubUsersVars(url="github.com")
    with pytest.raises(ValueError, match="unique"):
        GithubUsersVars(users=["alice", "alice"])
    with pytest.raises(ValueError, match="unique"):
        GithubUsersVars(absent=["carol", "carol"])
    with pytest.raises(ValueError, match="become_method"):
        GithubUsersVars(become_method="pkexec")
    # The role's own namespace is checked by resolve_vars, not the model.
    with pytest.raises(RoleVarsError, match="not a variable"):
        resolve_vars(GithubUsersVars, "github_users", make_inventory(user=["alice"]))


def test_explicit_empty_groups_is_a_state_not_an_omission():
    """``groups: ""`` means *no* secondary groups; omitting it means leave alone."""
    hv = GithubUsersVars(users=[{"name": "a", "groups": ""}])
    assert hv.users[0].groups == ()

    plan = github_users_plan(GithubUsersVars(users=["a"]), "Ubuntu")
    assert plan.accounts[0].groups is None


# --- the pure helpers ----------------------------------------------------------


def test_plan_freezes_the_role_templating():
    hv = GithubUsersVars(
        url="https://ghe.example.com/",
        users=["alice", {"name": "bob", "groups": "sudo, dev", "shell": "/bin/zsh"}],
        absent=["carol"],
    )
    plan = github_users_plan(hv, "Ubuntu")

    assert isinstance(plan, GithubUsersPlan)
    assert plan.key_urls == (
        "https://ghe.example.com/alice.keys",
        "https://ghe.example.com/bob.keys",
    )
    assert plan.absent == ("carol",)
    assert plan.exclusive is True
    assert plan.become == "sudo"
    # alice: the family default shell and no groups; bob: both from the entry,
    # with the comma-separated string split and stripped.
    assert plan.accounts[0].shell == "/bin/bash"
    assert plan.accounts[0].groups is None
    assert plan.accounts[0].home == "/home/alice"
    assert plan.accounts[1].shell == "/bin/zsh"
    assert plan.accounts[1].groups == ("sudo", "dev")


def test_parse_github_keys_keeps_key_lines_only():
    assert parse_github_keys("") == ()
    assert parse_github_keys("\n\n  \n") == ()
    assert parse_github_keys("# comment\nssh-rsa AAA a@b") == ("ssh-rsa AAA a@b",)
    # An option prefix is part of the key line for the whole-string comparison.
    assert parse_github_keys('from="10.0.0.1" ssh-rsa AAA a@b\n') == (
        'from="10.0.0.1" ssh-rsa AAA a@b',
    )


def test_every_target_family_has_a_default_shell():
    assert set(DEFAULT_SHELLS) == set(TARGET_FAMILIES)


def test_every_target_family_has_a_default_become_method():
    """D9's tables stay in step: one known tool per target family."""
    assert set(DEFAULT_BECOME_METHODS) == set(TARGET_FAMILIES)
    assert set(DEFAULT_BECOME_METHODS.values()) <= set(BECOME_METHODS)


def test_plan_become_follows_the_family_and_the_override():
    assert github_users_plan(GithubUsersVars(users=["a"]), "Ubuntu").become == "sudo"
    assert github_users_plan(GithubUsersVars(users=["a"]), "Alpine").become == "doas"
    # An explicit method wins on any family, including the bare ``none``.
    hv = GithubUsersVars(users=["a"], become_method="su")
    assert github_users_plan(hv, "Alpine").become == "su"


def test_privilege_kwargs_names_exactly_one_meta_parameter():
    """``op`` combines the flags doas-then-sudo-then-su, so only one is ever set."""
    assert privilege_kwargs("doas") == {"doas": True}
    assert privilege_kwargs("sudo") == {"sudo": True}
    assert privilege_kwargs("su") == {"su": True}
    assert privilege_kwargs("none") == {}


# --- the whole run as the driver prints it --------------------------------------

# Captured from a real ``report.tree()`` of the base inventory, not hand-written:
# two waves, the barrier between them, requests in task order. The spool
# digests are stable because both derive from fixed target paths.
FIRST_PASS_TREE = """(root)
  wave 0
    ubuntu: GitHub user present (alice) [changed: user alice absent, will create; home /home/alice missing, will create]
        $ sudo useradd -d /home/alice -s /bin/bash -m alice
        $ sudo mkdir -p /home/alice
        $ sudo chown alice:alice /home/alice
    ubuntu: GitHub user present (bob) [changed: user bob absent, will create; home /home/bob missing, will create]
        $ sudo useradd -d /home/bob -s /bin/bash -G sudo,dev -m bob
        $ sudo mkdir -p /home/bob
        $ sudo chown bob:bob /home/bob
    barrier: Fetch GitHub public keys → (('ssh-ed25519 AAAAAalice alice@laptop',), ('ssh-rsa AAAAAbob1 bob@desktop', 'ssh-ed25519 AAAAAbob2 bob@laptop'))
  wave 1
    ubuntu: GitHub authorized keys (alice) [changed: /home/alice/.ssh missing, will create; /home/alice/.ssh/authorized_keys missing, will create; keys differ, will rewrite /home/alice/.ssh/authorized_keys]
        $ sudo mkdir -p /home/alice/.ssh
        $ sudo chmod 700 /home/alice/.ssh
        $ sudo chown alice:alice /home/alice/.ssh
        $ sudo touch /home/alice/.ssh/authorized_keys
        $ sudo chmod 600 /home/alice/.ssh/authorized_keys
        $ sudo chown alice:alice /home/alice/.ssh/authorized_keys
        $ scp <authorized keys> -> /tmp/reemote-server-user-authorized-keys-878a0ffff73c2341/authorized_keys
        $ sudo sh -c 'mkdir -p /home/alice/.ssh && cp /tmp/reemote-server-user-authorized-keys-878a0ffff73c2341/authorized_keys /home/alice/.ssh/authorized_keys && chown alice:alice /home/alice/.ssh/authorized_keys && chmod 600 /home/alice/.ssh/authorized_keys && rm -rf /tmp/reemote-server-user-authorized-keys-878a0ffff73c2341'
    ubuntu: GitHub authorized keys (bob) [changed: /home/bob/.ssh missing, will create; /home/bob/.ssh/authorized_keys missing, will create; keys differ, will rewrite /home/bob/.ssh/authorized_keys]
        $ sudo mkdir -p /home/bob/.ssh
        $ sudo chmod 700 /home/bob/.ssh
        $ sudo chown bob:bob /home/bob/.ssh
        $ sudo touch /home/bob/.ssh/authorized_keys
        $ sudo chmod 600 /home/bob/.ssh/authorized_keys
        $ sudo chown bob:bob /home/bob/.ssh/authorized_keys
        $ scp <authorized keys> -> /tmp/reemote-server-user-authorized-keys-ba865432d9fd97d9/authorized_keys
        $ sudo sh -c 'mkdir -p /home/bob/.ssh && cp /tmp/reemote-server-user-authorized-keys-ba865432d9fd97d9/authorized_keys /home/bob/.ssh/authorized_keys && chown bob:bob /home/bob/.ssh/authorized_keys && chmod 600 /home/bob/.ssh/authorized_keys && rm -rf /tmp/reemote-server-user-authorized-keys-ba865432d9fd97d9'
    ubuntu: GitHub user absent (carol) [changed: user carol present, will remove]
        $ sudo userdel carol"""

CONVERGED_TREE = """(root)
  wave 0
    ubuntu: GitHub user present (alice) [no change: user alice already as requested; directory /home/alice already exists]
    ubuntu: GitHub user present (bob) [no change: user bob already as requested; directory /home/bob already exists]
    barrier: Fetch GitHub public keys → (('ssh-ed25519 AAAAAalice alice@laptop',), ('ssh-rsa AAAAAbob1 bob@desktop', 'ssh-ed25519 AAAAAbob2 bob@laptop'))
  wave 1
    ubuntu: GitHub authorized keys (alice) [no change: directory /home/alice/.ssh already exists; file /home/alice/.ssh/authorized_keys already exists]
    ubuntu: GitHub authorized keys (bob) [no change: directory /home/bob/.ssh already exists; file /home/bob/.ssh/authorized_keys already exists]
    ubuntu: GitHub user absent (carol) [no change: user carol already absent]"""

DRY_TREE = """(root)
  wave 0
    ubuntu: GitHub user present (alice) [changed: user alice absent, will create; home /home/alice missing, will create]
    ubuntu: GitHub user present (bob) [changed: user bob absent, will create; home /home/bob missing, will create]
    barrier: Fetch GitHub public keys → unknown until run"""


async def test_tree_snapshot(canned_keys):
    """The whole run as two trees: the deploy pass, then the no-change rerun.

    The barrier line sits inside the wave it closed, after that wave's request
    lines, and the fetched bodies print as the role received them.
    """
    inventory = make_inventory()
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)

    assert first.tree(show_commands=True) == FIRST_PASS_TREE

    second = await run_role(inventory, hosts)
    assert second.tree(show_commands=True) == CONVERGED_TREE

    dry = await run_role(inventory, make_hosts(inventory), dry=True)
    assert dry.tree(show_commands=True) == DRY_TREE
