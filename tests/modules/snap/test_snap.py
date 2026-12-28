# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Pytest coverage for the snap module's transport integration and seams.

The YAML fixtures cover SnapPackage/SnapPackages parsing, the snap.package
operation's rendering, quoting, idempotence and sudo/su/doas elevation. These
tests retain what the fixture harness cannot model: CannedShellHost transport
integration, SimulatedHost seam projections and copy semantics, the
gather_fact fan-out, unknown ``**kwargs`` absorption, seam command mutators,
end-to-end convergence through ``run`` / ``run_prepare`` + ``run_apply`` and
dry-run planning.

``asyncio_mode = "auto"`` lets the async tests run without decorators.
"""

from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    format_log,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import Host
from reemote.modules import snap
from reemote.modules.snap.snap import (
    SnapInstallCommand,
    SnapPackage,
    SnapPackageInfo,
    SnapPackages,
    SnapRefreshCommand,
    SnapRemoveCommand,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell``, recording the shell it was
    given so the transport tests can assert on it."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.last_shell: str | None = None

    async def run_shell(self, shell: str) -> str:
        self.last_shell = shell
        return self._stdout


def _installed(name: str, channel: str = "latest/stable") -> SnapPackageInfo:
    """One installed snap's ``SnapPackageInfo`` seeded into the
    ``snap_package_info`` seam store, spelled once per ``snap.package``
    operation test. Only the tracked ``channel`` the operation compares is
    given meaning; the store detail carries the empty-string placeholders an
    offline simulation has no store metadata to fill."""
    return {
        "name": name,
        "publisher": "",
        "snap_id": "",
        "channel": channel,
        "version": "",
    }


# --- Real-transport parse inputs and store-only planning ---------------------

# The ``output`` field of the baseline's ``snap.SnapPackage/lxd.json`` fixture,
# verbatim. The indented ``channels:`` table, the multi-line ``description``
# body and the ``commands:``/``services:`` lists must never be mistaken for a
# tracked top-level field row.
LXD_OUTPUT = """\
name:      lxd
summary:   LXD - container and VM manager
publisher: Canonical✓
store-url: https://snapcraft.io/lxd
contact:   lxc-devel@lists.linuxcontainers.org
license:   unset
description: |
  LXD is a system container and virtual machine manager.

  It offers a simple CLI and REST API to manage local or remote instances,
  uses an image based workflow and support for a variety of advanced features.
commands:
  - lxd.benchmark
  - lxd.buginfo
  - lxd.check-kernel
  - lxd.lxc
  - lxd.lxc-to-lxd
  - lxd
  - lxd.migrate
services:
  lxd.activate: oneshot, enabled, inactive
  lxd.daemon:   simple, enabled, active
snap-id:      J60k4JY0HppjwOjW8dZdYc8obXKxujRu
tracking:     4.0/stable/ubuntu-20.04
refresh-date: 17 days ago, at 23:00 UTC
channels:
  latest/stable:    5.6-794016a   2022-09-27 (23680) 142MB -
  latest/edge:      git-a0ed441   2022-10-01 (23729) 142MB -
  4.0/stable:       4.0.9-8e2046b 2022-03-26 (22753)  71MB -
installed:          4.0.9-8e2046b            (22753)  71MB -"""

# The baseline's documented ``fact`` for the lxd fixture, in reemote's entry shape:
# the hyphenated ``snap-id`` key becomes the ``snap_id`` field, the ``tracking``
# row is narrowed to ``<track>/<risk>`` and the ``installed`` row to the version
# token.
LXD_FACT: SnapPackageInfo = {
    "name": "lxd",
    "publisher": "Canonical✓",
    "snap_id": "J60k4JY0HppjwOjW8dZdYc8obXKxujRu",
    "channel": "4.0/stable",
    "version": "4.0.9-8e2046b",
}

# The matching fact subset of the baseline's ``snap.SnapPackage/snapd.json``
# fixture (a ``latest/stable`` tracking with no branch).
SNAPD_FACT: SnapPackageInfo = {
    "name": "snapd",
    "publisher": "Canonical**",
    "snap_id": "PMrrV4ml8uWuEUDBT8dSGnKUYbevVhc4",
    "channel": "latest/stable",
    "version": "2.57.2",
}


# --- Absent package reads as None --------------------------------------------


# A store snap that is NOT installed: ``snap info vlc`` still prints the store
# metadata -- name/publisher/snap-id and the indented channels table -- and
# exits zero, but carries no ``tracking:`` or ``installed:`` row. Captured from
# the demo Ubuntu host (vlc absent). The fact must read this as None so
# snap.package installs it rather than refreshing a snap that is not there.
VLC_STORE_ONLY_OUTPUT = """\
name:      vlc
summary:   The ultimate media player
publisher: VideoLAN**
store-url: https://snapcraft.io/vlc
contact:   https://www.videolan.org/support/
license:   GPL-2.0+
description: |
  VLC is a free and open source cross-platform multimedia player and
  framework that plays most multimedia files as well as DVDs, Audio CDs,
  VCDs, and various streaming protocols.
snap-id: RT9mcUhVsRYrDLG8qnvGiy26NKvv6Qkd
channels:
  latest/stable:    3.0.24-rc1                  2026-09-22 (4472) 278MB -
  latest/candidate: 3.0.24-rc1                  2026-09-17 (4472) 278MB -
  latest/beta:      3.0.24-65-g467f4cf351       2026-11-15 (4586) 275MB -
  latest/edge:      4.0.0-dev-39758-g5ff4fb8562 2026-11-15 (4587) 351MB -"""


async def test_snap_package_installs_a_store_only_snap():
    """Regression: over the real-transport parse path a store-only snap is
    planned as an install, not a refresh of a snap that is not installed (the
    bug that made examples/modules/snap/snap_package.py fail on vlc)."""
    host = CannedShellHost(VLC_STORE_ONLY_OUTPUT)
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in snap.package(ctx, packages=("vlc",))]
    assert ctx.changed
    assert ctx.reason == "1 package(s) to install"
    assert commands == [SnapInstallCommand(packages=("vlc",))]


# --- SimulatedHost seam -------------------------------------------------------


async def test_snap_package_reads_the_simulated_seam():
    """A SimulatedHost answers from its package-keyed ``snap_package_info``
    store, bypassing the shell; a name absent from it reads as ``None`` -- an
    absent package -- and so does the default empty store."""
    host = SimulatedHost(name="h", snap_package_info={"lxd": LXD_FACT})
    assert await SnapPackage.process(host, "lxd") == LXD_FACT
    assert await SnapPackage.process(host, "snapd") is None
    assert await SnapPackage.process(SimulatedHost(name="h"), "lxd") is None


async def test_snap_package_seam_returns_copies():
    """The seam hands back a fresh dict, so mutating the result never touches
    the simulated state."""
    host = SimulatedHost(name="h", snap_package_info={"lxd": LXD_FACT})
    info = await SnapPackage.process(host, "lxd")
    info["version"] = "mutated"
    assert await SnapPackage.process(host, "lxd") == LXD_FACT


# --- gather_fact fan-out ------------------------------------------------------


async def test_gather_fact_snap_package_reads_simulated_seams():
    """Across a simulated fleet the package argument reaches every host's seam;
    each answers from its own store, keyed by host name."""
    host1 = SimulatedHost(name="web1", snap_package_info={"lxd": LXD_FACT})
    host2 = SimulatedHost(name="web2")
    infos = await gather_fact([host1, host2], SnapPackage, "lxd")
    assert infos == {"web1": LXD_FACT, "web2": None}


async def test_gather_fact_snap_package_over_canned_shells():
    """The fan-out drives every host's real-transport path with the quoted
    per-package command and keys the parsed results by host name."""
    host1 = CannedShellHost(LXD_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    infos = await gather_fact([host1, host2], SnapPackage, "lxd")
    assert infos == {"web1": LXD_FACT, "web2": None}
    assert host1.last_shell == SnapPackage.command("lxd")
    assert host2.last_shell == SnapPackage.command("lxd")


# =============================================================================
# SnapPackages -- the bare ``snap list`` names of every installed snap
# =============================================================================

# The ``output`` field of the baseline's ``snap.SnapPackages/packages.json``
# fixture verbatim: the ``Name Version Rev Tracking Publisher Notes`` header
# followed by five installed snaps (the ``lxd`` row's Tracking column carries
# a trailing ``…`` and several Publisher cells a ``✓`` -- neither touches the
# leading ``Name`` token this fact keeps).
PACKAGES_OUTPUT = """\
Name              Version        Rev    Tracking         Publisher     Notes
core              16-2.57.2      13886  latest/stable    canonical✓    core
core18            20220831       2566   latest/stable    canonical✓    base
core20            20220826       1623   latest/stable    canonical✓    base
lxd               4.0.9-8e2046b  22753  4.0/stable/…     canonical✓    -
snapd             2.57.2         17029  latest/stable    canonical✓    snapd"""

# The fixture's ``fact`` field: the header discarded, each row's first token,
# in listing order.
PACKAGES_NAMES = ["core", "core18", "core20", "lxd", "snapd"]


# --- SimulatedHost seam (projected from the shared snap_package_info store) ---


async def test_snap_packages_projects_the_simulated_seam():
    """A SimulatedHost answers from the *same* ``snap_package_info`` store
    ``SnapPackage`` reads: the fact projects its keys -- the installed names --
    so the two snap facts never disagree; an empty store reads as ``[]``."""
    host = SimulatedHost(
        name="h", snap_package_info={"lxd": LXD_FACT, "snapd": SNAPD_FACT}
    )
    assert await SnapPackages.process(host) == ["lxd", "snapd"]
    assert await SnapPackages.process(SimulatedHost(name="h")) == []


async def test_snap_packages_seam_returns_copies():
    """The projected list is a fresh copy, so appending to the result never
    mutates the simulated store (the key set stays put)."""
    host = SimulatedHost(name="h", snap_package_info={"lxd": LXD_FACT})
    names = await SnapPackages.process(host)
    names.append("mutated")
    assert await SnapPackages.process(host) == ["lxd"]
    assert "mutated" not in host.snap_package_info


# --- gather_fact fan-out ------------------------------------------------------


async def test_gather_fact_snap_packages_reads_simulated_seams():
    """Across a simulated fleet each host projects its own store's keys, keyed
    by host name; an empty host answers ``[]``."""
    host1 = SimulatedHost(
        name="web1", snap_package_info={"lxd": LXD_FACT, "snapd": SNAPD_FACT}
    )
    host2 = SimulatedHost(name="web2")
    names = await gather_fact([host1, host2], SnapPackages)
    assert names == {"web1": ["lxd", "snapd"], "web2": []}


async def test_gather_fact_snap_packages_over_canned_shells():
    """The fan-out drives every host's real-transport path with the guarded
    ``snap list`` and keys the parsed name lists by host name."""
    host1 = CannedShellHost(PACKAGES_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    names = await gather_fact([host1, host2], SnapPackages)
    assert names == {"web1": PACKAGES_NAMES, "web2": []}
    assert host1.last_shell == SnapPackages.COMMAND
    assert host2.last_shell == SnapPackages.COMMAND


# =============================================================================
# snap.package -- the operation
# =============================================================================


# --- Unknown kwargs absorption -----------------------------------------------


async def test_snap_package_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    strips the ``name``/``sudo``/``su``/``doas`` meta-parameters, the rest is
    ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in snap.package(ctx, packages=("vlc",), future_flag=True)
    ]
    assert commands == [SnapInstallCommand(packages=("vlc",))]


# --- SimulatedHost seam dispatch ---------------------------------------------


async def test_snap_install_seam_records_the_channel():
    """``send_command`` maps ``SnapInstallCommand`` onto ``snap_package_info``:
    a new name gains an entry carrying the channel the command installed on."""
    host = SimulatedHost(name="h")
    await send_command(host, SnapInstallCommand(packages=("vlc",), channel="latest/edge"))
    assert host.snap_package_info["vlc"]["name"] == "vlc"
    assert host.snap_package_info["vlc"]["channel"] == "latest/edge"


async def test_snap_install_seam_keeps_existing_detail():
    """Re-installing a present name leaves its recorded detail untouched -- the
    mutator skips installed snaps, as ``snap`` leaves a present snap alone."""
    detail = {
        "name": "vlc",
        "publisher": "Canonical\u2713",
        "snap_id": "X",
        "channel": "4.0/stable",
        "version": "1.2",
    }
    host = SimulatedHost(name="h", snap_package_info={"vlc": detail})
    await send_command(host, SnapInstallCommand(packages=("vlc",), channel="latest/edge"))
    assert host.snap_package_info["vlc"] == detail


async def test_snap_remove_seam_drops_the_name():
    """Removal pops the entry so ``SnapPackage`` reports ``None`` afterwards;
    an absent name is tolerated."""
    host = SimulatedHost(name="h", snap_package_info={"vlc": _installed("vlc")})
    await send_command(host, SnapRemoveCommand(packages=("vlc",)))
    assert host.snap_package_info == {}
    await send_command(host, SnapRemoveCommand(packages=("absent",)))


async def test_snap_refresh_seam_switches_channel_without_aliasing():
    """The refresh REPLACES the entry with a channel-updated copy -- keeping
    the other fields -- and never mutates the seeded dict object in place, so
    a test's fixture is not aliased into host state."""
    detail = {
        "name": "lxd",
        "publisher": "Canonical\u2713",
        "snap_id": "J60k",
        "channel": "4.0/stable",
        "version": "4.0.9",
    }
    host = SimulatedHost(name="h", snap_package_info={"lxd": detail})
    await send_command(host, SnapRefreshCommand(packages=("lxd",), channel="latest/edge"))
    assert host.snap_package_info["lxd"]["channel"] == "latest/edge"
    assert host.snap_package_info["lxd"]["publisher"] == "Canonical\u2713"
    # The seeded object is untouched: the mutator wrote a fresh copy.
    assert detail["channel"] == "4.0/stable"


# --- End to end --------------------------------------------------------------


async def test_snap_package_end_to_end_install_then_noop():
    """Through run_prepare/run_apply: the install executes under sudo and
    renders in the log; a second prepare sees the name installed and plans no
    change (the fresh per-step fact cache observes the mutation)."""

    def install_deploy(host):
        yield op(snap.package, name="Install vlc", packages=("vlc",), sudo=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], install_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (SnapInstallCommand(packages=("vlc",)),)
    assert "$ sudo snap install vlc --channel=latest/stable" in format_log(report, show_commands=True)
    assert host.snap_package_info["vlc"]["channel"] == "latest/stable"
    _runtimes, plans2 = await run_prepare([host], install_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"


async def test_snap_package_end_to_end_channel_switch_then_noop():
    """An installed snap tracked elsewhere is re-channeled under sudo; the
    rerun is a no-op once the store records the new channel."""

    def edge_deploy(host):
        yield op(
            snap.package,
            name="Track lxd edge",
            packages=("lxd",),
            channel="latest/edge",
            sudo=True,
        )

    seed = {"lxd": _installed("lxd", "4.0/stable")}
    host = SimulatedHost(name="h", snap_package_info=seed)
    runtimes, plans = await run_prepare([host], edge_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    assert "$ sudo snap refresh lxd --channel=latest/edge" in format_log(report, show_commands=True)
    assert host.snap_package_info["lxd"]["channel"] == "latest/edge"
    _runtimes, plans2 = await run_prepare([host], edge_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"


async def test_snap_package_end_to_end_remove_then_noop():
    """``present=False`` removes under sudo and empties the store; the rerun
    reports nothing left to remove."""

    def remove_deploy(host):
        yield op(
            snap.package,
            name="Remove vlc",
            packages=("vlc",),
            present=False,
            sudo=True,
        )

    host = SimulatedHost(name="h", snap_package_info={"vlc": _installed("vlc")})
    runtimes, plans = await run_prepare([host], remove_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    assert "$ sudo snap remove vlc" in format_log(report, show_commands=True)
    assert host.snap_package_info == {}
    _runtimes, plans2 = await run_prepare([host], remove_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "no packages to remove"


async def test_snap_package_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the install is planned as a change but
    there is no apply report, so nothing runs on the host."""

    def install_deploy(host):
        yield op(snap.package, name="Install vlc", packages=("vlc",), sudo=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        install_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.commands == (SnapInstallCommand(packages=("vlc",)),)
    # Nothing ran: the dry run sent no command.
    assert host.snap_package_info == {}
