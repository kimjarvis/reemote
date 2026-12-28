"""Pytest coverage for ``reemote.modules.apk`` not expressible as YAML fixtures.

Fact command construction, real-shell output parsing, edge-case fail-open and
dedup/sort behavior, operation yielded shells (including ``sudo``/``su``/``doas``
elevation and shell quoting), ``ctx.reason`` strings, no-op branches and
operation-body ``ValueError``s are covered by the YAML fixture cases under
``tests/fixtures/modules/apk/`` (run by ``tests/fixtures/modules/test_facts.py``
and ``test_operations.py``).

This module keeps only what the fixture harness does not model:

- ``SimulatedHost`` fact seams and their copy semantics, plus ``gather_fact``
  multi-host fan-out (over seams and canned shells);
- ``SimulatedHost`` command-mutator seams (``send_command`` state changes);
- pure private helpers (``_apk_package_spec``, version-glob pin matchers,
  ``_add_repo_line``/``_remove_repo_line``) and descriptor/export structure
  contracts (e.g. ``ApkRemoveCommand`` having no modifier fields, deterministic
  ``_repo_spool_path``);
- ``**kwargs`` absorption (the fixture loader rejects non-formal kwargs);
- end-to-end ``run`` / ``run_prepare`` + ``run_apply`` convergence across multiple
  steps (cache refresh after apply), ``doas``/``sudo`` log rendering and
  ``dry=True`` plans that never send commands.

``asyncio_mode = "auto"`` lets the async tests below run without decorators.
"""




import shlex

import pytest

import reemote
from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    command_shell,
    format_log,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import Host
from reemote.modules import apk
from reemote.modules.apk import apk as apk_module
from reemote.modules.apk.apk import (
    ApkAutoremovablePackages,
    ApkExplicitPackages,
    ApkHeldPackages,
    ApkHoldCommand,
    ApkInstallCommand,
    ApkInstalledPackages,
    ApkPackage,
    ApkPackageInfo,
    ApkPackageUpgrade,
    ApkPackageVersion,
    ApkPurgeCommand,
    ApkRemoveCommand,
    ApkRepoInstallCommand,
    ApkRepositories,
    ApkRepositoriesFile,
    ApkRepository,
    ApkRepoUploadCommand,
    ApkSystemUpgradeCommand,
    ApkUpdateCommand,
    ApkUpgradable,
    ApkUpgradeAction,
    ApkUpgradeCommand,
    ApkVirtualCommand,
    _add_repo_line,
    _apk_package_spec,
    _is_version_glob,
    _pin_satisfied_by,
    _pin_satisfied_by_any,
    _remove_repo_line,
    _repo_spool_path,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell`` instead of connecting."""

    def __init__(self, stdout: str):
        super().__init__(name="canned")
        self._stdout = stdout
        self.last_shell: str | None = None

    async def run_shell(self, shell: str) -> str:
        self.last_shell = shell
        return self._stdout


def _held(name: str, constraint: str) -> ApkPackageVersion:
    """One held ``ApkPackageVersion`` entry -- the world constraint is the
    ``version`` -- spelled once per test."""
    return {"name": name, "version": constraint}


def _world(name: str, version: str = "") -> ApkPackageVersion:
    """One world ``ApkPackageVersion`` entry, spelled once per test."""
    return {"name": name, "version": version}


def _installed(name: str, version: str) -> ApkPackageVersion:
    """One installed ``ApkPackageVersion`` entry, spelled once per test."""
    return {"name": name, "version": version}


def _upgrade(
    name: str,
    action: ApkUpgradeAction,
    installed: str | None = None,
    candidate: str | None = None,
) -> ApkPackageUpgrade:
    """One ``ApkPackageUpgrade`` entry, spelled once per test."""
    return {
        "name": name,
        "action": action,
        "installed": installed,
        "candidate": candidate,
    }


def _repository(url: str, tag: str = "") -> ApkRepository:
    """One ``ApkRepository`` entry, spelled once per test."""
    return {"url": url, "tag": tag}


PACKAGES_2_OUTPUT = """\
WARNING: Ignoring APKINDEX.00740ba1.tar.gz: No such file or directory
WARNING: Ignoring APKINDEX.d8b2a6f4.tar.gz: No such file or directory
musl-1.1.22-r3 x86_64 {musl} (MIT) [installed]
zlib-1.2.11-r1 x86_64 {zlib} (zlib) [installed]
apk-tools-2.10.4-r2 x86_64 {apk-tools} (GPL2) [installed]
musl-utils-1.1.22-r3 x86_64 {musl} (MIT BSD GPL2+) [installed]
iproute2-5.17.0-r0 x86_64 {iproute2} (GPL-2.0-or-later) [installed]
linux-firmware-rtl_nic-20220509-r1 x86_64 {linux-firmware} (custom:multiple) [installed]
"""


PACKAGES_2_SEAM = {
    "musl": ["1.1.22-r3"],
    "zlib": ["1.2.11-r1"],
    "apk-tools": ["2.10.4-r2"],
    "musl-utils": ["1.1.22-r3"],
    "iproute2": ["5.17.0-r0"],
    "linux-firmware-rtl_nic": ["20220509-r1"],
}


PACKAGES_2_FACT = [
    _installed("apk-tools", "2.10.4-r2"),
    _installed("iproute2", "5.17.0-r0"),
    _installed("linux-firmware-rtl_nic", "20220509-r1"),
    _installed("musl", "1.1.22-r3"),
    _installed("musl-utils", "1.1.22-r3"),
    _installed("zlib", "1.2.11-r1"),
]


async def test_apk_packages_reads_the_simulated_seam():
    """A SimulatedHost exposes ``apk_packages`` (the installed-name -> version
    list state store) directly, bypassing the shell, and the fact projects it
    into entries; the default seam is ``{}`` -- no installed packages, so the
    fact answers ``[]``."""
    host = SimulatedHost(name="h", apk_packages=PACKAGES_2_SEAM)
    assert await ApkInstalledPackages.process(host) == PACKAGES_2_FACT
    assert await ApkInstalledPackages.process(SimulatedHost(name="h")) == []


async def test_apk_packages_seam_returns_copies():
    """Mutating a returned entry -- or the entry list itself --
    never touches the simulated state."""
    host = SimulatedHost(name="h", apk_packages=PACKAGES_2_SEAM)
    packages = await ApkInstalledPackages.process(host)
    packages[0]["version"] = "9.9-r0"
    packages.append(_installed("stray", "1.0-r0"))
    del packages[1]
    assert await ApkInstalledPackages.process(host) == PACKAGES_2_FACT
    assert host.apk_packages == PACKAGES_2_SEAM


async def test_gather_fact_apk_packages_reads_simulated_seams():
    """Across a simulated fleet each host answers from its own seam state,
    keyed by host name in inventory order."""
    host1 = SimulatedHost(name="web1", apk_packages=PACKAGES_2_SEAM)
    host2 = SimulatedHost(name="web2")
    packages = await gather_fact([host1, host2], ApkInstalledPackages)
    assert packages == {"web1": PACKAGES_2_FACT, "web2": []}


async def test_gather_fact_apk_packages_over_canned_shells():
    """The fan-out drives every host's real-transport path with the same
    COMMAND and keys the parsed results by host name."""
    host1 = CannedShellHost(PACKAGES_2_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    packages = await gather_fact([host1, host2], ApkInstalledPackages)
    assert packages == {"web1": PACKAGES_2_FACT, "web2": []}
    assert host1.last_shell == ApkInstalledPackages.COMMAND
    assert host2.last_shell == ApkInstalledPackages.COMMAND


WORLD_OUTPUT = """\
# explicitly requested packages
alpine-baselayout
alpine-keys
apk-tools
busybox
ca-certificates
curl=8.14.0-r0
nginx@edge
openssh>~9.7_p1-r4
!legacy-package
"""


WORLD_FACT = [
    _world("alpine-baselayout"),
    _world("alpine-keys"),
    _world("apk-tools"),
    _world("busybox"),
    _world("ca-certificates"),
    _world("curl", "=8.14.0-r0"),
    _world("nginx"),
    _world("openssh", ">~9.7_p1-r4"),
]


async def test_apk_explicit_packages_reads_the_simulated_seam():
    """A SimulatedHost exposes ``apk_explicit_packages`` directly, bypassing
    the shell; the default seam is ``[]`` -- nothing explicitly requested."""
    host = SimulatedHost(name="h", apk_explicit_packages=WORLD_FACT)
    assert await ApkExplicitPackages.process(host) == WORLD_FACT
    assert await ApkExplicitPackages.process(SimulatedHost(name="h")) == []


async def test_apk_explicit_packages_seam_returns_copies():
    """Mutating the returned list or its entries never touches the simulated
    state."""
    host = SimulatedHost(name="h", apk_explicit_packages=WORLD_FACT)
    entries = await ApkExplicitPackages.process(host)
    entries.append(_world("stray"))
    del entries[0]
    entries[0]["name"] = "mutated"
    assert await ApkExplicitPackages.process(host) == WORLD_FACT


async def test_gather_fact_apk_explicit_packages_reads_simulated_seams():
    """Across a simulated fleet each host answers from its own seam state,
    keyed by host name in inventory order."""
    host1 = SimulatedHost(name="web1", apk_explicit_packages=WORLD_FACT)
    host2 = SimulatedHost(name="web2")
    names = await gather_fact([host1, host2], ApkExplicitPackages)
    assert names == {"web1": WORLD_FACT, "web2": []}


async def test_gather_fact_apk_explicit_packages_over_canned_shells():
    """The fan-out drives every host's real-transport path with the same
    COMMAND and keys the parsed results by host name."""
    host1 = CannedShellHost(WORLD_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    names = await gather_fact([host1, host2], ApkExplicitPackages)
    assert names == {"web1": WORLD_FACT, "web2": []}
    assert host1.last_shell == ApkExplicitPackages.COMMAND
    assert host2.last_shell == ApkExplicitPackages.COMMAND


HELD_FACT = [
    _held("curl", "=8.14.0-r0"),
    _held("openssh", ">~9.7_p1-r4"),
]


async def test_apk_held_packages_reads_the_simulated_seam():
    """A SimulatedHost exposes ``apk_held_packages`` directly, bypassing the
    shell; the default seam is ``[]`` -- nothing pinned."""
    host = SimulatedHost(name="h", apk_held_packages=HELD_FACT)
    assert await ApkHeldPackages.process(host) == HELD_FACT
    assert await ApkHeldPackages.process(SimulatedHost(name="h")) == []


async def test_apk_held_packages_seam_returns_copies():
    """Mutating the returned list -- or one entry in it -- never touches
    the simulated state."""
    host = SimulatedHost(name="h", apk_held_packages=HELD_FACT)
    held = await ApkHeldPackages.process(host)
    held.append(_held("stray", "=1.0"))
    held.pop(0)
    held[0]["version"] = "=mutated"
    assert await ApkHeldPackages.process(host) == HELD_FACT


async def test_gather_fact_apk_held_packages_reads_simulated_seams():
    """Across a simulated fleet each host answers from its own seam state,
    keyed by host name in inventory order."""
    host1 = SimulatedHost(name="web1", apk_held_packages=HELD_FACT)
    host2 = SimulatedHost(name="web2")
    held = await gather_fact([host1, host2], ApkHeldPackages)
    assert held == {"web1": HELD_FACT, "web2": []}


async def test_gather_fact_apk_held_packages_over_canned_shells():
    """The fan-out drives every host's real-transport path with the same
    COMMAND and keys the parsed results by host name."""
    host1 = CannedShellHost(WORLD_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    held = await gather_fact([host1, host2], ApkHeldPackages)
    assert held == {"web1": HELD_FACT, "web2": []}
    assert host1.last_shell == ApkHeldPackages.COMMAND
    assert host2.last_shell == ApkHeldPackages.COMMAND


REPOSITORIES_OUTPUT = """\
# Alpine package repositories
https://dl-cdn.alpinelinux.org/alpine/v3.19/main
https://dl-cdn.alpinelinux.org/alpine/v3.19/community

# additional testing repository
@testing https://dl-cdn.alpinelinux.org/alpine/edge/testing
"""


REPOSITORIES_FACT: list[ApkRepository] = [
    _repository("https://dl-cdn.alpinelinux.org/alpine/v3.19/main"),
    _repository("https://dl-cdn.alpinelinux.org/alpine/v3.19/community"),
    _repository("https://dl-cdn.alpinelinux.org/alpine/edge/testing", "testing"),
]


async def test_apk_repositories_reads_the_simulated_seam():
    """A SimulatedHost exposes ``apk_repositories`` directly, bypassing the
    shell; the default seam is ``[]`` -- no repositories configured."""
    host = SimulatedHost(name="h", apk_repositories=REPOSITORIES_FACT)
    assert await ApkRepositories.process(host) == REPOSITORIES_FACT
    assert await ApkRepositories.process(SimulatedHost(name="h")) == []


async def test_apk_repositories_seam_returns_copies():
    """Mutating a returned dict, or the returned list, never touches the
    simulated state."""
    host = SimulatedHost(name="h", apk_repositories=REPOSITORIES_FACT)
    repositories = await ApkRepositories.process(host)
    repositories[0]["tag"] = "mutated"
    repositories.append(_repository("https://stray.example.com"))
    assert await ApkRepositories.process(host) == REPOSITORIES_FACT


async def test_gather_fact_apk_repositories_reads_simulated_seams():
    """Across a simulated fleet each host answers from its own seam state,
    keyed by host name in inventory order."""
    host1 = SimulatedHost(name="web1", apk_repositories=REPOSITORIES_FACT)
    host2 = SimulatedHost(name="web2")
    repositories = await gather_fact([host1, host2], ApkRepositories)
    assert repositories == {"web1": REPOSITORIES_FACT, "web2": []}


async def test_gather_fact_apk_repositories_over_canned_shells():
    """The fan-out drives every host's real-transport path with the same
    COMMAND and keys the parsed results by host name."""
    host1 = CannedShellHost(REPOSITORIES_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    repositories = await gather_fact([host1, host2], ApkRepositories)
    assert repositories == {"web1": REPOSITORIES_FACT, "web2": []}
    assert host1.last_shell == ApkRepositories.COMMAND
    assert host2.last_shell == ApkRepositories.COMMAND


INFO_OUTPUT = """\
curl-8.14.0-r0 Description:
URL retrieval utility and library
curl-8.14.0-r0 Webpage:
https://curl.se/
curl-8.14.0-r0 License:
curl
curl-8.14.0-r0 Installed size:
1085898
curl-8.14.0-r0 Depends on:
so:libc.musl-x86_64.so.1
so:libz.so.1
curl-8.14.0-r0 Provides:
curl-doc
curl-8.14.0-r0 Contains:
usr/bin/curl
usr/bin/curl-config
usr/lib/libcurl.so.4.8.0
curl-8.14.0-r0 is required by:
wget-1.21.4-r2
"""


CURL_FACT: ApkPackageInfo = {
    "name": "curl",
    "version": "8.14.0-r0",
    "description": "URL retrieval utility and library",
    "url": "https://curl.se/",
    "license": "curl",
    "size": 1085898,
    "depends": ["so:libc.musl-x86_64.so.1", "so:libz.so.1"],
    "provides": ["curl-doc"],
}


async def test_apk_package_reads_the_simulated_seam():
    """A SimulatedHost answers from its package-keyed ``apk_package_info``
    store, bypassing the shell; a name absent from it reads as ``None`` -- an
    absent package -- and so does the default empty store."""
    host = SimulatedHost(name="h", apk_package_info={"curl": CURL_FACT})
    assert await ApkPackage.process(host, "curl") == CURL_FACT
    assert await ApkPackage.process(host, "nginx") is None
    assert await ApkPackage.process(SimulatedHost(name="h"), "curl") is None


async def test_apk_package_seam_returns_copies():
    """Mutating a returned list field never touches the simulated state, so
    the seam hands back a fresh dict and fresh ``depends``/``provides`` lists."""
    host = SimulatedHost(name="h", apk_package_info={"curl": CURL_FACT})
    info = await ApkPackage.process(host, "curl")
    info["depends"].append("so:stray.so.1")
    info["provides"].clear()
    info["size"] = -1
    assert await ApkPackage.process(host, "curl") == CURL_FACT


async def test_gather_fact_apk_package_reads_simulated_seams():
    """Across a simulated fleet the package argument reaches every host's
    seam; each answers from its own store, keyed by host name."""
    host1 = SimulatedHost(name="web1", apk_package_info={"curl": CURL_FACT})
    host2 = SimulatedHost(name="web2")
    infos = await gather_fact([host1, host2], ApkPackage, "curl")
    assert infos == {"web1": CURL_FACT, "web2": None}


async def test_gather_fact_apk_package_over_canned_shells():
    """The fan-out drives every host's real-transport path with the quoted
    per-package command and keys the parsed results by host name."""
    host1 = CannedShellHost(INFO_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    infos = await gather_fact([host1, host2], ApkPackage, "curl")
    assert infos == {"web1": CURL_FACT, "web2": None}
    assert host1.last_shell == ApkPackage.command("curl")
    assert host2.last_shell == ApkPackage.command("curl")


def test_apk_version_glob_pin_helpers():
    """The pure comparison behind the gate: only ``*``, ``?`` and ``[`` mark a
    pattern (none can occur in an apk version-and-release -- the ``_`` of
    ``9.7_p1-r4`` and the ``-r`` tail do not either), the match is a
    case-sensitive ``fnmatch`` of the whole string, and a pattern is tested
    against every installed version."""
    assert _is_version_glob("16.*")
    assert _is_version_glob("16.20.?")
    assert _is_version_glob("16.[0-9]")
    assert not _is_version_glob("16.20.2-r0")
    assert not _is_version_glob("9.7_p1-r4")
    assert _pin_satisfied_by("16.*", "16.20.2-r0")
    assert not _pin_satisfied_by("16.*", "18.20.4-r0")
    assert _pin_satisfied_by("16.20.?", "16.20.2")
    assert _pin_satisfied_by("16.[0-9].0", "16.2.0")
    # A literal pin is plain equality, never a prefix match.
    assert _pin_satisfied_by("16.20.2-r0", "16.20.2-r0")
    assert not _pin_satisfied_by("16", "1.6.20-r0")
    assert _pin_satisfied_by_any("16.*", ["15.14.0-r0", "16.20.2-r0"])
    assert not _pin_satisfied_by_any("16.*", ["15.14.0-r0", "18.20.4-r0"])
    assert not _pin_satisfied_by_any("16.*", [])


def test_apk_package_spec_translates_a_glob_pin():
    """``_apk_package_spec`` keeps the internal ``<pkg>=<version>`` grammar and
    translates only the emitted string: a trailing wildcard becomes apk's ``~``
    prefix constraint, a lone ``*`` declares no prefix at all, and anything else
    passes through verbatim."""
    assert _apk_package_spec("nodejs=16.*") == "nodejs~16."
    assert _apk_package_spec("nodejs=16.20.?") == "nodejs~16.20."
    assert _apk_package_spec("nodejs=16.[0-9]") == "nodejs~16."
    assert _apk_package_spec("nodejs=*") == "nodejs"
    assert _apk_package_spec("nodejs=16.20.2-r0") == "nodejs=16.20.2-r0"
    assert _apk_package_spec("htop") == "htop"


def test_apk_package_spec_rejects_a_pattern_that_is_no_prefix():
    """A wildcard with a literal segment after it (``16.*.1``) has no apk
    equivalent, so the translator raises ``ValueError`` rather than emit a
    constraint apk could never satisfy -- and the operation carries the
    failure out at shell-rendering time."""
    with pytest.raises(ValueError, match="only a trailing wildcard"):
        _apk_package_spec("nodejs=16.*.1")
    command = ApkInstallCommand(packages=("nodejs=16.*.1",))
    with pytest.raises(ValueError):
        command.shell()


async def test_apk_install_seam_glob_pin_resolves_a_matching_version():
    """Issue #81's seam: a wildcard install records a matching already-recorded
    version of the name when one exists (what real apk resolves the ``~``
    constraint to) and the pattern itself otherwise -- which satisfies its own
    pin on the next pass."""
    host = SimulatedHost(name="h", apk_packages={"nodejs": ["16.20.2-r0"]})
    await send_command(host, ApkInstallCommand(packages=("nodejs=16.*",)))
    assert host.apk_packages == {"nodejs": ["16.20.2-r0"]}

    await send_command(host, ApkInstallCommand(packages=("nodejs=18.*",)))
    assert host.apk_packages == {"nodejs": ["18.*"]}


async def test_apk_remove_seam_glob_pin_drops_matching_versions():
    """A wildcard removal drops every version the pattern matches -- the same
    ``_pin_satisfied_by`` comparison the operation's presence gate makes --
    and leaves the rest of the name's versions installed."""
    host = SimulatedHost(
        name="h", apk_packages={"nodejs": ["16.19.0-r0", "16.20.2-r0", "18.19.0-r0"]}
    )
    await send_command(host, ApkRemoveCommand(packages=("nodejs=16.*",)))
    assert host.apk_packages == {"nodejs": ["18.19.0-r0"]}
    await send_command(host, ApkRemoveCommand(packages=("nodejs=18.*",)))
    assert host.apk_packages == {}


async def test_apk_packages_glob_pin_end_to_end_converges():
    """Issue #81's acceptance, end to end: a wildcard pin on a host already at a
    matching 16.x is a no-op from the first pass, and on a host at another line
    the install lands once and the second run converges -- a pinned
    ``nodejs=16.*`` request neither churns nor re-fires its handler."""

    def glob_deploy(host):
        yield op(
            apk.packages,
            name="Install any Node 16.x",
            packages=("nodejs=16.*",),
            sudo=True,
        )

    satisfied = SimulatedHost(name="h", apk_packages={"nodejs": ["16.20.2-r0"]})
    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Alpine", "connection": {}}],
        glob_deploy,
        host_factory=lambda entry: satisfied,
    )
    (entry,) = report.log
    assert not entry.changed
    assert entry.reason == "all packages present"
    assert entry.commands == ()

    other = SimulatedHost(name="h", apk_packages={"nodejs": ["18.20.4-r0"]})

    def factory(entry):
        return other

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Alpine", "connection": {}}],
        glob_deploy,
        host_factory=factory,
    )
    (entry2,) = report2.log
    assert entry2.changed
    assert entry2.commands == (ApkInstallCommand(packages=("nodejs=16.*",)),)
    log = format_log(report2, show_commands=True)
    assert "sudo apk add 'nodejs~16.'" in log

    _plans3, report3, _hosts3 = await run(
        [{"host": "h", "family": "Alpine", "connection": {}}],
        glob_deploy,
        host_factory=factory,
    )
    (entry3,) = report3.log
    assert not entry3.changed
    assert entry3.reason == "all packages present"
    assert entry3.commands == ()


async def test_apk_packages_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    strips the ``name``/``sudo`` meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in apk.packages(ctx, packages=("nginx",), future_flag=True)
    ]
    assert commands == [ApkInstallCommand(packages=("nginx",))]


def test_apk_install_command_defaults_render_no_modifiers():
    """With neither flag set the shell is the bare ``apk add`` the unmodified
    descriptor always rendered -- the new fields default to ``False``."""
    cmd = ApkInstallCommand(packages=("nginx",))
    assert cmd.shell() == "apk add nginx"
    assert not cmd.no_cache
    assert not cmd.no_scripts


def test_apk_remove_command_takes_no_modifiers():
    """The removal direction has no ``no_cache``/``no_scripts`` fields: apk's
    ``del`` neither downloads nor runs install scripts, so the flags are
    install/upgrade-only and ``ApkRemoveCommand`` stays unchanged."""
    cmd = ApkRemoveCommand(packages=("nginx",))
    assert cmd.shell() == "apk del nginx"
    assert not hasattr(cmd, "no_cache")
    assert not hasattr(cmd, "no_scripts")


async def test_apk_packages_modifiers_end_to_end_under_sudo():
    """Through run_prepare/run_apply: the flagged install executes under sudo
    and renders with both modifiers in the log; a second prepare sees the
    package installed and plans no change (the flags do not affect the
    fact-backed idempotence)."""

    def install_deploy(host):
        yield op(
            apk.packages,
            name="Install nginx without cache or scripts",
            packages=("nginx",),
            no_cache=True,
            no_scripts=True,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], install_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        ApkInstallCommand(packages=("nginx",), no_cache=True, no_scripts=True),
    )
    assert "$ sudo apk add --no-cache --no-scripts nginx" in format_log(report, show_commands=True)
    assert host.apk_packages == {"nginx": [""]}
    # A second prepare sees the package: no change, flags or not.
    _runtimes, plans2 = await run_prepare([host], install_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"


async def test_apk_install_seam_mutates_state():
    """``send_command`` maps ``ApkInstallCommand`` onto ``apk_packages``: a pin
    records its exact version, an unpinned name the ``[""]`` placeholder."""
    host = SimulatedHost(name="h")
    await send_command(host, ApkInstallCommand(packages=("nginx",)))
    assert host.apk_packages == {"nginx": [""]}
    await send_command(host, ApkInstallCommand(packages=("vim=1.2-r3",)))
    assert host.apk_packages == {"nginx": [""], "vim": ["1.2-r3"]}


async def test_apk_remove_seam_mutates_state():
    host = SimulatedHost(name="h", apk_packages={"nginx": ["1.23.0-r0"]})
    await send_command(host, ApkRemoveCommand(packages=("nginx",)))
    assert host.apk_packages == {}


async def test_apk_upgrade_seam_leaves_versions():
    """The ``latest``-upgrade path has no newer-version metadata to apply, so
    the simulated ``apk upgrade`` leaves the installed versions untouched."""
    host = SimulatedHost(name="h", apk_packages={"nginx": ["1.23.0-r0"]})
    await send_command(host, ApkUpgradeCommand(packages=("nginx",)))
    assert host.apk_packages == {"nginx": ["1.23.0-r0"]}


async def test_apk_packages_end_to_end_install_then_noop():
    """Through run_prepare/run_apply: the install executes under sudo and
    renders in the log; a second prepare sees the name installed and plans no
    change (the fresh per-step fact cache observes the mutation)."""

    def install_deploy(host):
        yield op(apk.packages, name="Install nginx", packages=("nginx",), sudo=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], install_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (ApkInstallCommand(packages=("nginx",)),)
    assert "$ sudo apk add nginx" in format_log(report, show_commands=True)
    assert host.apk_packages == {"nginx": [""]}
    # A second prepare sees the name installed: no change.
    _runtimes, plans2 = await run_prepare([host], install_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"


async def test_apk_packages_version_pin_install_simulates_by_exact_version():
    """A pinned install records the exact version, so a repeat pinned install
    is a no-op through the fresh per-step fact cache."""

    def pinned_deploy(host):
        yield op(
            apk.packages, name="Install pinned nginx", packages=("nginx=1.23.0-r0",)
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], pinned_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    assert report.log[0].changed
    assert host.apk_packages == {"nginx": ["1.23.0-r0"]}
    _runtimes, plans2 = await run_prepare([host], pinned_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"


async def test_apk_packages_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the install is planned as a change but
    there is no apply report, so nothing runs on the host."""

    def install_deploy(host):
        yield op(apk.packages, name="Install nginx", packages=("nginx",), sudo=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Alpine", "connection": {}}],
        install_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.commands == (ApkInstallCommand(packages=("nginx",)),)
    # Nothing ran: the dry run sent no command.
    assert host.apk_packages == {}


async def test_apk_virtual_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    strips the ``name``/``sudo``/``su`` meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in apk.virtual(
            ctx, tag="build-deps", packages=("gcc",), future_flag=True
        )
    ]
    assert commands == [
        ApkVirtualCommand(tag="build-deps", packages=("gcc",), present=True)
    ]


async def test_apk_virtual_add_seam_mutates_world_and_packages():
    """``send_command`` maps the create descriptor onto both seams the real
    ``apk add -t`` touches: the tag lands in ``apk_explicit_packages`` as a
    name-only entry (sorted, de-duplicated) and the members in
    ``apk_packages``."""
    host = SimulatedHost(name="h", apk_explicit_packages=[_world("curl")])
    await send_command(
        host, ApkVirtualCommand(tag="build-deps", packages=("gcc", "musl-dev"))
    )
    assert host.apk_explicit_packages == [_world("build-deps"), _world("curl")]
    assert host.apk_packages == {"gcc": [""], "musl-dev": [""]}


async def test_apk_virtual_remove_seam_drops_tag():
    """The remove descriptor drops the tag's entry from the world; a tag-only
    removal (no members named) leaves ``apk_packages`` untouched, as
    documented."""
    host = SimulatedHost(
        name="h",
        apk_explicit_packages=[_world("build-deps"), _world("curl")],
        apk_packages={"gcc": [""]},
    )
    await send_command(host, ApkVirtualCommand(tag="build-deps", present=False))
    assert host.apk_explicit_packages == [_world("curl")]
    assert host.apk_packages == {"gcc": [""]}


async def test_apk_virtual_end_to_end_create_then_noop():
    """Through run_prepare/run_apply: the create executes under sudo and
    renders in the log; a second prepare sees the tag in the world and plans no
    change (the fresh per-step fact cache observes the mutation)."""

    def create_deploy(host):
        yield op(
            apk.virtual,
            name="Create build-deps",
            tag="build-deps",
            packages=("gcc", "musl-dev"),
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], create_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        ApkVirtualCommand(tag="build-deps", packages=("gcc", "musl-dev"), present=True),
    )
    assert "$ sudo apk add -t build-deps gcc musl-dev" in format_log(report, show_commands=True)
    assert host.apk_explicit_packages == [_world("build-deps")]
    # A second prepare sees the tag in the world: no change.
    _runtimes, plans2 = await run_prepare([host], create_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "virtual package build-deps already present"


async def test_apk_virtual_end_to_end_create_then_remove_cycle():
    """A create step then a remove step in one deploy: prepare plans both as
    changes (nothing is applied yet, so both compare against the same
    pre-deployment world), while apply creates on the first step and the fresh
    per-step cache lets the second see the tag present and remove it."""

    def cycle_deploy(host):
        yield op(
            apk.virtual,
            name="Create build-deps",
            tag="build-deps",
            packages=("gcc",),
            sudo=True,
        )
        yield op(
            apk.virtual,
            name="Remove build-deps",
            tag="build-deps",
            present=False,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], cycle_deploy)
    # Prepare sends nothing and reuses one fact cache: the world stays empty, so
    # the create is a change and the remove (tag absent) is planned unchanged.
    assert plans["h"][0].changed
    assert not plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    create_entry, remove_entry = report.log
    assert create_entry.changed
    # Apply recreates the cache per step: the create ran, so the remove step now
    # sees the tag present and removes it.
    assert remove_entry.changed
    assert "$ sudo apk del build-deps" in format_log(report, show_commands=True)
    assert host.apk_explicit_packages == []


async def test_apk_virtual_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the create is planned as a change but
    there is no apply report, so nothing runs on the host."""

    def create_deploy(host):
        yield op(
            apk.virtual,
            name="Create build-deps",
            tag="build-deps",
            packages=("gcc",),
            sudo=True,
        )

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Alpine", "connection": {}}],
        create_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.commands == (
        ApkVirtualCommand(tag="build-deps", packages=("gcc",), present=True),
    )
    # Nothing ran: the dry run sent no command.
    assert host.apk_explicit_packages == []


async def test_apk_hold_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    strips the ``name``/``sudo``/``su`` meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in apk.hold(
            ctx, packages=("curl",), version="1.0-r0", future_flag=True
        )
    ]
    assert commands == [ApkHoldCommand(packages=("curl=1.0-r0",), present=True)]


async def test_apk_hold_seam_pins_name_to_constraint():
    """``send_command`` maps the hold descriptor onto the seam: each spec's
    bare name and constraint land in ``apk_held_packages`` as an
    ``ApkPackageVersion`` entry -- exactly as the fact parses the world
    line the real command writes, the constraint kept as the ``version``."""
    host = SimulatedHost(name="h")
    await send_command(
        host, ApkHoldCommand(packages=("curl=8.14.0-r0", "nginx~1.2"), present=True)
    )
    assert host.apk_held_packages == [
        _held("curl", "=8.14.0-r0"),
        _held("nginx", "~1.2"),
    ]


async def test_apk_unhold_seam_drops_the_pin():
    """The unhold descriptor removes the bare names' entries from
    ``apk_held_packages``;
    an absent name is tolerated and the installed versions are untouched."""
    host = SimulatedHost(
        name="h",
        apk_held_packages=[_held("curl", "=8.14.0-r0"), _held("nginx", "=1.2.3-r0")],
        apk_packages={"curl": ["8.14.0-r0"]},
    )
    await send_command(host, ApkHoldCommand(packages=("curl", "ghost"), present=False))
    assert host.apk_held_packages == [_held("nginx", "=1.2.3-r0")]
    assert host.apk_packages == {"curl": ["8.14.0-r0"]}


async def test_apk_hold_end_to_end_hold_then_noop():
    """Through run_prepare/run_apply: the hold executes under sudo and renders
    in the log; a second prepare sees the pin in the world and plans no change
    (the fresh per-step fact cache observes the mutation)."""

    def hold_deploy(host):
        yield op(
            apk.hold,
            name="Hold curl",
            packages=("curl",),
            version="8.14.0-r0",
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], hold_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        ApkHoldCommand(packages=("curl=8.14.0-r0",), present=True),
    )
    assert "$ sudo apk add curl=8.14.0-r0" in format_log(report, show_commands=True)
    assert host.apk_held_packages == [_held("curl", "=8.14.0-r0")]
    # A second prepare sees the pin: no change.
    _runtimes, plans2 = await run_prepare([host], hold_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages held"


async def test_apk_hold_end_to_end_hold_then_unhold_cycle():
    """A hold step then an unhold step in one deploy: prepare plans the hold as
    a change and the unhold as none (nothing is applied yet, so the world is
    still unpinned), while apply pins on the first step and the fresh per-step
    cache lets the second see the pin and release it."""

    def cycle_deploy(host):
        yield op(
            apk.hold,
            name="Hold curl",
            packages=("curl",),
            version="8.14.0-r0",
            sudo=True,
        )
        yield op(
            apk.hold,
            name="Unhold curl",
            packages=("curl",),
            present=False,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], cycle_deploy)
    # Prepare sends nothing and reuses one fact cache: the world stays
    # unpinned, so the hold is a change and the unhold (nothing held) is not.
    assert plans["h"][0].changed
    assert not plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    hold_entry, unhold_entry = report.log
    assert hold_entry.changed
    assert hold_entry.commands == (
        ApkHoldCommand(packages=("curl=8.14.0-r0",), present=True),
    )
    # Apply recreates the cache per step: the hold ran, so the unhold step now
    # sees the pin and releases it.
    assert unhold_entry.changed
    assert unhold_entry.commands == (
        ApkHoldCommand(packages=("curl",), present=False),
    )
    assert host.apk_held_packages == []


async def test_apk_hold_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the hold is planned as a change but
    there is no apply report, so nothing runs on the host."""

    def hold_deploy(host):
        yield op(
            apk.hold,
            name="Hold curl",
            packages=("curl",),
            version="8.14.0-r0",
            sudo=True,
        )

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Alpine", "connection": {}}],
        hold_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.commands == (
        ApkHoldCommand(packages=("curl=8.14.0-r0",), present=True),
    )
    # Nothing ran: the dry run sent no command.
    assert host.apk_held_packages == []


async def test_apk_autoremovable_reads_the_seam():
    """When the host carries the ``apk_autoremovable`` seam, the fact reads
    it verbatim and never shells out."""
    host = SimulatedHost(
        name="h",
        apk_autoremovable=[
            {"name": "curl", "version": "8.14.0-r0"},
            {"name": "zlib", "version": "1.2.11-r1"},
        ],
    )
    assert await ApkAutoremovablePackages.process(host) == [
        {"name": "curl", "version": "8.14.0-r0"},
        {"name": "zlib", "version": "1.2.11-r1"},
    ]


async def test_apk_autoremovable_seam_copies_the_list():
    """The seam read returns fresh dicts so a caller mutating the list, or an
    entry in it, cannot reach into the simulated state."""
    host = SimulatedHost(name="h", apk_autoremovable=[{"name": "curl", "version": "8.14.0-r0"}])
    first = await ApkAutoremovablePackages.process(host)
    first.append({"name": "poison", "version": "0-r0"})
    first[0]["version"] = "poisoned"
    assert host.apk_autoremovable == [{"name": "curl", "version": "8.14.0-r0"}]


async def test_apk_autoremovable_gather_fact_fans_out_over_hosts():
    """``gather_fact`` runs the fact's ``process`` concurrently across the
    inventory and returns a host-name-keyed mapping."""
    hosts = [
        SimulatedHost(name="a", apk_autoremovable=[{"name": "curl", "version": "8.14.0-r0"}]),
        SimulatedHost(name="b", apk_autoremovable=[]),
        SimulatedHost(
            name="c",
            apk_autoremovable=[
                {"name": "openssl", "version": "3.3.1-r0"},
                {"name": "zlib", "version": "1.2.11-r1"},
            ],
        ),
    ]
    result = await gather_fact(hosts, ApkAutoremovablePackages)
    assert result == {
        "a": [{"name": "curl", "version": "8.14.0-r0"}],
        "b": [],
        "c": [
            {"name": "openssl", "version": "3.3.1-r0"},
            {"name": "zlib", "version": "1.2.11-r1"},
        ],
    }


async def test_apk_autoremove_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; ``op()`` already
    strips the ``name``/``sudo``/``su`` meta-parameters, the rest is
    ignored -- including apt's ``wait_for_lock``, which apk deliberately
    does not offer."""
    host = SimulatedHost(
        name="h", apk_autoremovable=[{"name": "curl", "version": "8.14.0-r0"}]
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in apk.autoremove(ctx, wait_for_lock=60, future_flag=True)
    ]
    assert commands == [ApkPurgeCommand()]


async def test_apk_autoremove_seam_clears_the_fact_and_pops_installed():
    """``send_command`` maps the purge descriptor onto the seam: every
    ``apk_autoremovable`` entry's name is popped from ``apk_packages`` (so
    ``ApkInstalledPackages`` no longer reports it) and the fact itself is cleared (so
    a repeat purge reads empty)."""
    host = SimulatedHost(
        name="h",
        apk_autoremovable=[
            {"name": "curl", "version": "8.14.0-r0"},
            {"name": "zlib", "version": "1.2.11-r1"},
        ],
        apk_packages={
            "curl": ["8.14.0-r0"],
            "zlib": ["1.2.11-r1"],
            "busybox": ["1.36.1-r29"],
        },
    )
    await send_command(host, ApkPurgeCommand())
    assert host.apk_autoremovable == []
    assert host.apk_packages == {"busybox": ["1.36.1-r29"]}


async def test_apk_autoremove_seam_leaves_world_and_holds_untouched():
    """An orphan is by definition not a world entry, and a held package
    carries a version constraint in the world so it is never an orphan: the
    purge mutator therefore does not touch ``apk_explicit_packages`` or
    ``apk_held_packages``."""
    host = SimulatedHost(
        name="h",
        apk_autoremovable=[{"name": "orphan", "version": "1.0-r0"}],
        apk_packages={"orphan": ["1.0-r0"], "curl": ["8.14.0-r0"]},
        apk_explicit_packages=["busybox", "curl"],
        apk_held_packages=[_held("curl", "=8.14.0-r0")],
    )
    await send_command(host, ApkPurgeCommand())
    assert host.apk_explicit_packages == ["busybox", "curl"]
    assert host.apk_held_packages == [_held("curl", "=8.14.0-r0")]
    assert host.apk_packages == {"curl": ["8.14.0-r0"]}


async def test_apk_autoremove_end_to_end_purge_then_noop():
    """Through run_prepare/run_apply: the purge executes under sudo and
    renders in the log; a second prepare sees an empty ``ApkAutoremovablePackages``
    and plans no change (the fresh per-step fact cache observes the
    mutation)."""

    def autoremove_deploy(host):
        yield op(apk.autoremove, name="Purge orphans", sudo=True)

    host = SimulatedHost(
        name="h",
        apk_autoremovable=[
            {"name": "curl", "version": "8.14.0-r0"},
            {"name": "zlib", "version": "1.2.11-r1"},
        ],
        apk_packages={
            "curl": ["8.14.0-r0"],
            "zlib": ["1.2.11-r1"],
            "busybox": ["1.36.1-r29"],
        },
    )
    runtimes, plans = await run_prepare([host], autoremove_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (ApkPurgeCommand(),)
    assert "$ sudo apk add --purge" in format_log(report, show_commands=True)
    assert host.apk_autoremovable == []
    assert host.apk_packages == {"busybox": ["1.36.1-r29"]}
    # A second prepare sees nothing to purge.
    _runtimes, plans2 = await run_prepare([host], autoremove_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "no purgable packages"


async def test_apk_autoremove_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the purge is planned as a change
    but nothing runs on the host, so the seam still names the orphans."""

    def autoremove_deploy(host):
        yield op(apk.autoremove, name="Purge orphans", sudo=True)

    host = SimulatedHost(
        name="h",
        apk_autoremovable=[{"name": "curl", "version": "8.14.0-r0"}],
        apk_packages={"curl": ["8.14.0-r0"]},
    )
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Alpine", "connection": {}}],
        autoremove_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.commands == (ApkPurgeCommand(),)
    # Nothing ran: the dry run sent no command.
    assert host.apk_autoremovable == [{"name": "curl", "version": "8.14.0-r0"}]
    assert host.apk_packages == {"curl": ["8.14.0-r0"]}


MAIN_URL = "https://dl-cdn.alpinelinux.org/alpine/v3.19/main"


COMMUNITY_URL = "https://dl-cdn.alpinelinux.org/alpine/v3.19/community"


TESTING_URL = "https://dl-cdn.alpinelinux.org/alpine/edge/testing"


TESTING_LINE = f"@testing {TESTING_URL}"


REPOS_PATH = ApkRepositories.PATH


REPO_SPOOL = _repo_spool_path(REPOS_PATH)


REPO_SPOOL_DIR = REPO_SPOOL.rsplit("/", 1)[0]


REPO_INSTALL_INNER = (
    f"mkdir -p /etc/apk && cp {REPO_SPOOL} {REPOS_PATH} && "
    f"chmod 0644 {REPOS_PATH} && rm -rf {REPO_SPOOL_DIR}"
)


def test_apk_repo_descriptors_render_the_spool_and_install_pair():
    """The write is the family ``apt.repo`` shows: an unprivileged scp of the
    transformed text to the ``/tmp`` spool, then the elevated ``sh -c`` install
    overlaying the protected file. The ``echo >>`` append and the ``sed -i``
    delete the in-place form rendered are gone with the conversion."""
    upload = ApkRepoUploadCommand(content=f"{COMMUNITY_URL}\n", dest=REPO_SPOOL)
    assert str(upload) == f"scp <apk repositories> -> {REPO_SPOOL}"
    # Transfers ride the connection's scp channel as the login user, so no
    # escalator ever prefixes the scp line.
    assert command_shell(upload) == f"scp <apk repositories> -> {REPO_SPOOL}"
    assert command_shell(upload, sudo=True) == f"scp <apk repositories> -> {REPO_SPOOL}"
    assert command_shell(upload, doas=True) == f"scp <apk repositories> -> {REPO_SPOOL}"
    install = ApkRepoInstallCommand(spool=REPO_SPOOL, dest=REPOS_PATH)
    # The outer shlex quoting escapes the inner script, so assert on the
    # recovered script, never a raw substring.
    assert install.shell() == f"sh -c {shlex.quote(REPO_INSTALL_INNER)}"
    assert shlex.split(install.shell())[2] == REPO_INSTALL_INNER
    # Elevation covers the whole wrapper, and so every step of the ``&&`` chain
    # inside it (a bare prefix would root only the ``mkdir`` and leave the
    # cleanup unprivileged). Stock Alpine ships no sudo, hence ``doas``.
    assert command_shell(install, doas=True) == f"doas -n {install.shell()}"
    assert command_shell(install, sudo=True) == f"sudo {install.shell()}"
    assert command_shell(install, su=True) == f"su -c {shlex.quote(install.shell())}"


def test_apk_repo_spool_path_is_deterministic_per_dest():
    """The spool name is derived from the managed file's sha1: the same dest
    always maps to the same name (both deploy phases agree), a different dest
    never shares another's spool, and every path the install touches is
    quoted."""
    path = "/etc/apk repos/wei rd"
    spool = _repo_spool_path(path)
    assert spool == _repo_spool_path(path)
    assert spool.startswith("/tmp/reemote-apk-repo-")
    assert spool != REPO_SPOOL
    spool_dir = spool.rsplit("/", 1)[0]
    inner = shlex.split(ApkRepoInstallCommand(spool=spool, dest=path).shell())[2]
    assert inner.startswith("mkdir -p '/etc/apk repos' && ")
    assert f"cp {shlex.quote(spool)} {shlex.quote(path)} && " in inner
    assert f"chmod 0644 {shlex.quote(path)} && rm -rf {shlex.quote(spool_dir)}" in inner


REPOS_CONTENT = f"# Alpine repositories\n{MAIN_URL}\n{TESTING_LINE}\n"


async def test_apk_repositories_file_fact_reads_the_simulated_seam():
    """A SimulatedHost holds the file's bytes in ``remote_files``; the fact
    decodes them back verbatim -- comment, blank lines and tagged line
    included, none of which ``ApkRepositories`` reports -- and an absent path
    reads as None."""
    host = SimulatedHost(
        name="h", remote_files={REPOS_PATH: REPOS_CONTENT.encode()}
    )
    assert await ApkRepositoriesFile.process(host, REPOS_PATH) == REPOS_CONTENT
    assert await ApkRepositoriesFile.process(host, "/etc/apk/absent") is None


def test_apk_repo_add_transform_is_pure_and_idempotent():
    """``_add_repo_line`` appends exactly once: an absent file becomes the
    single line, a file whose text already carries a matching line comes back
    verbatim (the shared contains-match semantics -- a comment naming the URL
    counts), and re-applying the transform to its own result changes nothing."""
    assert _add_repo_line(None, COMMUNITY_URL) == f"{COMMUNITY_URL}\n"
    assert _add_repo_line("", COMMUNITY_URL) == f"{COMMUNITY_URL}\n"
    new = _add_repo_line(f"{MAIN_URL}\n", COMMUNITY_URL)
    assert new == f"{MAIN_URL}\n{COMMUNITY_URL}\n"
    assert _add_repo_line(new, COMMUNITY_URL) == new
    assert _add_repo_line(f"{MAIN_URL}\n{COMMUNITY_URL} # partner\n", COMMUNITY_URL) == (
        f"{MAIN_URL}\n{COMMUNITY_URL} # partner\n"
    )
    # Content with no trailing newline gains its separator before the line.
    assert _add_repo_line("# note", COMMUNITY_URL) == f"# note\n{COMMUNITY_URL}\n"


def test_apk_repo_remove_transform_keeps_other_lines():
    """``_remove_repo_line`` deletes exactly the lines the append would have
    skipped (the same anchored, escaped pattern), keeps the rest of the file
    and its newline style, and is a fixpoint on an absent or unmatched file.
    The contains match is the sed caveat carried over: removing a bare URL
    also drops a tagged line carrying it."""
    assert _remove_repo_line(
        f"{MAIN_URL}\n{COMMUNITY_URL} # partner\n", COMMUNITY_URL
    ) == f"{MAIN_URL}\n"
    # Deleting the only line leaves an empty file, not a lone newline.
    assert _remove_repo_line(f"{COMMUNITY_URL}\n", COMMUNITY_URL) == ""
    assert _remove_repo_line(None, COMMUNITY_URL) == ""
    assert _remove_repo_line("", COMMUNITY_URL) == ""
    assert _remove_repo_line(f"{MAIN_URL}\n", COMMUNITY_URL) == f"{MAIN_URL}\n"
    # A file with no trailing newline stays without one.
    assert _remove_repo_line(f"{MAIN_URL}\n{COMMUNITY_URL}", COMMUNITY_URL) == MAIN_URL
    # ... and the tagged variant of a removed bare URL goes with it.
    assert _remove_repo_line(f"{TESTING_LINE}\n", TESTING_URL) == ""


async def test_apk_repository_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    strips the ``name``/escalation meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in apk.repository(ctx, src=COMMUNITY_URL, future_flag=True)
    ]
    assert commands == [
        ApkRepoUploadCommand(content=f"{COMMUNITY_URL}\n", dest=REPO_SPOOL),
        ApkRepoInstallCommand(spool=REPO_SPOOL, dest=REPOS_PATH),
    ]


async def test_apk_repo_seam_spool_then_install():
    """``send_command`` writes the spool bytes with the transfer -- nothing at
    the managed path yet, no repository entry yet -- then the install moves
    them onto the file, drops the spool and refreshes existence, stats and the
    parsed ``apk_repositories`` seam."""
    host = SimulatedHost(name="h")
    await send_command(
        host, ApkRepoUploadCommand(content=f"{TESTING_LINE}\n", dest=REPO_SPOOL)
    )
    assert host.remote_files[REPO_SPOOL] == f"{TESTING_LINE}\n".encode()
    assert REPOS_PATH not in host.remote_files
    assert host.apk_repositories == []
    await send_command(
        host, ApkRepoInstallCommand(spool=REPO_SPOOL, dest=REPOS_PATH)
    )
    assert REPO_SPOOL not in host.remote_files
    assert host.remote_files[REPOS_PATH] == f"{TESTING_LINE}\n".encode()
    assert REPOS_PATH in host.existing_files
    assert host.file_stats[REPOS_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(f"{TESTING_LINE}\n"),
    }
    # The tagged line lands as its parsed entry (tag without the ``@``), so a
    # repeat ``apk.repository`` of the same line is a no-op.
    assert host.apk_repositories == [_repository(TESTING_URL, "testing")]


async def test_apk_repo_seam_install_replaces_previous_entries():
    """The seam refresh is content-based, not append-only: the entries the
    previous file text parsed into go and the new text's are kept once, so a
    repeat install never duplicates a repository -- the ``cp`` overlay's
    semantics, and what a removal that empties the file reports."""
    host = SimulatedHost(
        name="h",
        apk_repositories=[_repository(MAIN_URL), _repository(COMMUNITY_URL)],
        remote_files={REPOS_PATH: f"{MAIN_URL}\n{COMMUNITY_URL}\n".encode()},
    )
    for _ in range(2):
        await send_command(
            host, ApkRepoUploadCommand(content=f"{MAIN_URL}\n", dest=REPO_SPOOL)
        )
        await send_command(
            host, ApkRepoInstallCommand(spool=REPO_SPOOL, dest=REPOS_PATH)
        )
        assert host.remote_files[REPOS_PATH] == f"{MAIN_URL}\n".encode()
        assert host.apk_repositories == [_repository(MAIN_URL)]
    # An install that empties the managed file leaves it empty, not absent.
    await send_command(host, ApkRepoUploadCommand(content="", dest=REPO_SPOOL))
    await send_command(
        host, ApkRepoInstallCommand(spool=REPO_SPOOL, dest=REPOS_PATH)
    )
    assert host.remote_files[REPOS_PATH] == b""
    assert host.apk_repositories == []


async def test_apk_repo_seam_install_without_its_spool():
    """The install of an absent spool (a skipped or failed transfer) leaves
    every seam as it was -- the paired ``apt.key``/``apt.sources_file``
    mutators' tolerance."""
    host = SimulatedHost(name="h", apk_repositories=[_repository(COMMUNITY_URL)])
    await send_command(
        host, ApkRepoInstallCommand(spool=REPO_SPOOL, dest=REPOS_PATH)
    )
    assert REPOS_PATH not in host.remote_files
    assert REPOS_PATH not in host.existing_files
    assert host.apk_repositories == [_repository(COMMUNITY_URL)]


async def test_apk_repository_end_to_end_add_then_noop_under_doas():
    """Through run_prepare/run_apply: the transformed text is spooled by scp
    and installed under doas -- two privilege levels in one request, both
    rendered in the log -- and a second prepare sees the entry in the fact and
    plans no change (the fresh per-step fact cache observes the install)."""

    def add_deploy(host):
        yield op(
            apk.repository,
            name="Enable the community repository",
            src=COMMUNITY_URL,
            doas=True,
        )

    host = SimulatedHost(name="h", apk_repositories=[_repository(MAIN_URL)])
    runtimes, plans = await run_prepare([host], add_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    upload = ApkRepoUploadCommand(content=f"{COMMUNITY_URL}\n", dest=REPO_SPOOL)
    install = ApkRepoInstallCommand(spool=REPO_SPOOL, dest=REPOS_PATH)
    assert entry.commands == (upload, install)
    log = format_log(report, show_commands=True)
    # The transfer rides unprivileged scp; only the install elevates.
    assert f"    $ scp <apk repositories> -> {REPO_SPOOL}" in log
    assert f"    $ doas -n {install.shell()}" in log
    assert REPO_SPOOL not in host.remote_files  # the install cleaned it up
    assert host.remote_files[REPOS_PATH] == f"{COMMUNITY_URL}\n".encode()
    assert host.apk_repositories == [_repository(MAIN_URL), _repository(COMMUNITY_URL)]
    # A second prepare sees the repository configured: no change.
    _runtimes, plans2 = await run_prepare([host], add_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == f'apk repo "{COMMUNITY_URL}" exists'


async def test_apk_repository_repeat_add_in_one_deploy_apply_noop():
    """Two identical adds: the prepare plan shows both changed (its fact cache
    persists across steps), but the apply log shows the second as a no-op --
    the per-step fresh cache sees the entry the first pair installed, so the
    repositories file never grows a duplicate line."""

    def add_deploy(host):
        yield op(apk.repository, name="add once", src=COMMUNITY_URL, doas=True)
        yield op(apk.repository, name="add twice", src=COMMUNITY_URL, doas=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], add_deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == f'apk repo "{COMMUNITY_URL}" exists'
    assert host.remote_files[REPOS_PATH] == f"{COMMUNITY_URL}\n".encode()
    assert host.apk_repositories == [_repository(COMMUNITY_URL)]


async def test_apk_repository_end_to_end_add_then_remove_cycle():
    """An add step then a remove step in one deploy: prepare plans the add
    as a change and the remove unchanged (nothing applied yet, the entry
    absent), while apply adds on the first step and the fresh per-step
    cache lets the second see the entry present and remove it -- emptying the
    file through a ``content=""`` spool, the legitimate payload the in-place
    sed left behind."""

    def cycle_deploy(host):
        yield op(
            apk.repository, name="Add community", src=COMMUNITY_URL, doas=True
        )
        yield op(
            apk.repository,
            name="Remove community",
            src=COMMUNITY_URL,
            present=False,
            doas=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], cycle_deploy)
    assert plans["h"][0].changed
    assert not plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    add_entry, remove_entry = report.log
    assert add_entry.changed
    assert remove_entry.changed
    assert remove_entry.commands == (
        ApkRepoUploadCommand(content="", dest=REPO_SPOOL),
        ApkRepoInstallCommand(spool=REPO_SPOOL, dest=REPOS_PATH),
    )
    assert host.apk_repositories == []
    assert host.remote_files[REPOS_PATH] == b""


async def test_apk_repository_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the spool/install pair is planned as
    a change but nothing runs, so neither the spool nor the repositories file
    ever appears."""

    def add_deploy(host):
        yield op(
            apk.repository, name="Add community", src=COMMUNITY_URL, doas=True
        )

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Alpine", "connection": {}}],
        add_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.commands == (
        ApkRepoUploadCommand(content=f"{COMMUNITY_URL}\n", dest=REPO_SPOOL),
        ApkRepoInstallCommand(spool=REPO_SPOOL, dest=REPOS_PATH),
    )
    # Nothing ran: the dry run sent no command.
    assert host.apk_repositories == []
    assert host.remote_files == {}


async def test_apk_update_end_to_end_elevates_with_doas():
    def update_deploy(host):
        yield op(apk.update, name="Refresh indexes", doas=True)

    host = SimulatedHost(name="h", family="Alpine")
    _runtimes, plans = await run_prepare([host], update_deploy)
    assert plans["h"][0].commands == (ApkUpdateCommand(),)
    report = await run_apply(_runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (ApkUpdateCommand(),)
    assert "$ doas -n apk update" in format_log(report, show_commands=True)


async def test_apk_update_dry_run_does_not_send():
    def update_deploy(host):
        yield op(apk.update, name="Refresh indexes", doas=True)

    host = SimulatedHost(name="h", family="Alpine")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Alpine", "connection": {}}],
        update_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].commands == (ApkUpdateCommand(),)


UPGRADE_PLAN_OUTPUT = """\
( 1/20) Upgrading curl (8.0.0-r0 -> 8.0.1-r0)
(2/20) Downgrading downgraded (2.0-r0 -> 1.0-r0)
(3/20) Installing new-package (1.2.3-r0)
(4/20) Removing old-package (1.0-r0)
(5/20) Purging orphan (0.9-r0)
(6/20) Replacing replacement (1.0-r0 -> 1.0-r1)
(7/20) Replacing same-version-replacement (1.0-r0)
(8/20) Reinstalling same (1.0-r0)
(9/20) Updating pinning curl@edge (8.0.1-r0)
OK: 10 MiB in 20 packages
"""


UPGRADE_PLAN_FACT = [
    _upgrade("curl", "upgrade", "8.0.0-r0", "8.0.1-r0"),
    _upgrade("curl@edge", "update_pinning", "8.0.1-r0", "8.0.1-r0"),
    _upgrade("downgraded", "downgrade", "2.0-r0", "1.0-r0"),
    _upgrade("new-package", "install", candidate="1.2.3-r0"),
    _upgrade("old-package", "remove", installed="1.0-r0"),
    _upgrade("orphan", "purge", installed="0.9-r0"),
    _upgrade("replacement", "replace", "1.0-r0", "1.0-r1"),
    _upgrade("same", "reinstall", "1.0-r0", "1.0-r0"),
    _upgrade("same-version-replacement", "replace", "1.0-r0", "1.0-r0"),
]


def test_apk_upgradable_is_exported_from_public_namespaces():
    assert reemote.ApkUpgradable is ApkUpgradable
    assert reemote.ApkPackageUpgrade is ApkPackageUpgrade
    assert apk.ApkUpgradable is ApkUpgradable
    assert apk.ApkPackageUpgrade is ApkPackageUpgrade


async def test_apk_upgradable_reads_and_copies_the_simulated_seam():
    assert await ApkUpgradable.process(SimulatedHost(name="h")) == []
    seeded = [_upgrade("curl", "upgrade", "8.0.0-r0", "8.0.1-r0")]
    host = SimulatedHost(name="h", apk_upgradable=seeded)
    result = await ApkUpgradable.process(host)
    assert result == seeded
    assert result is not seeded
    result[0]["candidate"] = "mutated"
    result.append(_upgrade("stray", "install", candidate="1.0-r0"))
    assert await ApkUpgradable.process(host) == seeded
    assert host.apk_upgradable == seeded
    assert await ApkUpgradable.process(SimulatedHost(name="h", apk_upgradable=[])) == []
    assert await ApkUpgradable.process(SimulatedHost(name="h", apk_upgradable=None)) is None


async def test_gather_fact_apk_upgradable_reads_simulated_seams():
    seeded = [_upgrade("curl", "upgrade", "8.0.0-r0", "8.0.1-r0")]
    host1 = SimulatedHost(name="web1", apk_upgradable=seeded)
    host2 = SimulatedHost(name="web2", apk_upgradable=None)
    assert await gather_fact([host1, host2], ApkUpgradable) == {
        "web1": seeded,
        "web2": None,
    }


async def test_gather_fact_apk_upgradable_forwards_arguments_over_canned_shells():
    host1 = CannedShellHost(UPGRADE_PLAN_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("OK: 0 B in 0 packages\n")
    host2.name = "web2"
    assert await gather_fact([host1, host2], ApkUpgradable, True, True, True) == {
        "web1": UPGRADE_PLAN_FACT,
        "web2": [],
    }
    expected = "apk upgrade --available --no-cache --no-scripts --simulate"
    assert host1.last_shell == expected
    assert host2.last_shell == expected


async def test_apk_system_upgrade_applies_pending_actions_to_installed_state():
    pending = [
        _upgrade("curl", "upgrade", "8.0.0-r0", "8.0.1-r0"),
        _upgrade("downgraded", "downgrade", "2.0-r0", "1.0-r0"),
        _upgrade("new-package", "install", candidate="1.2.3-r0"),
        _upgrade("old-package", "remove", installed="1.0-r0"),
        _upgrade("orphan", "purge", installed="0.9-r0"),
        _upgrade("replacement", "replace", "1.0-r0", "1.0-r1"),
        _upgrade("same", "reinstall", "1.0-r0", "1.0-r0"),
        _upgrade("curl@edge", "update_pinning", "8.0.1-r0", "8.0.1-r0"),
    ]
    host = SimulatedHost(
        name="h",
        apk_packages={
            "curl": ["8.0.0-r0"],
            "downgraded": ["2.0-r0"],
            "old-package": ["1.0-r0"],
            "orphan": ["0.9-r0"],
            "replacement": ["1.0-r0"],
            "same": ["1.0-r0"],
        },
        apk_upgradable=pending,
    )
    host.execute_command(ApkSystemUpgradeCommand())
    assert host.apk_packages == {
        "curl": ["8.0.1-r0"],
        "downgraded": ["1.0-r0"],
        "new-package": ["1.2.3-r0"],
        "replacement": ["1.0-r1"],
        "same": ["1.0-r0"],
    }
    assert host.apk_upgradable == []
    assert await ApkInstalledPackages.process(host) == [
        _installed("curl", "8.0.1-r0"),
        _installed("downgraded", "1.0-r0"),
        _installed("new-package", "1.2.3-r0"),
        _installed("replacement", "1.0-r1"),
        _installed("same", "1.0-r0"),
    ]


async def test_apk_upgrade_repeat_in_one_deploy_converges_under_doas():
    def upgrade_deploy(host):
        yield op(apk.upgrade, name="Upgrade system", doas=True)
        yield op(apk.upgrade, name="Re-run upgrade", doas=True)

    host = SimulatedHost(
        name="h",
        family="Alpine",
        apk_packages={"curl": ["8.0.0-r0"]},
        apk_upgradable=[_upgrade("curl", "upgrade", "8.0.0-r0", "8.0.1-r0")],
    )
    runtimes, plans = await run_prepare([host], upgrade_deploy)
    assert all(plan.changed for plan in plans["h"])
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert first.commands == (ApkSystemUpgradeCommand(),)
    assert not second.changed
    assert second.commands == ()
    assert second.reason == "apk upgrade skipped, no changes would be performed"
    assert "$ doas -n apk upgrade" in format_log(report, show_commands=True)
    assert host.apk_upgradable == []
    assert host.apk_packages == {"curl": ["8.0.1-r0"]}


async def test_apk_upgrade_dry_run_plans_without_clearing_pending_state():
    def upgrade_deploy(host):
        yield op(apk.upgrade, name="Upgrade system", doas=True)

    host = SimulatedHost(
        name="h",
        family="Alpine",
        apk_packages={"curl": ["8.0.0-r0"]},
        apk_upgradable=[_upgrade("curl", "upgrade", "8.0.0-r0", "8.0.1-r0")],
    )
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Alpine", "connection": {}}],
        upgrade_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].commands == (ApkSystemUpgradeCommand(),)
    assert host.apk_upgradable == [
        _upgrade("curl", "upgrade", "8.0.0-r0", "8.0.1-r0")
    ]
    assert host.apk_packages == {"curl": ["8.0.0-r0"]}


async def test_apk_update_absorbs_unknown_kwargs():
    """``apk.update`` absorbs unknown keyword arguments like other apk ops."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apk.update(ctx, future_flag=True)]
    assert commands == [ApkUpdateCommand()]
    assert ctx.changed
    assert ctx.reason == "apk update"


async def test_apk_upgrade_absorbs_unknown_kwargs():
    """``apk.upgrade`` absorbs unknown keyword arguments like other apk ops."""
    host = SimulatedHost(name="h", apk_upgradable=None)
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apk.upgrade(ctx, future_flag=True)]
    assert commands == [ApkSystemUpgradeCommand()]
    assert ctx.changed
    assert ctx.reason == "apk upgrade simulation failed, will run anyway"


# --- Virtual provides (``p:`` lines in /lib/apk/db/installed) ---------------------


class _VirtualApkShellHost(Host):
    """Canned ``apk list --installed`` / installed-DB provides answers."""

    def __init__(self, apk_list: str, provides_output: str):
        super().__init__(name="canned")
        self.apk_list = apk_list
        self.provides_output = provides_output
        self.shells: list[str] = []

    async def run_shell(self, shell: str) -> str:
        self.shells.append(shell)
        if shell == ApkInstalledPackages.COMMAND:
            return self.apk_list
        if shell == apk_module._ApkProvides.COMMAND:
            return self.provides_output
        raise AssertionError(f"unexpected shell: {shell}")


def _procps_host() -> _VirtualApkShellHost:
    # Alpine 3.25: ``procps`` is a virtual name provided by ``procps-ng``;
    # ``apk list --installed`` prints ``procps-ng`` (and ``util-linux``).
    return _VirtualApkShellHost(
        apk_list=(
            "procps-ng-4.0.7-r2 x86_64 {procps-ng} (GPL-2.0-or-later) [installed]\n"
            "util-linux-2.42.4-r3 x86_64 {util-linux} (GPL-2.0-or-later) [installed]\n"
        ),
        provides_output=(
            "#reemote-apk-provides\n"
            "procps-ng\t4.0.7-r2\tprocps=4.0.7-r2 cmd:ps=4.0.7-r2\n"
            "musl\t1.2.5-r0\tso:libc.musl-x86_64.so.1=1.2.5\n"
        ),
    )


def test_apk_provides_parse_reads_marked_rows_only():
    rows = apk_module._ApkProvides.parse(
        [
            "#reemote-apk-provides",
            "procps-ng\t4.0.7-r2\tprocps=4.0.7-r2 cmd:ps=4.0.7-r2 so:libc.musl=1.0 unversioned",
            "pkg\t1.0-r0\tcap-only",
            "badline",
            "\t1.0\tempty-provider",
        ]
    )
    assert rows == [
        {"capability": "cap-only", "name": "pkg", "version": ""},
        {"capability": "cmd:ps", "name": "procps-ng", "version": "4.0.7-r2"},
        {"capability": "procps", "name": "procps-ng", "version": "4.0.7-r2"},
        {"capability": "so:libc.musl", "name": "procps-ng", "version": "1.0"},
        {"capability": "unversioned", "name": "procps-ng", "version": ""},
    ]
    assert apk_module._ApkProvides.parse([]) == []
    assert apk_module._ApkProvides.parse(["procps-ng\t4.0.7-r2\tprocps=4.0.7-r2"]) == []


async def test_apk_provides_process_canned_mismatch_and_simulated_seam():
    canned = Host(name="canned")

    async def fixed_stdout(shell: str) -> str:
        canned.last_shell = shell
        return "procps=4.0.7-r2\n"

    canned.run_shell = fixed_stdout  # type: ignore[method-assign]
    assert await apk_module._ApkProvides.process(canned) == []

    host = SimulatedHost(
        name="h",
        apk_provides=[
            {"capability": "cap-b", "name": "pkg", "version": "2"},
            {"capability": "cap-a", "name": "pkg"},
        ],
    )
    rows = await apk_module._ApkProvides.process(host)
    assert rows == [
        {"capability": "cap-a", "name": "pkg", "version": ""},
        {"capability": "cap-b", "name": "pkg", "version": "2"},
    ]
    rows[0]["version"] = "mutated"
    assert "version" not in host.apk_provides[1]


async def test_apk_packages_virtual_provide_converges_alpine_procps():
    host = _procps_host()
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in apk.packages(ctx, packages=("util-linux", "procps"))
    ]
    assert not ctx.changed
    assert ctx.reason == "all packages present"
    assert commands == []
    assert host.shells.count(apk_module._ApkProvides.COMMAND) == 1


async def test_apk_packages_skips_provides_read_when_real_names_cover_all():
    host = _procps_host()
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apk.packages(ctx, packages=("util-linux",))]
    assert not ctx.changed
    assert commands == []
    assert apk_module._ApkProvides.COMMAND not in host.shells


@pytest.mark.parametrize(
    ("spec", "provides_version", "converged"),
    [
        ("procps=4.0.7-r2", "4.0.7-r2", True),
        ("procps=4.0.6-r2", "4.0.7-r2", False),
        ("procps=4.0.7-r2", "", False),
        ("procps=4.0.*", "4.0.7-r2", True),
    ],
)
async def test_apk_packages_pinned_virtual_spec_matches_provide_version(
    spec, provides_version, converged
):
    host = SimulatedHost(
        name="h",
        apk_packages={"procps-ng": ["4.0.7-r2"]},
        apk_provides=[
            {"capability": "procps", "name": "procps-ng", "version": provides_version}
        ],
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apk.packages(ctx, packages=(spec,))]
    assert ctx.changed is not converged
    expected = [] if converged else [ApkInstallCommand(packages=(spec,))]
    assert commands == expected


async def test_apk_packages_unprovided_virtual_still_installs():
    host = _procps_host()
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in apk.packages(ctx, packages=("util-linux", "procps-missing"))
    ]
    assert ctx.changed
    assert commands == [ApkInstallCommand(packages=("procps-missing",))]


async def test_apk_packages_remove_virtual_removes_providers_once():
    host = SimulatedHost(
        name="h",
        apk_packages={"procps-ng": ["4.0.7-r2"]},
        apk_provides=[
            {"capability": "procps", "name": "procps-ng", "version": "4.0.7-r2"},
            {"capability": "other-cap", "name": "procps-ng", "version": ""},
        ],
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in apk.packages(
            ctx,
            packages=("procps", "other-cap", "absent-cap"),
            present=False,
        )
    ]
    assert ctx.changed
    assert commands == [ApkRemoveCommand(packages=("procps-ng",))]


def test_apk_provides_is_private():
    assert "_ApkProvides" not in apk_module.__all__
    assert "_ApkProvide" not in apk_module.__all__
    assert not hasattr(apk, "_ApkProvides")
