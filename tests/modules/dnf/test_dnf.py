# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Tests for the dnf module: its facts and the operations layer.

The fixture-expressible behaviour of the dnf facts and operations --
command/output parsing, yielded commands, quoting, no-op branches and
validation errors -- lives in the YAML fixtures under
``tests/fixtures/modules/dnf``. This module keeps the pytest coverage the
fixture harness does not model: ``SimulatedHost`` seams and copy-on-read
semantics, ``gather_fact`` fan-out, ``send_command`` seam mutators, pure
private helpers, structural descriptor and export checks, unknown
``**kwargs`` absorption, and multi-step ``run`` / dry-run / determinism
convergence. It also covers general library properties: inventory and
host validation, meta parameters (``sudo``/``su``/``doas``), fact caching
(4.4), sequential "act, then read" apply semantics (8.2/9), cross-host
lockstep (8.2), --dry behaviour (8.1) and determinism checking (11.1).
"""

import asyncio
import copy
import hashlib
import io
import shlex
import subprocess
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace

import pytest

from reemote.core import FactCache, OpContext, OperationRequest, Privilege, op
from reemote.drivers import (
    DeterminismError,
    command_shell,
    format_log,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import (
    CommandError,
    CommandNotFoundError,
    Host,
    InventoryError,
    validate_inventory,
)
from reemote.modules import dnf, files
from reemote.modules.dnf.dnf import (
    DnfAvailableGroups,
    DnfCleanCommand,
    DnfDisabledModules,
    DnfDowngradeCommand,
    DnfEnabledModules,
    DnfGroupInstallCommand,
    DnfGroupMarkRemoveCommand,
    DnfGroupRemoveCommand,
    DnfGroups,
    DnfInstallCommand,
    DnfInstalledModules,
    DnfKeyImportCommand,
    DnfKeyRemoveCommand,
    DnfKeyUploadCommand,
    DnfMakecacheCommand,
    DnfModuleDisableCommand,
    DnfModuleEnableCommand,
    DnfPackages,
    DnfPackageUpgrade,
    DnfRemoveCommand,
    DnfRepoFile,
    DnfRepoInstallCommand,
    DnfRepoList,
    DnfRepositories,
    DnfRepoUploadCommand,
    DnfUpdateCommand,
    DnfUpgradable,
    RpmGpgKeys,
    RpmInstallCommand,
    RpmPackage,
    RpmProvides,
    _is_version_glob,
    _key_spool_path,
    _normalize_group_types,
    _pin_satisfied_by,
    _pin_satisfied_by_any,
    _repo_spool_path,
    _rpmvercmp,
    _sort_rpm_versions,
)
from reemote.modules.files.files import FileCommand, FileLink, LinkCommand
from tests.simulated_host import SimulatedHost


class ScriptedShellHost(Host):
    """Answers ``run_shell`` by matching substrings of the shell, recording
    every call.

    An operation that reads several facts needs a different reply per query --
    and a test that asserts which queries were issued and how often needs the
    recorded shells.
    """

    def __init__(self, script: dict[str, str]):
        super().__init__(name="scripted")
        self.script = script
        self.shells: list[str] = []

    async def run_shell(self, shell: str) -> str:
        self.shells.append(shell)
        for needle, stdout in self.script.items():
            if needle in shell:
                return stdout
        return ""


def _module_entries(modules: dict[str, str]) -> list[dict[str, str]]:
    """Adapt a documented name->stream mapping to sorted ``DnfModule`` entries.

    Keeps the baseline's documented dict fixtures verbatim while the facts return
    the shared TypedDict entry list.
    """
    return [
        {"name": name, "stream": stream} for name, stream in sorted(modules.items())
    ]


def _group_entries(names: list[str]) -> list[dict[str, str]]:
    """Adapt documented group names to sorted ``DnfGroup`` entries."""
    return [{"name": name} for name in sorted(names)]


async def test_dnf_packages_seam_read_is_a_sorted_copy():
    """The seam answer is sorted and copy-on-read: mutating the returned
    entries (or their versions lists) never touches simulated state."""
    host = SimulatedHost(
        name="h", packages={"vim": ["9.0"], "nginx": ["1.24.0", "1.20.0"]}
    )
    result = await DnfPackages.process(host)
    assert result == [
        {"name": "nginx", "versions": ["1.20.0", "1.24.0"]},
        {"name": "vim", "versions": ["9.0"]},
    ]
    result[0]["versions"].append("mutated")
    result.append({"name": "mutated", "versions": []})
    assert host.packages == {"vim": ["9.0"], "nginx": ["1.24.0", "1.20.0"]}


def test_dnf_rpm_version_ordering_matches_rpm_semantics():
    assert _sort_rpm_versions(
        [
            "1.10.0",
            "1.9.0",
            "1.0^git",
            "1.0",
            "1.0a",
            "1.0~rc1",
            "2.0-10",
            "2.0-2",
            "1:0.1",
        ]
    ) == [
        "1.0~rc1",
        "1.0",
        "1.0a",
        "1.0^git",
        "1.9.0",
        "1.10.0",
        "2.0-2",
        "2.0-10",
        "1:0.1",
    ]
    assert _rpmvercmp("1.0^git", "1.0a") > 0
    assert _rpmvercmp("1.0a", "1.0^git") < 0


def test_dnf_upgradable_command_normalizes_exit_100_but_preserves_errors():
    """The shell wrapper treats dnf's "updates available" status as success."""
    available = subprocess.run(
        [
            "sh",
            "-c",
            "dnf() { printf 'git.x86_64 2.0-1.el9 updates\\n'; return 100; }; "
            + DnfUpgradable.COMMAND,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert available.returncode == 0
    assert available.stdout == "git.x86_64 2.0-1.el9 updates\n"

    failed = subprocess.run(
        ["sh", "-c", "dnf() { return 1; }; " + DnfUpgradable.COMMAND],
        capture_output=True,
        text=True,
        check=False,
    )
    assert failed.returncode == 1


async def test_dnf_upgradable_seam_defaults_empty_and_returns_a_sorted_copy():
    host = SimulatedHost(name="h")
    assert await DnfUpgradable.process(host) == []
    host.dnf_upgradable = [
        {"name": "vim", "installed": "9.0", "candidate": "9.1"},
        {"name": "git", "installed": "1.0", "candidate": "2.0"},
    ]
    result = await DnfUpgradable.process(host)
    assert [entry["name"] for entry in result] == ["git", "vim"]
    result[0]["candidate"] = "mutated"
    assert host.dnf_upgradable[1]["candidate"] == "2.0"


async def test_gather_fact_dnf_upgradable_returns_host_aligned_rows():
    hosts = [
        SimulatedHost(
            name="web1",
            dnf_upgradable=[
                {"name": "git", "installed": "1.0", "candidate": "2.0"}
            ],
        ),
        SimulatedHost(name="web2"),
    ]
    assert await gather_fact(hosts, DnfUpgradable) == {
        "web1": [{"name": "git", "installed": "1.0", "candidate": "2.0"}],
        "web2": [],
    }


# The example result from the baseline ``dnf.DnfRepositories`` documentation: a
# single AlmaLinux BaseOS repository parsed out of its ``.repo`` file. The baseline
# flattens every option into the entry; reemote keeps the identifying fields
# fixed and moves the open-ended options into the ``options`` sub-dict.
ALMALINUX_BASEOS_REPO = {
    "repoid": "baseos",
    "name": "AlmaLinux $releasever - BaseOS",
    "filename": "/etc/yum.repos.d/almalinux.repo",
    "options": {
        "mirrorlist": "https://mirrors.almalinux.org/mirrorlist/$releasever/baseos",
        "enabled": "1",
        "gpgcheck": "1",
        "countme": "1",
        "gpgkey": "file:///etc/pki/rpm-gpg/RPM-GPG-KEY-AlmaLinux-9",
        "metadata_expire": "86400",
        "enabled_metadata": "1",
    },
}


async def test_dnf_repositories_reads_the_simulated_seam():
    """A SimulatedHost exposes ``repositories`` directly, bypassing the shell."""
    host = SimulatedHost(name="h", repositories=[ALMALINUX_BASEOS_REPO])
    assert await DnfRepositories.process(host) == [ALMALINUX_BASEOS_REPO]


# The ``.repo`` file dnf.repo constructs for a DockerCE repo, reused across the
# fact and operation tests below. ``$basearch`` must survive verbatim: the write
# shell-quotes the content, so the remote shell never expands it.
DOCKER_BASEURL = "https://download.docker.com/linux/centos/7/$basearch/stable"


DOCKER_REPO_PATH = "/etc/yum.repos.d/DockerCE.repo"


DOCKER_REPO_CONTENT = (
    "[DockerCE]\n"
    "name=DockerCE\n"
    f"baseurl={DOCKER_BASEURL}\n"
    "enabled=1\n"
    "gpgcheck=1\n"
)


# The spool path dnf.repo uploads to, derived from the managed file -- the
# tests spell the same call the operation makes. The spool file now lives
# inside a sha1-derived /tmp directory; the install rm -rf's the directory.
REPO_SPOOL = _repo_spool_path(DOCKER_REPO_PATH)


async def test_dnf_repofile_reads_the_simulated_seam():
    """A SimulatedHost stores repo-file content in ``remote_files``; the fact
    decodes it back, and an absent path reads as None."""
    host = SimulatedHost(
        name="h", remote_files={DOCKER_REPO_PATH: DOCKER_REPO_CONTENT.encode()}
    )
    assert await DnfRepoFile.process(host, DOCKER_REPO_PATH) == DOCKER_REPO_CONTENT
    assert await DnfRepoFile.process(host, "/etc/yum.repos.d/absent.repo") is None


def test_dnf_repofile_command_guards_on_existence():
    """The real-transport command cats the file only behind a ``test -e`` guard
    and leads with the marker, so absence is distinguishable from empty."""
    command = DnfRepoFile.command(DOCKER_REPO_PATH)
    assert command.startswith(f"test -e {DOCKER_REPO_PATH}")
    assert DnfRepoFile.MARKER in command
    assert f"cat -- {DOCKER_REPO_PATH}" in command


# The example result from the baseline ``dnf.DnfEnabledModules`` documentation,
# produced by parsing the ``dnf module list --enabled`` table below (the
# ``multiple_modules`` case from the baseline's own fact tests).
DOCUMENTED_ENABLED_MODULES = {"postgresql": "16", "nodejs": "20"}


async def test_dnf_enabled_modules_reads_the_simulated_seam():
    """A SimulatedHost exposes the ``enabled_modules`` name->stream store
    directly, bypassing the shell; the fact projects it into entries."""
    host = SimulatedHost(name="h", enabled_modules=DOCUMENTED_ENABLED_MODULES)
    assert await DnfEnabledModules.process(host) == _module_entries(
        DOCUMENTED_ENABLED_MODULES
    )


# The example result from the baseline ``dnf.DnfDisabledModules`` documentation
# lists ``["ruby", "php"]``; the fact returns ``DnfModule`` entries *sorted* by
# name, each keeping the stream its ``[x]`` row carries.
DOCUMENTED_DISABLED_MODULES = ["php", "ruby"]


async def test_dnf_disabled_modules_reads_the_simulated_seam():
    """A SimulatedHost exposes the ``disabled_modules`` name store directly,
    bypassing the shell; the fact projects it into entries with stream ""
    (a simulated disable names no stream)."""
    host = SimulatedHost(name="h", disabled_modules=DOCUMENTED_DISABLED_MODULES)
    assert await DnfDisabledModules.process(host) == [
        {"name": "php", "stream": ""},
        {"name": "ruby", "stream": ""},
    ]


# ``dnf module list --installed`` marks installed streams with ``[i]``; the
# fact turns each such row into a ``DnfModule`` entry, ignoring the header,
# blank lines and the trailing ``Hint:`` line (whose ``[i]nstalled`` word must
# not be mistaken for a flag).
DOCUMENTED_INSTALLED_MODULES = {"postgresql": "16", "nodejs": "20"}


async def test_dnf_installed_modules_reads_the_simulated_seam():
    """A SimulatedHost exposes the ``installed_modules`` name->stream store
    directly, bypassing the shell; the fact projects it into entries."""
    host = SimulatedHost(name="h", installed_modules=DOCUMENTED_INSTALLED_MODULES)
    assert await DnfInstalledModules.process(host) == _module_entries(
        DOCUMENTED_INSTALLED_MODULES
    )


DOCUMENTED_INSTALLED_GROUPS = [
    "Container Management",
    "Core",
    "Development Tools",
    "Minimal Install",
    "Server with GUI",
]


async def test_dnf_groups_reads_the_simulated_seam():
    """A SimulatedHost exposes the ``installed_groups`` name store directly,
    bypassing the shell; the fact projects it into sorted entries."""
    host = SimulatedHost(name="h", installed_groups=set(DOCUMENTED_INSTALLED_GROUPS))
    assert await DnfGroups.process(host) == _group_entries(DOCUMENTED_INSTALLED_GROUPS)


async def test_dnf_available_groups_reads_the_simulated_seam():
    """A SimulatedHost exposes the ``available_groups`` name store directly,
    bypassing the shell; the fact projects it into sorted entries."""
    host = SimulatedHost(name="h", available_groups={"3D Printing", "Core"})
    assert await DnfAvailableGroups.process(host) == _group_entries(
        ["3D Printing", "Core"]
    )


DOCUMENTED_REPO_LIST = [
    {"repoid": "baseos", "name": "AlmaLinux 9 - BaseOS", "status": "enabled"},
    {"repoid": "appstream", "name": "AlmaLinux 9 - AppStream", "status": "enabled"},
    {
        "repoid": "epel",
        "name": "Extra Packages for Enterprise Linux 9 - x86_64",
        "status": "disabled",
    },
]


async def test_dnf_repolist_reads_the_simulated_seam():
    """A SimulatedHost exposes ``repo_list`` directly, bypassing the shell."""
    host = SimulatedHost(name="h", repo_list=DOCUMENTED_REPO_LIST)
    assert await DnfRepoList.process(host) == DOCUMENTED_REPO_LIST


async def test_dnf_repolist_seam_read_copies_each_entry():
    """The seam answer copies every entry dict, so mutating the result never
    touches simulated state."""
    host = SimulatedHost(name="h", repo_list=DOCUMENTED_REPO_LIST)
    result = await DnfRepoList.process(host)
    result[0]["repoid"] = "mutated"
    assert host.repo_list == DOCUMENTED_REPO_LIST


# A ``.rpm`` file on the target host and the package it provides, reused across
# the RpmPackage fact and dnf.rpm operation tests below. ``RPM_FILE_VERSION`` is
# rpm's ``VERSION-RELEASE`` (what ``%{VERSION}-%{RELEASE}`` prints).
RPM_FILE_PATH = "/tmp/foo-1.0-1.el9.x86_64.rpm"


RPM_FILE_NAME = "foo"


RPM_FILE_VERSION = "1.0-1.el9"


RPM_FILE_INFO = {"name": RPM_FILE_NAME, "version": RPM_FILE_VERSION}


def test_rpm_package_command_queries_installed_then_file():
    """The real-transport command queries the installed package first, then --
    behind a ``test -e`` guard -- the ``.rpm`` file, mirroring the baseline's
    ``rpm -q ... || rpm -qp ...`` chain."""
    command = RpmPackage.command(RPM_FILE_PATH)
    assert "--queryformat" in command
    assert f"-q {RPM_FILE_PATH}" in command
    assert f"! test -e {RPM_FILE_PATH}" in command
    assert f"-qp {RPM_FILE_PATH}" in command


async def test_rpm_package_reads_the_simulated_seam():
    """A SimulatedHost exposes ``rpm_packages`` (installed name -> version) and
    ``rpm_files`` (path -> metadata); both are readable and an unknown key
    reads as None."""
    host = SimulatedHost(
        name="h",
        rpm_packages={RPM_FILE_NAME: RPM_FILE_VERSION},
        rpm_files={RPM_FILE_PATH: RPM_FILE_INFO},
    )
    assert await RpmPackage.process(host, RPM_FILE_NAME) == RPM_FILE_INFO
    assert await RpmPackage.process(host, RPM_FILE_PATH) == RPM_FILE_INFO
    assert await RpmPackage.process(host, "absent") is None


NGINX_DEFAULT_SITE = "/etc/nginx/sites-enabled/default"


DEFAULT_TARGET = "/etc/nginx/sites-available/default"


HTTPD_WELCOME_CONF = "/etc/httpd/conf.d/welcome.conf"


# EPEL9's ClamAV subpackages that survive only as a ``Provides:`` value, reused
# across the fact and the ``dnf.packages`` tests below. ``EL9_CLAMAV_PACKAGES``
# is what ``rpm -qa`` really reports (the *provider* names); ``EL9_CLAMAV_REQUEST``
# is upstream's documented package list, two of whose names are virtual; and
# ``EL9_CLAMAV_PROVIDES`` is what ``rpm -q --whatprovides`` answers for them.
EL9_CLAMAV_VERSION = "1.4.6-1.el9"


EL9_CLAMAV_PACKAGES = {
    "clamav": [EL9_CLAMAV_VERSION],
    "clamav-data": [EL9_CLAMAV_VERSION],
    "clamav-filesystem": [EL9_CLAMAV_VERSION],
    "clamav-freshclam": [EL9_CLAMAV_VERSION],
    "clamd": [EL9_CLAMAV_VERSION],
}


EL9_CLAMAV_REQUEST = (
    "clamav",
    "clamav-update",
    "clamav-scanner-systemd",
    "clamav-data",
)


EL9_CLAMAV_PROVIDES = [
    {
        "capability": "clamav-scanner-systemd",
        "name": "clamd",
        "version": EL9_CLAMAV_VERSION,
    },
    {
        "capability": "clamav-update",
        "name": "clamav-freshclam",
        "version": EL9_CLAMAV_VERSION,
    },
]


def test_rpm_provides_command_batches_one_query_per_capability():
    """A single shell answers the whole batch: a ``for`` loop over the requested
    capabilities -- caller order preserved -- each iteration echoing the marker
    line that lets ``parse`` attribute the provider row and then querying
    ``--whatprovides``. ``2> /dev/null`` drops rpm's "no package provides"
    complaint and the trailing ``|| true`` keeps the last such miss from
    failing the gather."""
    command = RpmProvides.command(("clamav-update", "clamav-scanner-systemd"))
    assert command.startswith("for capability in clamav-update clamav-scanner-systemd; do")
    assert f'{RpmProvides.CAPABILITY_MARKER} %s\\n" "$capability"' in command
    assert "-q --whatprovides \"$capability\"" in command
    assert "2> /dev/null" in command
    assert command.endswith("done || true")


def test_rpm_provides_command_quotes_a_capability_with_metacharacters():
    """Like every other argument, a requested name reaches the remote shell
    quoted, so a metacharacter cannot break out of the loop word."""
    capability = "clamav;touch /tmp/pwned"
    command = RpmProvides.command((capability,))
    assert f"for capability in {shlex.quote(capability)}; do" in command


async def test_rpm_provides_real_and_simulated_paths_use_rpm_version_order():
    marker = RpmProvides.CAPABILITY_MARKER
    output = [
        f"{marker} virtual-foo",
        "provider 1.10.0",
        "provider 1.9.0",
        "provider 1.10.0",
    ]
    expected = [
        {"capability": "virtual-foo", "name": "provider", "version": "1.9.0"},
        {"capability": "virtual-foo", "name": "provider", "version": "1.10.0"},
    ]
    assert RpmProvides.parse(output) == expected
    host = SimulatedHost(
        name="h",
        packages={"provider": ["1.10.0", "1.9.0"]},
        rpm_provides=[
            {"capability": "virtual-foo", "name": "provider", "version": "1.0"}
        ],
    )
    assert await RpmProvides.process(host, ("virtual-foo",)) == expected


async def test_rpm_provides_seam_answers_only_the_requested_capabilities():
    """The seam projects the seeded rows down to the capabilities asked for,
    so a test seeds the whole database and the fact reports just its query."""
    host = SimulatedHost(
        name="h",
        packages=dict(EL9_CLAMAV_PACKAGES),
        rpm_provides=[dict(row) for row in EL9_CLAMAV_PROVIDES],
    )
    assert await RpmProvides.process(host, ("clamav-update",)) == [EL9_CLAMAV_PROVIDES[1]]


async def test_rpm_provides_seam_drops_a_row_whose_provider_is_not_installed():
    """``rpm --whatprovides`` only reports an *installed* package, so the seam
    ignores a seeded row whose provider has left ``packages`` -- the state a
    simulated removal leaves behind, and what makes a virtual ``absent``
    request converge on its second pass."""
    host = SimulatedHost(
        name="h",
        packages={"clamav": [EL9_CLAMAV_VERSION]},
        rpm_provides=[dict(row) for row in EL9_CLAMAV_PROVIDES],
    )
    assert await RpmProvides.process(host, ("clamav-update", "clamav-scanner-systemd")) == []


async def test_rpm_provides_seam_read_is_a_sorted_copy():
    """The seam answer is sorted by capability and copied: mutating the
    returned rows never touches simulated state."""
    seeded = [dict(row) for row in reversed(EL9_CLAMAV_PROVIDES)]
    host = SimulatedHost(
        name="h", packages=dict(EL9_CLAMAV_PACKAGES), rpm_provides=seeded
    )
    result = await RpmProvides.process(
        host, ("clamav-update", "clamav-scanner-systemd")
    )
    assert result == [dict(row) for row in EL9_CLAMAV_PROVIDES]
    result[0]["name"] = "mutated"
    assert host.rpm_provides == seeded


@pytest.mark.parametrize(
    ("versions", "rpm_files", "group_packages", "command", "expected_versions"),
    [
        pytest.param([""], {}, None, None, ["1.0"], id="unknown-placeholder"),
        pytest.param(
            ["1.0"],
            {},
            None,
            DnfInstallCommand(packages=("provider=2.0",)),
            ["2.0"],
            id="pinned-install",
        ),
        pytest.param(
            ["1.9.0", "1.10.0", "1.11.0"],
            {},
            None,
            DnfRemoveCommand(packages=("provider=1.11.0",)),
            ["1.9.0", "1.10.0"],
            id="partial-removal",
        ),
        pytest.param(
            ["1.0"],
            {},
            None,
            DnfRemoveCommand(packages=("provider",)),
            [],
            id="full-removal",
        ),
        pytest.param(
            ["1.0"],
            {"/tmp/provider.rpm": {"name": "provider", "version": "3.0"}},
            None,
            RpmInstallCommand(src="/tmp/provider.rpm"),
            ["3.0"],
            id="rpm-install",
        ),
        pytest.param(
            ["1.9.0", "1.10.0"],
            {},
            ("provider",),
            DnfGroupInstallCommand(group="group"),
            ["1.9.0", "1.10.0"],
            id="group-concrete-version",
        ),
        pytest.param(
            [""],
            {},
            ("provider",),
            DnfGroupInstallCommand(group="group"),
            ["1.0"],
            id="group-unknown-version",
        ),
    ],
)
async def test_rpm_provides_seam_tracks_package_mutations(
    versions, rpm_files, group_packages, command, expected_versions
):
    host = SimulatedHost(
        name="h",
        packages={"provider": list(versions)},
        rpm_provides=[
            {"capability": "virtual-foo", "name": "provider", "version": "1.0"}
        ],
        rpm_files=rpm_files,
        available_groups={"group"} if group_packages else set(),
        group_packages={"group": group_packages} if group_packages else {},
    )
    if command is not None:
        await send_command(host, command)
    assert await RpmProvides.process(host, ("virtual-foo",)) == [
        {"capability": "virtual-foo", "name": "provider", "version": version}
        for version in expected_versions
    ]


async def test_rpm_provides_empty_request_issues_no_shell():
    """Nothing queried means nothing run: an empty ``for`` list would be a
    shell syntax error, so the fact short-circuits."""
    host = ScriptedShellHost({})
    assert await RpmProvides.process(host, ()) == []
    assert host.shells == []


WEB_INVENTORY = [
    {
        "host": "web1",
        "family": "RedHat",
        "connection": {"key_path": "~/.ssh/id_ed25519"},
    },
    {
        "host": "web2",
        "family": "RedHat",
        "connection": {"key_path": "~/.ssh/id_ed25519"},
    },
]


# Simulated pre-deployment state per host name (test-framework data, NOT
# inventory): web1 fresh, web2 already configured (design doc section 9).
WEB_INITIAL_STATE = {
    "web1": {"installs_links": {"nginx": {NGINX_DEFAULT_SITE: DEFAULT_TARGET}}},
    "web2": {
        "packages": {"nginx": [""]},
        "links": {NGINX_DEFAULT_SITE: DEFAULT_TARGET},
        # ``files.link`` now stats the path through the ``Link`` fact, so
        # the pre-deployment link needs its stat row alongside the target.
        "link_stats": {
            NGINX_DEFAULT_SITE: {
                "mode": 777,
                "user": "root",
                "group": "root",
                "link_target": DEFAULT_TARGET,
            }
        },
    },
}


def simulated_web_factory(entry: dict) -> SimulatedHost:
    """``host_factory`` building SimulatedHosts with the section-9 state."""
    host = SimulatedHost.from_inventory(entry)
    # Deep-copy: send_command mutates the host's dicts in place, which must
    # not leak back into the shared fixture.
    for attr, value in WEB_INITIAL_STATE.get(host.name, {}).items():
        setattr(host, attr, copy.deepcopy(value))
    return host


def deploy(host: Host) -> Generator[OperationRequest]:
    """Example deploy script (design doc section 7/9).

    Install nginx, then remove its default site. Branch-free, so it is
    deterministic across the prepare and apply phases.
    """
    yield op(dnf.packages, name="Install nginx", packages=("nginx",))
    yield op(
        files.link,
        name="Remove default site",
        path=NGINX_DEFAULT_SITE,
        present=False,
    )


def test_host_from_inventory_maps_known_and_extra_keys():
    host = Host.from_inventory(
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {"key_path": "~/.ssh/id_ed25519"},
            "privilege": {"sudo_user": "deploy"},
            "groups": ["web"],  # unrecognised key -> preserved in extra
        }
    )
    assert host.name == "web1"
    assert host.connection == {"key_path": "~/.ssh/id_ed25519"}
    assert host.privilege == {"sudo_user": "deploy"}
    assert host.extra == {"groups": ["web"]}


def test_from_inventory_rejects_the_removed_group_key():
    """The inventory ``group`` field is gone; a stale entry fails validation
    rather than silently landing in ``extra``."""
    entry = {
        "host": "web1",
        "family": "RedHat",
        "connection": {},
        "group": "webservers",
    }
    with pytest.raises(InventoryError, match="group"):
        Host.from_inventory(entry)
    with pytest.raises(InventoryError, match="group"):
        validate_inventory([entry])


def test_host_from_inventory_maps_tags():
    host = Host.from_inventory(
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {},
            "tags": ["ubuntu_host", "web"],
        }
    )
    assert host.tags == ["ubuntu_host", "web"]


def test_host_tags_default_when_absent():
    host = Host.from_inventory({"host": "web1", "family": "RedHat", "connection": {}})
    assert host.tags == []


def test_from_inventory_rejects_non_string_tags():
    with pytest.raises(InventoryError):
        Host.from_inventory(
            {"host": "web1", "family": "RedHat", "connection": {}, "tags": [1, 2]}
        )


def test_deploy_branches_on_family_and_tags():
    """A deploy generator can select work from the host's static classifiers."""
    host = Host.from_inventory(
        {
            "host": "web1",
            "family": "RedHat",
            "connection": {},
            "tags": ["webserver", "web"],
        }
    )

    def deploy(h: Host):
        if h.family == "RedHat":
            yield op(dnf.packages, name="family role", packages=("nginx",))
        if "webserver" in h.tags:
            yield op(dnf.packages, name="tag role", packages=("vim",))

    names = [request.name for request in deploy(host)]
    assert names == ["family role", "tag role"]


async def test_inventory_host_reaches_the_real_transport_boundary():
    """A plain Host carries its connection data into facts and operations,
    where the missing real SSH transport is reported explicitly."""
    host = Host.from_inventory(WEB_INVENTORY[0])
    assert host.connection == {"key_path": "~/.ssh/id_ed25519"}
    with pytest.raises(NotImplementedError):
        await DnfPackages.process(host)
    with pytest.raises(NotImplementedError):
        await send_command(host, DnfInstallCommand(packages=("nginx",)))


def test_validate_inventory_accepts_a_wellformed_inventory():
    entries = validate_inventory(WEB_INVENTORY)
    assert [entry.host for entry in entries] == ["web1", "web2"]
    assert [entry.family for entry in entries] == ["RedHat", "RedHat"]
    assert entries[0].connection == {"key_path": "~/.ssh/id_ed25519"}


def test_validate_inventory_requires_a_list():
    with pytest.raises(InventoryError, match="must be a list"):
        validate_inventory({"host": "web1", "family": "RedHat", "connection": {}})


def test_validate_inventory_reports_the_offending_entry_index():
    # The TypeAdapter reports every bad entry by its list index in the error
    # ``loc`` (here entry 1 is missing ``connection``).
    with pytest.raises(InventoryError, match=r"1\.connection"):
        validate_inventory(
            [
                {"host": "web1", "family": "RedHat", "connection": {}},
                {"host": "web2", "family": "RedHat"},
            ]
        )


def test_from_inventory_requires_a_connection_key():
    with pytest.raises(InventoryError, match="connection"):
        Host.from_inventory({"host": "web1"})


def test_from_inventory_requires_a_host_key():
    with pytest.raises(InventoryError, match="host"):
        Host.from_inventory({"connection": {}})


def test_validate_inventory_requires_a_family():
    with pytest.raises(InventoryError, match="family"):
        validate_inventory([{"host": "web1", "connection": {}}])


def test_validate_inventory_rejects_an_unknown_family():
    # Only the three families reemote ships modules for are accepted.
    with pytest.raises(InventoryError, match="family"):
        validate_inventory([{"host": "web1", "family": "Debian", "connection": {}}])


def test_from_inventory_carries_the_family_onto_the_host():
    host = Host.from_inventory({"host": "web1", "family": "Alpine", "connection": {}})
    assert host.family == "Alpine"


def test_from_inventory_rejects_a_non_dict_entry():
    with pytest.raises(InventoryError, match="must be a dictionary"):
        Host.from_inventory("web1")


def test_connect_options_forwards_asyncssh_named_options():
    """Recognised asyncssh key names pass through verbatim; path options expand."""
    host = Host(
        name="web1",
        connection={
            "address": "10.0.0.1",
            "user": "admin",
            "port": 2222,
            "key_path": "~/keys/id_ed25519",
            "proxy_command": "ssh -W %h:%p bastion",
            "known_hosts": None,
            "keepalive_interval": 30,
            "preferred_auth": ["publickey", "password"],
        },
    )
    address, kwargs = host._connect_options()
    assert address == "10.0.0.1"
    assert kwargs["username"] == "admin"
    assert kwargs["port"] == 2222
    assert kwargs["proxy_command"] == "ssh -W %h:%p bastion"
    assert kwargs["keepalive_interval"] == 30
    assert kwargs["preferred_auth"] == ["publickey", "password"]
    # ``key_path`` is a single-key shorthand, expanded to an absolute path.
    assert kwargs["client_keys"] == [str(Path("~/keys/id_ed25519").expanduser())]
    # A key present but set to ``None`` is forwarded verbatim, so an explicit
    # ``known_hosts=None`` reaches asyncssh and disables host key checking.
    assert kwargs["known_hosts"] is None


def test_connect_options_merges_passthrough_last():
    """``asyncssh_connect_kwargs`` reaches asyncssh and may override options."""
    host = Host(
        name="web1",
        connection={
            "address": "10.0.0.1",
            "port": 22,
            "asyncssh_connect_kwargs": {"port": 2222, "family": 0},
        },
    )
    _address, kwargs = host._connect_options()
    assert kwargs["port"] == 2222  # passthrough wins
    assert kwargs["family"] == 0  # non-first-class option still forwarded


def test_connect_options_rejects_forbidden_kbdint_auth():
    """``kbdint_auth`` is expressly forbidden in the connection mapping."""
    host = Host(
        name="web1",
        connection={"address": "10.0.0.1", "kbdint_auth": True},
    )
    with pytest.raises(InventoryError, match="kbdint_auth"):
        host._connect_options()


def test_connect_options_rejects_forbidden_option_in_passthrough():
    """A forbidden option cannot be smuggled through ``asyncssh_connect_kwargs``."""
    host = Host(
        name="web1",
        connection={
            "address": "10.0.0.1",
            "asyncssh_connect_kwargs": {"kbdint_auth": True},
        },
    )
    with pytest.raises(InventoryError, match="kbdint_auth"):
        host._connect_options()


def test_operation_request_kwargs_are_copied():
    kwargs = {"packages": ("nginx",)}
    request = OperationRequest(func=dnf.packages, kwargs=kwargs, name="Install nginx")
    kwargs["packages"] = ("vim",)  # mutating the caller's dict...
    assert request.kwargs["packages"] == ("nginx",)  # ...must not leak in


def test_operation_request_value_equality_and_hashing():
    a = op(dnf.packages, name="Install nginx", packages=("nginx",))
    b = op(dnf.packages, name="Install nginx", packages=("nginx",))
    assert a == b
    assert hash(a) == hash(b)
    assert a != op(dnf.packages, name="Install nginx", packages=("vim",))


def test_op_sudo_is_a_meta_parameter_not_forwarded_to_the_operation():
    request = op(dnf.packages, name="Install nginx", packages=("nginx",), sudo=True)
    # ``sudo`` is captured on the request, never mixed into the operation's
    # kwargs (dnf.packages has no ``sudo`` parameter).
    assert request.sudo is Privilege.ON
    assert "sudo" not in request.kwargs
    assert request.kwargs == {"packages": ("nginx",)}
    # Unflagged by default: "no opinion", not a deliberate opt-out.
    assert op(dnf.packages, packages=("nginx",)).sudo is Privilege.UNSET


def test_sudo_participates_in_request_equality_and_hashing():
    plain = op(dnf.packages, name="Install nginx", packages=("nginx",))
    elevated = op(dnf.packages, name="Install nginx", packages=("nginx",), sudo=True)
    other_elevated = op(
        dnf.packages, name="Install nginx", packages=("nginx",), sudo=True
    )
    assert plain != elevated  # a sudo difference must not pair in lockstep
    assert elevated == other_elevated
    assert hash(elevated) == hash(other_elevated)


def test_op_su_is_a_meta_parameter_not_forwarded_to_the_operation():
    request = op(dnf.packages, name="Install nginx", packages=("nginx",), su=True)
    # ``su`` is captured on the request, never mixed into the operation's
    # kwargs (dnf.packages has no ``su`` parameter).
    assert request.su is Privilege.ON
    assert "su" not in request.kwargs
    assert request.kwargs == {"packages": ("nginx",)}
    assert op(dnf.packages, packages=("nginx",)).su is Privilege.UNSET


def test_su_participates_in_request_equality_and_hashing():
    plain = op(dnf.packages, name="Install nginx", packages=("nginx",))
    elevated = op(dnf.packages, name="Install nginx", packages=("nginx",), su=True)
    other = op(dnf.packages, name="Install nginx", packages=("nginx",), su=True)
    assert plain != elevated  # a su difference must not pair in lockstep
    assert elevated == other
    assert hash(elevated) == hash(other)
    # sudo and su are independent flags: a request differs on either.
    sudo_only = op(dnf.packages, name="Install nginx", packages=("nginx",), sudo=True)
    assert sudo_only != elevated


def test_op_doas_is_a_meta_parameter_not_forwarded_to_the_operation():
    request = op(dnf.packages, name="Install nginx", packages=("nginx",), doas=True)
    # ``doas`` is captured on the request, never mixed into the operation's
    # kwargs (dnf.packages has no ``doas`` parameter).
    assert request.doas is Privilege.ON
    assert "doas" not in request.kwargs
    assert request.kwargs == {"packages": ("nginx",)}
    assert op(dnf.packages, packages=("nginx",)).doas is Privilege.UNSET


def test_doas_participates_in_request_equality_and_hashing():
    plain = op(dnf.packages, name="Install nginx", packages=("nginx",))
    elevated = op(dnf.packages, name="Install nginx", packages=("nginx",), doas=True)
    other = op(dnf.packages, name="Install nginx", packages=("nginx",), doas=True)
    assert plain != elevated  # a doas difference must not pair in lockstep
    assert elevated == other
    assert hash(elevated) == hash(other)
    # doas is independent of sudo and su: a request differs on any of them.
    sudo_only = op(dnf.packages, name="Install nginx", packages=("nginx",), sudo=True)
    su_only = op(dnf.packages, name="Install nginx", packages=("nginx",), su=True)
    assert sudo_only != elevated
    assert su_only != elevated


def test_command_shell_applies_the_sudo_prefix():
    cmd = DnfInstallCommand(packages=("nginx",))
    assert command_shell(cmd) == "dnf install -y nginx"
    assert command_shell(cmd, sudo=True) == "sudo dnf install -y nginx"
    # A run-as user is emitted as ``sudo -u <user>`` (shell-quoted)...
    assert (
        command_shell(cmd, sudo=True, sudo_user="deploy")
        == "sudo -u deploy dnf install -y nginx"
    )
    # ``root`` is sudo's own default target, so it collapses to a bare ``sudo``.
    assert (
        command_shell(cmd, sudo=True, sudo_user="root")
        == "sudo dnf install -y nginx"
    )
    # ...but only when elevation was actually requested.
    assert command_shell(cmd, sudo_user="deploy") == "dnf install -y nginx"


async def test_send_command_prefixes_sudo_on_the_real_transport_path():
    """A plain Host (no ``execute_command`` seam) gets the elevated shell."""

    class RecordingHost(Host):
        """Records the transport seam instead of opening a real connection."""

        def __init__(self):
            super().__init__(name="rec")
            self.sent: list[str] = []

        async def _run_shell(self, shell: str):
            self.sent.append(shell)
            return SimpleNamespace(exit_status=0, stdout="", stderr="")

    host = RecordingHost()
    await send_command(host, DnfInstallCommand(packages=("nginx",)), sudo=True)
    await send_command(host, DnfInstallCommand(packages=("nginx",)))
    assert host.sent == ["sudo dnf install -y nginx", "dnf install -y nginx"]


async def test_send_command_sources_sudo_user_from_host_privilege():
    """The run-as user comes from the inventory ``privilege`` section, never
    from the operation -- the op only carries ``sudo=True``."""

    class RecordingHost(Host):
        def __init__(self, privilege):
            super().__init__(name="rec", privilege=privilege)
            self.sent: list[str] = []

        async def _run_shell(self, shell: str):
            self.sent.append(shell)
            return SimpleNamespace(exit_status=0, stdout="", stderr="")

    host = RecordingHost({"sudo_user": "deploy"})
    await send_command(host, DnfInstallCommand(packages=("nginx",)), sudo=True)
    # Unprivileged: no elevation even though a sudo_user is configured.
    await send_command(host, DnfInstallCommand(packages=("nginx",)))
    assert host.sent == [
        "sudo -u deploy dnf install -y nginx",
        "dnf install -y nginx",
    ]


class _AskpassRecordingHost(Host):
    """Records the transport seam and fakes the askpass-setup round-trip.

    Stands in for the real transport so the askpass command construction can be
    asserted without an SSH connection: the ``_ASKPASS_SETUP`` call (detected by
    its ``mktemp``) returns a canned helper path, everything else empty stdout.
    """

    ASKPASS_PATH = "/tmp/reemote-askpass-abc123"

    def __init__(self, privilege):
        super().__init__(name="rec", privilege=privilege)
        self.sent: list[str] = []

    async def _run_shell(self, shell: str):
        self.sent.append(shell)
        stdout = f"{self.ASKPASS_PATH}\n" if "mktemp" in shell else ""
        return SimpleNamespace(exit_status=0, stdout=stdout, stderr="")


async def test_run_shell_sudo_uses_askpass_when_password_configured():
    """A ``sudo_password`` in privilege runs the command under ``sudo -A`` with
    the generated askpass helper, the password supplied via the environment (no
    TTY), and the run-as user still applied."""
    host = _AskpassRecordingHost({"sudo_user": "deploy", "sudo_password": "s3cr3t"})
    await send_command(host, DnfInstallCommand(packages=("nginx",)), sudo=True)
    # First round-trip writes the helper, second runs the elevated command.
    setup, elevated = host.sent
    assert "mktemp" in setup
    assert elevated == (
        "env SUDO_ASKPASS=/tmp/reemote-askpass-abc123 "
        "REEMOTE_SUDO_PASSWORD=s3cr3t "
        "sudo -A -k -u deploy dnf install -y nginx"
    )


async def test_run_shell_sudo_collapses_the_root_run_as_user_to_a_bare_sudo():
    """``sudo_user: root`` is ``sudo``'s own default target, so it collapses to
    a bare ``sudo`` (no ``-u root``): the login user is already in sudoers and
    ``sudo`` elevates to root on its own."""
    host = _AskpassRecordingHost({"sudo_user": "root", "sudo_password": "s3cr3t"})
    await send_command(host, DnfInstallCommand(packages=("nginx",)), sudo=True)
    _setup, elevated = host.sent
    assert elevated == (
        "env SUDO_ASKPASS=/tmp/reemote-askpass-abc123 "
        "REEMOTE_SUDO_PASSWORD=s3cr3t "
        "sudo -A -k dnf install -y nginx"
    )
    assert "-u root" not in elevated


async def test_run_shell_sudo_creates_the_askpass_helper_once():
    """The helper is cached per host: two elevated commands write it once."""
    host = _AskpassRecordingHost({"sudo_password": "pw"})
    await send_command(host, DnfInstallCommand(packages=("a",)), sudo=True)
    await send_command(host, DnfInstallCommand(packages=("b",)), sudo=True)
    assert sum("mktemp" in s for s in host.sent) == 1


async def test_run_shell_sudo_shell_quotes_the_password():
    """A password with shell metacharacters is quoted, not interpolated raw."""
    host = _AskpassRecordingHost({"sudo_password": "p@ss w0rd';rm"})
    await send_command(host, DnfInstallCommand(packages=("a",)), sudo=True)
    elevated = host.sent[-1]
    assert shlex.quote("p@ss w0rd';rm") in elevated
    assert elevated.endswith("sudo -A -k dnf install -y a")


def test_command_shell_applies_the_su_prefix():
    cmd = DnfInstallCommand(packages=("nginx",))
    # Default su runs ``su -c``; su's own default target (root) collapses to a
    # bare ``su -c`` rather than naming root.
    assert command_shell(cmd, su=True) == "su -c 'dnf install -y nginx'"
    assert command_shell(cmd, su=True, su_user="root") == "su -c 'dnf install -y nginx'"
    # A non-root target is named.
    assert (
        command_shell(cmd, su=True, su_user="deploy")
        == "su deploy -c 'dnf install -y nginx'"
    )
    # ...but only when su was actually requested.
    assert command_shell(cmd, su_user="deploy") == "dnf install -y nginx"


def test_command_shell_combines_sudo_then_su_in_order():
    """When both flags are set the order is sudo -> su: sudo is the outer
    prefix and su runs inside it."""
    cmd = DnfInstallCommand(packages=("nginx",))
    assert command_shell(cmd, sudo=True, su=True) == "sudo su -c 'dnf install -y nginx'"
    assert (
        command_shell(cmd, sudo=True, sudo_user="deploy", su=True, su_user="app")
        == "sudo -u deploy su app -c 'dnf install -y nginx'"
    )


async def test_send_command_prefixes_su_on_the_real_transport_path():
    class RecordingHost(Host):
        def __init__(self, privilege=None):
            super().__init__(name="rec", privilege=privilege or {})
            self.sent: list[str] = []

        async def _run_shell(self, shell: str):
            self.sent.append(shell)
            return SimpleNamespace(exit_status=0, stdout="", stderr="")

    host = RecordingHost()
    await send_command(host, DnfInstallCommand(packages=("nginx",)), su=True)
    await send_command(host, DnfInstallCommand(packages=("nginx",)))
    assert host.sent == [
        "su -c 'dnf install -y nginx'",
        "dnf install -y nginx",
    ]


async def test_send_command_sources_su_user_from_host_privilege():
    """The su target comes from the inventory ``privilege`` section, never from
    the operation -- the op only carries ``su=True``."""

    class RecordingHost(Host):
        def __init__(self, privilege):
            super().__init__(name="rec", privilege=privilege)
            self.sent: list[str] = []

        async def _run_shell(self, shell: str):
            self.sent.append(shell)
            return SimpleNamespace(exit_status=0, stdout="", stderr="")

    host = RecordingHost({"su_user": "deploy"})
    await send_command(host, DnfInstallCommand(packages=("nginx",)), su=True)
    # Unprivileged: no su even though a su_user is configured.
    await send_command(host, DnfInstallCommand(packages=("nginx",)))
    assert host.sent == [
        "su deploy -c 'dnf install -y nginx'",
        "dnf install -y nginx",
    ]


async def test_send_command_combines_sudo_then_su_on_the_real_transport():
    """sudo is the outer escalation, running su inside it (order sudo -> su)."""

    class RecordingHost(Host):
        def __init__(self, privilege):
            super().__init__(name="rec", privilege=privilege)
            self.sent: list[str] = []

        async def _run_shell(self, shell: str):
            self.sent.append(shell)
            return SimpleNamespace(exit_status=0, stdout="", stderr="")

    host = RecordingHost({"sudo_user": "root", "su_user": "deploy"})
    await send_command(
        host, DnfInstallCommand(packages=("nginx",)), sudo=True, su=True
    )
    assert host.sent == ["sudo su deploy -c 'dnf install -y nginx'"]


async def test_run_shell_su_uses_askpass_when_password_configured():
    """A ``su_password`` pipes the password to su's stdin via the helper, since
    su has no ``-A`` askpass mechanism; the target user is still applied."""
    host = _AskpassRecordingHost({"su_user": "deploy", "su_password": "s3cr3t"})
    await send_command(host, DnfInstallCommand(packages=("nginx",)), su=True)
    setup, elevated = host.sent
    assert "mktemp" in setup
    assert elevated == (
        "env REEMOTE_SU_PASSWORD=s3cr3t /tmp/reemote-askpass-abc123 "
        "| su deploy -c 'dnf install -y nginx'"
    )


async def test_run_shell_su_creates_the_askpass_helper_once():
    host = _AskpassRecordingHost({"su_password": "pw"})
    await send_command(host, DnfInstallCommand(packages=("a",)), su=True)
    await send_command(host, DnfInstallCommand(packages=("b",)), su=True)
    assert sum("mktemp" in s for s in host.sent) == 1


async def test_run_shell_su_shell_quotes_the_password():
    host = _AskpassRecordingHost({"su_password": "p@ss w0rd';rm"})
    await send_command(host, DnfInstallCommand(packages=("a",)), su=True)
    elevated = host.sent[-1]
    assert shlex.quote("p@ss w0rd';rm") in elevated
    assert elevated.endswith("| su -c 'dnf install -y a'")


async def test_send_command_sudo_su_with_su_password_wraps_the_pipe_in_sh():
    """When su carries a password its stdin pipe must stay intact under sudo,
    so sudo runs the pipeline through ``sh -c`` (order sudo -> su)."""
    host = _AskpassRecordingHost(
        {"sudo_user": "root", "su_user": "app", "su_password": "s3cr3t"}
    )
    await send_command(
        host, DnfInstallCommand(packages=("nginx",)), sudo=True, su=True
    )
    elevated = host.sent[-1]
    assert elevated.startswith("sudo ")
    assert "sh -c " in elevated
    assert "su app -c" in elevated
    assert "REEMOTE_SU_PASSWORD=s3cr3t" in elevated


def test_command_shell_applies_the_doas_prefix():
    cmd = DnfInstallCommand(packages=("nginx",))
    # doas is passwordless and always non-interactive: ``doas -n``. Its own
    # default target (root) collapses to a bare ``doas -n``.
    assert command_shell(cmd, doas=True) == "doas -n dnf install -y nginx"
    assert (
        command_shell(cmd, doas=True, doas_user="root")
        == "doas -n dnf install -y nginx"
    )
    # A non-root target is named.
    assert (
        command_shell(cmd, doas=True, doas_user="deploy")
        == "doas -n -u deploy dnf install -y nginx"
    )
    # ...but only when doas was actually requested.
    assert command_shell(cmd, doas_user="deploy") == "dnf install -y nginx"


def test_command_shell_combines_doas_then_sudo_then_su_in_order():
    """With every flag set the order is doas -> sudo -> su: doas is the
    outermost prefix, su the innermost payload."""
    cmd = DnfInstallCommand(packages=("nginx",))
    assert (
        command_shell(cmd, doas=True, sudo=True, su=True)
        == "doas -n sudo su -c 'dnf install -y nginx'"
    )
    assert (
        command_shell(
            cmd,
            doas=True,
            doas_user="ops",
            sudo=True,
            sudo_user="deploy",
            su=True,
            su_user="app",
        )
        == "doas -n -u ops sudo -u deploy su app -c 'dnf install -y nginx'"
    )
    # doas wrapping sudo alone: doas stays outermost.
    assert (
        command_shell(cmd, doas=True, sudo=True)
        == "doas -n sudo dnf install -y nginx"
    )


async def test_send_command_prefixes_doas_on_the_real_transport_path():
    class RecordingHost(Host):
        def __init__(self, privilege=None):
            super().__init__(name="rec", privilege=privilege or {})
            self.sent: list[str] = []

        async def _run_shell(self, shell: str):
            self.sent.append(shell)
            return SimpleNamespace(exit_status=0, stdout="", stderr="")

    host = RecordingHost()
    await send_command(host, DnfInstallCommand(packages=("nginx",)), doas=True)
    await send_command(host, DnfInstallCommand(packages=("nginx",)))
    assert host.sent == [
        "doas -n dnf install -y nginx",
        "dnf install -y nginx",
    ]


async def test_send_command_sources_doas_user_from_host_privilege():
    """The doas target comes from the inventory ``privilege`` section, never
    from the operation -- the op only carries ``doas=True``."""

    class RecordingHost(Host):
        def __init__(self, privilege):
            super().__init__(name="rec", privilege=privilege)
            self.sent: list[str] = []

        async def _run_shell(self, shell: str):
            self.sent.append(shell)
            return SimpleNamespace(exit_status=0, stdout="", stderr="")

    host = RecordingHost({"doas_user": "deploy"})
    await send_command(host, DnfInstallCommand(packages=("nginx",)), doas=True)
    # Unprivileged: no doas even though a doas_user is configured.
    await send_command(host, DnfInstallCommand(packages=("nginx",)))
    assert host.sent == [
        "doas -n -u deploy dnf install -y nginx",
        "dnf install -y nginx",
    ]


async def test_send_command_combines_doas_then_sudo_then_su_on_the_real_transport():
    """doas is the outermost escalation, running sudo (and su inside it)."""

    class RecordingHost(Host):
        def __init__(self, privilege):
            super().__init__(name="rec", privilege=privilege)
            self.sent: list[str] = []

        async def _run_shell(self, shell: str):
            self.sent.append(shell)
            return SimpleNamespace(exit_status=0, stdout="", stderr="")

    host = RecordingHost(
        {"doas_user": "root", "sudo_user": "root", "su_user": "deploy"}
    )
    await send_command(
        host, DnfInstallCommand(packages=("nginx",)), doas=True, sudo=True, su=True
    )
    assert host.sent == ["doas -n sudo su deploy -c 'dnf install -y nginx'"]


async def test_send_command_doas_su_with_su_password_wraps_the_pipe_in_sh():
    """When doas is the outermost wrapper around an su-password pipeline -- no
    sudo layer in between -- doas runs the pipeline through ``sh -c`` so the
    ``... | su ...`` pipe stays intact (doas execs its command directly)."""
    host = _AskpassRecordingHost(
        {"doas_user": "root", "su_user": "app", "su_password": "s3cr3t"}
    )
    await send_command(
        host, DnfInstallCommand(packages=("nginx",)), doas=True, su=True
    )
    elevated = host.sent[-1]
    assert elevated.startswith("doas -n ")
    assert "sh -c " in elevated
    assert "su app -c" in elevated
    assert "REEMOTE_SU_PASSWORD=s3cr3t" in elevated


async def test_run_shell_doas_is_passwordless_and_needs_no_askpass_helper():
    """doas has no askpass mechanism: an elevated doas command is a single
    round-trip (``doas -n ...``) with no helper-setup call, since the privilege
    section carries no password."""
    host = _AskpassRecordingHost({"doas_user": "deploy"})
    await send_command(host, DnfInstallCommand(packages=("nginx",)), doas=True)
    # No ``mktemp`` setup round-trip: doas runs the command directly.
    assert sum("mktemp" in s for s in host.sent) == 0
    assert host.sent == ["doas -n -u deploy dnf install -y nginx"]


async def test_send_command_raises_command_error_on_nonzero_exit():
    """The apply path is fail-fast: a command that exits non-zero raises
    ``CommandError`` instead of being silently reported as applied."""

    class FailingHost(Host):
        async def _run_shell(self, shell: str):
            return SimpleNamespace(exit_status=1, stdout="", stderr="dnf: boom")

    host = FailingHost(name="f")
    with pytest.raises(CommandError) as excinfo:
        await send_command(host, DnfInstallCommand(packages=("nginx",)))
    assert excinfo.value.exit_status == 1
    assert excinfo.value.command == "dnf install -y nginx"
    assert "dnf: boom" in excinfo.value.stderr


async def test_run_shell_sudo_failure_reports_a_credential_free_command():
    """A failed elevated command reports the credential-free ``sudo``
    rendering, never the askpass command that carries the password."""

    class FailingSudoHost(Host):
        def __init__(self):
            super().__init__(
                name="f",
                privilege={"sudo_user": "root", "sudo_password": "s3cr3t"},
            )
            self._askpass_path = "/tmp/reemote-askpass-cached"  # skip the setup

        async def _run_shell(self, shell: str):
            return SimpleNamespace(exit_status=1, stdout="", stderr="sudo: failed")

    host = FailingSudoHost()
    with pytest.raises(CommandError) as excinfo:
        await send_command(host, DnfInstallCommand(packages=("nginx",)), sudo=True)
    assert excinfo.value.command == "sudo dnf install -y nginx"
    assert "s3cr3t" not in excinfo.value.command
    assert "s3cr3t" not in str(excinfo.value)


async def test_fact_gathering_tolerates_a_nonzero_exit():
    """``run_shell`` without ``check`` (the fact path) returns stdout and does
    not raise on a non-zero exit -- reads like ``readlink`` on an absent link
    exit non-zero legitimately."""

    class NonZeroHost(Host):
        async def _run_shell(self, shell: str):
            return SimpleNamespace(exit_status=1, stdout="", stderr="")

    host = NonZeroHost(name="f")
    assert await host.run_shell("readlink /absent") == ""


class MissingCommandHost(Host):
    """Answers every shell with the exit status of a command not found."""

    async def _run_shell(self, shell: str):
        return SimpleNamespace(
            exit_status=127,
            stdout="",
            stderr="-bash: lsb_release: command not found",
        )


async def test_run_shell_raises_command_not_found_even_without_check():
    """Exit 127 is the shell's command-not-found status: the fact path
    (``check`` off) must raise instead of parsing the empty stdout into a
    fact default."""
    host = MissingCommandHost(name="f")
    with pytest.raises(CommandNotFoundError) as excinfo:
        await host.run_shell("lsb_release -ca")
    assert isinstance(excinfo.value, CommandError)
    assert excinfo.value.exit_status == 127
    assert excinfo.value.command == "lsb_release -ca"
    assert "command not found on f" in str(excinfo.value)
    assert "lsb_release: command not found" in str(excinfo.value)


async def test_send_command_raises_command_not_found_for_a_missing_tool():
    """The apply path reports a missing tool as the same ``CommandError``
    subclass, so existing fail-fast handling catches it unchanged."""
    host = MissingCommandHost(name="f")
    with pytest.raises(CommandError) as excinfo:
        await send_command(host, DnfInstallCommand(packages=("nginx",)))
    assert isinstance(excinfo.value, CommandNotFoundError)
    assert excinfo.value.command == "dnf install -y nginx"


async def test_run_shell_tolerates_a_shell_guarded_missing_command():
    """A fact that deliberately tolerates an absent tool guards its command
    with ``|| true`` (``Which``, ``Last``), so the shell exits 0 and the read
    stays tolerant -- the 127 never reaches the transport."""

    class GuardedHost(Host):
        async def _run_shell(self, shell: str):
            return SimpleNamespace(exit_status=0, stdout="", stderr="")

    host = GuardedHost(name="f")
    assert await host.run_shell("command -v nosuchcommand || true") == ""


async def test_fact_cache_caches_per_key():
    host = SimulatedHost(name="h", packages={"nginx": [""]})
    cache = FactCache(host, phase="prepare")
    assert await cache.get(DnfPackages) == [{"name": "nginx", "versions": [""]}]

    host.packages["vim"] = [""]
    # Cached: the mutation is not visible through the same cache...
    assert await cache.get(DnfPackages) == [{"name": "nginx", "versions": [""]}]
    # ...but a fresh cache sees it, which is exactly the per-step
    # recreation the apply driver relies on.
    assert await FactCache(host, phase="apply").get(DnfPackages) == [
        {"name": "nginx", "versions": [""]},
        {"name": "vim", "versions": [""]},
    ]


async def test_fact_cache_keys_include_args():
    host = SimulatedHost(name="h", links={"/a": "/target-a"})
    cache = FactCache(host, phase="prepare")
    assert await cache.get(FileLink, "/a") == "/target-a"
    assert await cache.get(FileLink, "/b") is None


async def test_gather_fact_returns_a_host_aligned_mapping():
    """gather_fact runs one fact across all hosts and keys the results by host
    name, so a single await yields every host's value."""
    hosts = [
        SimulatedHost(name="web1", packages={"nginx": [""]}),
        SimulatedHost(name="web2", packages={"nginx": [""], "vim": [""]}),
        SimulatedHost(name="web3", packages={}),
    ]
    assert await gather_fact(hosts, DnfPackages) == {
        "web1": [{"name": "nginx", "versions": [""]}],
        "web2": [
            {"name": "nginx", "versions": [""]},
            {"name": "vim", "versions": [""]},
        ],
        "web3": [],
    }


async def test_gather_fact_forwards_args_and_kwargs():
    """Positional/keyword args reach each fact's process, exactly as
    FactCache.get forwards them (here FileLink's src path)."""
    hosts = [
        SimulatedHost(name="web1", links={"/a": "/target-a"}),
        SimulatedHost(name="web2", links={"/a": "/target-b"}),
    ]
    assert await gather_fact(hosts, FileLink, "/a") == {
        "web1": "/target-a",
        "web2": "/target-b",
    }
    # A path no host has a link for gathers to None everywhere.
    assert await gather_fact(hosts, FileLink, "/missing") == {
        "web1": None,
        "web2": None,
    }


async def test_gather_fact_runs_hosts_concurrently():
    """The per-host reads overlap rather than running one host at a time: a
    fact tracking the in-flight high-water mark sees both hosts running
    before either returns (a serial loop would peak at 1)."""
    in_flight = 0
    peak = 0

    class SlowFact:
        @classmethod
        async def process(cls, host):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0)  # yield so the other host's process starts
            in_flight -= 1
            return host.name

    hosts = [SimulatedHost(name="web1"), SimulatedHost(name="web2")]
    assert await gather_fact(hosts, SlowFact) == {"web1": "web1", "web2": "web2"}
    assert peak == 2


async def test_dnf_packages_allowerasing_flows_through_run_and_format_log():
    """End-to-end through the deploy/apply loop: the request keeps its flag, the
    elevated command is logged with ``--allowerasing`` and the simulated host
    converges (the seam keys on ``packages``, so the flag changes nothing there)."""

    def ae_deploy(host):
        yield op(
            dnf.packages,
            name="Install flatpak",
            packages=("flatpak",),
            allowerasing=True,
            sudo=True,
        )

    _plans, report, (host,) = await run(
        [{"host": "a", "family": "RedHat", "connection": {}}],
        ae_deploy,
        host_factory=SimulatedHost.from_inventory,
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        DnfInstallCommand(packages=("flatpak",), allowerasing=True),
    )
    assert host.packages == {"flatpak": [""]}
    assert "$ sudo dnf install -y --allowerasing flatpak" in format_log(report, show_commands=True)


async def test_dnf_virtual_provider_version_tracks_simulated_updates():
    host = SimulatedHost(
        name="h",
        packages={"provider": ["1.0"]},
        rpm_provides=[
            {"capability": "virtual-foo", "name": "provider", "version": "1.0"}
        ],
        dnf_upgradable=[
            {"name": "provider", "installed": "1.0", "candidate": "2.0"}
        ],
    )
    await send_command(host, DnfUpdateCommand(packages=("provider",)))
    assert await RpmProvides.process(host, ("virtual-foo",)) == [
        {"capability": "virtual-foo", "name": "provider", "version": "2.0"}
    ]

    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in dnf.packages(ctx, packages=("virtual-foo=2.0",))
    ]
    assert commands == []
    assert not ctx.changed
    assert ctx.reason == "all packages present"


async def test_dnf_packages_latest_second_apply_is_a_noop():
    """The first apply installs the candidate and retires its pending row; the
    second full run reports no commands and no change."""

    def latest_deploy(host):
        yield op(
            dnf.packages, name="latest", packages=("git",), latest=True, sudo=True
        )

    host = SimulatedHost(
        name="h",
        packages={"git": ["1.0"]},
        dnf_upgradable=[
            {"name": "git", "installed": "1.0", "candidate": "2.0"}
        ],
    )

    def factory(entry):
        return host

    inventory = [{"host": "h", "family": "RedHat", "connection": {}}]
    _plans, report, _hosts = await run(
        inventory, latest_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (DnfUpdateCommand(packages=("git",)),)
    assert host.packages == {"git": ["2.0"]}
    assert host.dnf_upgradable == []

    _plans2, report2, _hosts2 = await run(
        inventory, latest_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == "all packages present"
    assert entry2.commands == ()


async def test_dnf_update_seam_applies_only_selected_non_excluded_upgrades():
    host = SimulatedHost(
        name="h",
        packages={"git": ["1.0"], "curl": ["8.0"]},
        dnf_upgradable=[
            {"name": "git", "installed": "1.0", "candidate": "2.0"},
            {"name": "curl", "installed": "8.0", "candidate": "9.0"},
        ],
    )
    await send_command(host, DnfUpdateCommand(packages=("git",)))
    assert host.packages == {"git": ["2.0"], "curl": ["8.0"]}
    assert host.dnf_upgradable == [
        {"name": "curl", "installed": "8.0", "candidate": "9.0"}
    ]
    await send_command(host, DnfUpdateCommand(exclude=("curl",)))
    assert host.packages["curl"] == ["8.0"]
    await send_command(host, DnfUpdateCommand())
    assert host.packages["curl"] == ["9.0"]
    assert host.dnf_upgradable == []


async def test_dnf_install_seam_retires_only_a_matching_pending_upgrade():
    pending: DnfPackageUpgrade = {
        "name": "nodejs",
        "installed": "16.19.0",
        "candidate": "16.20.2",
    }
    host = SimulatedHost(
        name="h", packages={"nodejs": ["16.19.0"]}, dnf_upgradable=[pending]
    )
    await send_command(host, DnfInstallCommand(packages=("nodejs=15.*",)))
    assert host.packages == {"nodejs": ["15.*"]}
    assert host.dnf_upgradable == [
        {"name": "nodejs", "installed": "15.*", "candidate": "16.20.2"}
    ]
    await send_command(host, DnfInstallCommand(packages=("nodejs=16.*",)))
    assert host.packages == {"nodejs": ["16.20.2"]}
    assert host.dnf_upgradable == []


@pytest.mark.parametrize(
    ("versions", "rpm_files", "group_packages", "command", "expected_packages"),
    [
        pytest.param(
            ["1.0"],
            {},
            None,
            DnfInstallCommand(packages=("pkg=3.0",)),
            {"pkg": ["3.0"]},
            id="pinned-install",
        ),
        pytest.param(
            ["1.0"],
            {},
            None,
            DnfInstallCommand(packages=("pkg=1:1.0",)),
            {"pkg": ["1:1.0"]},
            id="epoch-newer-than-candidate",
        ),
        pytest.param(
            ["1.0"],
            {"/tmp/pkg.rpm": {"name": "pkg", "version": "3.0"}},
            None,
            RpmInstallCommand(src="/tmp/pkg.rpm"),
            {"pkg": ["3.0"]},
            id="rpm-install",
        ),
        pytest.param(
            ["1.0", "3.0"],
            {},
            None,
            DnfRemoveCommand(packages=("pkg=1.0",)),
            {"pkg": ["3.0"]},
            id="partial-removal",
        ),
        pytest.param(
            ["1.0", "3.0"],
            {},
            ("pkg",),
            DnfGroupInstallCommand(group="group"),
            {"pkg": ["1.0", "3.0"]},
            id="group-install",
        ),
    ],
)
async def test_dnf_mutations_retire_pending_upgrade_when_newer_than_candidate(
    versions, rpm_files, group_packages, command, expected_packages
):
    host = SimulatedHost(
        name="h",
        packages={"pkg": list(versions)},
        dnf_upgradable=[
            {"name": "pkg", "installed": "1.0", "candidate": "2.0"}
        ],
        rpm_files=rpm_files,
        available_groups={"group"} if group_packages else set(),
        group_packages={"group": group_packages} if group_packages else {},
    )
    await send_command(host, command)
    assert host.packages == expected_packages
    assert host.dnf_upgradable == []

    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in dnf.packages(ctx, packages=("pkg",), latest=True)]
    assert commands == []
    assert not ctx.changed
    assert ctx.reason == "all packages present"


async def test_dnf_remove_seam_retires_pending_upgrade_when_package_is_removed():
    host = SimulatedHost(
        name="h",
        packages={"git": ["1.0"]},
        dnf_upgradable=[
            {"name": "git", "installed": "1.0", "candidate": "2.0"}
        ],
    )
    await send_command(host, DnfRemoveCommand(packages=("git",)))
    assert host.packages == {}
    assert host.dnf_upgradable == []


async def test_dnf_remove_seam_keeps_pending_upgrade_for_a_remaining_version():
    host = SimulatedHost(
        name="h",
        packages={"nodejs": ["16.19.0", "16.20.1"]},
        dnf_upgradable=[
            {"name": "nodejs", "installed": "16.20.1", "candidate": "16.20.2"}
        ],
    )
    await send_command(host, DnfRemoveCommand(packages=("nodejs=16.19.0",)))
    assert host.packages == {"nodejs": ["16.20.1"]}
    assert host.dnf_upgradable == [
        {"name": "nodejs", "installed": "16.20.1", "candidate": "16.20.2"}
    ]


async def test_dnf_remove_seam_updates_pending_installed_version_after_partial_removal():
    host = SimulatedHost(
        name="h",
        packages={"nodejs": ["16.19.0", "16.20.1"]},
        dnf_upgradable=[
            {"name": "nodejs", "installed": "16.20.1", "candidate": "16.20.2"}
        ],
    )
    await send_command(host, DnfRemoveCommand(packages=("nodejs=16.20.1",)))
    assert host.packages == {"nodejs": ["16.19.0"]}
    assert host.dnf_upgradable == [
        {"name": "nodejs", "installed": "16.19.0", "candidate": "16.20.2"}
    ]


async def test_dnf_remove_seam_uses_rpm_order_for_remaining_pending_version():
    host = SimulatedHost(
        name="h",
        packages={"pkg": ["1.9.0", "1.10.0", "1.11.0"]},
        dnf_upgradable=[
            {"name": "pkg", "installed": "1.11.0", "candidate": "1.12.0"}
        ],
    )
    await send_command(host, DnfRemoveCommand(packages=("pkg=1.11.0",)))
    assert host.packages == {"pkg": ["1.9.0", "1.10.0"]}
    assert host.dnf_upgradable == [
        {"name": "pkg", "installed": "1.10.0", "candidate": "1.12.0"}
    ]


async def test_dnf_rpm_install_seam_reconciles_pending_upgrade():
    candidate = RPM_FILE_VERSION
    pending: DnfPackageUpgrade = {
        "name": RPM_FILE_NAME,
        "installed": "0.9-1.el9",
        "candidate": candidate,
    }
    host = SimulatedHost(
        name="h",
        packages={RPM_FILE_NAME: ["0.9-1.el9"]},
        rpm_files={RPM_FILE_PATH: RPM_FILE_INFO},
        dnf_upgradable=[pending],
    )
    await send_command(host, RpmInstallCommand(src=RPM_FILE_PATH))
    assert host.packages == {RPM_FILE_NAME: [candidate]}
    assert host.dnf_upgradable == []

    older = SimulatedHost(
        name="h",
        packages={RPM_FILE_NAME: ["0.9-1.el9"]},
        rpm_files={RPM_FILE_PATH: {"name": RPM_FILE_NAME, "version": "1.0-1.el9"}},
        dnf_upgradable=[
            {"name": RPM_FILE_NAME, "installed": "0.9-1.el9", "candidate": "2.0-1.el9"}
        ],
    )
    await send_command(older, RpmInstallCommand(src=RPM_FILE_PATH))
    assert older.packages == {RPM_FILE_NAME: ["1.0-1.el9"]}
    assert older.dnf_upgradable == [
        {"name": RPM_FILE_NAME, "installed": "1.0-1.el9", "candidate": "2.0-1.el9"}
    ]


async def test_dnf_downgrade_seam_updates_pending_installed_version():
    host = SimulatedHost(
        name="h",
        packages={"nodejs": ["18.19.0"]},
        dnf_upgradable=[
            {"name": "nodejs", "installed": "18.19.0", "candidate": "18.20.2"}
        ],
    )
    await send_command(host, DnfDowngradeCommand(packages=("nodejs=17.0.0",)))
    assert host.packages == {"nodejs": ["17.0.0"]}
    assert host.dnf_upgradable == [
        {"name": "nodejs", "installed": "17.0.0", "candidate": "18.20.2"}
    ]


async def test_dnf_downgrade_seam_retires_pending_upgrade_at_candidate():
    host = SimulatedHost(
        name="h",
        packages={"git": ["1.0"]},
        dnf_upgradable=[
            {"name": "git", "installed": "1.0", "candidate": "2.0"}
        ],
    )
    await send_command(host, DnfDowngradeCommand(packages=("git=2.0",)))
    assert host.packages == {"git": ["2.0"]}
    assert host.dnf_upgradable == []


def test_dnf_version_glob_pin_helpers():
    """The pure comparison behind the gate: only ``*``, ``?`` and ``[`` mark a
    pattern (none can occur in an RPM version or release -- an epoch colon
    does not either), the match is a case-sensitive ``fnmatch`` of the whole
    string, and a pattern is tested against every installed version."""
    assert _is_version_glob("16.*")
    assert _is_version_glob("16.20.?")
    assert _is_version_glob("16.[0-9]")
    assert not _is_version_glob("16.20.2-1.el9")
    assert not _is_version_glob("2:9.1-1.el9")
    assert _pin_satisfied_by("16.*", "16.20.2-1.el9")
    assert not _pin_satisfied_by("16.*", "18.20.4-1.el9")
    assert _pin_satisfied_by("16.20.?", "16.20.2")
    assert _pin_satisfied_by("16.[0-9].0", "16.2.0")
    # A literal pin is plain equality, never a prefix match.
    assert _pin_satisfied_by("16.20.2", "16.20.2")
    assert not _pin_satisfied_by("16.20", "16.20.2")
    assert _pin_satisfied_by_any("16.*", ["15.14.0", "16.20.2"])
    assert not _pin_satisfied_by_any("16.*", ["15.14.0", "18.20.4"])
    assert not _pin_satisfied_by_any("16.*", [])


async def test_dnf_install_seam_glob_pin_resolves_a_matching_version():
    """Issue #80's seam: a wildcard install records a matching already-recorded
    version of the name when one exists (what real dnf resolves the glob to)
    and the pattern itself otherwise -- which satisfies its own pin on the
    next pass."""
    host = SimulatedHost(name="h", packages={"nodejs": ["16.20.2-1.el9"]})
    await send_command(host, DnfInstallCommand(packages=("nodejs=16.*",)))
    assert host.packages == {"nodejs": ["16.20.2-1.el9"]}

    await send_command(host, DnfInstallCommand(packages=("nodejs=18.*",)))
    assert host.packages == {"nodejs": ["18.*"]}


async def test_dnf_remove_seam_glob_pin_drops_matching_versions():
    """A wildcard removal drops every version the pattern matches -- the same
    ``_pin_satisfied_by`` comparison the operation's presence gate makes --
    and leaves the rest of the name's versions installed."""
    host = SimulatedHost(
        name="h", packages={"nodejs": ["16.19.0", "16.20.2", "18.19.0"]}
    )
    await send_command(host, DnfRemoveCommand(packages=("nodejs=16.*",)))
    assert host.packages == {"nodejs": ["18.19.0"]}
    await send_command(host, DnfRemoveCommand(packages=("nodejs=18.*",)))
    assert host.packages == {}


async def test_dnf_packages_glob_pin_end_to_end_converges():
    """Issue #80's acceptance, end to end: a wildcard pin on a host already at
    a matching 16.x is a no-op from the first pass, and on a host at another
    line the install lands once and the second run converges -- a pinned
    ``nodejs=16.*`` request (geerlingguy.nodejs's ``nodejs-16*`` glob) neither
    churns nor re-fires its handler."""

    def glob_deploy(host):
        yield op(
            dnf.packages,
            name="Install any Node 16.x",
            packages=("nodejs=16.*",),
            sudo=True,
        )

    satisfied = SimulatedHost(name="h", packages={"nodejs": ["16.20.2-1.el9"]})
    _plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        glob_deploy,
        host_factory=lambda entry: satisfied,
    )
    (entry,) = report.log
    assert not entry.changed
    assert entry.reason == "all packages present"
    assert entry.commands == ()

    other = SimulatedHost(name="h", packages={"nodejs": ["18.20.4-1.el9"]})

    def factory(entry):
        return other

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        glob_deploy,
        host_factory=factory,
    )
    (entry2,) = report2.log
    assert entry2.changed
    assert entry2.commands == (DnfInstallCommand(packages=("nodejs=16.*",)),)
    log = format_log(report2, show_commands=True)
    assert "sudo dnf install -y 'nodejs-16.*'" in log

    _plans3, report3, _hosts3 = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        glob_deploy,
        host_factory=factory,
    )
    (entry3,) = report3.log
    assert not entry3.changed
    assert entry3.reason == "all packages present"
    assert entry3.commands == ()


async def test_dnf_packages_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    strips the ``name``/``sudo`` meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in dnf.packages(ctx, packages=("nginx",), future_flag=True)
    ]
    assert commands == [DnfInstallCommand(packages=("nginx",))]


async def test_dnf_options_flow_through_run_and_format_log():
    """End-to-end: clean/update/install all execute and render in the log."""

    def opts_deploy(host):
        yield op(
            dnf.packages,
            name="Update and install nginx",
            packages=("nginx",),
            clean=True,
            update=True,
        )

    _plans, report, (host,) = await run(
        [{"host": "a", "family": "RedHat", "connection": {}}],
        opts_deploy,
        host_factory=SimulatedHost.from_inventory,
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        DnfCleanCommand(),
        DnfUpdateCommand(),
        DnfInstallCommand(packages=("nginx",)),
    )
    assert host.packages == {"nginx": [""]}
    log = format_log(report, show_commands=True)
    assert "$ dnf clean all" in log
    assert "$ dnf update -y" in log
    assert "$ dnf install -y nginx" in log


async def test_dnf_version_pin_install_simulates_by_name():
    """The simulated seam records the pin's version under the bare name, so
    the version-aware comparison and the fresh-fact-cache property hold for
    pinned installs too."""

    def pinned_deploy(host):
        yield op(dnf.packages, name="Install pinned nginx", packages=("nginx=1.23.0",))

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], pinned_deploy)
    assert plans["h"][0].changed
    report = await run_apply(runtimes, plans=plans)
    assert report.log[0].changed
    assert host.packages == {"nginx": ["1.23.0"]}
    # A second prepare sees the name as installed: no change.
    _runtimes, plans2 = await run_prepare([host], pinned_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"


async def test_dnf_version_pin_downgrade_simulates_and_converges():
    """End-to-end: ``allow_downgrade=True`` downgrades an already-installed
    name to the pinned version through the simulated seam, and a second
    prepare sees the exact version as present and plans no change."""

    def pinned_deploy(host):
        yield op(
            dnf.packages,
            name="Downgrade pinned nginx",
            packages=("nginx=1.23.0",),
            allow_downgrade=True,
        )

    host = SimulatedHost(name="h", packages={"nginx": ["1.24.0"]})
    runtimes, plans = await run_prepare([host], pinned_deploy)
    assert plans["h"][0].changed
    assert plans["h"][0].reason == "1 package(s) to downgrade"
    report = await run_apply(runtimes, plans=plans)
    assert report.log[0].changed
    assert host.packages == {"nginx": ["1.23.0"]}
    # A second prepare now sees the exact pinned version: no change.
    _runtimes, plans2 = await run_prepare([host], pinned_deploy)
    assert not plans2["h"][0].changed
    assert plans2["h"][0].reason == "all packages present"


async def test_dnf_packages_skips_the_provides_query_when_every_name_hits():
    """The fallback costs nothing on the common path: when the names-only index
    settles every request, no ``--whatprovides`` shell is issued at all."""
    host = ScriptedShellHost(
        {"rpm -qa": f"clamav {EL9_CLAMAV_VERSION}\nclamav-data {EL9_CLAMAV_VERSION}\n"}
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in dnf.packages(ctx, packages=("clamav", "clamav-data"))
    ]
    assert commands == []
    assert not ctx.changed
    assert len(host.shells) == 1
    assert not any("--whatprovides" in shell for shell in host.shells)


async def test_dnf_packages_queries_provides_once_for_only_the_missed_names():
    """Over the real-transport path the residual misses are resolved in one
    batched query naming only those capabilities, and the provider rows it
    returns settle the request."""
    marker = RpmProvides.CAPABILITY_MARKER
    host = ScriptedShellHost(
        {
            "rpm -qa": (
                f"clamav {EL9_CLAMAV_VERSION}\n"
                f"clamav-data {EL9_CLAMAV_VERSION}\n"
            ),
            "--whatprovides": (
                f"{marker} clamav-update\n"
                f"clamav-freshclam {EL9_CLAMAV_VERSION}\n"
                f"{marker} clamav-scanner-systemd\n"
                f"clamd {EL9_CLAMAV_VERSION}\n"
            ),
        }
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in dnf.packages(ctx, packages=EL9_CLAMAV_REQUEST)]
    assert commands == []
    assert not ctx.changed
    queries = [shell for shell in host.shells if "--whatprovides" in shell]
    assert len(queries) == 1
    assert "for capability in clamav-update clamav-scanner-systemd; do" in queries[0]
    assert "for capability in clamav " not in queries[0]


async def test_dnf_packages_virtual_provides_converge_through_run():
    """End-to-end through ``run``: on a host whose providers are already
    installed the deploy plans no change and issues no command, so a handler
    attached to the request never fires -- the issue's symptom."""

    def clamav_deploy(host):
        yield op(
            dnf.packages,
            name="Install ClamAV",
            packages=EL9_CLAMAV_REQUEST,
            sudo=True,
        )

    def factory(entry):
        host = SimulatedHost.from_inventory(entry)
        host.packages = dict(EL9_CLAMAV_PACKAGES)
        host.rpm_provides = [dict(row) for row in EL9_CLAMAV_PROVIDES]
        return host

    _plans, report, (host,) = await run(
        [{"host": "a", "family": "RedHat", "connection": {}}],
        clamav_deploy,
        host_factory=factory,
    )
    (entry,) = report.log
    assert not entry.changed
    assert entry.commands == ()
    assert host.packages == EL9_CLAMAV_PACKAGES
    assert "$ dnf install" not in format_log(report, show_commands=True)


async def test_dnf_repo_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot, like every other
    dnf operation; op() already strips the meta-parameters."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in dnf.repo(
            ctx, src="DockerCE", baseurl=DOCKER_BASEURL, future_flag=True
        )
    ]
    assert commands == [
        DnfRepoUploadCommand(content=DOCKER_REPO_CONTENT, dest=REPO_SPOOL),
        DnfRepoInstallCommand(spool=REPO_SPOOL, dest=DOCKER_REPO_PATH),
    ]


def test_dnf_repo_upload_command_renders_as_an_unprivileged_scp():
    """The spool transfer has no shell(); it renders via __str__ and -- being a
    TransferCommand -- is never elevated, even though dnf.repo's request is
    sudo=True for the install half. The content rides as data, so the literal
    ``$basearch`` can never be shell-expanded."""
    cmd = DnfRepoUploadCommand(content=DOCKER_REPO_CONTENT, dest=REPO_SPOOL)
    assert not hasattr(cmd, "shell")
    assert str(cmd) == f"scp <repo file> -> {REPO_SPOOL}"
    assert command_shell(cmd) == f"scp <repo file> -> {REPO_SPOOL}"
    assert command_shell(cmd, sudo=True) == f"scp <repo file> -> {REPO_SPOOL}"


async def test_dnf_repo_simulated_seam_spools_then_installs():
    """send_command maps the transfer onto remote_files (via put_file) and the
    install onto the dest path with a root-owned 0644 file_stats row while
    clearing the spool file -- the two-step effect of one dnf.repo request."""
    host = SimulatedHost(name="h")
    await send_command(
        host,
        DnfRepoUploadCommand(content=DOCKER_REPO_CONTENT, dest=REPO_SPOOL),
    )
    assert host.remote_files[REPO_SPOOL] == DOCKER_REPO_CONTENT.encode()
    await send_command(
        host, DnfRepoInstallCommand(spool=REPO_SPOOL, dest=DOCKER_REPO_PATH)
    )
    assert host.remote_files[DOCKER_REPO_PATH] == DOCKER_REPO_CONTENT.encode()
    assert REPO_SPOOL not in host.remote_files
    assert DOCKER_REPO_PATH in host.existing_files
    assert host.file_stats[DOCKER_REPO_PATH] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(DOCKER_REPO_CONTENT.encode()),
    }


async def test_dnf_repo_end_to_end_write_then_noop():
    """Through run(): the first apply writes the file into the simulated remote
    filesystem; a second run sees the matching content and is a no-op. The
    request kwargs are plain strings, so the determinism guard holds with no
    module-level constant (unlike files.put's identity-compared IO source)."""

    def repo_deploy(host):
        yield op(
            dnf.repo,
            name="Add DockerCE repo",
            src="DockerCE",
            baseurl=DOCKER_BASEURL,
            sudo=True,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's write

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], repo_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        DnfRepoUploadCommand(content=DOCKER_REPO_CONTENT, dest=REPO_SPOOL),
        DnfRepoInstallCommand(spool=REPO_SPOOL, dest=DOCKER_REPO_PATH),
    )
    assert host.remote_files[DOCKER_REPO_PATH] == DOCKER_REPO_CONTENT.encode()
    assert REPO_SPOOL not in host.remote_files  # install cleaned the spool
    log = format_log(report, show_commands=True)
    assert f"    $ scp <repo file> -> {REPO_SPOOL}" in log
    assert "    $ sudo sh -c " in log

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], repo_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == f"repo file already up to date ({DOCKER_REPO_PATH})"


async def test_dnf_repo_remove_after_write_in_one_deploy():
    """The apply phase's fresh per-step fact cache sees the write, so a following
    present=False in the same deploy removes it -- while the prepare plan (which
    never sends) still shows the removal as a no-op."""

    def repo_deploy(host):
        yield op(dnf.repo, name="add", src="DockerCE", baseurl=DOCKER_BASEURL)
        yield op(dnf.repo, name="remove", src="DockerCE", present=False)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], repo_deploy)
    assert plans["h"][0].changed  # write: absent -> differs
    assert not plans["h"][1].changed  # remove: still absent during prepare
    report = await run_apply(runtimes, plans=plans)
    add, remove = report.log
    assert add.changed
    assert remove.changed
    assert remove.reason == f"repo file {DOCKER_REPO_PATH} present, will remove"
    assert host.remote_files == {}


async def test_dnf_repo_proxy_password_installs_0600():
    """A proxy_password tightens the install mode to 0600; the simulated
    install seam records that mode in file_stats so a later deploy sees the
    credential-protected file."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in dnf.repo(
            ctx,
            src="DockerCE",
            baseurl=DOCKER_BASEURL,
            proxy="http://proxy.example.com:3128",
            proxy_password="s3cret",
        )
    ]
    for cmd in commands:
        await send_command(host, cmd)
    assert host.file_stats[DOCKER_REPO_PATH]["mode"] == 600


async def test_dnf_repo_datadog_options_end_to_end_write_then_noop():
    """Through run(): the extended options are plain hashable kwargs, so the
    determinism guard holds; the first apply writes the file and a second run
    with identical arguments is a no-op."""

    def repo_deploy(host):
        yield op(
            dnf.repo,
            name="Add restricted repo",
            src="DockerCE",
            baseurl=DOCKER_BASEURL,
            includepkgs="docker-ce docker-ce-cli containerd.io",
            repo_gpgcheck=False,
            sudo=True,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], repo_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    content = host.remote_files[DOCKER_REPO_PATH].decode()
    assert "repo_gpgcheck=0\n" in content
    assert content.endswith("includepkgs=docker-ce docker-ce-cli containerd.io\n")

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], repo_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == f"repo file already up to date ({DOCKER_REPO_PATH})"


async def test_dnf_repo_packagecloud_options_end_to_end_write_then_noop():
    """Through run(): the varnish role's packagecloud repository — module_hotfixes
    and priority ride as plain hashable kwargs, append in a fixed order after
    the datadog block, and the second apply with identical arguments is a
    no-op (issue #84)."""

    def repo_deploy(host):
        yield op(
            dnf.repo,
            name="Add Varnish packagecloud.io yum repo",
            src="varnishcache_varnish76",
            baseurl="https://packagecloud.io/varnishcache/varnish76/el/9/$basearch",
            description="Varnish Cache packagecloud.io repository.",
            gpgkey="https://packagecloud.io/varnishcache/varnish76/gpgkey",
            repo_gpgcheck=False,
            module_hotfixes=True,
            priority=99,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    path = "/etc/yum.repos.d/varnishcache_varnish76.repo"

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], repo_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert host.remote_files[path].decode() == (
        "[varnishcache_varnish76]\n"
        "name=Varnish Cache packagecloud.io repository.\n"
        "baseurl=https://packagecloud.io/varnishcache/varnish76/el/9/$basearch\n"
        "enabled=1\n"
        "gpgcheck=1\n"
        "gpgkey=https://packagecloud.io/varnishcache/varnish76/gpgkey\n"
        "repo_gpgcheck=0\n"
        "module_hotfixes=1\n"
        "priority=99\n"
    )

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], repo_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == f"repo file already up to date ({path})"


async def test_dnf_makecache_is_stateless_and_unscoped():
    """No fact is read: the operation always reports a change and yields the
    bare ``dnf -y makecache``; unknown kwargs are absorbed."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in dnf.makecache(ctx, future_flag=True)]
    assert ctx.changed
    assert ctx.reason == "dnf makecache"
    assert commands == [DnfMakecacheCommand()]
    assert commands[0].shell() == "dnf -y makecache"


async def test_dnf_cache_ops_after_repo_write_in_one_deploy():
    """The role's sequence in ONE deploy: write the repo file, then the scoped
    clean-metadata and makecache refreshes. All three apply; on a second run
    the repo write is a no-op while the stateless cache ops still report a
    change (unconditional refresh -- no cross-phase fact gating)."""

    def cache_deploy(host):
        yield op(
            dnf.repo,
            name="Add DockerCE repo",
            src="DockerCE",
            baseurl=DOCKER_BASEURL,
            sudo=True,
        )
        yield op(
            dnf.clean,
            name="Drop stale DockerCE metadata",
            what="metadata",
            repos=("DockerCE",),
            sudo=True,
        )
        yield op(
            dnf.makecache,
            name="Refresh DockerCE metadata",
            repos=("DockerCE",),
            sudo=True,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], cache_deploy, host_factory=factory
    )
    write, clean_entry, makecache_entry = report.log
    assert write.changed
    assert clean_entry.changed
    assert clean_entry.commands == (
        DnfCleanCommand(what="metadata", repos=("DockerCE",)),
    )
    assert makecache_entry.changed
    assert makecache_entry.commands == (DnfMakecacheCommand(repos=("DockerCE",)),)
    assert host.remote_files[DOCKER_REPO_PATH] == DOCKER_REPO_CONTENT.encode()
    log = format_log(report, show_commands=True)
    assert "    $ sudo dnf clean metadata '--disablerepo=*' --enablerepo=DockerCE" in log
    assert "    $ sudo dnf -y makecache '--disablerepo=*' --enablerepo=DockerCE" in log

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], cache_deploy, host_factory=factory
    )
    write2, clean2, makecache2 = report2.log
    assert not write2.changed
    assert clean2.changed
    assert makecache2.changed


async def test_dnf_rpm_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already strips
    the ``name``/``sudo`` meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h", rpm_files={RPM_FILE_PATH: RPM_FILE_INFO})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in dnf.rpm(ctx, src=RPM_FILE_PATH, future_flag=True)]
    assert commands == [RpmInstallCommand(src=RPM_FILE_PATH)]


async def test_dnf_rpm_simulated_seam_mutates_state():
    """``send_command`` maps the install descriptor onto the simulated state: the
    file's name/version land in ``rpm_packages`` and the name in ``packages`` (so
    ``DnfPackages`` sees it too)."""
    host = SimulatedHost(name="h", rpm_files={RPM_FILE_PATH: RPM_FILE_INFO})
    await send_command(host, RpmInstallCommand(src=RPM_FILE_PATH))
    assert host.rpm_packages == {RPM_FILE_NAME: RPM_FILE_VERSION}
    assert RPM_FILE_NAME in host.packages


async def test_dnf_rpm_end_to_end_install_then_noop():
    """Through run(): the first apply installs the ``.rpm`` into the simulated
    state; a second run sees the matching installed version and is a no-op. The
    request kwargs are plain strings, so the determinism guard holds with no
    module-level constant."""

    def rpm_deploy(host):
        yield op(
            dnf.rpm,
            name="Install foo from a .rpm",
            src=RPM_FILE_PATH,
            sudo=True,
        )

    host = SimulatedHost(name="h", rpm_files={RPM_FILE_PATH: RPM_FILE_INFO})

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's install

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], rpm_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (RpmInstallCommand(src=RPM_FILE_PATH),)
    assert host.rpm_packages == {RPM_FILE_NAME: RPM_FILE_VERSION}
    assert f"sudo rpm -i {RPM_FILE_PATH}" in format_log(report, show_commands=True)

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], rpm_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == f"rpm {RPM_FILE_PATH} is installed"


async def test_dnf_rpm_remove_after_install_in_one_deploy():
    """The apply phase's fresh per-step fact cache sees the install, so a following
    present=False in the same deploy removes it -- while the prepare plan (which
    never sends) still shows the removal as a no-op."""

    def rpm_deploy(host):
        yield op(dnf.rpm, name="install", src=RPM_FILE_PATH)
        yield op(dnf.rpm, name="remove", src=RPM_FILE_PATH, present=False)

    host = SimulatedHost(name="h", rpm_files={RPM_FILE_PATH: RPM_FILE_INFO})
    runtimes, plans = await run_prepare([host], rpm_deploy)
    assert plans["h"][0].changed  # install: file present, package absent
    assert not plans["h"][1].changed  # remove: still absent during prepare
    report = await run_apply(runtimes, plans=plans)
    install, remove = report.log
    assert install.changed
    assert remove.changed
    assert remove.reason == f"rpm {RPM_FILE_PATH} installed, will remove"
    assert host.rpm_packages == {}
    assert RPM_FILE_NAME not in host.packages


async def test_dnf_rpm_converges_after_the_staged_file_is_cleaned_up():
    """End to end: the first pass installs from the staged ``.rpm``, a tmpreaper
    takes the artifact away, and the second pass -- with the hint -- reports no
    change instead of the ``CommandError`` ``rpm -i`` used to raise on an
    already-converged host (issue #55)."""

    def rpm_deploy(host):
        yield op(
            dnf.rpm,
            name="Install the vendor release package",
            src=RPM_FILE_PATH,
            package=RPM_FILE_NAME,
            version=RPM_FILE_VERSION,
            sudo=True,
        )

    host = SimulatedHost(name="h", rpm_files={RPM_FILE_PATH: RPM_FILE_INFO})

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's install

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], rpm_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (RpmInstallCommand(src=RPM_FILE_PATH),)

    del host.rpm_files[RPM_FILE_PATH]  # the artifact is cleaned out of /tmp

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], rpm_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.commands == ()
    assert entry2.reason == (
        f"rpm {RPM_FILE_NAME} is installed (staged file {RPM_FILE_PATH} absent)"
    )


def test_rpm_gpg_keys_command_queries_the_pseudo_packages():
    """The query selects the gpg-pubkey pseudo-package name and prints
    VERSION (key id), RELEASE and SUMMARY -- the rpmdb view of the keyring,
    which ``dnf list installed`` never shows."""
    assert RpmGpgKeys.COMMAND == (
        "rpm -qa gpg-pubkey --queryformat '%{VERSION} %{RELEASE} %{SUMMARY}\n'"
    )


async def test_rpm_gpg_keys_seam_read_is_a_sorted_copy():
    """The seam answer sorts by keyid then release and is copy-on-read:
    mutating the returned entries never touches simulated state."""
    host = SimulatedHost(
        name="h",
        rpm_gpg_keys=[
            {"keyid": "4172a230", "release": "53a0b1c2", "summary": "gpg(datadog)"},
            {"keyid": "060a6254", "release": "572bde81", "summary": "gpg(docker)"},
        ],
    )
    result = await RpmGpgKeys.process(host)
    assert [entry["keyid"] for entry in result] == ["060a6254", "4172a230"]
    result[0]["summary"] = "mutated"
    result.append({"keyid": "ffffffff", "release": "0", "summary": ""})
    assert host.rpm_gpg_keys == [
        {"keyid": "4172a230", "release": "53a0b1c2", "summary": "gpg(datadog)"},
        {"keyid": "060a6254", "release": "572bde81", "summary": "gpg(docker)"},
    ]


# A stand-in ASCII-armored GPG public key. dnf.key imports the *content* of an
# IO stream (never a path), so the tests only need opaque, stable bytes; the
# simulated host records them verbatim.
GPG_KEY_BYTES = (
    b"-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
    b"mQIN reemote test key material\n"
    b"-----END PGP PUBLIC KEY BLOCK-----\n"
)


# dnf.key imports into the rpm keyring (no managed dest), so the spool dir is
# keyed on a fixed constant; the import rm -rf's the whole directory.
KEY_SPOOL = _key_spool_path()


async def test_dnf_key_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already strips
    the name/sudo meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    stream = io.BytesIO(GPG_KEY_BYTES)
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in dnf.key(ctx, src=stream, future_flag=True)]
    assert commands == [
        DnfKeyUploadCommand(src=stream, dest=KEY_SPOOL),
        DnfKeyImportCommand(path=KEY_SPOOL),
    ]


def test_dnf_key_upload_command_renders_as_an_unprivileged_scp():
    """The spool transfer has no shell(); it renders via __str__ and -- being a
    TransferCommand -- is never elevated, even though dnf.key's request is
    sudo=True for the import half. This is the command_shell guard: the log
    shows a plain ``scp ...``, never a misleading ``sudo scp ...``."""
    stream = io.BytesIO(GPG_KEY_BYTES)
    cmd = DnfKeyUploadCommand(src=stream, dest=KEY_SPOOL)
    assert not hasattr(cmd, "shell")
    assert str(cmd) == f"scp <stream> -> {KEY_SPOOL}"
    assert command_shell(cmd) == f"scp <stream> -> {KEY_SPOOL}"
    assert command_shell(cmd, sudo=True) == f"scp <stream> -> {KEY_SPOOL}"


async def test_dnf_key_simulated_seam_spools_then_imports():
    """send_command maps the transfer onto remote_files (via put_file) and the
    import onto imported_keys while clearing the spool file -- the two-step
    effect of one dnf.key request."""
    host = SimulatedHost(name="h")
    stream = io.BytesIO(GPG_KEY_BYTES)
    await send_command(host, DnfKeyUploadCommand(src=stream, dest=KEY_SPOOL))
    assert host.remote_files[KEY_SPOOL] == GPG_KEY_BYTES
    await send_command(host, DnfKeyImportCommand(path=KEY_SPOOL))
    assert host.imported_keys == {GPG_KEY_BYTES}
    assert KEY_SPOOL not in host.remote_files


async def test_dnf_key_end_to_end_imports_over_run():
    """Through run(): the apply phase spools the stream by scp then imports it,
    so the simulated host records the key and the spool file is gone. The stream
    is one object captured by the deploy closure, so both phases pass the
    identical object and the determinism guard holds. The log shows the transfer
    unprivileged and only the import elevated."""
    stream = io.BytesIO(GPG_KEY_BYTES)

    def key_deploy(host):
        yield op(dnf.key, name="Import GPG key", src=stream, sudo=True)

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], key_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        DnfKeyUploadCommand(src=stream, dest=KEY_SPOOL),
        DnfKeyImportCommand(path=KEY_SPOOL),
    )
    assert host.imported_keys == {GPG_KEY_BYTES}
    assert KEY_SPOOL not in host.remote_files
    log = format_log(report, show_commands=True)
    assert f"    $ scp <stream> -> {KEY_SPOOL}" in log
    assert "    $ sudo sh -c " in log


async def test_dnf_key_dry_run_plans_without_importing():
    """dry=True materializes the plan (no keyid -> stateless, changed, two
    commands) but sends nothing, so no key is imported and no spool file is
    written."""
    stream = io.BytesIO(GPG_KEY_BYTES)

    def key_deploy(host):
        yield op(dnf.key, name="Import GPG key", src=stream, sudo=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        key_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert len(planned.commands) == 2
    assert host.imported_keys == set()
    assert host.remote_files == {}


async def test_dnf_key_fresh_stream_per_phase_trips_determinism():
    """The stream is compared by identity, so a deploy that builds a new one per
    invocation diverges between the prepare and apply phases and the guard
    raises -- the reason the example hoists its stream to a module constant."""

    def key_deploy(host):
        yield op(dnf.key, name="Import GPG key", src=io.BytesIO(GPG_KEY_BYTES))

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], key_deploy)
    with pytest.raises(DeterminismError):
        await run_apply(runtimes, plans=plans)


# The legacy Datadog signing key the ansible-datadog role removes by default
# (datadog_rpm_remove_keys: [4172A230]), as rpm stores it: lowercased short id
# plus the hex creation-timestamp release of the gpg-pubkey pseudo-package.
LEGACY_KEY_ENTRY = {
    "keyid": "4172a230",
    "release": "53a0b1c2",
    "summary": "gpg(Datadog, Inc. (Datadog RPM key) <package@datadoghq.com>)",
}


async def test_dnf_key_remove_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot on the removal
    direction too; op() already strips the name/sudo meta-parameters."""
    host = SimulatedHost(name="h", rpm_gpg_keys=[dict(LEGACY_KEY_ENTRY)])
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in dnf.key(
            ctx, keyid="4172a230", present=False, future_flag=True
        )
    ]
    assert commands == [DnfKeyRemoveCommand(keyid="4172a230", release="53a0b1c2")]


async def test_dnf_key_remove_simulated_seam_mutates_state():
    """send_command maps the erase onto rpm_gpg_keys: the named entry goes,
    the others stay, and imported_keys (the import-event observation store)
    is untouched."""
    other = {"keyid": "060a6254", "release": "572bde81", "summary": "gpg(docker)"}
    host = SimulatedHost(
        name="h", rpm_gpg_keys=[dict(LEGACY_KEY_ENTRY), dict(other)]
    )
    host.imported_keys.add(GPG_KEY_BYTES)
    await send_command(
        host, DnfKeyRemoveCommand(keyid="4172a230", release="53a0b1c2")
    )
    assert host.rpm_gpg_keys == [other]
    assert host.imported_keys == {GPG_KEY_BYTES}


async def test_dnf_key_import_seam_registers_an_rpmdb_entry():
    """The simulated import also records a stub RpmGpgKey entry (keyid and
    release derived from the content hash -- no OpenPGP parsing is modeled),
    so RpmGpgKeys reports the import and a re-import of the same bytes adds
    no duplicate."""
    host = SimulatedHost(name="h")
    stream = io.BytesIO(GPG_KEY_BYTES)
    await send_command(host, DnfKeyUploadCommand(src=stream, dest=KEY_SPOOL))
    await send_command(host, DnfKeyImportCommand(path=KEY_SPOOL))
    assert len(host.rpm_gpg_keys) == 1
    entry = host.rpm_gpg_keys[0]
    assert entry["summary"] == "gpg(reemote simulated key)"
    assert await RpmGpgKeys.process(host) == [entry]
    stream.seek(0)
    await send_command(host, DnfKeyUploadCommand(src=stream, dest=KEY_SPOOL))
    await send_command(host, DnfKeyImportCommand(path=KEY_SPOOL))
    assert len(host.rpm_gpg_keys) == 1


async def test_dnf_key_remove_end_to_end_over_run():
    """Through run(): the first removal request erases the seeded key (the
    log shows the elevated rpm -e), and the identical second request is a
    no-op in the apply phase because the fresh per-step fact cache sees the
    erase -- the same fact-gated idempotence the import direction has with
    ``keyid``."""

    def key_deploy(host):
        yield op(
            dnf.key,
            name="Remove legacy GPG key",
            keyid="4172A230",
            present=False,
            sudo=True,
        )
        yield op(
            dnf.key,
            name="Remove legacy GPG key again",
            keyid="4172A230",
            present=False,
            sudo=True,
        )

    host = SimulatedHost(name="h", rpm_gpg_keys=[dict(LEGACY_KEY_ENTRY)])
    plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        key_deploy,
        host_factory=lambda entry: host,
    )
    first, second = report.log
    assert first.changed
    assert first.commands == (
        DnfKeyRemoveCommand(keyid="4172a230", release="53a0b1c2"),
    )
    assert not second.changed
    assert second.commands == ()
    assert host.rpm_gpg_keys == []
    # In the prepare phase nothing is sent, so both requests plan as changes.
    assert all(planned.changed for planned in plans["h"])
    log = format_log(report, show_commands=True)
    assert "    $ sudo rpm -e gpg-pubkey-4172a230-53a0b1c2" in log


async def test_dnf_key_remove_dry_run_plans_without_removing():
    """dry=True materializes the removal plan (changed, one command) but
    sends nothing, so the seeded key stays in the simulated rpm keyring."""

    def key_deploy(host):
        yield op(
            dnf.key,
            name="Remove legacy GPG key",
            keyid="4172A230",
            present=False,
            sudo=True,
        )

    host = SimulatedHost(name="h", rpm_gpg_keys=[dict(LEGACY_KEY_ENTRY)])
    plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        key_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert len(planned.commands) == 1
    assert host.rpm_gpg_keys == [LEGACY_KEY_ENTRY]


async def test_dnf_key_import_keyid_second_deploy_is_noop():
    """Through run(), twice over one persistent host: the first deploy
    imports (the simulated seam records a stub gpg-pubkey entry whose keyid
    is the content hash's last 8 digits), and the identical second deploy is
    a full no-op -- no transfer, no import, changed=False."""
    stub_keyid = hashlib.sha256(GPG_KEY_BYTES).hexdigest()[-8:]
    stream = io.BytesIO(GPG_KEY_BYTES)

    def key_deploy(host):
        yield op(
            dnf.key,
            name="Import GPG key",
            src=stream,
            keyid=stub_keyid,
            sudo=True,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], key_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        DnfKeyUploadCommand(src=stream, dest=KEY_SPOOL),
        DnfKeyImportCommand(path=KEY_SPOOL),
    )
    assert host.imported_keys == {GPG_KEY_BYTES}
    _plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], key_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert not entry.changed
    assert entry.commands == ()
    assert host.imported_keys == {GPG_KEY_BYTES}
    assert len(host.rpm_gpg_keys) == 1


async def test_dnf_key_import_keyid_dry_run_noop_when_present():
    """dry=True with the key already imported plans the no-op (changed=False,
    zero commands) and sends nothing -- the plan a converged host sees."""
    stream = io.BytesIO(GPG_KEY_BYTES)

    def key_deploy(host):
        yield op(
            dnf.key,
            name="Import GPG key",
            src=stream,
            keyid="4172A230",
            sudo=True,
        )

    host = SimulatedHost(name="h", rpm_gpg_keys=[dict(LEGACY_KEY_ENTRY)])
    plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        key_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert not planned.changed
    assert planned.commands == ()
    assert host.imported_keys == set()
    assert host.remote_files == {}


# The module/stream the baseline's own dnf.module operation tests use: enabling
# postgresql:16 and disabling ruby. Reused for command/reason parity below.
MODULE_NAME = "postgresql"


MODULE_STREAM = "16"


async def test_dnf_module_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already strips
    the name/sudo meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in dnf.module(
            ctx, module=MODULE_NAME, stream=MODULE_STREAM, future_flag=True
        )
    ]
    assert commands == [
        DnfModuleEnableCommand(module=MODULE_NAME, stream=MODULE_STREAM)
    ]


async def test_dnf_module_enable_simulated_seam_mutates_state():
    """``send_command`` maps the enable descriptor onto the simulated state: the
    stream lands in ``enabled_modules`` and any disabled marker is cleared, so
    the two module facts stay consistent."""
    host = SimulatedHost(name="h", disabled_modules=[MODULE_NAME])
    await send_command(
        host, DnfModuleEnableCommand(module=MODULE_NAME, stream=MODULE_STREAM)
    )
    assert host.enabled_modules == {MODULE_NAME: MODULE_STREAM}
    assert MODULE_NAME not in host.disabled_modules


async def test_dnf_module_disable_simulated_seam_mutates_state():
    """``send_command`` maps the disable descriptor onto the simulated state: the
    module lands in ``disabled_modules`` (sorted) and any enabled stream is
    cleared."""
    host = SimulatedHost(name="h", enabled_modules={MODULE_NAME: MODULE_STREAM})
    await send_command(host, DnfModuleDisableCommand(module=MODULE_NAME))
    assert host.enabled_modules == {}
    assert host.disabled_modules == [MODULE_NAME]


async def test_dnf_module_end_to_end_enable_then_noop():
    """Through run(): the first apply enables the stream into the simulated
    state (elevated, per the sudo flag); a second run sees it enabled and is a
    no-op. The request kwargs are plain strings, so the determinism guard holds
    with no module-level constant."""

    def module_deploy(host):
        yield op(
            dnf.module,
            name="Enable PostgreSQL 16",
            module=MODULE_NAME,
            stream=MODULE_STREAM,
            sudo=True,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's enable

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], module_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        DnfModuleEnableCommand(module=MODULE_NAME, stream=MODULE_STREAM),
    )
    assert host.enabled_modules == {MODULE_NAME: MODULE_STREAM}
    assert (
        f"sudo dnf module enable -y {MODULE_NAME}:{MODULE_STREAM}" in format_log(report, show_commands=True)
    )

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}], module_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == f"dnf module {MODULE_NAME}:{MODULE_STREAM} is already enabled"


async def test_dnf_module_enable_then_noop_in_one_deploy():
    """The apply phase's fresh per-step fact cache sees the first enable, so a
    second identical enable in the same deploy is a no-op -- while the prepare
    plan (which never sends) shows both as changes against the empty state."""

    def module_deploy(host):
        yield op(dnf.module, name="enable", module=MODULE_NAME, stream=MODULE_STREAM)
        yield op(dnf.module, name="re-enable", module=MODULE_NAME, stream=MODULE_STREAM)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], module_deploy)
    assert plans["h"][0].changed  # enable: empty state -> not enabled
    assert plans["h"][1].changed  # prepare never sends, so still not enabled
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == f"dnf module {MODULE_NAME}:{MODULE_STREAM} is already enabled"
    assert host.enabled_modules == {MODULE_NAME: MODULE_STREAM}


# The group the geerlingguy.ruby role's RedHat branch installs through
# ``ansible.builtin.yum`` (issue #83's trigger) -- a real EL group name that
# carries a space, which is what the quoting tests below exercise.
GROUP_NAME = "Development Tools"


def test_dnf_group_types_normalizer():
    """The helper accepts either spelling, strips and lower-cases tokens, and
    keeps them in the given order."""
    assert _normalize_group_types("mandatory") == ("mandatory",)
    assert _normalize_group_types(("All", " default ")) == ("all", "default")
    with pytest.raises(ValueError, match="groups must name at least one"):
        _normalize_group_types((" ",))
    with pytest.raises(ValueError, match="groups must each be one of"):
        _normalize_group_types("everything")


async def test_dnf_group_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the sibling operations' global-arguments slot; op()
    already strips the name/sudo meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in dnf.group(ctx, GROUP_NAME, future_flag=True)]
    assert commands == [DnfGroupInstallCommand(group=GROUP_NAME)]


async def test_dnf_group_install_simulated_seam_mutates_state():
    """``send_command`` maps the install descriptor onto the group stores: the
    name moves from ``available_groups`` into ``installed_groups``, the store the
    gate re-reads, so a repeat run converges."""
    host = SimulatedHost(name="h", available_groups={GROUP_NAME})
    await send_command(host, DnfGroupInstallCommand(group=GROUP_NAME))
    assert host.installed_groups == {GROUP_NAME}
    assert host.available_groups == set()


async def test_dnf_group_install_seam_seeds_group_packages():
    """``group_packages`` is the membership the removal verbs act on: the install
    puts those names in the package store, leaving an already-installed version
    alone, so the difference between the two removals is observable."""
    host = SimulatedHost(
        name="h",
        available_groups={GROUP_NAME},
        group_packages={GROUP_NAME: ("gcc", "make")},
        packages={"bash": ["5.1.8"]},
    )
    await send_command(host, DnfGroupInstallCommand(group=GROUP_NAME))
    assert host.installed_groups == {GROUP_NAME}
    assert host.packages == {"bash": ["5.1.8"], "gcc": [""], "make": [""]}


async def test_dnf_group_install_seam_reconciles_member_pending_upgrades():
    """Group install preserves member versions and reconciles stale pending rows."""
    host = SimulatedHost(
        name="h",
        available_groups={GROUP_NAME},
        group_packages={GROUP_NAME: ("gcc", "make")},
        packages={"gcc": ["11.0"], "make": ["12.0"]},
        dnf_upgradable=[
            {"name": "gcc", "installed": "11.0", "candidate": "12.0"},
            {"name": "make", "installed": "11.0", "candidate": "12.0"},
        ],
    )
    await send_command(host, DnfGroupInstallCommand(group=GROUP_NAME))
    assert host.packages == {"gcc": ["11.0"], "make": ["12.0"]}
    assert host.dnf_upgradable == [
        {"name": "gcc", "installed": "11.0", "candidate": "12.0"}
    ]


async def test_dnf_group_install_seam_retires_pending_upgrade_at_rpm_newest_candidate():
    host = SimulatedHost(
        name="h",
        available_groups={GROUP_NAME},
        group_packages={GROUP_NAME: ("pkg",)},
        packages={"pkg": ["1.9.0", "1.10.0"]},
        dnf_upgradable=[
            {"name": "pkg", "installed": "1.9.0", "candidate": "1.10.0"}
        ],
    )
    await send_command(host, DnfGroupInstallCommand(group=GROUP_NAME))
    assert host.packages == {"pkg": ["1.9.0", "1.10.0"]}
    assert host.dnf_upgradable == []


async def test_dnf_group_remove_simulated_seam_mutates_state():
    """``send_command`` maps the remove descriptor the other way: the name leaves
    ``installed_groups``, is available again, and the group's members go from the
    package store -- what ``dnf group remove`` does."""
    host = SimulatedHost(
        name="h",
        installed_groups={GROUP_NAME},
        group_packages={GROUP_NAME: ("gcc", "make")},
        packages={"gcc": [""], "make": [""], "bash": ["5.1.8"]},
    )
    await send_command(host, DnfGroupRemoveCommand(group=GROUP_NAME))
    assert host.installed_groups == set()
    assert host.available_groups == {GROUP_NAME}
    assert host.packages == {"bash": ["5.1.8"]}


async def test_dnf_group_mark_remove_simulated_seam_keeps_packages():
    """The seam does not reuse the removal mutator: ``dnf group mark remove`` drops
    the record and touches no package, which is the entire content of
    ``remove_packages=False`` and what the shared mutator hid before (issue #85)."""
    host = SimulatedHost(
        name="h",
        installed_groups={GROUP_NAME},
        group_packages={GROUP_NAME: ("gcc", "make")},
        packages={"gcc": [""], "make": [""], "bash": ["5.1.8"]},
    )
    await send_command(host, DnfGroupMarkRemoveCommand(group=GROUP_NAME))
    assert host.installed_groups == set()
    assert host.available_groups == {GROUP_NAME}
    assert host.packages == {"gcc": [""], "make": [""], "bash": ["5.1.8"]}


async def test_dnf_group_end_to_end_install_then_noop():
    """Through run(): the first apply installs the group into the simulated state
    (elevated, per the sudo flag); a second run sees it installed and is a
    no-op."""

    def group_deploy(host):
        yield op(
            dnf.group,
            name=f"Install {GROUP_NAME}",
            group=GROUP_NAME,
            sudo=True,
        )

    host = SimulatedHost(name="h", available_groups={GROUP_NAME})

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's install

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        group_deploy,
        host_factory=factory,
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (DnfGroupInstallCommand(group=GROUP_NAME),)
    assert host.installed_groups == {GROUP_NAME}
    assert (
        "sudo dnf group install -y --setopt=group_package_types=mandatory "
        f"'{GROUP_NAME}'" in format_log(report, show_commands=True)
    )

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        group_deploy,
        host_factory=factory,
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == f"dnf group {GROUP_NAME} is already installed"


async def test_dnf_group_install_then_noop_in_one_deploy():
    """The apply phase's fresh per-step fact cache sees the first install, so a
    second identical request in the same deploy is a no-op -- while the prepare
    plan (which never sends) shows both as changes against the empty state."""

    def group_deploy(host):
        yield op(dnf.group, name="install", group=GROUP_NAME)
        yield op(dnf.group, name="re-install", group=GROUP_NAME)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], group_deploy)
    assert plans["h"][0].changed  # install: empty state -> not installed
    assert plans["h"][1].changed  # prepare never sends, so still not installed
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == f"dnf group {GROUP_NAME} is already installed"
    assert host.installed_groups == {GROUP_NAME}


async def test_dnf_group_install_then_remove_in_one_deploy():
    """One deploy can install and then remove the group: the removal reads the
    state the install wrote, so it is planned as a change rather than skipped as
    "not installed"."""

    def group_deploy(host):
        yield op(dnf.group, name="install", group=GROUP_NAME)
        yield op(dnf.group, name="remove", group=GROUP_NAME, present=False)

    host = SimulatedHost(name="h", available_groups={GROUP_NAME})
    runtimes, plans = await run_prepare([host], group_deploy)
    assert plans["h"][0].changed
    assert not plans["h"][1].changed  # prepare sees only the pre-deploy state
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert second.changed
    assert second.commands == (DnfGroupRemoveCommand(group=GROUP_NAME),)
    assert host.installed_groups == set()
    assert host.available_groups == {GROUP_NAME}


async def test_dnf_group_end_to_end_remove_drops_group_packages():
    """Through run(): the default removal erases the group and its members, which
    ``DnfPackages`` then stops reporting; the second run converges."""

    def remove_deploy(host):
        yield op(
            dnf.group,
            name=f"Remove {GROUP_NAME}",
            group=GROUP_NAME,
            present=False,
            sudo=True,
        )

    host = SimulatedHost(
        name="h",
        installed_groups={GROUP_NAME},
        group_packages={GROUP_NAME: ("gcc", "make")},
        packages={"gcc": [""], "make": [""], "bash": ["5.1.8"]},
    )

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        remove_deploy,
        host_factory=factory,
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (DnfGroupRemoveCommand(group=GROUP_NAME),)
    assert f"sudo dnf group remove -y '{GROUP_NAME}'" in format_log(report, show_commands=True)
    assert host.installed_groups == set()
    assert await DnfPackages.process(host) == [{"name": "bash", "versions": ["5.1.8"]}]

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        remove_deploy,
        host_factory=factory,
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == f"dnf group {GROUP_NAME} is not installed"


async def test_dnf_group_end_to_end_mark_remove_keeps_group_packages():
    """Through run(): the record-only direction uninstalls nothing -- the group
    leaves ``DnfGroups`` while ``DnfPackages`` still carries every member, so the
    two verbs are distinguishable offline, not just in the command text."""

    def mark_deploy(host):
        yield op(
            dnf.group,
            name=f"Unmark {GROUP_NAME}",
            group=GROUP_NAME,
            present=False,
            remove_packages=False,
            sudo=True,
        )

    host = SimulatedHost(
        name="h",
        installed_groups={GROUP_NAME},
        group_packages={GROUP_NAME: ("gcc", "make")},
        packages={"gcc": [""], "make": [""], "bash": ["5.1.8"]},
    )
    _plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        mark_deploy,
        host_factory=lambda entry: host,
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (DnfGroupMarkRemoveCommand(group=GROUP_NAME),)
    assert f"sudo dnf group mark remove -y '{GROUP_NAME}'" in format_log(report, show_commands=True)
    assert host.installed_groups == set()
    assert await DnfPackages.process(host) == [
        {"name": "bash", "versions": ["5.1.8"]},
        {"name": "gcc", "versions": [""]},
        {"name": "make", "versions": [""]},
    ]


async def test_dnf_update_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already strips
    the name/sudo meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in dnf.update(ctx, future_flag=True)]
    assert commands == [DnfUpdateCommand()]


async def test_dnf_update_simulated_seam_is_recognised_and_a_noop():
    """``send_command`` maps the descriptor onto the seam without error: the
    simulated update resolves no new versions, so it leaves the in-memory
    state untouched rather than raising ``TypeError`` for an unknown command."""
    host = SimulatedHost(name="h", packages={"nginx": [""]})
    await send_command(host, DnfUpdateCommand())
    assert host.packages == {"nginx": [""]}


async def test_dnf_update_end_to_end_over_run():
    """Through run(): the plan reports the change and the apply log shows the
    elevated ``dnf update -y`` (the request is flagged ``sudo=True``)."""

    def update_deploy(host):
        yield op(dnf.update, name="Update all packages", sudo=True)

    _plans, report, _hosts = await run(
        [{"host": "a", "family": "RedHat", "connection": {}}],
        update_deploy,
        host_factory=SimulatedHost.from_inventory,
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (DnfUpdateCommand(),)
    assert "$ sudo dnf update -y" in format_log(report, show_commands=True)


async def test_dnf_update_dry_run_plans_without_sending():
    """``dry=True`` stops after prepare: the update is planned as a change but
    there is no apply report, so nothing runs on the host."""

    def update_deploy(host):
        yield op(dnf.update, name="Update all packages", sudo=True)

    host = SimulatedHost(name="h", packages={"nginx": [""]})
    plans, report, _hosts = await run(
        [{"host": "h", "family": "RedHat", "connection": {}}],
        update_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.reason == "dnf update"
    assert planned.commands == (DnfUpdateCommand(),)


async def test_files_link_remove_when_present():
    # ``files.link`` stats the path through the ``Link`` fact, so the stat
    # row -- not just the ``FileLink`` target map -- has to be seeded.
    host = SimulatedHost(
        name="h",
        links={NGINX_DEFAULT_SITE: DEFAULT_TARGET},
        link_stats={
            NGINX_DEFAULT_SITE: {
                "mode": 777,
                "user": "root",
                "group": "root",
                "link_target": DEFAULT_TARGET,
            }
        },
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in files.link(ctx, path=NGINX_DEFAULT_SITE, present=False)]
    assert ctx.changed
    assert ctx.reason == f"{NGINX_DEFAULT_SITE} present, will remove"
    assert commands == [LinkCommand(path=NGINX_DEFAULT_SITE, target=None)]


async def test_files_file_remove_when_present():
    # ``files.file`` stats the path through the ``File`` fact, so the row --
    # not just the ``FileExists`` marker -- has to be seeded.
    host = SimulatedHost(
        name="h",
        existing_files={HTTPD_WELCOME_CONF},
        file_stats={HTTPD_WELCOME_CONF: {"mode": 644, "user": "root", "group": "root"}},
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in files.file(ctx, path=HTTPD_WELCOME_CONF, present=False)]
    assert ctx.changed
    assert ctx.reason == f"{HTTPD_WELCOME_CONF} present, will remove"
    assert commands == [FileCommand(path=HTTPD_WELCOME_CONF, present=False)]


async def test_files_file_no_change_when_already_absent():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in files.file(ctx, path=HTTPD_WELCOME_CONF, present=False)]
    assert not ctx.changed
    # recorded even when unchanged (10)
    assert ctx.reason == f"file {HTTPD_WELCOME_CONF} does not exist"
    assert commands == []


async def test_apply_sequential_facts_the_section_9_trace():
    _plans, report, (web1, web2) = await run(
        WEB_INVENTORY, deploy, host_factory=simulated_web_factory
    )

    by_host: dict[str, list] = {}
    for entry in report.log:
        by_host.setdefault(entry.host, []).append(entry)

    # web1: nginx installed, which creates the default-site link; the next
    # operation's fresh fact cache sees it and removes it.
    w1_install, w1_link = by_host["web1"]
    assert w1_install.changed and w1_install.commands == (
        DnfInstallCommand(packages=("nginx",)),
    )
    assert w1_link.changed and w1_link.reason == f"{NGINX_DEFAULT_SITE} present, will remove"
    assert w1_link.commands == (LinkCommand(path=NGINX_DEFAULT_SITE, target=None),)

    # web2: nginx already present (no-op), but the default-site link
    # still exists pre-deployment, so its removal is a real change.
    w2_install, w2_link = by_host["web2"]
    assert not w2_install.changed and w2_install.reason == "all packages present"
    assert (
        w2_link.changed
        and w2_link.reason == f"{NGINX_DEFAULT_SITE} present, will remove"
    )

    # Final state: nginx installed on both, default site gone on both.
    for host in (web1, web2):
        assert host.packages == {"nginx": [""]}
        assert host.links == {}


async def test_apply_sequential_facts_with_file_side_effects():
    """The httpd scenario: installing the package drops welcome.conf, which
    the next operation's fresh fact cache sees and removes."""

    def httpd_deploy(host):
        yield op(dnf.packages, name="Install httpd", packages=("httpd",))
        yield op(
            files.file,
            name="Remove welcome configuration",
            path=HTTPD_WELCOME_CONF,
            present=False,
        )

    host = SimulatedHost(name="h", installs_files={"httpd": {HTTPD_WELCOME_CONF}})
    runtimes, plans = await run_prepare([host], httpd_deploy)
    # During prepare nothing has run, so the file is not there yet.
    assert not plans["h"][1].changed
    assert plans["h"][1].reason == f"file {HTTPD_WELCOME_CONF} does not exist"

    report = await run_apply(runtimes, plans=plans)
    install, remove = report.log
    assert install.changed
    assert remove.changed and remove.reason == f"{HTTPD_WELCOME_CONF} present, will remove"
    assert remove.commands == (FileCommand(path=HTTPD_WELCOME_CONF, present=False),)
    # Final state: httpd installed, welcome.conf gone.
    assert host.packages == {"httpd": [""]}
    assert host.existing_files == set()


async def test_apply_is_lockstep_across_hosts():
    """All hosts execute their Nth request before any pulls request N+1."""
    hosts = [
        SimulatedHost(name=name, installs_links={"nginx": {"/l": "/t"}})
        for name in ("a", "b", "c")
    ]
    runtimes, plans = await run_prepare(hosts, deploy)
    report = await run_apply(runtimes, plans=plans)
    # The driver executes step by step over all hosts, so the log must be
    # grouped by operation index: three installs, then three link removals.
    assert [entry.name for entry in report.log] == [
        "Install nginx",
        "Install nginx",
        "Install nginx",
        "Remove default site",
        "Remove default site",
        "Remove default site",
    ]


async def test_prepare_and_apply_fan_out_across_hosts():
    """``run_prepare`` and ``run_apply`` step 2 gather per-host work with
    ``asyncio.gather``, so hosts overlap within a phase/step instead of
    running one at a time. A probe operation tracks the in-flight high-water
    mark across hosts; a serial loop would peak at 1, the gather peaks at 2.
    Ordering stays deterministic (input/host order) despite the overlap."""
    in_flight = 0
    peak = 0

    async def probe_op(ctx):
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0)  # yield so the other host's step starts
        in_flight -= 1
        # A pure probe: it changes nothing, so it yields no commands. The
        # conditional yield is what makes probe_op an async generator.
        ctx.changed = False
        ctx.reason = "concurrency probe"
        if ctx.changed:
            yield DnfInstallCommand(packages=())

    def probe_deploy(host):
        yield op(probe_op, name="probe")

    hosts = [SimulatedHost(name="a"), SimulatedHost(name="b")]

    runtimes, plans = await run_prepare(hosts, probe_deploy)
    assert peak == 2  # both hosts' prepares overlapped
    assert list(plans) == ["a", "b"]  # deterministic, input order

    peak = 0  # isolate the apply phase
    report = await run_apply(runtimes, plans=plans)
    assert peak == 2  # both hosts' step-2 execution overlapped
    assert [entry.host for entry in report.log] == ["a", "b"]


async def test_hosts_finishing_at_different_steps():
    """A host whose generator ends early does not stall the others."""

    def uneven_deploy(host):
        yield op(dnf.packages, name="Install nginx", packages=("nginx",))
        if host.name == "b":
            yield op(dnf.packages, name="Install vim", packages=("vim",))

    _plans, report, (a, b) = await run(
        [
            {"host": "a", "family": "RedHat", "connection": {}},
            {"host": "b", "family": "RedHat", "connection": {}},
        ],
        uneven_deploy,
        host_factory=SimulatedHost.from_inventory,
    )
    assert [entry.name for entry in report.log] == [
        "Install nginx",
        "Install nginx",
        "Install vim",
    ]
    assert a.packages == {"nginx": [""]}
    assert b.packages == {"nginx": [""], "vim": [""]}


async def test_sudo_flag_flows_into_the_apply_log():
    """The request's sudo flag is recorded on the log entry and rendered."""

    def sudo_deploy(host):
        yield op(dnf.packages, name="Install nginx", packages=("nginx",), sudo=True)

    _plans, report, _hosts = await run(
        [{"host": "a", "family": "RedHat", "connection": {}}],
        sudo_deploy,
        host_factory=SimulatedHost.from_inventory,
    )
    (entry,) = report.log
    assert entry.sudo is True
    # The simulated seam ignores privilege (nginx is still installed), but the
    # rendered log shows the elevated shell that would go over SSH.
    assert _hosts[0].packages == {"nginx": [""]}
    assert "sudo dnf install -y nginx" in format_log(report, show_commands=True)


async def test_sudo_user_from_privilege_flows_into_the_apply_log():
    """The run-as user is read from the inventory ``privilege`` section and
    rendered in the log; the op itself only carries ``sudo=True``."""

    def sudo_deploy(host):
        yield op(dnf.packages, name="Install nginx", packages=("nginx",), sudo=True)

    _plans, report, _hosts = await run(
        [{"host": "a", "family": "RedHat", "connection": {}, "privilege": {"sudo_user": "deploy"}}],
        sudo_deploy,
        host_factory=SimulatedHost.from_inventory,
    )
    (entry,) = report.log
    assert entry.sudo_user == "deploy"
    assert "sudo -u deploy dnf install -y nginx" in format_log(report, show_commands=True)


async def test_sudo_password_never_appears_in_the_apply_log():
    """The password lives only in the inventory and the execution string; the
    rendered log shows the credential-free elevated command, never the secret."""

    def sudo_deploy(host):
        yield op(dnf.packages, name="Install nginx", packages=("nginx",), sudo=True)

    _plans, report, _hosts = await run(
        [
            {
                "host": "a",
                "family": "RedHat",
                "connection": {},
                "privilege": {"sudo_user": "deploy", "sudo_password": "s3cr3t"},
            }
        ],
        sudo_deploy,
        host_factory=SimulatedHost.from_inventory,
    )
    rendered = format_log(report, show_commands=True)
    assert "s3cr3t" not in rendered
    assert "sudo -u deploy dnf install -y nginx" in rendered


async def test_su_user_from_privilege_flows_into_the_apply_log():
    """The su target is read from the inventory ``privilege`` section and
    rendered in the log; the op itself only carries ``su=True``."""

    def su_deploy(host):
        yield op(dnf.packages, name="Install nginx", packages=("nginx",), su=True)

    _plans, report, _hosts = await run(
        [{"host": "a", "family": "RedHat", "connection": {}, "privilege": {"su_user": "deploy"}}],
        su_deploy,
        host_factory=SimulatedHost.from_inventory,
    )
    (entry,) = report.log
    assert entry.su is True
    assert entry.su_user == "deploy"
    assert "su deploy -c 'dnf install -y nginx'" in format_log(report, show_commands=True)


async def test_su_password_never_appears_in_the_apply_log():
    def su_deploy(host):
        yield op(dnf.packages, name="Install nginx", packages=("nginx",), su=True)

    _plans, report, _hosts = await run(
        [
            {
                "host": "a",
                "family": "RedHat",
                "connection": {},
                "privilege": {"su_user": "deploy", "su_password": "s3cr3t"},
            }
        ],
        su_deploy,
        host_factory=SimulatedHost.from_inventory,
    )
    rendered = format_log(report, show_commands=True)
    assert "s3cr3t" not in rendered
    assert "su deploy -c 'dnf install -y nginx'" in rendered


async def test_dry_run_reports_plan_without_touching_hosts():
    plans, report, (web1, _web2) = await run(
        WEB_INVENTORY, deploy, host_factory=simulated_web_factory, dry=True
    )

    assert report is None
    # The plan reflects pre-deployment state: on web1 the link does not
    # exist yet, so the removal is reported as a no-op (section 9 prepare).
    assert [p.changed for p in plans["web1"]] == [True, False]
    assert plans["web1"][0].reason == "1 package(s) to install"
    assert plans["web1"][1].reason == f"link {NGINX_DEFAULT_SITE} does not exist"
    # web2: nginx present (no change), link present (would be removed).
    assert [p.changed for p in plans["web2"]] == [False, True]
    assert plans["web2"][1].reason == f"{NGINX_DEFAULT_SITE} present, will remove"
    # Hosts untouched.
    assert web1.packages == {}
    assert web1.links == {}


async def test_prepare_materializes_commands_for_changed_ops():
    plans, _, _hosts = await run(
        WEB_INVENTORY[:1], deploy, host_factory=simulated_web_factory, dry=True
    )
    install = plans["web1"][0]
    assert install.commands == (DnfInstallCommand(packages=("nginx",)),)


async def test_determinism_violation_is_a_hard_error():
    """Branching on a mutable fact diverges between phases -> hard error."""

    def nondeterministic_deploy(host):
        yield op(dnf.packages, name="Install nginx", packages=("nginx",))
        if "nginx" in host.packages:  # mutable-fact branch: forbidden
            yield op(dnf.packages, name="Install vim", packages=("vim",))
        else:
            yield op(dnf.packages, name="Install emacs", packages=("emacs",))

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], nondeterministic_deploy)
    with pytest.raises(DeterminismError, match="diverges"):
        await run_apply(runtimes, plans=plans)


# Real-transport read cases for the dnf listing facts: each entry is
# (fact class, seedable SimulatedHost kwargs, output lines, expected fact value).
_LISTING_FACT_CASES = [
    (
        DnfGroups,
        {"installed_groups": None},
        ["Installed Groups:", "   Headless Management"],
        [{"name": "Headless Management"}],
    ),
    (
        DnfAvailableGroups,
        {"available_groups": None},
        ["Available Groups:", "   Development Tools"],
        [{"name": "Development Tools"}],
    ),
    (
        DnfEnabledModules,
        {"enabled_modules": None},
        ["postgresql   16 [e]   server   PostgreSQL"],
        [{"name": "postgresql", "stream": "16"}],
    ),
    (
        DnfDisabledModules,
        {"disabled_modules": None},
        ["postgresql   16 [x]   server   PostgreSQL"],
        [{"name": "postgresql", "stream": "16"}],
    ),
    (
        DnfInstalledModules,
        {"installed_modules": None},
        ["postgresql   16 [i]   server   PostgreSQL"],
        [{"name": "postgresql", "stream": "16"}],
    ),
    (
        DnfRepoList,
        {"repo_list": None},
        ["repo id   repo name   status", "baseos   BaseOS   enabled"],
        [{"repoid": "baseos", "name": "BaseOS", "status": "enabled"}],
    ),
    (
        DnfUpgradable,
        {"dnf_upgradable": None, "packages": {"curl": ["8.12.1-8.el10"]}},
        ["curl.x86_64   8.12.1-9.el10_3   baseos"],
        [
            {
                "name": "curl",
                "installed": "8.12.1-8.el10",
                "candidate": "8.12.1-9.el10_3",
            }
        ],
    ),
]


@pytest.mark.parametrize(
    ("fact_cls", "seams", "lines", "expected"), _LISTING_FACT_CASES
)
async def test_dnf_listing_facts_return_login_tier_result_without_elevating(
    fact_cls, seams, lines, expected
):
    host = SimulatedHost(
        name="h",
        privilege_tools={"sudo": "usable"},
        shell_results={
            fact_cls.COMMAND: {
                "exit_status": 0,
                "stdout": "\n".join(lines) + "\n",
                "stderr": "",
            }
        },
        **seams,
    )
    assert await fact_cls.process(host) == expected
    assert host.ran_shells == [fact_cls.COMMAND]


@pytest.mark.parametrize(
    ("fact_cls", "seams", "lines", "expected"), _LISTING_FACT_CASES
)
@pytest.mark.parametrize(
    ("privilege_tools", "prefix"),
    [
        ({"sudo": "usable"}, "sudo"),
        ({"sudo": "absent", "doas": "usable"}, "doas -n"),
    ],
)
async def test_dnf_listing_facts_elevate_on_unprivileged_nonzero_exit(
    fact_cls, seams, lines, expected, privilege_tools, prefix
):
    elevated = f"{prefix} sh -c {shlex.quote(fact_cls.COMMAND)}"
    host = SimulatedHost(
        name="h",
        privilege_tools=privilege_tools,
        shell_results={
            fact_cls.COMMAND: {
                "exit_status": 1,
                "stdout": "",
                "stderr": "Signing key not found: Is this ok [y/N]",
            },
            elevated: {
                "exit_status": 0,
                "stdout": "\n".join(lines) + "\n",
                "stderr": "",
            },
        },
        **seams,
    )
    assert await fact_cls.process(host) == expected
    assert host.ran_shells == [fact_cls.COMMAND, elevated]


@pytest.mark.parametrize(
    ("fact_cls", "seams", "lines", "expected"), _LISTING_FACT_CASES
)
async def test_dnf_listing_facts_raise_when_elevated_read_also_fails(
    fact_cls, seams, lines, expected
):
    elevated = f"sudo sh -c {shlex.quote(fact_cls.COMMAND)}"
    host = SimulatedHost(
        name="h",
        privilege_tools={"sudo": "usable"},
        shell_results={
            fact_cls.COMMAND: {
                "exit_status": 1,
                "stdout": "",
                "stderr": "unprivileged metadata failure",
            },
            elevated: {
                "exit_status": 1,
                "stdout": "",
                "stderr": "repo metadata GPG signature check failed",
            },
        },
        **seams,
    )
    with pytest.raises(CommandError) as excinfo:
        await fact_cls.process(host)
    assert excinfo.value.exit_status == 1
    assert "repo metadata GPG signature check failed" in excinfo.value.stderr
    assert host.ran_shells == [fact_cls.COMMAND, elevated]


@pytest.mark.parametrize(
    ("fact_cls", "seams", "lines", "expected"), _LISTING_FACT_CASES
)
async def test_dnf_listing_facts_fail_loudly_when_no_elevation_tool_exists(
    fact_cls, seams, lines, expected
):
    host = SimulatedHost(
        name="h",
        privilege_tools={},
        shell_results={
            fact_cls.COMMAND: {
                "exit_status": 4,
                "stdout": "",
                "stderr": "cannot read repository metadata",
            }
        },
        **seams,
    )
    with pytest.raises(CommandError) as excinfo:
        await fact_cls.process(host)
    assert excinfo.value.exit_status == 4
    assert excinfo.value.command == fact_cls.COMMAND
    assert host.ran_shells == [fact_cls.COMMAND]


@pytest.mark.parametrize(
    ("fact_cls", "seams", "lines", "expected"), _LISTING_FACT_CASES
)
async def test_dnf_listing_facts_raise_command_not_found_without_elevating(
    fact_cls, seams, lines, expected
):
    host = SimulatedHost(
        name="h",
        privilege_tools={"sudo": "usable"},
        shell_results={
            fact_cls.COMMAND: {
                "exit_status": 127,
                "stdout": "",
                "stderr": "sh: dnf: command not found",
            }
        },
        **seams,
    )
    with pytest.raises(CommandNotFoundError):
        await fact_cls.process(host)
    assert host.ran_shells == [fact_cls.COMMAND]

