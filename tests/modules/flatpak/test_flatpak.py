# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for Flatpak seams, gather fan-out and multi-step integration.

YAML fixtures under ``tests/fixtures/modules/flatpak/`` cover the real-transport
fact commands and parsing (including absent/error outputs, runtime defaults and
scope flags), plus every ``flatpak.packages``/``flatpak.latest`` branch: install,
update and remove rendering, idempotent no-ops, ``latest`` filtering, dropped
``purge`` handling, scope flags, shell quoting and elevation.

Kept here are what the fixture harness cannot express: ``SimulatedHost`` fact
seams and copy semantics, ``send_command`` seam mutators, ``gather_fact``
fan-out, scoped-fact validation (the fact harness has no ``exception:``),
unknown ``**kwargs`` absorption, and multi-step ``run``/prepare/apply/dry-run
convergence. ``asyncio_mode = "auto"`` lets the async tests run without
decorators.
"""


import pytest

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
from reemote.modules import flatpak
from reemote.modules.flatpak.flatpak import (
    FlatpakInstallCommand,
    FlatpakPackage,
    FlatpakPackageInfo,
    FlatpakPackages,
    FlatpakRemoveCommand,
    FlatpakUpdateCommand,
    FlatpakUpdates,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell``, recording the shell it was
    given so gather and scope checks can assert on it."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.last_shell: str | None = None

    async def run_shell(self, shell: str) -> str:
        self.last_shell = shell
        return self._stdout


def test_flatpak_packages_keeps_its_public_operation_name():
    """Plan and log labels use the public name, not the private helper's."""
    assert flatpak.packages.__name__ == "packages"


# --- Canned-shell fixtures ----------------------------------------------------

# The ``output`` field of the baseline's ``flatpak.FlatpakPackage/vlc.json`` fixture,
# verbatim. Only the three indented ``ID:``/``Ref:``/``Version:`` rows are
# tracked; the unindented title line, the blank lines around it and every other
# label (``Arch``, ``Branch``, ``License``, ``Origin``, ``Collection``,
# ``Installation``, ``Installed``, ``Runtime``, ``Sdk`` and the commit block)
# must never be mistaken for one.
VLC_OUTPUT = """\

VLC - VLC media player, the open-source multimedia player

          ID: org.videolan.VLC
         Ref: app/org.videolan.VLC/x86_64/stable
        Arch: x86_64
      Branch: stable
     Version: 3.0.21
     License: GPL-2.0+
      Origin: flathub
  Collection: org.flathub.Stable
Installation: system
   Installed: 98.9 MB
     Runtime: org.kde.Platform/x86_64/5.15-23.08
         Sdk: org.kde.Sdk/x86_64/5.15-23.08

      Commit: 00fce8e80caa0b5a74e4fd8baeda39e5450f406e9992586a578ec991258c927c
      Parent: 4905cf9d41d96f96b967ea4150a7f5d06930158f125fd41603936ddcd006aaaa
     Subject: Update VLC to 3.0.21 and some deps (c6a6bb62)
        Date: 2024-06-09 13:21:31 +0000"""

# The baseline's documented ``fact`` for the vlc fixture, in reemote's entry shape.
VLC_FACT: FlatpakPackageInfo = {
    "id": "org.videolan.VLC",
    "ref": "app/org.videolan.VLC/x86_64/stable",
    "version": "3.0.21",
}

# The baseline's documented kodi ``fact``: its version carries a non-numeric
# suffix (``21.0-Omega``), which reemote's capture keeps whole.
KODI_FACT: FlatpakPackageInfo = {
    "id": "tv.kodi.Kodi",
    "ref": "app/tv.kodi.Kodi/x86_64/stable",
    "version": "21.0-Omega",
}


# --- SimulatedHost seam -------------------------------------------------------


async def test_flatpak_package_reads_the_simulated_seam():
    """A SimulatedHost answers from its package-keyed ``flatpak_package_info``
    store, bypassing the shell; a name absent from it reads as ``None`` -- an
    absent package -- and so does the default empty store."""
    host = SimulatedHost(name="h", flatpak_package_info={"org.videolan.VLC": VLC_FACT})
    assert await FlatpakPackage.process(host, "org.videolan.VLC") == VLC_FACT
    assert await FlatpakPackage.process(host, "tv.kodi.Kodi") is None
    assert await FlatpakPackage.process(SimulatedHost(name="h"), "org.videolan.VLC") is None


async def test_flatpak_package_seam_returns_copies():
    """The seam hands back a fresh dict, so mutating the result never touches
    the simulated state."""
    host = SimulatedHost(name="h", flatpak_package_info={"org.videolan.VLC": VLC_FACT})
    info = await FlatpakPackage.process(host, "org.videolan.VLC")
    info["version"] = "mutated"
    assert await FlatpakPackage.process(host, "org.videolan.VLC") == VLC_FACT


# --- gather_fact fan-out ------------------------------------------------------


async def test_gather_fact_flatpak_package_reads_simulated_seams():
    """Across a simulated fleet the package argument reaches every host's seam;
    each answers from its own store, keyed by host name."""
    host1 = SimulatedHost(name="web1", flatpak_package_info={"org.videolan.VLC": VLC_FACT})
    host2 = SimulatedHost(name="web2")
    infos = await gather_fact([host1, host2], FlatpakPackage, "org.videolan.VLC")
    assert infos == {"web1": VLC_FACT, "web2": None}


async def test_gather_fact_flatpak_package_over_canned_shells():
    """The fan-out drives every host's real-transport path with the quoted
    per-package command and keys the parsed results by host name."""
    host1 = CannedShellHost(VLC_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    infos = await gather_fact([host1, host2], FlatpakPackage, "org.videolan.VLC")
    assert infos == {"web1": VLC_FACT, "web2": None}
    assert host1.last_shell == FlatpakPackage.command("org.videolan.VLC")
    assert host2.last_shell == FlatpakPackage.command("org.videolan.VLC")


# =============================================================================
# FlatpakPackages -- the bare ``flatpak list`` application IDs
# =============================================================================

# The ``output`` of the baseline's ``flatpak.FlatpakPackages/packages.json``
# fixture verbatim: the ``Application ID`` header followed by four installed
# applications.
PACKAGES_OUTPUT = """\
Application ID
com.bitwarden.desktop
com.mattermost.Desktop
org.videolan.VLC
tv.kodi.Kodi"""

# The fixture's ``fact``: the header discarded, every remaining row one
# dotted application ID, in listing order.
PACKAGES_IDS = [
    "com.bitwarden.desktop",
    "com.mattermost.Desktop",
    "org.videolan.VLC",
    "tv.kodi.Kodi",
]


# --- SimulatedHost seam (projected from the shared flatpak_package_info store) ---


async def test_flatpak_packages_projects_the_simulated_seam():
    """A SimulatedHost answers from the *same* ``flatpak_package_info`` store
    ``FlatpakPackage`` reads: the fact projects its keys -- the installed
    application IDs -- so the two flatpak facts never disagree; an empty
    store reads as ``[]``."""
    host = SimulatedHost(
        name="h", flatpak_package_info={"org.videolan.VLC": VLC_FACT, "tv.kodi.Kodi": KODI_FACT}
    )
    assert await FlatpakPackages.process(host) == ["org.videolan.VLC", "tv.kodi.Kodi"]
    assert await FlatpakPackages.process(SimulatedHost(name="h")) == []


async def test_flatpak_packages_seam_returns_copies():
    """The projected list is a fresh copy, so appending to the result never
    mutates the simulated store (the key set stays put)."""
    host = SimulatedHost(name="h", flatpak_package_info={"org.videolan.VLC": VLC_FACT})
    ids = await FlatpakPackages.process(host)
    ids.append("mutated")
    assert await FlatpakPackages.process(host) == ["org.videolan.VLC"]
    assert "mutated" not in host.flatpak_package_info


# --- gather_fact fan-out ------------------------------------------------------


async def test_gather_fact_flatpak_packages_reads_simulated_seams():
    """Across a simulated fleet each host projects its own store's keys,
    keyed by host name; an empty host answers ``[]``."""
    host1 = SimulatedHost(name="web1", flatpak_package_info={"org.videolan.VLC": VLC_FACT})
    host2 = SimulatedHost(name="web2")
    ids = await gather_fact([host1, host2], FlatpakPackages)
    assert ids == {"web1": ["org.videolan.VLC"], "web2": []}


async def test_gather_fact_flatpak_packages_over_canned_shells():
    """The fan-out drives every host's real-transport path with the guarded
    ``flatpak list`` and keys the parsed ID lists by host name."""
    host1 = CannedShellHost(PACKAGES_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    ids = await gather_fact([host1, host2], FlatpakPackages)
    assert ids == {"web1": PACKAGES_IDS, "web2": []}
    assert host1.last_shell == FlatpakPackages.COMMAND
    assert host2.last_shell == FlatpakPackages.COMMAND


# =============================================================================
# flatpak.packages -- the operation
# =============================================================================


# --- Unknown kwargs -----------------------------------------------------------


async def test_flatpak_packages_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    strips the ``name``/``sudo``/``su``/``doas`` meta-parameters, the rest is
    ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in flatpak.packages(ctx, packages=("org.videolan.VLC",), future_flag=True)
    ]
    assert commands == [FlatpakInstallCommand(packages=("org.videolan.VLC",))]


# --- SimulatedHost seam dispatch ----------------------------------------------


async def test_flatpak_install_seam_records_the_applications():
    """``send_command`` maps ``FlatpakInstallCommand`` onto
    ``flatpak_package_info``: a new name gains a placeholder entry and both
    flatpak facts see it -- the install remote is not modeled."""
    host = SimulatedHost(name="h")
    await send_command(
        host, FlatpakInstallCommand(packages=("org.videolan.VLC",), remote="flathub")
    )
    assert host.flatpak_package_info["org.videolan.VLC"] == {
        "id": "org.videolan.VLC",
        "ref": "",
        "version": "",
    }
    assert await FlatpakPackages.process(host) == ["org.videolan.VLC"]


async def test_flatpak_install_seam_keeps_existing_detail():
    """Re-installing a present name leaves its recorded detail untouched --
    the mutator skips installed applications, as ``flatpak install`` leaves a
    present application alone."""
    host = SimulatedHost(name="h", flatpak_package_info={"org.videolan.VLC": VLC_FACT})
    await send_command(host, FlatpakInstallCommand(packages=("org.videolan.VLC",)))
    assert host.flatpak_package_info["org.videolan.VLC"] == VLC_FACT


async def test_flatpak_remove_seam_drops_the_name():
    """Removal pops the entry so ``FlatpakPackage`` reports ``None`` and
    ``FlatpakPackages`` no longer lists it afterwards; an absent name is
    tolerated."""
    host = SimulatedHost(name="h", flatpak_package_info={"org.videolan.VLC": VLC_FACT})
    await send_command(host, FlatpakRemoveCommand(packages=("org.videolan.VLC",)))
    assert host.flatpak_package_info == {}
    await send_command(host, FlatpakRemoveCommand(packages=("absent",)))


# --- End to end ---------------------------------------------------------------


async def test_flatpak_packages_end_to_end_install_then_noop():
    """Through run_prepare/run_apply: the install executes under sudo and
    renders in the log; a second prepare sees the ID listed and plans no
    change (the fresh per-step fact cache observes the mutation)."""

    def install_deploy(host):
        yield op(
            flatpak.packages, name="Install vlc", packages=("org.videolan.VLC",), sudo=True
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], install_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (FlatpakInstallCommand(packages=("org.videolan.VLC",)),)
    assert "$ sudo flatpak install --system --noninteractive org.videolan.VLC" in format_log(report, show_commands=True)
    assert host.flatpak_package_info["org.videolan.VLC"]["id"] == "org.videolan.VLC"
    _runtimes, plans2 = await run_prepare([host], install_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"


async def test_flatpak_packages_end_to_end_remove_then_noop():
    """``present=False`` removes under sudo and empties the store; the rerun
    reports nothing left to remove."""

    def remove_deploy(host):
        yield op(
            flatpak.packages,
            name="Remove vlc",
            packages=("org.videolan.VLC",),
            present=False,
            sudo=True,
        )

    host = SimulatedHost(name="h", flatpak_package_info={"org.videolan.VLC": VLC_FACT})
    runtimes, plans = await run_prepare([host], remove_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    assert "$ sudo flatpak uninstall --system --noninteractive org.videolan.VLC" in format_log(report, show_commands=True)
    assert host.flatpak_package_info == {}
    _runtimes, plans2 = await run_prepare([host], remove_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "no packages to remove"


async def test_flatpak_packages_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the install is planned as a change
    but there is no apply report, so nothing runs on the host."""

    def install_deploy(host):
        yield op(
            flatpak.packages, name="Install vlc", packages=("org.videolan.VLC",), sudo=True
        )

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
    assert planned.commands == (FlatpakInstallCommand(packages=("org.videolan.VLC",)),)
    # Nothing ran: the dry run sent no command.
    assert host.flatpak_package_info == {}


# =============================================================================
# Scoped facts and latest updates
# =============================================================================


@pytest.mark.parametrize(
    "read",
    [
        lambda method: FlatpakPackage.command("org.videolan.VLC", method),
        lambda method: FlatpakPackages.command(method),
        lambda method: FlatpakUpdates.command(method),
    ],
)
def test_flatpak_facts_reject_an_unknown_scope(read):
    with pytest.raises(ValueError, match="flatpak method must be 'system' or 'user'"):
        read("global")  # type: ignore[arg-type]


async def test_flatpak_package_scopes_are_isolated():
    user_fact = {"id": "org.videolan.VLC", "ref": "app/user/stable", "version": "2.0"}
    host = SimulatedHost(
        name="h",
        flatpak_package_info={"org.videolan.VLC": VLC_FACT},
        flatpak_user_package_info={"org.videolan.VLC": user_fact},
    )
    assert await FlatpakPackage.process(host, "org.videolan.VLC") == VLC_FACT
    assert await FlatpakPackage.process(host, "org.videolan.VLC", "user") == user_fact
    assert await FlatpakPackage.process(host, "tv.kodi.Kodi", "user") is None
    assert await FlatpakPackages.process(host) == ["org.videolan.VLC"]
    assert await FlatpakPackages.process(host, "user") == ["org.videolan.VLC"]
    host.flatpak_user_package_info["tv.kodi.Kodi"] = KODI_FACT
    assert await FlatpakPackages.process(host) == ["org.videolan.VLC"]
    assert await FlatpakPackages.process(host, "user") == [
        "org.videolan.VLC",
        "tv.kodi.Kodi",
    ]


async def test_flatpak_facts_reject_an_unknown_scope_during_gather():
    host = CannedShellHost("")
    with pytest.raises(ValueError, match="flatpak method"):
        await FlatpakPackage.process(host, "org.videolan.VLC", "global")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="flatpak method"):
        await FlatpakPackages.process(host, "global")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="flatpak method"):
        await FlatpakUpdates.process(host, "global")  # type: ignore[arg-type]


async def test_gather_fact_forwards_flatpak_scope():
    host1 = SimulatedHost(name="web1", flatpak_user_package_info={"org.videolan.VLC": VLC_FACT})
    host2 = SimulatedHost(name="web2")
    infos = await gather_fact([host1, host2], FlatpakPackage, "org.videolan.VLC", method="user")
    ids = await gather_fact([host1, host2], FlatpakPackages, method="user")
    assert infos == {"web1": VLC_FACT, "web2": None}
    assert ids == {"web1": ["org.videolan.VLC"], "web2": []}


async def test_flatpak_updates_scoped_seam_and_gather():
    host1 = SimulatedHost(
        name="web1", flatpak_updates={"system": {"org.videolan.VLC"}}
    )
    host2 = SimulatedHost(
        name="web2",
        flatpak_updates={
            "user": {"org.gimp.GIMP", "org.videolan.VLC"},
            "system": {"org.videolan.VLC"},
        },
    )
    assert await FlatpakUpdates.process(host1) == ["org.videolan.VLC"]
    assert await FlatpakUpdates.process(host1, "user") == []
    updates = await gather_fact([host1, host2], FlatpakUpdates, method="user")
    assert updates == {"web1": [], "web2": ["org.gimp.GIMP", "org.videolan.VLC"]}
    # Each answer is a fresh list.
    updates["web1"].append("mutated")
    assert await FlatpakUpdates.process(host1, "user") == []


async def test_flatpak_packages_install_and_remove_only_the_selected_scope():
    host = SimulatedHost(
        name="h",
        flatpak_package_info={"org.videolan.VLC": VLC_FACT},
        flatpak_user_package_info={"tv.kodi.Kodi": KODI_FACT},
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in flatpak.packages(
            ctx,
            packages=("org.videolan.VLC", "tv.kodi.Kodi"),
            present=False,
            method="user",
        )
    ]
    assert commands == [FlatpakRemoveCommand(packages=("tv.kodi.Kodi",), method="user")]
    await send_command(host, commands[0])
    assert host.flatpak_package_info == {"org.videolan.VLC": VLC_FACT}
    assert host.flatpak_user_package_info == {}


async def test_flatpak_update_seam_retires_only_selected_scope_updates():
    host = SimulatedHost(
        name="h",
        flatpak_package_info={"org.videolan.VLC": VLC_FACT},
        flatpak_user_package_info={"org.videolan.VLC": VLC_FACT},
        flatpak_updates={
            "system": {"org.videolan.VLC", "org.gimp.GIMP"},
            "user": {"org.videolan.VLC"},
        },
    )
    await send_command(
        host, FlatpakUpdateCommand(packages=("org.videolan.VLC",), method="user")
    )
    assert await FlatpakUpdates.process(host) == ["org.gimp.GIMP", "org.videolan.VLC"]
    assert await FlatpakUpdates.process(host, "user") == []
    assert host.flatpak_package_info == {"org.videolan.VLC": VLC_FACT}
    assert host.flatpak_user_package_info == {"org.videolan.VLC": VLC_FACT}


@pytest.mark.parametrize("method", ["system", "user"])
async def test_flatpak_latest_end_to_end_installs_updates_then_converges(method):
    def latest_deploy(host):
        yield op(
            flatpak.latest,
            name="Keep VLC current",
            packages=("org.videolan.VLC",),
            method=method,
            sudo=method == "system",
        )

    host = SimulatedHost(
        name="h", flatpak_updates={method: {"org.videolan.VLC"}}
    )
    runtimes, plans = await run_prepare([host], latest_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        FlatpakInstallCommand(packages=("org.videolan.VLC",), method=method),
    )

    # A fresh prepare sees the app installed with its update still pending.
    _runtimes, update_plans = await run_prepare([host], latest_deploy)
    assert update_plans["h"][0].commands == (
        FlatpakUpdateCommand(packages=("org.videolan.VLC",), method=method),
    )
    update_runtimes, _ = await run_prepare([host], latest_deploy)
    update_report = await run_apply(update_runtimes, plans=update_plans)
    assert update_report.log[0].changed

    # Applying the update retired the pending marker: a third pass is a no-op.
    _runtimes, converged = await run_prepare([host], latest_deploy)
    assert not converged["h"][0].changed
    assert converged["h"][0].reason == "all packages present and up to date"


@pytest.mark.parametrize("method", ["system", "user"])
async def test_flatpak_scoped_install_end_to_end_then_noop(method):
    def install_deploy(host):
        yield op(
            flatpak.packages,
            name="Install scoped VLC",
            packages=("org.videolan.VLC",),
            method=method,
            sudo=method == "system",
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], install_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    assert report.log[0].commands == (
        FlatpakInstallCommand(packages=("org.videolan.VLC",), method=method),
    )
    scope = f"--{method}"
    prefix = "sudo " if method == "system" else ""
    assert (
        f"$ {prefix}flatpak install {scope} --noninteractive org.videolan.VLC"
        in format_log(report, show_commands=True)
    )
    _runtimes, plans2 = await run_prepare([host], install_deploy)
    assert not plans2["h"][0].changed
