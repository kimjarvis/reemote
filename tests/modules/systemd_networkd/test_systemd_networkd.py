# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Offline tests for the systemd-networkd facts, operations and descriptors.

Three transport tiers are exercised without a network: a ``CannedHost`` answers
every fact shell with fixed stdout (the real-transport parse path), a
``StatusHost`` answers at the raw-transport layer with a chosen exit status
(exit 127 for a missing ``networkctl``), and ``SimulatedHost`` carries the
in-memory seams the library facts project -- ``remote_files``/``file_stats`` for
unit and manager-config files, ``networkd_links`` for the runtime link table --
so idempotence and the apply-phase mutations are checked end to end through
``run``.
"""

import asyncio
import json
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
from reemote.core import FactCache, OpContext, OperationError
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
    NetworkctlCommand,
    NetworkdConfig,
    NetworkdFileInstallCommand,
    NetworkdFileRemoveCommand,
    NetworkdFileUploadCommand,
    NetworkdLinks,
    NetworkdUnitFile,
    NetworkdUnits,
    _spool_path,
)
from tests.simulated_host import SimulatedHost

# The three managed unit kinds, each with its trailing newline owned by the
# caller (the whole-file model compares byte for byte).
NETWORK_UNIT = "[Match]\nName=eth0\n\n[Network]\nDHCP=yes\n"
NETDEV_UNIT = "[NetDev]\nName=br0\nKind=bridge\n"
LINK_UNIT = "[Match]\nOriginalName=*\n\n[Link]\nMTUBytes=1400\n"
UNIT_PATH = "/etc/systemd/network/20-eth0.network"

INVENTORY = [
    {
        "host": "node",
        "family": "Ubuntu",
        "connection": {"key_path": "~/.ssh/id_ed25519"},
    }
]

# A trimmed real ``networkctl list --json=short`` document (systemd 255): the
# top level is an object carrying an ``Interfaces`` array (not a bare list),
# ``HardwareAddress`` and each ``Address`` are octet arrays, ``Family`` is 2 for
# IPv4 and 10 for IPv6, the matched ``NetworkFile`` is absolute (netplan writes
# ``/run/systemd/network``) and absent for an unmanaged link.
NETWORKCTL_JSON = json.dumps(
    {
        "Interfaces": [
            {
                "Index": 2,
                "Name": "eth0",
                "Type": "ether",
                "Kind": "pending",
                "Flags": 4163,
                "FlagsString": "up,broadcast,running,multicast",
                "HardwareAddress": [188, 36, 17, 238, 58, 4],
                "AdministrativeState": "configured",
                "OperationalState": "routable",
                "NetworkFile": "/run/systemd/network/10-netplan-eth0.network",
                "Addresses": [
                    {
                        "Family": 10,
                        "Address": [
                            254, 128, 0, 0, 0, 0, 0, 0,
                            190, 36, 17, 255, 254, 238, 58, 4,
                        ],
                        "PrefixLength": 64,
                        "ConfigSource": "static",
                    },
                    {
                        "Family": 2,
                        "Address": [192, 168, 0, 127],
                        "PrefixLength": 24,
                        "ConfigSource": "dhcp",
                    },
                ],
            },
            {
                "Index": 468,
                "Name": "br0",
                "Type": "bridge",
                "FlagsString": "no-carrier",
                "AdministrativeState": "unmanaged",
                "OperationalState": "no-carrier",
            },
        ],
        "RoutingPolicyRules": [],
    }
)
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


class CannedHost(Host):
    """Answer every fact shell with fixed stdout and record the shells."""

    def __init__(self, stdout: str = ""):
        super().__init__(name="canned")
        self.stdout = stdout
        self.shells: list[str] = []

    async def run_shell(self, shell: str, *, check: bool = False) -> str:
        self.shells.append(shell)
        return self.stdout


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
        NetworkdUnitFile.command("/etc/systemd/network/20-eth0.network"),
    ):
        completed = subprocess.run(
            ["bash", "-n", "-c", script], capture_output=True, text=True, check=False
        )
        assert completed.returncode == 0, completed.stderr


def test_units_parse_projects_kind_path_and_mode():
    """Each marker row carries its path then its mode (so a path with a space
    survives ``rpartition``), rows before the first marker are ignored, an
    unmanaged suffix is skipped and the result is ordered by kind group then
    path."""
    marker = NetworkdUnits.MARKER
    rows = [
        "junk before the first marker cannot forge a section",
        f"{marker} /etc/systemd/network/90-lan.link 600",
        f"{marker} /etc/systemd/network/20-eth0.network 644",
        f"{marker} /etc/systemd/network/10-br 0.netdev ",
        f"{marker} /etc/systemd/network/README.conf 644",
    ]
    assert NetworkdUnits.parse(rows) == {
        "20-eth0.network": {
            "kind": "network",
            "path": "/etc/systemd/network/20-eth0.network",
            "mode": "644",
        },
        "10-br 0.netdev": {
            "kind": "netdev",
            "path": "/etc/systemd/network/10-br 0.netdev",
            "mode": None,
        },
        "90-lan.link": {
            "kind": "link",
            "path": "/etc/systemd/network/90-lan.link",
            "mode": "600",
        },
    }
    assert list(NetworkdUnits.parse(rows)) == [
        "20-eth0.network",
        "10-br 0.netdev",
        "90-lan.link",
    ]


def test_units_parse_normalizes_a_non_numeric_mode():
    """Only ``stat``'s octal digits are a mode; shell noise reads as None --
    the mode is metadata, never a reason to lose the file entry."""
    marker = NetworkdUnits.MARKER
    units = NetworkdUnits.parse([f"{marker} /etc/systemd/network/a.network not-a-mode"])
    assert units == {"a.network": {"kind": "network", "path": "/etc/systemd/network/a.network", "mode": None}}


async def test_units_process_real_transport_sends_the_walk_once():
    host = CannedHost(
        f"{NetworkdUnits.MARKER} /etc/systemd/network/20-eth0.network 644\n"
    )
    units = await NetworkdUnits.process(host)
    assert units["20-eth0.network"]["kind"] == "network"
    assert host.shells == [NetworkdUnits.COMMAND]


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


async def test_unit_file_process_real_transport():
    """No marker means absent; a bare marker means an empty file; the content
    after the marker keeps its trailing newline (no line split here)."""
    missing = CannedHost("")
    assert await NetworkdUnitFile.process(missing, UNIT_PATH) is None

    empty = CannedHost(f"{NetworkdUnitFile.MARKER}\n")
    assert await NetworkdUnitFile.process(empty, UNIT_PATH) == ""

    written = CannedHost(f"{NetworkdUnitFile.MARKER}\n{NETWORK_UNIT}")
    assert await NetworkdUnitFile.process(written, UNIT_PATH) == NETWORK_UNIT
    assert written.shells == [NetworkdUnitFile.command(UNIT_PATH)]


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


async def test_links_parse_reads_the_interfaces_array():
    """The object/``Interfaces`` shape, the octet-array MAC and addresses, the
    ``IFF_UP`` bit and the absolute ``NetworkFile`` all project; a link without
    numeric ``Flags`` falls back to ``FlagsString``."""
    assert NetworkdLinks.parse([NETWORKCTL_JSON]) == {"eth0": ETH0_INFO, "br0": BR0_INFO}


@pytest.mark.parametrize(
    "output",
    [
        [],
        [""],
        ["not json at all"],
        [json.dumps([{"Name": "eth0"}])],  # the proposal's bare-list shape
        [json.dumps({"Interfaces": "wrong"})],
        [json.dumps({"Interfaces": [{"Type": "ether"}, {"Name": ""}]})],
    ],
)
def test_links_parse_degrades_to_empty(output):
    """Malformed, empty or entry-less documents read as ``{}`` -- "unknown to
    networkctl" -- rather than raising."""
    assert NetworkdLinks.parse(output) == {}


def test_links_parse_prefers_numeric_flags():
    """``Flags`` is authoritative: a numeric mask without ``IFF_UP`` wins over a
    ``FlagsString`` that still names ``up``."""
    links = NetworkdLinks.parse(
        [json.dumps({"Interfaces": [{"Name": "eth1", "Flags": 4162, "FlagsString": "up"}]})]
    )
    assert links["eth1"]["up"] is False


def test_links_parse_falls_back_to_sysfs_flags():
    """A release whose JSON omits both ``Flags`` and ``FlagsString`` (systemd
    249 on Ubuntu 22.04) still gets the kernel ``IFF_UP`` bit from the sysfs
    marker rows appended in the same round-trip; JSON flags still win when
    present."""
    marker = NetworkdLinks.FLAGS_MARKER
    output = [
        json.dumps(
            {
                "Interfaces": [
                    {"Name": "lo", "Type": "loopback"},
                    {"Name": "eth0", "Type": "ether"},
                    {"Name": "rndummy0", "Type": "dummy"},
                    {"Name": "eth1", "Flags": 0x82},
                ]
            }
        ),
        f"{marker} lo 0x9",
        f"{marker} eth0 0x1003",
        f"{marker} rndummy0 0x82",
        f"{marker} eth1 0x83",
    ]
    links = NetworkdLinks.parse(output)
    assert links["lo"]["up"] is True
    assert links["eth0"]["up"] is True
    assert links["rndummy0"]["up"] is False
    assert links["eth1"]["up"] is False


def test_links_command_appends_sysfs_flags():
    """The link read stays one round-trip: the JSON listing is followed by
    marker rows carrying each interface's sysfs flags, and the ``&&`` keeps a
    missing ``networkctl``'s exit 127 as the command's status."""
    command = NetworkdLinks.COMMAND
    assert command.startswith("networkctl list --json=short && ")
    assert "/sys/class/net/*" in command
    assert command.count(NetworkdLinks.FLAGS_MARKER) == 1


def test_links_parse_keeps_a_string_hardware_address():
    """An older or per-device release that spells the MAC as text is kept,
    lowercased; a bogus octet list is dropped."""
    links = NetworkdLinks.parse(
        [
            json.dumps(
                {
                    "Interfaces": [
                        {"Name": "eth2", "HardwareAddress": "AA:BB:CC:DD:EE:FF"},
                        {"Name": "eth3", "HardwareAddress": [300, "x"]},
                        {"Name": "eth4", "Addresses": ["junk", {"Address": "10.0.0.1"}]},
                    ]
                }
            )
        ]
    )
    assert links["eth2"]["mac"] == "aa:bb:cc:dd:ee:ff"
    assert links["eth3"]["mac"] is None
    assert links["eth4"]["addresses"] == ["10.0.0.1"]


async def test_links_process_real_transport_sends_one_command():
    host = CannedHost(NETWORKCTL_JSON)
    assert await NetworkdLinks.process(host) == {"eth0": ETH0_INFO, "br0": BR0_INFO}
    assert host.shells == [NetworkdLinks.COMMAND]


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


def test_config_parse_merges_files_last_one_wins():
    """The main file is read before its drop-ins, a later file overwrites an
    earlier value, comments, blank lines and rows without ``=`` are skipped, and
    keys are flattened to ``Section.Key``."""
    marker = NetworkdConfig.MARKER
    rows = [
        f"{marker} /etc/systemd/networkd.conf",
        "[Network]",
        "#WatchdogSec=2min",
        "",
        "WatchdogSec=10min",
        "SpeedingSec=20kmh",
        "bogus line",
        "[Resolve]",
        "MDNS=yes",
        f"{marker} /etc/systemd/networkd.conf.d/10-drop.conf",
        "BareKey=kept",
        "[Network]",
        "WatchdogSec=1min",
    ]
    assert NetworkdConfig.parse(rows) == {
        "Network.WatchdogSec": "1min",
        "Network.SpeedingSec": "20kmh",
        "Resolve.MDNS": "yes",
        "BareKey": "kept",
    }


async def test_config_process_real_transport_sends_the_walk():
    host = CannedHost(
        f"{NetworkdConfig.MARKER} /etc/systemd/networkd.conf\n[Network]\nSpeedingSec=30kmh\n"
    )
    assert await NetworkdConfig.process(host) == {"Network.SpeedingSec": "30kmh"}
    assert host.shells == [NetworkdConfig.COMMAND]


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


def test_networkctl_command_renders_every_action():
    """The action word leads, the interface names follow quoted, and only
    ``reload`` takes none."""
    assert NetworkctlCommand(action="reload").shell() == "networkctl reload"
    assert NetworkctlCommand(action="up", interfaces=("eth0",)).shell() == (
        "networkctl up eth0"
    )
    assert NetworkctlCommand(action="down", interfaces=("eth0", "br0")).shell() == (
        "networkctl down eth0 br0"
    )
    assert NetworkctlCommand(action="renew", interfaces=("a b",)).shell() == (
        "networkctl renew 'a b'"
    )
    assert NetworkctlCommand(action="reconfigure", interfaces=("eth0;id",)).shell() == (
        "networkctl reconfigure 'eth0;id'"
    )


def test_install_command_wraps_the_sequence_in_one_sh_c():
    """A bare ``sudo`` prefix would elevate only the first command of the
    ``&&`` chain, so the whole mkdir/cp/chmod/rm sequence is one quoted
    ``sh -c`` payload; the spool *directory* is removed, not just the file."""
    spool = "/tmp/reemote-systemd-networkd-abc123/20-eth0.network"
    cmd = NetworkdFileInstallCommand(spool=spool, dest=UNIT_PATH)
    rendered = cmd.shell()
    assert rendered.startswith("sh -c ")
    inner = shlex.split(rendered)[2]
    assert inner == (
        "mkdir -p /etc/systemd/network && "
        f"cp {spool} {UNIT_PATH} && "
        f"chmod 0644 {UNIT_PATH} && "
        "rm -rf /tmp/reemote-systemd-networkd-abc123"
    )
    assert command_shell(cmd, sudo=True).startswith("sudo sh -c ")
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(rendered)}"


def test_install_command_quotes_paths_with_spaces():
    """Every path is shell-quoted, so a name carrying a space (or a shell
    metacharacter) stays one token and the spool *directory* is what gets
    removed."""
    spool = "/tmp/spool dir/20 a.network"
    dest = "/etc/systemd/network/20 a.network"
    rendered = NetworkdFileInstallCommand(spool=spool, dest=dest).shell()
    assert shlex.quote(spool) in rendered
    inner = shlex.split(rendered)[2]
    tokens = shlex.split(inner)
    assert spool in tokens
    assert dest in tokens
    assert tokens[-3:] == ["rm", "-rf", "/tmp/spool dir"]
    assert inner.startswith("mkdir -p /etc/systemd/network &&")


def test_remove_command_is_a_tolerant_rm_f():
    cmd = NetworkdFileRemoveCommand(path="/etc/systemd/network/20 a.network")
    assert cmd.shell() == "rm -f '/etc/systemd/network/20 a.network'"
    assert command_shell(cmd, sudo=True) == "sudo rm -f '/etc/systemd/network/20 a.network'"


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


# --- Operation: network_unit --------------------------------------------------


async def test_network_unit_writes_a_missing_file_then_reloads():
    host = SimulatedHost(name="node")
    ctx, commands = await materialize(
        host, op(systemd_networkd.network_unit, filename="20-eth0.network", content=NETWORK_UNIT)
    )
    spool = _spool_path(UNIT_PATH)
    assert ctx.changed is True
    assert "missing or differs" in ctx.reason
    assert commands == [
        NetworkdFileUploadCommand(content=NETWORK_UNIT, dest=spool),
        NetworkdFileInstallCommand(spool=spool, dest=UNIT_PATH),
        NetworkctlCommand(action="reload"),
    ]


async def test_network_unit_is_idempotent_on_identical_content():
    host = SimulatedHost(name="node")
    host.remote_files[UNIT_PATH] = NETWORK_UNIT.encode()
    ctx, commands = await materialize(
        host, op(systemd_networkd.network_unit, filename="20-eth0.network", content=NETWORK_UNIT)
    )
    assert commands == []
    assert ctx.changed is False
    assert "already up to date" in ctx.reason


async def test_network_unit_treats_a_trailing_newline_as_drift():
    """The comparison is byte for byte, so the caller owns the newline: a file
    missing it is rewritten rather than reported as in state."""
    host = SimulatedHost(name="node")
    host.remote_files[UNIT_PATH] = NETWORK_UNIT.rstrip("\n").encode()
    ctx, commands = await materialize(
        host, op(systemd_networkd.network_unit, filename="20-eth0.network", content=NETWORK_UNIT)
    )
    assert ctx.changed is True
    assert len(commands) == 3


async def test_network_unit_removal_chains_a_reload_only_when_present():
    host = SimulatedHost(name="node")
    host.remote_files[UNIT_PATH] = NETWORK_UNIT.encode()
    ctx, commands = await materialize(
        host,
        op(systemd_networkd.network_unit, filename="20-eth0.network", present=False),
    )
    assert ctx.changed is True
    assert "will remove" in ctx.reason
    assert commands == [
        NetworkdFileRemoveCommand(path=UNIT_PATH),
        NetworkctlCommand(action="reload"),
    ]

    absent = SimulatedHost(name="node")
    ctx2, commands2 = await materialize(
        absent,
        op(systemd_networkd.network_unit, filename="20-eth0.network", present=False),
    )
    assert commands2 == []
    assert ctx2.changed is False
    assert "already absent" in ctx2.reason


@pytest.mark.parametrize(
    ("filename", "content", "reloads"),
    [
        ("20-eth0.network", NETWORK_UNIT, True),
        ("10-br0.netdev", NETDEV_UNIT, True),
        ("90-lan.link", LINK_UNIT, False),
    ],
)
async def test_network_unit_reload_follows_the_managed_kind(filename, content, reloads):
    """``networkctl reload`` re-reads ``.network``/``.netdev`` files; a ``.link``
    file belongs to systemd-udevd, so its write chains nothing."""
    host = SimulatedHost(name="node")
    ctx, commands = await materialize(
        host,
        op(systemd_networkd.network_unit, filename=filename, content=content),
    )
    assert ctx.changed is True
    networkctl = [c for c in commands if isinstance(c, NetworkctlCommand)]
    assert len(networkctl) == int(reloads)


async def test_network_unit_reload_false_defers_the_reload():
    host = SimulatedHost(name="node")
    _ctx, commands = await materialize(
        host,
        op(
            systemd_networkd.network_unit,
            filename="20-eth0.network",
            content=NETWORK_UNIT,
            reload=False,
        ),
    )
    assert all(not isinstance(c, NetworkctlCommand) for c in commands)
    assert len(commands) == 2


@pytest.mark.parametrize(
    "filename",
    ["", ".hidden.network", "sub/20-eth0.network", "/etc/systemd/network/x.network", "20-eth0.conf", "20-eth0"],
)
async def test_network_unit_rejects_a_name_outside_the_managed_set(filename):
    """A separator would escape ``/etc/systemd/network``, a dotfile would be
    hidden from the globs the facts walk, and any other suffix is not a
    networkd unit -- all raise before a command is built."""
    host = SimulatedHost(name="node")
    with pytest.raises(ValueError):
        await materialize(
            host, op(systemd_networkd.network_unit, filename=filename, content="x\n")
        )


async def test_network_unit_requires_content_when_present():
    host = SimulatedHost(name="node")
    with pytest.raises(ValueError, match="requires content"):
        await materialize(host, op(systemd_networkd.network_unit, filename="20-eth0.network"))


# --- Operation: link_state ----------------------------------------------------


@pytest.mark.parametrize(
    ("interface", "up", "action", "changed"),
    [
        ("eth0", True, "up", True),
        ("eth0", False, None, False),
        ("br0", False, "down", True),
        ("br0", True, None, False),
    ],
)
async def test_link_state_reconciles_the_iff_up_flag(interface, up, action, changed):
    """``networkctl up``/``down`` toggle the kernel ``IFF_UP`` bit, so that flag
    -- not ``AdministrativeState``, which reads ``unmanaged`` for a link that is
    perfectly well up -- decides whether anything is yielded."""
    host = seeded_host()
    ctx, commands = await materialize(
        host, op(systemd_networkd.link_state, interface=interface, up=up)
    )
    assert ctx.changed is changed
    assert commands == ([] if action is None else [NetworkctlCommand(action=action, interfaces=(interface,))])
    if action:
        await send_command(host, commands[0])
        assert host.networkd_links[interface]["up"] is up


async def test_link_state_unknown_interface_raises():
    """Guessing that a typo'd name is "already down" would leave a NIC enabled,
    so an interface missing from ``networkctl list`` is a hard error."""
    host = seeded_host()
    ctx = OpContext(host=host, facts=FactCache(host, phase="test"))
    with pytest.raises(OperationError, match="not known to networkctl"):
        async for _ in systemd_networkd.link_state(ctx, interface="eth9"):
            pass


# --- Operation: reconfigure_links / reload ------------------------------------


@pytest.mark.parametrize(
    ("renew", "action"),
    [(False, "reconfigure"), (True, "renew")],
)
async def test_reconfigure_links_is_stateless(renew, action):
    """No fact records "these links already have the unit applied", so every
    request yields and reports a change (the ``firewalld.reload`` precedent).
    ``reconfigure`` does *not* re-read the unit files -- ``reload`` does."""
    host = seeded_host()
    ctx, commands = await materialize(
        host,
        op(systemd_networkd.reconfigure_links, interfaces=("eth0", "br0"), renew=renew),
    )
    assert commands == [NetworkctlCommand(action=action, interfaces=("eth0", "br0"))]
    assert ctx.changed is True
    assert f"networkctl {action} eth0, br0 will run" == ctx.reason


async def test_reconfigure_links_requires_at_least_one_interface():
    host = SimulatedHost(name="node")
    with pytest.raises(ValueError, match="at least one interface"):
        await materialize(host, op(systemd_networkd.reconfigure_links, interfaces=()))


async def test_reload_always_runs():
    """Forcing is the only mode, so the proposal's ``force`` parameter is
    unnecessary -- and ``systemd.daemon_reload`` is not chained, because it
    refreshes systemd's *service* units, not networkd's ``.network`` files."""
    host = seeded_host()
    ctx, commands = await materialize(host, op(systemd_networkd.reload))
    assert commands == [NetworkctlCommand(action="reload")]
    assert ctx.changed is True
    assert "networkctl reload will run" == ctx.reason
    assert not any("systemctl" in command_shell(c) for c in commands)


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
