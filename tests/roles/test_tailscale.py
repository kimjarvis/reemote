# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline end-to-end tests for the ``tailscale`` role (§17.5).

The role is library code, so it is imported (``from reemote.roles import ...``)
and replayed against ``SimulatedHost`` through the real wave driver:
``run_waves(inventory, tailscale(v), host_factory=...)``. No gather -> snapshot
-> factory harness, no ``importlib`` loader: the two barriers inside the role --
the ``LinuxDistribution`` read that keys the vendor repository, and the
``TailscaleStatus`` read that carries both the outputs and the "is connected"
assertion -- are run by the driver.

The load-bearing assertion is the migration's idempotence claim: run the role,
then run it *again* against the same persistent hosts, and the second pass must
report no change anywhere. It is a real convergence proof, because the rerun
re-derives every barrier outcome -- ``ensure_authenticated`` re-reads the node
status, and only a host the first pass left ``Running`` makes it a no-op.

The simulation seams it relies on (``tests/simulated_host.py``): an elevated
(``sudo=True``) ``TailscaleAuthenticateCommand`` flips ``elevated_tailscale_status``
to ``Running``/online and fills the node IPs (``authenticate_tailscale``), a
``TailscaleConnectionCommand`` maps ``up``/``down`` onto backend state
(``set_tailscale_connection``), and a fact read of ``TailscaleStatus`` under sudo
answers from that same elevated store -- which is why the closing assertion sees
exactly what ``up`` did. apt/dnf/systemd/files.directory carry their usual seams.
"""

from dataclasses import FrozenInstanceError
from typing import Any

import pytest
from pydantic import ValidationError

from reemote import run_waves
from reemote.roles import TailscaleOutputs, TailscaleVars, tailscale
from reemote.roles.tailscale import (
    redhat_major,
    repository_segment,
    ubuntu_codename,
)
from reemote.rolevars import RoleVarsError, resolve_vars
from tests.simulated_host import SimulatedHost

# The role's stable request names -- the notification channel, and the labels a
# log line carries. Kept here so a rename in the role shows up as a test failure
# rather than a silently-empty assertion.
ADD_REPO = "Add the Tailscale repository"
INSTALL = "Install tailscale"
START = "Start the Tailscale daemon"
AUTHENTICATE = "Authenticate the Tailscale node"
CONNECT = "Connect the Tailscale node"

STOP = "Stop the Tailscale daemon"
REMOVE_PKG = "Remove tailscale"
REMOVE_REPO = "Remove the Tailscale repository"
REMOVE_STATE = "Remove the Tailscale state directory"
REMOVE_SOCKET = "Remove the Tailscale socket directory"

# The two families' live distribution facts (the LinuxDistribution seam's
# shape). Ubuntu keys its apt tree on VERSION_CODENAME; RedHat keys the RPM tree
# on the bare major.
UBUNTU_DISTRO = {
    "name": "Ubuntu",
    "family": "Ubuntu",
    "major": 24,
    "minor": 4,
    "release_meta": {"VERSION_CODENAME": "noble"},
}
REDHAT_DISTRO = {
    "name": "Rocky",
    "family": "RedHat",
    "major": 9,
    "minor": None,
    "release_meta": {},
}
AUTH_KEY = "tskey-auth-test-0123456789"


def make_inventory(family: str = "Ubuntu", **overrides: Any) -> list[dict[str, Any]]:
    """A two-host inventory: one target of *family*, one Alpine host to be skipped.

    The role variables ride on the entry's ``roles`` mapping under ``"tailscale"``,
    written with the model's bare field names, which is what
    ``resolve_vars(TailscaleVars, "tailscale", inventory)`` binds -- so a test
    changes a variable exactly the way an operator does. The ``node1`` target
    carries *overrides*; the ``edge`` host keeps the defaults but is outside the
    two target families, so the role must never touch it.
    """
    entry: dict[str, Any] = {
        "host": "node1",
        "family": family,
        "connection": {
            "address": "192.0.2.20",
            "username": "admin",
            "key_path": "~/.ssh/id_ed25519",
        },
        "roles": {"tailscale": {}},
    }
    entry["roles"]["tailscale"].update(overrides)
    return [
        entry,
        {
            "host": "edge",
            "family": "Alpine",
            "connection": {"address": "192.0.2.21", "username": "admin"},
        },
    ]


def make_hosts(
    inventory: list[dict[str, Any]], *, connected: bool = False
) -> dict[str, SimulatedHost]:
    """Materialize the inventory into persistent simulated hosts.

    Each target gets its family's distribution facts (the barrier the repository
    URL interpolates). ``connected=True`` pre-runs the node to ``Running`` so the
    authentication operations no-op -- the shape of a host the role already
    converged on.
    """
    hosts: dict[str, SimulatedHost] = {}
    for entry in inventory:
        host = SimulatedHost.from_inventory(entry)
        if entry.get("family") == "Ubuntu":
            host.linux_distribution = dict(UBUNTU_DISTRO)
        elif entry.get("family") == "RedHat":
            host.linux_distribution = dict(REDHAT_DISTRO)
        if connected and entry.get("host") == "node1":
            host.elevated_tailscale_status.update(
                backend_state="Running",
                online=True,
                self_dns_name="node1.example.ts.net",
                tailscale_ips=["100.64.0.1", "fd7a:115c:a1e0::1"],
                current_tailnet="example.ts.net",
            )
        hosts[host.name] = host
    return hosts


async def run_role(
    inventory: list[dict[str, Any]],
    hosts: dict[str, SimulatedHost],
    *,
    dry: bool = False,
) -> Any:
    """Resolve the role's variables and run one wave pass against persistent hosts.

    The same ``SimulatedHost`` objects come back for every entry, so node state
    survives from one pass to the next -- which is the whole point of the rerun.
    """
    v = resolve_vars(TailscaleVars, "tailscale", inventory)

    def factory(entry: dict[str, Any]) -> SimulatedHost:
        return hosts[entry["host"]]

    report, _hosts = await run_waves(
        inventory, tailscale(v), host_factory=factory, dry=dry
    )
    return report


def changed_entries(report: Any) -> list[Any]:
    """Every changed log entry of one pass."""
    return [entry for entry in report.merged().log if entry.changed]


def entry_named(report: Any, name: str, host: str = "node1") -> Any:
    """The one log entry with *name* on *host*."""
    return next(
        e for e in report.merged().log if e.name == name and e.host == host
    )


def log_names(report: Any, host: str = "node1") -> list[str]:
    """Every request name on *host*, in the order the body emitted them."""
    return [e.name for e in report.merged().log if e.host == host]


def host_records(report: Any, host: str) -> list[Any]:
    """Every record (request step or barrier) attributed to *host*."""
    return [record for record in report.records if record.host == host]


def barrier_types(report: Any, host: str = "node1") -> list[str]:
    """The class names of *host*'s explicit barriers, in order."""
    return [
        type(record.barrier).__name__
        for record in host_records(report, host)
        if record.barrier
    ]


# --- Ubuntu: the first pass installs, starts and connects ---------------------


async def test_ubuntu_first_pass_provisions():
    inventory = make_inventory(family="Ubuntu", auth_key=AUTH_KEY)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["node1"]

    # Repository, package, daemon and authentication all ran and reported a
    # change; the follow-up connect is already satisfied by ``up`` and no-ops.
    for name in (ADD_REPO, INSTALL, START, AUTHENTICATE):
        assert entry_named(report, name).changed, name
    assert not entry_named(report, CONNECT).changed
    assert log_names(report) == [ADD_REPO, INSTALL, START, AUTHENTICATE, CONNECT]

    # The node ended Running, and that is exactly what the closing status read
    # (and therefore the connected assertion) saw.
    assert host.elevated_tailscale_status["backend_state"] == "Running"
    assert host.elevated_tailscale_status["online"] is True
    assert host.apt_packages.get("tailscale")
    assert host.services.get("tailscaled.service") == "active"
    assert "tailscaled.service" in host.enabled_services


async def test_two_barriers_one_request_wave():
    """present + binaries managed: the distribution read, then the status read.

    Repo, package, service, authentication and connection are all in one wave
    (the driver applies each before pulling the next, the ``repo_epel``
    precedent); only the two explicit ``fact`` barriers close waves.
    """
    inventory = make_inventory(family="Ubuntu", auth_key=AUTH_KEY)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert barrier_types(report) == ["FactRequest", "FactRequest"]


# --- RedHat: the same shape on the dnf tree -----------------------------------


async def test_redhat_first_pass_provisions():
    inventory = make_inventory(family="RedHat", auth_key=AUTH_KEY)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)
    host = hosts["node1"]

    for name in (ADD_REPO, INSTALL, START, AUTHENTICATE):
        assert entry_named(report, name).changed, name
    assert log_names(report) == [ADD_REPO, INSTALL, START, AUTHENTICATE, CONNECT]

    assert host.packages.get("tailscale")
    assert host.elevated_tailscale_status["backend_state"] == "Running"


# --- convergence --------------------------------------------------------------


async def test_second_pass_changes_nothing():
    inventory = make_inventory(family="Ubuntu", auth_key=AUTH_KEY)
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    assert changed_entries(first), "the first pass must actually deploy something"

    second = await run_role(inventory, hosts)
    assert changed_entries(second) == []
    # Every request is still planned and re-read -- the two barriers run again --
    # but nothing reports a change: the package is present, the unit is running,
    # and ``ensure_authenticated`` sees a Running node and yields no command.
    assert log_names(second) == [ADD_REPO, INSTALL, START, AUTHENTICATE, CONNECT]
    assert barrier_types(second) == ["FactRequest", "FactRequest"]


async def test_already_connected_node_authenticates_as_noop():
    """A host whose node is already ``Running``: the connect half no-ops.

    The repository and package still install (the host is otherwise fresh), so the
    run is not entirely a no-op -- but ``ensure_authenticated``/``ensure_connection_state``
    read a Running node and yield no command, which is the whole convergence claim
    for the authentication leg.
    """
    inventory = make_inventory(family="Ubuntu", auth_key=AUTH_KEY)
    hosts = make_hosts(inventory, connected=True)
    report = await run_role(inventory, hosts)

    assert not entry_named(report, AUTHENTICATE).changed
    assert not entry_named(report, CONNECT).changed
    assert entry_named(report, INSTALL).changed


# --- the up_skip branch: install and start, but never authenticate ------------


async def test_up_skip_installs_but_does_not_connect():
    inventory = make_inventory(family="Ubuntu", up_skip=True)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert log_names(report) == [ADD_REPO, INSTALL, START]
    assert entry_named(report, INSTALL).changed
    # No key is needed on this path, and the node stays logged out.
    assert hosts["node1"].elevated_tailscale_status["backend_state"] == "Stopped"


async def test_manage_binaries_skip_emits_only_the_daemon_and_up():
    """``manage_binaries_skip`` drops the distribution barrier and the repo/package.

    With nothing to install there is no URL to interpolate, so the
    ``LinuxDistribution`` barrier disappears: one barrier (the status read),
    not two.
    """
    inventory = make_inventory(
        family="Ubuntu", auth_key=AUTH_KEY, manage_binaries_skip=True
    )
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert log_names(report) == [START, AUTHENTICATE, CONNECT]
    assert barrier_types(report) == ["FactRequest"]


# --- the absent stream: a single teardown wave, reads nothing -----------------


async def test_absent_uninstalls_and_converges():
    inventory = make_inventory(family="Ubuntu", auth_key=AUTH_KEY)
    hosts = make_hosts(inventory)
    # Provision first, then tear the same host down.
    await run_role(inventory, hosts)
    host = hosts["node1"]
    assert host.apt_packages.get("tailscale")

    absent = make_inventory(family="Ubuntu", state="absent")
    report = await run_role(absent, hosts)
    for name in (STOP, REMOVE_PKG, REMOVE_REPO):
        assert entry_named(report, name).changed, name
    assert not host.apt_packages.get("tailscale")
    assert host.services.get("tailscaled.service") == "inactive"
    # The absent stream reads nothing: no distribution barrier, no status read.
    assert barrier_types(report) == []

    # A rerun of the teardown is a full no-op -- the state trees were never
    # created, and everything else is already gone.
    second = await run_role(absent, hosts)
    assert changed_entries(second) == []


# --- the family guard is the body's opening ``if`` ----------------------------


async def test_off_family_host_emits_nothing():
    inventory = make_inventory(family="Ubuntu", auth_key=AUTH_KEY)
    hosts = make_hosts(inventory)
    report = await run_role(inventory, hosts)

    assert host_records(report, "edge") == []
    assert [e for e in report.merged().log if e.host == "edge"] == []
    edge = hosts["edge"]
    assert edge.apt_packages == {}
    assert edge.elevated_tailscale_status["backend_state"] == "Stopped"


# --- dry is a one-wave preview that stops at the first barrier ----------------


async def test_dry_preview_applies_nothing():
    inventory = make_inventory(family="Ubuntu", auth_key=AUTH_KEY)
    hosts = make_hosts(inventory)
    host = hosts["node1"]

    report = await run_role(inventory, hosts, dry=True)

    assert report.merged().log == []
    assert host.apt_packages == {}
    assert host.services == {}
    assert host.elevated_tailscale_status["backend_state"] == "Stopped"
    assert "barrier: LinuxDistribution → unknown until run" in report.tree(show_commands=True)


# --- fail-fast: a connect with no auth key raises before any request ----------


async def test_present_without_auth_key_fails_fast():
    inventory = make_inventory(family="Ubuntu")  # no auth_key, up_skip defaults False
    hosts = make_hosts(inventory)

    with pytest.raises(ValueError, match="no auth_key"):
        await run_role(inventory, hosts)

    host = hosts["node1"]
    assert host.apt_packages == {}
    assert host.services == {}


# --- the wave tree, and that the auth key never reaches the log ---------------


async def test_wave_tree_and_secret_never_logged():
    """Two waves on the first pass, none changing on the rerun, key redacted.

    The tree is the role's whole story: the ``LinuxDistribution`` barrier, then
    one request wave (repo, package, daemon, authentication, connection) closed by
    the ``TailscaleStatus`` read. A rerun converges -- no ``[changed:`` line -- and
    the sensitive auth key never appears, because ``ensure_authenticated`` spools
    it to a private file and passes ``--authkey=file:...``, never argv.
    """
    inventory = make_inventory(family="Ubuntu", auth_key=AUTH_KEY)
    hosts = make_hosts(inventory)
    first = await run_role(inventory, hosts)
    tree = first.tree(show_commands=True)

    assert "  wave 0\n" in tree and "  wave 1\n" in tree
    assert "  wave 2\n" not in tree  # no third wave: one barrier, one request wave
    assert "barrier: LinuxDistribution →" in tree
    assert "barrier: TailscaleStatus →" in tree
    assert "--authkey=file:/tmp/reemote-tailscale-auth-" in tree
    assert AUTH_KEY not in tree
    assert "[changed:" in tree

    second = await run_role(inventory, hosts)
    assert "[changed:" not in second.tree(show_commands=True)


# --- the pure half, unit-tested directly --------------------------------------


def test_ubuntu_codename_reads_release_meta():
    assert ubuntu_codename("node1", UBUNTU_DISTRO) == "noble"


def test_ubuntu_codename_requires_a_codename():
    with pytest.raises(ValueError, match="VERSION_CODENAME"):
        ubuntu_codename("node1", {"release_meta": {}})


def test_redhat_major_takes_the_leading_segment():
    assert redhat_major("node1", REDHAT_DISTRO) == "9"
    assert redhat_major("node1", {"major": "9.4"}) == "9"


def test_redhat_major_requires_a_digit():
    with pytest.raises(ValueError, match="numeric major"):
        redhat_major("node1", {"major": None})


def test_repository_segment_dispatches_by_family():
    assert repository_segment("n", "Ubuntu", UBUNTU_DISTRO) == "noble"
    assert repository_segment("n", "RedHat", REDHAT_DISTRO) == "9"


# --- typed variables ----------------------------------------------------------


def test_inventory_binds_the_prefixed_variables():
    inventory = make_inventory(
        family="Ubuntu",
        auth_key=AUTH_KEY,
        advertise_tags=["tag:web", "tag:ssh"],
        up_skip=False,
    )
    v = resolve_vars(TailscaleVars, "tailscale", inventory)

    assert v["node1"].auth_key == AUTH_KEY
    assert v["node1"].advertise_tags == ("tag:web", "tag:ssh")
    # The off-family host carries no tailscale mapping: role defaults apply.
    assert v["edge"] == TailscaleVars()


def test_vars_default_to_present():
    assert TailscaleVars().state == "present"


def test_vars_reject_bad_values():
    with pytest.raises(ValidationError, match="state"):
        TailscaleVars(state="removed")
    with pytest.raises(ValidationError, match="release_stability"):
        TailscaleVars(release_stability="unstable")


def test_vars_are_frozen_and_reject_unknown_fields():
    v = TailscaleVars()
    with pytest.raises(ValidationError):
        v.state = "absent"  # type: ignore[misc]
    # The Ansible variable names, not the bare fields, are forbidden extras.
    with pytest.raises(ValidationError):
        TailscaleVars(tailscale_authkey=AUTH_KEY)
    # tailscale_args has no field at all: it is a forbidden extra (D3), not a
    # silently-ignored knob.
    with pytest.raises(ValidationError):
        TailscaleVars(tailscale_args="--ssh")


def test_typoed_role_variable_is_reported_not_ignored():
    inventory = make_inventory(family="Ubuntu", auth_ky=AUTH_KEY)
    with pytest.raises(RoleVarsError, match="auth_ky"):
        resolve_vars(TailscaleVars, "tailscale", inventory)


# --- outputs ------------------------------------------------------------------


def test_outputs_default_empty_and_are_frozen():
    out = TailscaleOutputs()
    assert (out.backend_state, out.online, out.current_tailnet) == ("", False, "")
    assert out.tailscale_ips == ()
    with pytest.raises(FrozenInstanceError):
        out.backend_state = "Running"  # type: ignore[misc]
