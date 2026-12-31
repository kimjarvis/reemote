# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for the systemd-networkd facts, operations and descriptors.

The YAML fixture leaves under ``tests/fixtures/modules/systemd_networkd/``
cover the pure parser branches, the shell command contracts, the operation
command lists and their ``ValueError``/``OperationError`` paths. What remains
here is behaviour the fixture harness cannot model: ``SimulatedHost`` seams and
copy isolation, transport failures (exit 127 for a missing ``networkctl``),
descriptor structural contracts, unknown ``**kwargs`` absorption and the
multi-step ``run``/``run_prepare``/``run_apply`` integration.
"""

import asyncio
import shlex
import shutil
import subprocess
from collections.abc import Generator
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace

import pytest

import reemote
from reemote import (
    Host,
    OperationRequest,
    format_log,
    op,
    systemd_networkd,
)
from reemote.core import FactCache, OpContext
from reemote.drivers import (
    command_shell,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import CommandNotFoundError
from reemote.modules.systemd_networkd.systemd_networkd import (
    NetworkdConfig,
    NetworkdFileInstallCommand,
    NetworkdFileUploadCommand,
    NetworkdLinks,
    NetworkdUnitFile,
    NetworkdUnits,
    _spool_path,
)
from tests.simulated_host import SimulatedHost

# The managed unit content owns its trailing newline (the whole-file model
# compares byte for byte).
NETWORK_UNIT = "[Match]\nName=eth0\n\n[Network]\nDHCP=yes\n"
UNIT_PATH = "/etc/systemd/network/20-eth0.network"

INVENTORY = [
    {
        "host": "node",
        "family": "Ubuntu",
        "connection": {"key_path": "~/.ssh/id_ed25519"},
    }
]

ETH0_INFO = {
    "index": 2,
    "type": "ether",
    "administrative_state": "configured",
    "operational_state": "routable",
    "up": True,
    "mac": "bc:24:11:ee:3a:04",
    "addresses": ["fe80::be24:11ff:feee:3a04/64", "192.168.0.127/24"],
    "network_file": "/run/systemd/network/10-netplan-eth0.network",
}
BR0_INFO = {
    "index": 468,
    "type": "bridge",
    "administrative_state": "unmanaged",
    "operational_state": "no-carrier",
    "up": False,
    "mac": None,
    "addresses": [],
    "network_file": None,
}


class StatusHost(Host):
    """Answer the raw transport with a chosen exit status, below ``run_shell``."""

    def __init__(self, exit_status: int = 0, stdout: str = "", stderr: str = ""):
        super().__init__(name="status")
        self.result = SimpleNamespace(stdout=stdout, stderr=stderr, exit_status=exit_status)
        self.shells: list[str] = []

    async def _run_shell(self, shell: str):
        self.shells.append(shell)
        return self.result


class LocalHost(Host):
    """Execute transfer-preparation shells locally and upload to a real path."""

    def __init__(self, root: Path):
        super().__init__(name="local")
        self.root = root

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        completed = await asyncio.to_thread(
            subprocess.run,
            shell,
            shell=True,
            capture_output=True,
            text=True,
            check=False,
        )
        return completed.stdout

    async def upload_file(self, src, remote: str) -> None:
        target = self.root / remote.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(src.read())


async def materialize(host: Host, request: OperationRequest):
    ctx = OpContext(
        host=host,
        facts=FactCache(host, phase="test"),
        sudo=request.sudo.elevates(),
        su=request.su.elevates(),
        doas=request.doas.elevates(),
    )
    commands = [cmd async for cmd in request.func(ctx, **request.kwargs)]
    return ctx, commands


def seeded_host(**kwargs) -> SimulatedHost:
    """A simulated host that knows ``eth0`` (down) and ``br0`` (up)."""
    host = SimulatedHost(name="node", **kwargs)
    host.networkd_links["eth0"] = dict(ETH0_INFO, up=False)
    host.networkd_links["br0"] = dict(BR0_INFO, up=True)
    return host


# --- Facts: NetworkdUnits -----------------------------------------------------


def test_units_command_walks_the_three_groups_in_order():
    """One round-trip globs ``.network``, then ``.netdev``, then ``.link``, and
    the whole walk is ``|| true``-guarded so an empty directory (very common:
    netplan writes ``/run``) exits 0 with no rows rather than 127."""
    command = NetworkdUnits.COMMAND
    globs = [
        part.rstrip(";")
        for part in shlex.split(command)
        if part.startswith("/etc/systemd/network/*.")
    ]
    assert globs == [
        "/etc/systemd/network/*.network",
        "/etc/systemd/network/*.netdev",
        "/etc/systemd/network/*.link",
    ]
    assert command.count(NetworkdUnits.MARKER) == 1
    assert "stat -c %a" in command
    assert command.endswith("|| true")


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash for -n")
def test_unit_walks_parse_as_posix_shell():
    """The marker walks are shipped as literal shells, so a syntax error is a
    library bug: ``bash -n`` checks the grammar without executing anything."""
    for script in (
        NetworkdUnits.COMMAND,
        NetworkdConfig.COMMAND,
        NetworkdLinks.COMMAND,
        NetworkdUnitFile.command(UNIT_PATH),
    ):
        completed = subprocess.run(
            ["bash", "-n", "-c", script], capture_output=True, text=True, check=False
        )
        assert completed.returncode == 0, completed.stderr


def test_units_parse_orders_by_kind_group_then_path():
    """The result keeps the walk's kind-group then path order (which a JSON
    round-trip dict comparison cannot assert)."""
    marker = NetworkdUnits.MARKER
    rows = [
        f"{marker} /etc/systemd/network/90-lan.link 600",
        f"{marker} /etc/systemd/network/20-eth0.network 644",
        f"{marker} /etc/systemd/network/10-br 0.netdev ",
    ]
    assert list(NetworkdUnits.parse(rows)) == [
        "20-eth0.network",
        "10-br 0.netdev",
        "90-lan.link",
    ]


async def test_units_seam_projects_the_shared_file_store():
    """The simulated read projects ``remote_files`` onto the managed directory
    (mode from the ``file_stats`` row the install leaves behind, rendered the
    way ``stat -c %a`` spells it) and ignores everything else."""
    host = SimulatedHost(name="node")
    host.remote_files[UNIT_PATH] = NETWORK_UNIT.encode()
    host.remote_files["/etc/systemd/network/99-no-stats.netdev"] = b"[NetDev]\nName=t0\n"
    host.remote_files["/etc/sysctl.conf"] = b""
    host.remote_files["/etc/systemd/network/notes.md"] = b""
    host.file_stats[UNIT_PATH] = {"user": "root", "group": "root", "mode": 600}
    units = await NetworkdUnits.process(host)
    assert units == {
        "99-no-stats.netdev": {
            "kind": "netdev",
            "path": "/etc/systemd/network/99-no-stats.netdev",
            "mode": None,
        },
        "20-eth0.network": {
            "kind": "network",
            "path": UNIT_PATH,
            "mode": "600",
        },
    }


# --- Facts: NetworkdUnitFile --------------------------------------------------


def test_unit_file_command_quotes_the_path_and_marks_existence():
    """The marker precedes the ``cat`` only when ``test -e`` passes, so an
    existing-but-empty file is distinguishable from a missing one; the path is
    shell-quoted."""
    path = "/etc/systemd/network/we ird;id.network"
    command = NetworkdUnitFile.command(path)
    assert shlex.quote(path) in command
    assert command.startswith(f"test -e {shlex.quote(path)}")
    assert NetworkdUnitFile.MARKER in command
    assert command.rstrip().endswith(f"cat -- {shlex.quote(path)}; }}")


async def test_unit_file_seam_round_trips_an_install():
    """The spool install writes the shared ``remote_files`` store, which is
    exactly what the fact reads back -- the whole-file idempotence loop."""
    host = SimulatedHost(name="node")
    assert await NetworkdUnitFile.process(host, UNIT_PATH) is None
    spool = _spool_path(UNIT_PATH)
    await send_command(host, NetworkdFileUploadCommand(content=NETWORK_UNIT, dest=spool))
    await send_command(host, NetworkdFileInstallCommand(spool=spool, dest=UNIT_PATH))
    assert await NetworkdUnitFile.process(host, UNIT_PATH) == NETWORK_UNIT
    assert spool not in host.remote_files  # the install removed the spool


# --- Facts: NetworkdLinks -----------------------------------------------------


def test_links_command_appends_sysfs_flags():
    """The link read stays one round-trip: the JSON listing is followed by
    marker rows carrying each interface's sysfs flags, and the ``&&`` keeps a
    missing ``networkctl``'s exit 127 as the command's status."""
    command = NetworkdLinks.COMMAND
    assert command.startswith("networkctl list --json=short && ")
    assert "/sys/class/net/*" in command
    assert command.count(NetworkdLinks.FLAGS_MARKER) == 1


async def test_links_process_raises_on_a_missing_networkctl():
    """No ``requires_command`` gate: exit 127 is the shell's own
    command-not-found status, and ``Host.run_shell`` turns it into
    ``CommandNotFoundError`` rather than an empty fact."""
    host = StatusHost(exit_status=127, stderr="sh: 1: networkctl: not found")
    with pytest.raises(CommandNotFoundError):
        await NetworkdLinks.process(host)


async def test_links_seam_returns_a_copy():
    """Callers cannot mutate the host's link table through the fact value (the
    ``up`` flag is what ``link_state`` compares)."""
    host = seeded_host()
    links = await NetworkdLinks.process(host)
    links["eth0"]["up"] = True
    links["eth0"]["addresses"].append("10.0.0.1/8")
    assert host.networkd_links["eth0"]["up"] is False
    assert host.networkd_links["eth0"]["addresses"] == ETH0_INFO["addresses"]


# --- Facts: NetworkdConfig ----------------------------------------------------


async def test_config_seam_projects_only_manager_paths():
    """Unit files and non-``.conf`` drop-ins are not manager configuration; an
    unseeded host reads ``{}`` because a stock ``networkd.conf`` comments out
    every row."""
    host = SimulatedHost(name="node")
    host.remote_files["/etc/systemd/networkd.conf"] = (
        b"[Network]\n#WatchdogSec=2min\nWatchdogSec=10min\n"
    )
    host.remote_files["/etc/systemd/networkd.conf.d/20-later.conf"] = (
        b"[Network]\nWatchdogSec=1min\n"
    )
    host.remote_files["/etc/systemd/networkd.conf.d/notes.md"] = (
        b"[Network]\nWatchdogSec=5min\n"
    )
    host.remote_files[UNIT_PATH] = NETWORK_UNIT.encode()
    assert await NetworkdConfig.process(host) == {"Network.WatchdogSec": "1min"}
    assert await NetworkdConfig.process(SimulatedHost(name="node")) == {}


# --- Descriptors --------------------------------------------------------------


def test_upload_command_is_a_transfer_with_no_shell():
    """Transfers ride the connection's scp channel, so there is no shell text:
    the loggable form is the ``__str__`` rendering and the request's ``sudo``
    never applies to the copy."""
    cmd = NetworkdFileUploadCommand(content=NETWORK_UNIT, dest="/tmp/a network")
    assert not hasattr(cmd, "shell")
    assert str(cmd) == "scp <networkd unit> -> /tmp/a network"
    assert command_shell(cmd, sudo=True) == str(cmd)
    with pytest.raises(FrozenInstanceError):
        cmd.dest = "/tmp/b"


async def test_upload_command_transfer_creates_the_spool_parent(tmp_path):
    """``scp`` does not mkdir, so the descriptor creates the sha1-derived
    ``/tmp`` directory itself before uploading; the upload is unprivileged even
    for a ``sudo`` request."""
    host = LocalHost(tmp_path)
    spool = _spool_path(UNIT_PATH)
    await NetworkdFileUploadCommand(content=NETWORK_UNIT, dest=spool).transfer(host)
    written = tmp_path / spool.lstrip("/")
    assert written.read_text() == NETWORK_UNIT
    assert (tmp_path / Path(spool).parent).is_dir()


def test_spool_path_is_derived_from_the_managed_path():
    """Deterministic across the two deploy phases (a per-materialization name
    would diverge and trip the determinism guard), one directory per managed
    file, basename preserved."""
    first = _spool_path(UNIT_PATH)
    assert first == _spool_path(UNIT_PATH)
    assert first.startswith("/tmp/reemote-systemd-networkd-")
    assert first.endswith("/20-eth0.network")
    assert _spool_path("/etc/systemd/network/90-lan.link") != first


# --- Operation kwargs absorption ----------------------------------------------


async def test_operations_absorb_unknown_kwargs():
    host = seeded_host()
    for request in (
        op(
            systemd_networkd.network_unit,
            filename="20-eth0.network",
            content=NETWORK_UNIT,
            future_flag=True,
        ),
        op(systemd_networkd.link_state, interface="eth0", future_flag=True),
        op(
            systemd_networkd.reconfigure_links,
            interfaces=("eth0",),
            future_flag=True,
        ),
        op(systemd_networkd.reload, future_flag=True),
    ):
        _ctx, commands = await materialize(host, request)
        assert commands


# --- End to end through the driver --------------------------------------------


def deploy_all(host: Host) -> Generator[OperationRequest]:
    """One of each kind of step, all elevated, branch-free so both phases
    materialize the same requests."""
    yield op(
        systemd_networkd.network_unit,
        name="Write the WAN unit",
        filename="20-eth0.network",
        content=NETWORK_UNIT,
        sudo=True,
    )
    yield op(systemd_networkd.link_state, name="Bring eth0 up", interface="eth0", sudo=True)
    yield op(systemd_networkd.reload, name="Reload networkd", sudo=True)


async def test_deploy_plans_then_applies_then_noops():
    """The dry run plans without sending, the applied run converges the host,
    and the second pass reports the write as a no-op while the stateless
    reload step still runs."""
    host = seeded_host()

    def factory(entry: dict) -> SimulatedHost:
        return host

    plans, dry_report, _hosts = await run(
        INVENTORY, deploy_all, host_factory=factory, dry=True
    )
    assert dry_report is None
    assert [entry.changed for entry in plans["node"]] == [True, True, True]
    assert host.remote_files.get(UNIT_PATH) is None  # a dry run sends nothing

    _plans, report, _hosts = await run(INVENTORY, deploy_all, host_factory=factory)
    assert report is not None
    log = format_log(report, show_commands=True)
    spool = _spool_path(UNIT_PATH)
    assert f"$ sudo sh -c 'mkdir -p /etc/systemd/network && cp {spool} " in log
    assert "$ sudo networkctl up eth0" in log
    assert log.count("$ sudo networkctl reload") == 2  # chained + explicit step
    assert host.remote_files[UNIT_PATH] == NETWORK_UNIT.encode()
    assert host.networkd_links["eth0"]["up"] is True
    assert [p for p in host.remote_files if p.startswith("/tmp")] == []

    plans2, report2, _hosts = await run(INVENTORY, deploy_all, host_factory=factory)
    assert [entry.changed for entry in plans2["node"]] == [False, False, True]
    log2 = format_log(report2, show_commands=True)
    assert "networkctl up" not in log2
    assert log2.count("$ sudo networkctl reload") == 1


async def test_install_then_remove_cycle_sees_its_own_mutation():
    """Prepare reads pre-deployment state only (both steps planned as changes
    for a file that does not exist yet is impossible: the removal sees the
    absence), while the apply phase runs them in order and the file is gone."""

    def cycle(host: Host) -> Generator[OperationRequest]:
        yield op(
            systemd_networkd.network_unit,
            name="Install",
            filename="20-eth0.network",
            content=NETWORK_UNIT,
            sudo=True,
        )
        yield op(
            systemd_networkd.network_unit,
            name="Remove",
            filename="20-eth0.network",
            present=False,
            sudo=True,
        )

    host = SimulatedHost(name="node")
    runtimes, plans = await run_prepare([host], cycle)
    assert plans["node"][0].changed is True
    # Prepare reads pre-deployment state: there is nothing to remove yet.
    assert plans["node"][1].changed is False
    report = await run_apply(runtimes, plans=plans)
    log = format_log(report, show_commands=True)
    assert "$ sudo rm -f /etc/systemd/network/20-eth0.network" in log
    assert UNIT_PATH not in host.remote_files
    assert host.file_stats.get(UNIT_PATH) is None


async def test_gather_fact_fans_out_across_hosts():
    """The read-only facts gather over the fan-out helper, keyed by host name;
    the link read is unprivileged (``networkctl list`` is world-readable)."""
    seeded = seeded_host()
    empty = SimulatedHost(name="web2")
    links = await gather_fact([seeded, empty], NetworkdLinks)
    assert links["node"]["eth0"] == dict(ETH0_INFO, up=False)
    assert links["web2"] == {}
    units = await gather_fact([seeded, empty], NetworkdUnits)
    assert units == {"node": {}, "web2": {}}
    config = await gather_fact([seeded, empty], NetworkdConfig)
    assert config == {"node": {}, "web2": {}}


# --- Public surface -----------------------------------------------------------


def test_public_exports_match_namespace():
    for name in (
        "NetworkdUnits",
        "NetworkdUnitInfo",
        "NetworkdUnitFile",
        "NetworkdLinks",
        "NetworkdLinkInfo",
        "NetworkdConfig",
        "NetworkdFileUploadCommand",
        "NetworkdFileInstallCommand",
        "NetworkdFileRemoveCommand",
        "NetworkctlCommand",
    ):
        assert getattr(reemote, name) is getattr(systemd_networkd, name)
    for name in ("network_unit", "link_state", "reconfigure_links", "reload"):
        assert callable(getattr(systemd_networkd, name))
        assert name not in reemote.__all__
    assert "systemd_networkd" in reemote.__all__
    assert systemd_networkd.__all__ == sorted(systemd_networkd.__all__)


def test_operation_sequence_arguments_must_be_tuples():
    with pytest.raises(TypeError, match="unhashable"):
        op(systemd_networkd.reconfigure_links, interfaces=["eth0"])


def test_meta_parameters_are_not_forwarded_to_operation():
    request = op(
        systemd_networkd.network_unit,
        filename="20-eth0.network",
        content=NETWORK_UNIT,
        sudo=True,
    )
    assert request.kwargs == {"filename": "20-eth0.network", "content": NETWORK_UNIT}
