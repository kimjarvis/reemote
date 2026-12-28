# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Pytest coverage for the apt module that the YAML fixture harness cannot model.

The baseline and added YAML cases under ``tests/fixtures/modules/apt/`` cover
the per-call behaviour of every fact and operation (commands, reasons,
exceptions, shell quoting, idempotent no-ops, elevation and dropped kwargs).
The tests here keep the parts the fixture harness does not model:

- Fact ``SimulatedHost`` seams (copy semantics) and the ``gather_fact``
  fan-out, including canned-shell real-transport fan-out and argument
  forwarding across the apt facts and ``DebPackage``.
- Descriptor ``.shell()`` rendering and lazy exceptions raised inside
  ``.shell()`` during command parsing.
- Unknown ``**kwargs`` absorption (``future_flag``) and pure private helpers
  (``_clean_keyid``, ``_matches_keyid``, version/glob pin helpers, repo
  transforms, spool path derivation).
- Public export checks and ``SimulatedHost`` ``send_command`` seam mutations.
- Multi-step ``run()`` / ``run_prepare`` + ``run_apply`` convergence, dry-run,
  determinism and URL ``signed_by`` fetch tests (monkeypatched URL fetch).

``asyncio_mode = "auto"`` lets the async tests below run without decorators.
"""

import hashlib
import inspect
import io
import shlex
import urllib.request
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from reemote.core import FactCache, OpContext, op
from reemote.drivers import (
    DeterminismError,
    command_shell,
    format_log,
    format_plan,
    gather_fact,
    run,
    run_apply,
    run_prepare,
    send_command,
)
from reemote.hosts import CommandError, CommandNotFoundError, Host
from reemote.modules import apt
from reemote.modules.apt import apt as apt_module
from reemote.modules.apt.apt import (
    AptAutocleanPending,
    AptAutoremovable,
    AptAutoRemoveCommand,
    AptBrokenDependencies,
    AptBrokenPackages,
    AptBuildDepCommand,
    AptCleanCommand,
    AptDistUpgradeCommand,
    AptHeldPackages,
    AptInstallCommand,
    AptInstallFixCommand,
    AptKey,
    AptKeyInstallCommand,
    AptKeys,
    AptKeyUploadCommand,
    AptMarkHoldCommand,
    AptMarkUnholdCommand,
    AptPackageInfo,
    AptPackages,
    AptPackageUpgrade,
    AptPolicy,
    AptPpaCommand,
    AptRemoveCommand,
    AptRepoInstallCommand,
    AptRepoUploadCommand,
    AptSources,
    AptSourcesFile,
    AptSourcesFileInstallCommand,
    AptSourcesFileRemoveCommand,
    AptSourcesFileUploadCommand,
    AptUpdateCommand,
    AptUpdateStamp,
    AptUpgradable,
    AptUpgradeCommand,
    DebInstallCommand,
    DebPackage,
    DebPackageInfo,
    SimulateOperationWillChange,
    _add_repo_line,
    _clean_keyid,
    _is_version_glob,
    _key_spool_path,
    _matches_keyid,
    _pin_satisfied_by,
    _pin_satisfied_by_any,
    _remove_repo_line,
    _repo_spool_path,
    _sources_spool_path,
)
from tests.simulated_host import SimulatedHost


class CannedShellHost(Host):
    """Returns fixed stdout from ``run_shell`` instead of connecting."""

    def __init__(self, stdout: str, exit_status: int = 0, stderr: str = ""):
        super().__init__(name="canned")
        self._stdout = stdout
        self.exit_status = exit_status
        self.stderr = stderr
        self.last_shell: str | None = None

    async def run_shell(self, shell: str) -> str:
        self.last_shell = shell
        return self._stdout

    async def run_shell_result(self, shell: str) -> SimpleNamespace:
        self.last_shell = shell
        return SimpleNamespace(
            exit_status=self.exit_status, stdout=self._stdout, stderr=self.stderr
        )


# --- Custom directory command (the baseline's gpg.GpgKeyrings/custom_directory.json) ---

# The ``command`` field of the baseline's ``gpg.GpgKeyrings/custom_directory.json``
# fixture, whose ``arg`` is the single directory ``/custom/keyring/path``.
CUSTOM_COMMAND = (
    "find \"/custom/keyring/path\""
    " -type f \\( -name '*.gpg' -o -name '*.kbx' \\) 2>/dev/null"
    " -exec sh -c 'echo \"KEYRING:$1\";"
    " gpg --list-keys --with-colons --keyring \"$1\" --no-default-keyring 2>/dev/null || true' _ {} \\; ;"
    " find \"/custom/keyring/path\""
    " -type f -name '*.asc' 2>/dev/null"
    " -exec sh -c 'echo \"KEYRING:$1\"; gpg --with-colons \"$1\" 2>/dev/null || true' _ {} \\;"
)


# --- Real-transport parity (the baseline's apt.AptKeys/keys.json fixture) ----------

# The ``output`` field of the baseline's ``apt.AptKeys/keys.json`` fixture: three
# Ubuntu signing keys, each in its own binary keyring file.
KEYS_OUTPUT = [
    "KEYRING:/etc/apt/trusted.gpg.d/ubuntu-keyring.gpg",
    "tru:t:1:1601454628:0:3:1:5",
    "pub:-:4096:1:3B4FE6ACC0B21F32:1336770936:::-:::scSC::::::23::0:",
    "fpr:::::::::790BC7277767219C42C86F933B4FE6ACC0B21F32:",
    "uid:-::::1336770936::B7A02867A0C1D32B594B36C00E20C8C57E397748::Ubuntu Archive Automatic Signing Key (2012) <ftpmaster@ubuntu.com>::::::::::0:",
    "KEYRING:/etc/apt/trusted.gpg.d/ubuntu-keyring2.gpg",
    "tru:t:1:1601454628:0:3:1:5:",
    "pub:-:4096:1:D94AA3F0EFE21092:1336774248:::-:::scSC::::::23::0:",
    "fpr:::::::::843938DF228D22F7B3742BC0D94AA3F0EFE21092:",
    "uid:-::::1336774248::77355A0B96082B2694009775B6490C605BD16B6F::Ubuntu CD Image Automatic Signing Key (2012) <cdimage@ubuntu.com>::::::::::0:",
    "KEYRING:/etc/apt/trusted.gpg.d/ubuntu-keyring3.gpg",
    "tru:t:1:1601454628:0:3:1:5",
    "pub:-:4096:1:871920D1991BC93C:1537196506:::-:::scSC::::::23::0:",
    "fpr:::::::::F6ECB3762474EDA9D21B7022871920D1991BC93C:",
    "uid:-::::1537196506::BE438F08F546424C0EA810FD722053597EB5127B::Ubuntu Archive Automatic Signing Key (2018) <ftpmaster@ubuntu.com>::::::::::0:",
]

# The fixture's ``fact`` field -- the flattened keys. Its first entry is also
# the documented example result in the baseline's ``apt.AptKeys`` docstring.
UBUNTU_APT_KEYS = {
    "3B4FE6ACC0B21F32": {
        "validity": "-",
        "length": 4096,
        "subkeys": {},
        "fingerprint": "790BC7277767219C42C86F933B4FE6ACC0B21F32",
        "uid_hash": "B7A02867A0C1D32B594B36C00E20C8C57E397748",
        "uid": "Ubuntu Archive Automatic Signing Key (2012) <ftpmaster@ubuntu.com>",
    },
    "D94AA3F0EFE21092": {
        "validity": "-",
        "length": 4096,
        "subkeys": {},
        "fingerprint": "843938DF228D22F7B3742BC0D94AA3F0EFE21092",
        "uid_hash": "77355A0B96082B2694009775B6490C605BD16B6F",
        "uid": "Ubuntu CD Image Automatic Signing Key (2012) <cdimage@ubuntu.com>",
    },
    "871920D1991BC93C": {
        "validity": "-",
        "length": 4096,
        "subkeys": {},
        "fingerprint": "F6ECB3762474EDA9D21B7022871920D1991BC93C",
        "uid_hash": "BE438F08F546424C0EA810FD722053597EB5127B",
        "uid": "Ubuntu Archive Automatic Signing Key (2018) <ftpmaster@ubuntu.com>",
    },
}


def _key_entries(fixture: dict[str, dict]) -> list[AptKey]:
    """A the baseline key fixture as reemote's typed entry list.

    The baseline keys its answer by key id and re-keys subkeys by their ids;
    reemote's documented shape keeps each entry's ``id`` and its subkeys
    as a list (the ``_list_valued`` AptSources precedent), so fixture
    parity compares against this normalization.
    """
    entries: list[AptKey] = []
    for key_id, details in fixture.items():
        entry: AptKey = {"id": key_id, **details}
        entry["subkeys"] = [
            {"id": sub_id, **sub} for sub_id, sub in details["subkeys"].items()
        ]
        entries.append(entry)
    return entries


# --- Fixture key shape (the baseline's gpg.GpgKeyrings/asc_only.json fixture) ------

# The fixture's keys, flattened out of their per-keyring ``keys`` blocks.
ASC_ONLY_KEYS = {
    "B7C5D7D6350947F8": {
        "validity": "-",
        "length": 4096,
        "subkeys": {
            "16E0B0B5FC11C3A7": {
                "validity": "-",
                "length": 4096,
                "fingerprint": "CFD35E5D1F5CBDE15AE59C5E16E0B0B5FC11C3A7",
            }
        },
        "fingerprint": "4D64390375060AA4D3E84D8FB7C5D7D6350947F8",
        "uid_hash": "7B1EFED0F7198D8488DD53F0E95BB93FC4D0A10C",
        "uid": "Debian Stable Release Key (12/bookworm) <debian-release@lists.debian.org>",
    },
    "4F368D5D67269BAC": {
        "validity": "-",
        "length": 4096,
        "subkeys": {
            "D7AB25251C0A3EE3": {
                "validity": "-",
                "length": 4096,
                "fingerprint": "C5691F97B9C30A5CF0A3B1F9D7AB25251C0A3EE3",
            }
        },
        "fingerprint": "80E46CDDD2798E51FB74F84E4F368D5D67269BAC",
        "uid_hash": "BB28BDBA35F9A1A92F44E4C96A9E86FC66F9D4E6",
        "uid": "Debian Archive Automatic Signing Key (12/bookworm) <ftpmaster@debian.org>",
    },
}


# --- SimulatedHost seam -------------------------------------------------------


async def test_apt_keys_reads_the_simulated_seam():
    """A SimulatedHost exposes ``apt_keys`` directly, bypassing the shell;
    the directories argument does not filter the already-flattened seam."""
    host = SimulatedHost(name="h", apt_keys=_key_entries(UBUNTU_APT_KEYS))
    assert await AptKeys.process(host) == _key_entries(UBUNTU_APT_KEYS)
    assert await AptKeys.process(host, ["/custom/keyring/path"]) == _key_entries(UBUNTU_APT_KEYS)
    # The default seam is [] -- a simulated machine with no keyrings found.
    assert await AptKeys.process(SimulatedHost(name="h")) == []


async def test_apt_keys_seam_returns_copies():
    """Mutating the returned list, a key entry or its subkey entries never
    touches the simulated state."""
    host = SimulatedHost(name="h", apt_keys=_key_entries(ASC_ONLY_KEYS))
    keys = await AptKeys.process(host)
    keys[0]["uid"] = "mutated"
    keys[0]["subkeys"][0]["length"] = 1
    keys[0]["subkeys"].append({"id": "FFFFFFFFFFFFFFFF", "validity": "-", "length": 1})
    del keys[1]
    assert await AptKeys.process(host) == _key_entries(ASC_ONLY_KEYS)


# --- gather_fact fan-out ------------------------------------------------------


async def test_gather_fact_apt_keys_forwards_directories():
    """gather_fact forwards the directories argument to every host's process
    and keys the results by host name in inventory order."""
    host1 = CannedShellHost("\n".join(KEYS_OUTPUT))
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    keys = await gather_fact([host1, host2], AptKeys, ["/custom/keyring/path"])
    assert keys == {"web1": _key_entries(UBUNTU_APT_KEYS), "web2": []}
    assert host1.last_shell == CUSTOM_COMMAND
    assert host2.last_shell == CUSTOM_COMMAND


async def test_gather_fact_apt_keys_reads_simulated_seams():
    """Across a simulated fleet each host answers from its own seam state."""
    host1 = SimulatedHost(name="web1", apt_keys=_key_entries(UBUNTU_APT_KEYS))
    host2 = SimulatedHost(name="web2")
    keys = await gather_fact([host1, host2], AptKeys)
    assert keys == {"web1": _key_entries(UBUNTU_APT_KEYS), "web2": []}


# --- AptPackages fixture data (the baseline's apt.AptPackages/packages.yaml fixture)

# The ``output`` field of the baseline's ``apt.AptPackages/packages.yaml`` fixture:
# the Listing... header plus five installed packages, one with an
# architecture suffix (libc6:i386) and two with epoch-prefixed versions.
PACKAGES_OUTPUT = [
    "Listing...",
    "adduser/jammy,jammy,now 3.118ubuntu5 all [installed,automatic]",
    "docker-ce/jammy,now 5:24.0.7-1~ubuntu.22.04~jammy amd64 [installed]",
    "htop/jammy 3.0.5-7build2 amd64 [installed,automatic]",
    "libc6:i386/jammy,now 2.35-0ubuntu3.4 i386 [installed,automatic]",
    "nginx/jammy,now 1:1.18.0-6ubuntu14.4 amd64 [installed,automatic]",
]

# The fixture's ``fact`` field -- the documented list-of-versions shape.
UBUNTU_APT_PACKAGES = {
    "adduser": ["3.118ubuntu5"],
    "docker-ce": ["5:24.0.7-1~ubuntu.22.04~jammy"],
    "htop": ["3.0.5-7build2"],
    "libc6:i386": ["2.35-0ubuntu3.4"],
    "nginx": ["1:1.18.0-6ubuntu14.4"],
}


def _package_entries(fixture: dict[str, list[str]]) -> list[AptPackageInfo]:
    """A the baseline package fixture as reemote's sorted typed entry list.

    The baseline keys its answer by name; reemote's documented shape returns
    ``AptPackageInfo`` entries sorted by name (the ``ApkInstalledPackages``
    divergence), so fixture parity compares against this normalization.
    """
    return [
        {"name": name, "versions": list(versions)}
        for name, versions in sorted(fixture.items())
    ]


# --- SimulatedHost seam -------------------------------------------------------


async def test_apt_packages_reads_the_simulated_seam():
    """A SimulatedHost exposes ``apt_packages`` directly, bypassing the
    shell; the fact projects the name -> versions store into entries and
    the default seam is {} -- no installed packages, read as []."""
    host = SimulatedHost(name="h", apt_packages=UBUNTU_APT_PACKAGES)
    assert await AptPackages.process(host) == _package_entries(UBUNTU_APT_PACKAGES)
    assert await AptPackages.process(SimulatedHost(name="h")) == []


async def test_apt_packages_seam_returns_copies():
    """Mutating the returned list, an entry or its version list never
    touches the simulated state."""
    host = SimulatedHost(name="h", apt_packages=UBUNTU_APT_PACKAGES)
    packages = await AptPackages.process(host)
    packages[2]["versions"].append("9.9")  # htop, third in sorted order
    packages.append({"name": "stray", "versions": ["1.0"]})
    del packages[0]  # adduser
    assert await AptPackages.process(host) == _package_entries(UBUNTU_APT_PACKAGES)


# --- gather_fact fan-out ------------------------------------------------------


async def test_gather_fact_apt_packages_reads_simulated_seams():
    """Across a simulated fleet each host answers from its own seam state,
    keyed by host name in inventory order."""
    host1 = SimulatedHost(name="web1", apt_packages=UBUNTU_APT_PACKAGES)
    host2 = SimulatedHost(name="web2")
    packages = await gather_fact([host1, host2], AptPackages)
    assert packages == {"web1": _package_entries(UBUNTU_APT_PACKAGES), "web2": []}


async def test_gather_fact_apt_packages_over_canned_shells():
    """The fan-out drives every host's real-transport path with the same
    COMMAND and keys the parsed results by host name."""
    host1 = CannedShellHost("\n".join(PACKAGES_OUTPUT))
    host1.name = "web1"
    host2 = CannedShellHost("Listing...\n")
    host2.name = "web2"
    packages = await gather_fact([host1, host2], AptPackages)
    assert packages == {"web1": _package_entries(UBUNTU_APT_PACKAGES), "web2": []}
    assert host1.last_shell == AptPackages.COMMAND
    assert host2.last_shell == AptPackages.COMMAND


# --- AptSources fixture helpers (the baseline's apt.AptSources fixtures) -----------

# The baseline's fixture command cats the same three globs behind its
# ``##UPSTREAM_FILE`` marker inside an ``sh -c`` wrapper; reemote renames
# the marker to its own ``#reemote-aptsource`` (like DnfRepositories'
# filename marker) and drops the wrapper -- run_shell already provides a
# shell.
SOURCES_COMMAND = (
    "for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.list"
    " /etc/apt/sources.list.d/*.sources; do "
    '[ -e "$f" ] || continue; printf "#reemote-aptsource %s\\n" "$f"; cat "$f"; echo; '
    "done"
)


def _sources_stdout(output: list[str]) -> str:
    """Join a baseline fixture's output lines, renaming its file marker.

    The fixture lines are otherwise verbatim; only the ``##UPSTREAM_FILE``
    prefix becomes reemote's own FILE_MARKER (the documented rename).
    """
    return "\n".join(
        line.replace("##UPSTREAM_FILE ", f"{AptSources.FILE_MARKER} ", 1)
        if line.startswith("##UPSTREAM_FILE ")
        else line
        for line in output
    )


def _list_valued(fact: list[dict]) -> list[dict]:
    """A baseline fixture fact with every option value wrapped into a list.

    The baseline collapses single-valued options to a bare string; reemote's
    documented usability deviation keeps every value a list, so fixture
    parity compares against this normalization.
    """
    return [
        {
            **repo,
            "options": {
                key: value if isinstance(value, list) else [value]
                for key, value in repo["options"].items()
            },
        }
        for repo in fact
    ]


# --- Real-transport parity (the baseline's apt.AptSources/sources.json fixture) ----

# The ``output`` field of the baseline's ``apt.AptSources/sources.json`` fixture:
# two legacy files, comma-split arch options, a signed-by keyring and a
# stray "nope" line the regex must ignore.
SOURCES_OUTPUT = [
    "##UPSTREAM_FILE /etc/apt/sources.list",
    "deb http://archive.ubuntu.com/ubuntu trusty restricted",
    "##UPSTREAM_FILE /etc/apt/sources.list.d/mongodb.list",
    "deb-src [arch=amd64,i386] http://archive.ubuntu.com/ubuntu trusty main",
    "deb [arch=amd64,arm64 signed-by=/usr/share/keyrings/mongodb-server-7.0.gpg] https://repo.mongodb.org/apt/ubuntu jammy/mongodb-org/7.0 multiverse",
    "nope",
]

# The fixture's ``fact`` field -- the baseline's AptRepo entries as plain dicts.
SOURCES_FACT = [
    {
        "url": "http://archive.ubuntu.com/ubuntu",
        "distribution": "trusty",
        "type": "deb",
        "components": ["restricted"],
        "options": {},
        "filename": "/etc/apt/sources.list",
    },
    {
        "url": "http://archive.ubuntu.com/ubuntu",
        "distribution": "trusty",
        "type": "deb-src",
        "components": ["main"],
        "options": {"arch": ["amd64", "i386"]},
        "filename": "/etc/apt/sources.list.d/mongodb.list",
    },
    {
        "url": "https://repo.mongodb.org/apt/ubuntu",
        "distribution": "jammy/mongodb-org/7.0",
        "type": "deb",
        "components": ["multiverse"],
        "options": {
            "arch": ["amd64", "arm64"],
            "signed-by": "/usr/share/keyrings/mongodb-server-7.0.gpg",
        },
        "filename": "/etc/apt/sources.list.d/mongodb.list",
    },
]


# --- SimulatedHost seam -------------------------------------------------------


async def test_apt_sources_reads_the_simulated_seam():
    """A SimulatedHost exposes ``apt_sources`` directly, bypassing the
    shell; the default seam is [] -- no sources files configured."""
    sources = _list_valued(SOURCES_FACT)
    host = SimulatedHost(name="h", apt_sources=sources)
    assert await AptSources.process(host) == sources
    assert await AptSources.process(SimulatedHost(name="h")) == []


async def test_apt_sources_seam_returns_copies():
    """Mutating an entry, its components, an option list or the options
    dict never touches the simulated state."""
    sources = _list_valued(SOURCES_FACT)
    host = SimulatedHost(name="h", apt_sources=sources)
    result = await AptSources.process(host)
    result[1]["components"].append("universe")
    result[1]["options"]["arch"].append("arm64")
    result[1]["options"]["trusted"] = ["yes"]
    result[2]["url"] = "mutated"
    del result[0]
    assert await AptSources.process(host) == sources


# --- gather_fact fan-out ------------------------------------------------------


async def test_gather_fact_apt_sources_over_canned_shells():
    """The fan-out drives every host's real-transport path with the same
    COMMAND and keys the parsed results by host name in inventory order."""
    host1 = CannedShellHost(_sources_stdout(SOURCES_OUTPUT))
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    sources = await gather_fact([host1, host2], AptSources)
    assert sources == {"web1": _list_valued(SOURCES_FACT), "web2": []}
    assert host1.last_shell == SOURCES_COMMAND
    assert host2.last_shell == SOURCES_COMMAND


async def test_gather_fact_apt_sources_reads_simulated_seams():
    """Across a simulated fleet each host answers from its own seam state."""
    sources = _list_valued(SOURCES_FACT)
    host1 = SimulatedHost(name="web1", apt_sources=sources)
    host2 = SimulatedHost(name="web2")
    assert await gather_fact([host1, host2], AptSources) == {"web1": sources, "web2": []}


# --- AptAutocleanPending: Ansible-compatible autoclean idempotence ---------------


AUTOCLEAN_DELETIONS = """\
NOTE: This is only a simulation!
Del hello 2.10-3 [52.1 kB]
Del libfoo:amd64 1:1.2-4 [310 kB]
"""


async def test_apt_autoclean_pending_real_transport_and_seam():
    assert await AptAutocleanPending.process(SimulatedHost(name="h")) is False
    assert (
        await AptAutocleanPending.process(
            SimulatedHost(name="h", apt_autoclean_pending=True)
        )
        is True
    )


async def test_gather_fact_apt_autoclean_pending_reads_simulated_seams():
    host1 = SimulatedHost(name="web1", apt_autoclean_pending=True)
    host2 = SimulatedHost(name="web2")
    assert await gather_fact([host1, host2], AptAutocleanPending) == {
        "web1": True,
        "web2": False,
    }


async def test_apt_autoclean_pending_retries_denied_simulation_elevated():
    class DeniedAutocleanHost(CannedShellHost):
        def __init__(self):
            super().__init__(
                AUTOCLEAN_DELETIONS,
                exit_status=100,
                stderr=(
                    "E: Unable to read /var/cache/apt/archives/partial/ - "
                    "open (13: Permission denied)"
                ),
            )
            self.elevated_shells: list[str] = []

        async def run_shell_privileged_auto(self, shell: str) -> str:
            self.elevated_shells.append(shell)
            return AUTOCLEAN_DELETIONS

    host = DeniedAutocleanHost()
    assert await AptAutocleanPending.process(host) is True
    assert host.last_shell == AptAutocleanPending.COMMAND
    assert host.elevated_shells == [
        f"sh -c {shlex.quote(AptAutocleanPending.COMMAND)}"
    ]


async def test_apt_autoclean_pending_missing_apt_get_is_not_silenced():
    host = CannedShellHost("", exit_status=127, stderr="apt-get: not found")
    with pytest.raises(CommandNotFoundError) as excinfo:
        await AptAutocleanPending.process(host)
    assert excinfo.value.exit_status == 127
    assert excinfo.value.command == AptAutocleanPending.COMMAND


async def test_apt_autoclean_pending_other_simulation_errors_are_not_silenced():
    host = CannedShellHost("", exit_status=100, stderr="E: Unable to read cache")
    with pytest.raises(CommandError) as excinfo:
        await AptAutocleanPending.process(host)
    assert excinfo.value.exit_status == 100


# --- AptHeldPackages: reemote original (no baseline fixture) -------------------

# Realistic ``apt-mark showhold`` output: four held packages in arbitrary
# dpkg order, one with an architecture suffix. The baseline ships no fixture
# for this fact -- it is a reemote original.
HELD_OUTPUT = [
    "linux-image-generic",
    "docker-ce",
    "libc6:i386",
    "linux-headers-generic",
]

# The parsed answer: de-duplicated, sorted entries, the :i386 suffix intact
# and an empty versions list (showhold prints no version).
HELD_PACKAGES: list[AptPackageInfo] = [
    {"name": "docker-ce", "versions": []},
    {"name": "libc6:i386", "versions": []},
    {"name": "linux-headers-generic", "versions": []},
    {"name": "linux-image-generic", "versions": []},
]


# --- SimulatedHost seam -------------------------------------------------------


async def test_apt_held_packages_reads_the_simulated_seam():
    """A SimulatedHost exposes ``apt_held_packages`` directly, bypassing the
    shell; the default seam is [] -- nothing marked hold."""
    host = SimulatedHost(name="h", apt_held_packages=HELD_PACKAGES)
    assert await AptHeldPackages.process(host) == HELD_PACKAGES
    assert await AptHeldPackages.process(SimulatedHost(name="h")) == []


async def test_apt_held_packages_seam_returns_copies():
    """Mutating the returned list, an entry or its versions list never
    touches the simulated state."""
    host = SimulatedHost(name="h", apt_held_packages=HELD_PACKAGES)
    held = await AptHeldPackages.process(host)
    held.append({"name": "stray", "versions": []})
    held.remove({"name": "docker-ce", "versions": []})
    held[0]["name"] = "mutated"
    held[0]["versions"].append("9.9")
    assert await AptHeldPackages.process(host) == HELD_PACKAGES


# --- gather_fact fan-out ------------------------------------------------------


async def test_gather_fact_apt_held_packages_reads_simulated_seams():
    """Across a simulated fleet each host answers from its own seam state,
    keyed by host name in inventory order."""
    host1 = SimulatedHost(name="web1", apt_held_packages=HELD_PACKAGES)
    host2 = SimulatedHost(name="web2")
    held = await gather_fact([host1, host2], AptHeldPackages)
    assert held == {"web1": HELD_PACKAGES, "web2": []}


async def test_gather_fact_apt_held_packages_over_canned_shells():
    """The fan-out drives every host's real-transport path with the same
    COMMAND and keys the parsed results by host name."""
    host1 = CannedShellHost("\n".join(HELD_OUTPUT))
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    held = await gather_fact([host1, host2], AptHeldPackages)
    assert held == {"web1": HELD_PACKAGES, "web2": []}
    assert host1.last_shell == AptHeldPackages.COMMAND
    assert host2.last_shell == AptHeldPackages.COMMAND


# --- AptPolicy: reemote original (no baseline fixture) -------------------------

# Realistic ``apt-cache policy nginx`` output on Ubuntu noble: an upgrade is
# available from noble-updates, the installed version came from
# noble-security (the *** row, also in the local dpkg status), and the base
# noble version is still offered. The baseline ships no fixture for this fact --
# it is a reemote original.
NGINX_POLICY_OUTPUT = """\
nginx:
  Installed: 1.24.0-2ubuntu7.1
  Candidate: 1.24.0-2ubuntu7.3
  Version table:
     1.24.0-2ubuntu7.3 500
        500 http://archive.ubuntu.com/ubuntu noble-updates/main amd64 Packages
 *** 1.24.0-2ubuntu7.1 500
        500 http://security.ubuntu.com/ubuntu noble-security/main amd64 Packages
        100 /var/lib/dpkg/status
     1.24.0-2ubuntu7 500
        500 http://archive.ubuntu.com/ubuntu noble/main amd64 Packages
"""

# The parsed answer: the *** marker dropped, origins stripped of their
# leading priority, rows in apt's printed order.
NGINX_POLICY = {
    "installed": "1.24.0-2ubuntu7.1",
    "candidate": "1.24.0-2ubuntu7.3",
    "versions": [
        {
            "version": "1.24.0-2ubuntu7.3",
            "priority": 500,
            "origins": [
                "http://archive.ubuntu.com/ubuntu noble-updates/main amd64 Packages",
            ],
        },
        {
            "version": "1.24.0-2ubuntu7.1",
            "priority": 500,
            "origins": [
                "http://security.ubuntu.com/ubuntu noble-security/main amd64 Packages",
                "/var/lib/dpkg/status",
            ],
        },
        {
            "version": "1.24.0-2ubuntu7",
            "priority": 500,
            "origins": [
                "http://archive.ubuntu.com/ubuntu noble/main amd64 Packages",
            ],
        },
    ],
}


# --- SimulatedHost seam -------------------------------------------------------


async def test_apt_policy_reads_the_simulated_seam():
    """A SimulatedHost exposes ``apt_policy`` keyed by package name,
    bypassing the shell; an absent name (and the default {} seam) reads as
    None, like an unknown package."""
    host = SimulatedHost(name="h", apt_policy={"nginx": NGINX_POLICY})
    assert await AptPolicy.process(host, "nginx") == NGINX_POLICY
    assert await AptPolicy.process(host, "no-such-package") is None
    assert await AptPolicy.process(SimulatedHost(name="h"), "nginx") is None


async def test_apt_policy_seam_returns_copies():
    """Mutating the returned dict, a version entry or its origins list never
    touches the simulated state."""
    host = SimulatedHost(name="h", apt_policy={"nginx": NGINX_POLICY})
    policy = await AptPolicy.process(host, "nginx")
    policy["candidate"] = "mutated"
    policy["versions"][1]["origins"].append("http://stray.example.com")
    policy["versions"][0]["priority"] = 1
    del policy["versions"][2]
    assert await AptPolicy.process(host, "nginx") == NGINX_POLICY


# --- gather_fact fan-out ------------------------------------------------------


async def test_gather_fact_apt_policy_forwards_package():
    """gather_fact forwards the package argument to every host's process and
    keys the results by host name in inventory order."""
    host1 = CannedShellHost(NGINX_POLICY_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    policies = await gather_fact([host1, host2], AptPolicy, "nginx")
    assert policies == {"web1": NGINX_POLICY, "web2": None}
    assert host1.last_shell == "LC_ALL=C apt-cache policy nginx"
    assert host2.last_shell == "LC_ALL=C apt-cache policy nginx"


async def test_gather_fact_apt_policy_reads_simulated_seams():
    """Across a simulated fleet each host answers from its own seam state."""
    host1 = SimulatedHost(name="web1", apt_policy={"nginx": NGINX_POLICY})
    host2 = SimulatedHost(name="web2")
    assert await gather_fact([host1, host2], AptPolicy, "nginx") == {
        "web1": NGINX_POLICY,
        "web2": None,
    }


# --- AptUpgradable: reemote original (no baseline fixture) ---------------------

# Realistic ``apt list --upgradable`` output on Ubuntu noble: the
# ``Listing... Done`` header, a comma-separated multi-suite source-info,
# an epoch-prefixed version jump and an architecture-suffixed name.
# The baseline ships no fixture for this fact -- it is a reemote original.
UPGRADABLE_OUTPUT = """\
Listing... Done
libssl3t64/noble-updates 3.0.13-0ubuntu3.5 amd64 [upgradable from: 3.0.13-0ubuntu3.4]
vim/noble-updates,noble-security 2:9.1.0016-1ubuntu7.6 amd64 [upgradable from: 2:9.1.0016-1ubuntu7.4]
libc6:i386/noble-updates 2.39-0ubuntu8.4 i386 [upgradable from: 2.39-0ubuntu8.3]
"""

# The parsed answer: name -> installed/candidate entries sorted by name,
# the :i386 suffix and the epoch prefixes intact, suite and architecture
# columns dropped.
UPGRADABLE_PACKAGES: list[AptPackageUpgrade] = [
    {
        "name": "libc6:i386",
        "installed": "2.39-0ubuntu8.3",
        "candidate": "2.39-0ubuntu8.4",
    },
    {
        "name": "libssl3t64",
        "installed": "3.0.13-0ubuntu3.4",
        "candidate": "3.0.13-0ubuntu3.5",
    },
    {
        "name": "vim",
        "installed": "2:9.1.0016-1ubuntu7.4",
        "candidate": "2:9.1.0016-1ubuntu7.6",
    },
]


# --- SimulatedHost seam -------------------------------------------------------


async def test_apt_upgradable_reads_the_simulated_seam():
    """A SimulatedHost exposes ``apt_upgradable`` directly, bypassing the
    shell; the default seam is [] -- a fully up-to-date machine."""
    host = SimulatedHost(name="h", apt_upgradable=UPGRADABLE_PACKAGES)
    assert await AptUpgradable.process(host) == UPGRADABLE_PACKAGES
    assert await AptUpgradable.process(SimulatedHost(name="h")) == []


async def test_apt_upgradable_seam_returns_copies():
    """Mutating the returned list or one of its entry dicts never touches
    the simulated state."""
    host = SimulatedHost(name="h", apt_upgradable=UPGRADABLE_PACKAGES)
    upgrades = await AptUpgradable.process(host)
    upgrades[2]["candidate"] = "mutated"  # vim, third in sorted order
    del upgrades[1]  # libssl3t64
    upgrades.append({"name": "stray", "installed": "1", "candidate": "2"})
    assert await AptUpgradable.process(host) == UPGRADABLE_PACKAGES


# --- gather_fact fan-out ------------------------------------------------------


async def test_gather_fact_apt_upgradable_reads_simulated_seams():
    """Across a simulated fleet each host answers from its own seam state,
    keyed by host name in inventory order."""
    host1 = SimulatedHost(name="web1", apt_upgradable=UPGRADABLE_PACKAGES)
    host2 = SimulatedHost(name="web2")
    upgrades = await gather_fact([host1, host2], AptUpgradable)
    assert upgrades == {"web1": UPGRADABLE_PACKAGES, "web2": []}


async def test_gather_fact_apt_upgradable_over_canned_shells():
    """The fan-out drives every host's real-transport path with the same
    COMMAND and keys the parsed results by host name."""
    host1 = CannedShellHost(UPGRADABLE_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("Listing... Done\n")
    host2.name = "web2"
    upgrades = await gather_fact([host1, host2], AptUpgradable)
    assert upgrades == {"web1": UPGRADABLE_PACKAGES, "web2": []}
    assert host1.last_shell == AptUpgradable.COMMAND
    assert host2.last_shell == AptUpgradable.COMMAND


# --- AptAutoremovable: reemote original (no baseline fixture) ------------------

# Realistic ``apt-get --just-print autoremove`` output on Ubuntu noble:
# progress lines, the indented removal summary, the count line, then one
# machine-readable Remv row per removable package. The baseline ships no
# fixture for this fact -- it is a reemote original.
AUTOREMOVE_OUTPUT = """\
Reading package lists... Done
Building dependency tree... Done
Reading state information... Done
The following packages will be REMOVED:
  libllvm17t64 linux-headers-6.8.0-45 linux-headers-6.8.0-45-generic
0 upgraded, 0 newly installed, 3 to remove and 12 not upgraded.
Remv linux-headers-6.8.0-45-generic [6.8.0-45.45]
Remv linux-headers-6.8.0-45 [6.8.0-45.45]
Remv libllvm17t64 [1:17.0.6-9ubuntu1]
"""

# The parsed answer: only the Remv rows, de-duplicated and sorted, each
# keeping its bracketed version as a one-element versions list.
AUTOREMOVABLE_PACKAGES: list[AptPackageInfo] = [
    {"name": "libllvm17t64", "versions": ["1:17.0.6-9ubuntu1"]},
    {"name": "linux-headers-6.8.0-45", "versions": ["6.8.0-45.45"]},
    {"name": "linux-headers-6.8.0-45-generic", "versions": ["6.8.0-45.45"]},
]


# --- SimulatedHost seam -------------------------------------------------------


async def test_apt_autoremovable_reads_the_simulated_seam():
    """A SimulatedHost exposes ``apt_autoremovable`` directly, bypassing the
    shell; the default seam is [] -- nothing an autoremove would remove."""
    host = SimulatedHost(name="h", apt_autoremovable=AUTOREMOVABLE_PACKAGES)
    assert await AptAutoremovable.process(host) == AUTOREMOVABLE_PACKAGES
    assert await AptAutoremovable.process(SimulatedHost(name="h")) == []


async def test_apt_autoremovable_seam_returns_copies():
    """Mutating the returned list, an entry or its versions list never
    touches the simulated state."""
    host = SimulatedHost(name="h", apt_autoremovable=AUTOREMOVABLE_PACKAGES)
    removable = await AptAutoremovable.process(host)
    removable.append({"name": "stray", "versions": ["1.0"]})
    removable.remove({"name": "libllvm17t64", "versions": ["1:17.0.6-9ubuntu1"]})
    removable[0]["versions"].append("mutated")
    assert await AptAutoremovable.process(host) == AUTOREMOVABLE_PACKAGES


# --- gather_fact fan-out ------------------------------------------------------


async def test_gather_fact_apt_autoremovable_reads_simulated_seams():
    """Across a simulated fleet each host answers from its own seam state,
    keyed by host name in inventory order."""
    host1 = SimulatedHost(name="web1", apt_autoremovable=AUTOREMOVABLE_PACKAGES)
    host2 = SimulatedHost(name="web2")
    removable = await gather_fact([host1, host2], AptAutoremovable)
    assert removable == {"web1": AUTOREMOVABLE_PACKAGES, "web2": []}


async def test_gather_fact_apt_autoremovable_over_canned_shells():
    """The fan-out drives every host's real-transport path with the same
    COMMAND and keys the parsed results by host name."""
    host1 = CannedShellHost(AUTOREMOVE_OUTPUT)
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    removable = await gather_fact([host1, host2], AptAutoremovable)
    assert removable == {"web1": AUTOREMOVABLE_PACKAGES, "web2": []}
    assert host1.last_shell == AptAutoremovable.COMMAND
    assert host2.last_shell == AptAutoremovable.COMMAND


# --- DebPackage fact (baseline parity) ----------------------------------------

# A standalone ``.deb`` already on the target host (the kind ``files.put``
# uploads before ``apt.deb`` installs it), reused across the fact and operation
# tests below.
DEB_FILE_PATH = "/tmp/google-chrome-stable_current_amd64.deb"
DEB_FILE_NAME = "google-chrome-stable"
DEB_FILE_VERSION = "131.0.6778.85-1"
DEB_FILE_INFO: DebPackageInfo = {"name": DEB_FILE_NAME, "version": DEB_FILE_VERSION}


async def test_deb_package_reads_the_simulated_seam():
    """A SimulatedHost answers a ``.deb`` path from ``deb_files`` and an
    installed name from ``apt_packages``; an unknown key reads as None."""
    host = SimulatedHost(
        name="h",
        deb_files={DEB_FILE_PATH: DEB_FILE_INFO},
        apt_packages={DEB_FILE_NAME: [DEB_FILE_VERSION]},
    )
    assert await DebPackage.process(host, DEB_FILE_PATH) == DEB_FILE_INFO
    expected = {"name": DEB_FILE_NAME, "version": DEB_FILE_VERSION}
    assert await DebPackage.process(host, DEB_FILE_NAME) == expected
    assert await DebPackage.process(host, "absent") is None


async def test_deb_package_seam_returns_copies():
    """Mutating the returned dict never touches the simulated state."""
    host = SimulatedHost(name="h", deb_files={DEB_FILE_PATH: DEB_FILE_INFO})
    info = await DebPackage.process(host, DEB_FILE_PATH)
    info["version"] = "tampered"
    assert await DebPackage.process(host, DEB_FILE_PATH) == DEB_FILE_INFO


# --- apt.deb operation (baseline parity) --------------------------------------

# The three-pass install sequence the baseline's ``apt.deb`` yields (its ``add.json``
# fixture commands), rendered for ``DEB_FILE_PATH``.
DPKG_INSTALL_SHELL = f"dpkg --force-confdef --force-confold -i {DEB_FILE_PATH}"
DPKG_INSTALL_TOLERANT_SHELL = f"{DPKG_INSTALL_SHELL} 2> /dev/null || true"
APT_INSTALL_FIX_SHELL = (
    "DEBIAN_FRONTEND=noninteractive apt-get -y "
    '-o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" '
    "install -f"
)
APT_REMOVE_SHELL = (
    "DEBIAN_FRONTEND=noninteractive apt-get -y "
    '-o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" '
    "remove test"
)
INSTALL_COMMANDS = [
    DebInstallCommand(src=DEB_FILE_PATH, ignore_deps_errors=True),
    AptInstallFixCommand(),
    DebInstallCommand(src=DEB_FILE_PATH),
]


async def test_apt_deb_converges_after_the_staged_file_is_cleaned_up():
    """End to end: the first pass installs from the staged ``.deb``, a tmpreaper
    takes the artifact away, and the second pass -- with the hint -- reports no
    change instead of the ``CommandError`` the final ``dpkg -i`` pass used to
    raise on an already-converged host (issue #55)."""

    def deb_deploy(host):
        yield op(
            apt.deb,
            name="Install the vendored package",
            src=DEB_FILE_PATH,
            package=DEB_FILE_NAME,
            version=DEB_FILE_VERSION,
            sudo=True,
        )

    host = SimulatedHost(name="h", deb_files={DEB_FILE_PATH: DEB_FILE_INFO})

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's install

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        deb_deploy,
        host_factory=factory,
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == tuple(INSTALL_COMMANDS)

    del host.deb_files[DEB_FILE_PATH]  # the artifact is cleaned out of /tmp

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        deb_deploy,
        host_factory=factory,
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.commands == ()
    assert entry2.reason == (
        f"deb {DEB_FILE_NAME} is installed (staged file {DEB_FILE_PATH} absent)"
    )


async def test_apt_deb_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already strips
    the ``name``/``sudo`` meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h", deb_files={DEB_FILE_PATH: DEB_FILE_INFO})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.deb(ctx, src=DEB_FILE_PATH, future_flag=True)]
    assert commands == INSTALL_COMMANDS


def test_deb_install_command_shell_and_elevation():
    """The descriptor renders the plain and tolerant ``dpkg -i`` forms and
    elevates as a whole under sudo -- the ``|| true`` fallback needs no root, so
    the ``dpkg`` arm stays elevated (unlike dnf.rpm's rejected ``|| rpm -i``)."""
    assert DebInstallCommand(src=DEB_FILE_PATH).shell() == DPKG_INSTALL_SHELL
    tolerant = DebInstallCommand(src=DEB_FILE_PATH, ignore_deps_errors=True)
    assert tolerant.shell() == DPKG_INSTALL_TOLERANT_SHELL
    assert command_shell(tolerant, sudo=True) == f"sudo {DPKG_INSTALL_TOLERANT_SHELL}"
    # A path with a space is shell-quoted.
    assert (
        DebInstallCommand(src="/tmp/my pkg.deb").shell()
        == "dpkg --force-confdef --force-confold -i '/tmp/my pkg.deb'"
    )


def test_apt_install_fix_command_shell_matches_baseline():
    """The dependency-fix pass renders the baseline's ``install -f`` command, with the
    lock timeout inserted before the dpkg options when requested."""
    assert AptInstallFixCommand().shell() == APT_INSTALL_FIX_SHELL
    assert AptInstallFixCommand(wait_for_lock=True).shell() == (
        "DEBIAN_FRONTEND=noninteractive apt-get -y -o DPkg::Lock::Timeout=60 "
        '-o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" '
        "install -f"
    )
    assert command_shell(AptInstallFixCommand(), sudo=True) == (
        f"sudo {APT_INSTALL_FIX_SHELL}"
    )


def test_apt_remove_command_shell_matches_baseline():
    """The removal pass renders the baseline's ``remove_existing.json`` command and
    shell-quotes each package name."""
    assert AptRemoveCommand(packages=("test",)).shell() == APT_REMOVE_SHELL
    assert AptRemoveCommand(packages=("my pkg",)).shell().endswith("remove 'my pkg'")


async def test_apt_deb_simulated_seam_mutates_state():
    """``send_command`` maps the install descriptors onto ``apt_packages`` and
    the removal descriptor back out; the middle fix pass has no state effect."""
    host = SimulatedHost(name="h", deb_files={DEB_FILE_PATH: DEB_FILE_INFO})
    for cmd in INSTALL_COMMANDS:
        await send_command(host, cmd)
    assert host.apt_packages == {DEB_FILE_NAME: [DEB_FILE_VERSION]}
    await send_command(host, AptRemoveCommand(packages=(DEB_FILE_NAME,)))
    assert host.apt_packages == {}


async def test_apt_deb_end_to_end_install_then_noop():
    """Through run(): the first apply installs the ``.deb`` into the simulated
    state; a second run sees the matching installed version and is a no-op."""

    def deb_deploy(host):
        yield op(apt.deb, name="Install Chrome from a .deb", src=DEB_FILE_PATH, sudo=True)

    host = SimulatedHost(name="h", deb_files={DEB_FILE_PATH: DEB_FILE_INFO})

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's install

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deb_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == tuple(INSTALL_COMMANDS)
    assert host.apt_packages == {DEB_FILE_NAME: [DEB_FILE_VERSION]}
    log = format_log(report, show_commands=True)
    assert f"sudo {DPKG_INSTALL_SHELL}" in log
    assert f"sudo {APT_INSTALL_FIX_SHELL}" in log

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deb_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == f"deb {DEB_FILE_PATH} is installed"


async def test_apt_deb_dry_run_sends_nothing():
    """dry=True materializes the plan (changed, three commands) but mutates no
    simulated state -- the install is only planned, never sent."""

    def deb_deploy(host):
        yield op(apt.deb, name="Install Chrome", src=DEB_FILE_PATH, sudo=True)

    host = SimulatedHost(name="h", deb_files={DEB_FILE_PATH: DEB_FILE_INFO})
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        deb_deploy,
        dry=True,
        host_factory=lambda entry: host,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].commands == tuple(INSTALL_COMMANDS)
    assert host.apt_packages == {}


async def test_apt_deb_remove_after_install_in_one_deploy():
    """The apply phase's fresh per-step fact cache sees the install, so a following
    present=False in the same deploy removes it -- while the prepare plan (which
    never sends) still shows the removal as a no-op."""

    def deb_deploy(host):
        yield op(apt.deb, name="install", src=DEB_FILE_PATH)
        yield op(apt.deb, name="remove", src=DEB_FILE_PATH, present=False)

    host = SimulatedHost(name="h", deb_files={DEB_FILE_PATH: DEB_FILE_INFO})
    runtimes, plans = await run_prepare([host], deb_deploy)
    assert plans["h"][0].changed  # install: file present, package absent
    assert not plans["h"][1].changed  # remove: still absent during prepare
    report = await run_apply(runtimes, plans=plans)
    install, remove = report.log
    assert install.changed
    assert remove.changed
    assert remove.reason == f"deb {DEB_FILE_PATH} installed, will remove"
    assert host.apt_packages == {}


# --- SimulateOperationWillChange fact (baseline parity) ------------------------

# The ``command`` field of the baseline's ``apt.SimulateOperationWillChange``
# fixtures: the non-interactive prefix plus ``LC_ALL=C`` and ``--dry-run``.
SIMULATE_COMMAND = (
    "LC_ALL=C DEBIAN_FRONTEND=noninteractive apt-get -y "
    '-o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" '
    "upgrade --dry-run"
)

# The ``output`` field of the baseline's ``apt.SimulateOperationWillChange/
# upgrade.json`` fixture, verbatim: the simulation banner, progress lines,
# the indented upgrade summary, the count line, then Inst/Conf detail rows.
SIM_UPGRADE_OUTPUT = [
    "NOTE: This is only a simulation!",
    "      apt-get needs root privileges for real execution.",
    "      Keep also in mind that locking is deactivated,",
    "      so don't depend on the relevance to the real current situation!",
    "Reading package lists... Done",
    "Building dependency tree... Done",
    "Reading state information... Done",
    "Calculating upgrade... Done",
    "The following packages will be upgraded:",
    "  apache2-bin firefox-esr gir1.2-javascriptcoregtk-4.0 gir1.2-javascriptcoregtk-4.1 gir1.2-webkit2-4.0",
    "  gir1.2-webkit2-4.1 libgsf-1-114 libgsf-1-common libgsf-bin libjavascriptcoregtk-4.0-18",
    "  libjavascriptcoregtk-4.1-0 libjavascriptcoregtk-6.0-1 libwebkit2gtk-4.0-37 libwebkit2gtk-4.1-0",
    "  libwebkitgtk-6.0-4",
    "15 upgraded, 0 newly installed, 0 to remove and 0 not upgraded.",
    "Inst apache2-bin [2.4.62-1~deb12u1] (2.4.62-1~deb12u2 Debian-Security:12/stable-security [amd64])",
    "Inst firefox-esr [128.3.0esr-1~deb12u1] (128.3.1esr-1~deb12u1 Debian-Security:12/stable-security [amd64])",
    "Inst gir1.2-webkit2-4.0 [2.44.3-1~deb12u1] (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64]) []",
    "Inst gir1.2-javascriptcoregtk-4.0 [2.44.3-1~deb12u1] (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64]) []",
    "Inst libwebkit2gtk-4.0-37 [2.44.3-1~deb12u1] (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64]) []",
    "Inst libjavascriptcoregtk-4.0-18 [2.44.3-1~deb12u1] (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64])",
    "Inst gir1.2-webkit2-4.1 [2.44.3-1~deb12u1] (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64]) []",
    "Inst gir1.2-javascriptcoregtk-4.1 [2.44.3-1~deb12u1] (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64]) []",
    "Inst libwebkit2gtk-4.1-0 [2.44.3-1~deb12u1] (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64]) []",
    "Inst libjavascriptcoregtk-4.1-0 [2.44.3-1~deb12u1] (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64])",
    "Inst libgsf-1-common [1.14.50-1] (1.14.50-1+deb12u1 Debian-Security:12/stable-security [all])",
    "Inst libgsf-1-114 [1.14.50-1] (1.14.50-1+deb12u1 Debian-Security:12/stable-security [amd64])",
    "Inst libgsf-bin [1.14.50-1] (1.14.50-1+deb12u1 Debian-Security:12/stable-security [amd64])",
    "Inst libwebkitgtk-6.0-4 [2.44.3-1~deb12u1] (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64]) []",
    "Inst libjavascriptcoregtk-6.0-1 [2.44.3-1~deb12u1] (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64])",
    "Conf apache2-bin (2.4.62-1~deb12u2 Debian-Security:12/stable-security [amd64])",
    "Conf firefox-esr (128.3.1esr-1~deb12u1 Debian-Security:12/stable-security [amd64])",
    "Conf gir1.2-webkit2-4.0 (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64])",
    "Conf gir1.2-javascriptcoregtk-4.0 (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64])",
    "Conf libwebkit2gtk-4.0-37 (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64])",
    "Conf libjavascriptcoregtk-4.0-18 (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64])",
    "Conf gir1.2-webkit2-4.1 (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64])",
    "Conf gir1.2-javascriptcoregtk-4.1 (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64])",
    "Conf libwebkit2gtk-4.1-0 (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64])",
    "Conf libjavascriptcoregtk-4.1-0 (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64])",
    "Conf libgsf-1-common (1.14.50-1+deb12u1 Debian-Security:12/stable-security [all])",
    "Conf libgsf-1-114 (1.14.50-1+deb12u1 Debian-Security:12/stable-security [amd64])",
    "Conf libgsf-bin (1.14.50-1+deb12u1 Debian-Security:12/stable-security [amd64])",
    "Conf libwebkitgtk-6.0-4 (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64])",
    "Conf libjavascriptcoregtk-6.0-1 (2.46.0-2~deb12u1 Debian-Security:12/stable-security [amd64])",
]

# The fixture's ``fact`` field: fifteen proposed upgrades, nothing else.
SIM_UPGRADE_FACT = {
    "upgraded": 15,
    "newly_installed": 0,
    "removed": 0,
    "not_upgraded": 0,
}

SIM_ZERO_FACT = {"upgraded": 0, "newly_installed": 0, "removed": 0, "not_upgraded": 0}

# The proposed counts of the baseline's ``apt.dist_upgrade/dist_upgrade_autoremove
# .json`` operation fixture -- nonzero in every field.
DIST_UPGRADE_CHANGES = {
    "upgraded": 10,
    "newly_installed": 3,
    "removed": 2,
    "not_upgraded": 3,
}


async def test_simulate_reads_the_simulated_seam():
    """A SimulatedHost exposes ``apt_simulations`` keyed by subcommand
    phrase; an absent phrase reads as None, like a failed simulation."""
    host = SimulatedHost(name="h", apt_simulations={"dist-upgrade": DIST_UPGRADE_CHANGES})
    assert await SimulateOperationWillChange.process(host, "dist-upgrade") == (
        DIST_UPGRADE_CHANGES
    )
    assert await SimulateOperationWillChange.process(host, "autoremove") is None
    assert await SimulateOperationWillChange.process(SimulatedHost(name="h"), "x") is None


async def test_simulate_seam_returns_copies():
    """Mutating the returned dict never touches the simulated state."""
    host = SimulatedHost(name="h", apt_simulations={"dist-upgrade": DIST_UPGRADE_CHANGES})
    changes = await SimulateOperationWillChange.process(host, "dist-upgrade")
    changes["upgraded"] = 999
    assert host.apt_simulations["dist-upgrade"] == DIST_UPGRADE_CHANGES


async def test_gather_fact_simulate_forwards_the_command_argument():
    """The fan-out forwards the subcommand phrase to every host and keys
    the answers by host name in inventory order."""
    host1 = SimulatedHost(name="web1", apt_simulations={"dist-upgrade": DIST_UPGRADE_CHANGES})
    host2 = SimulatedHost(name="web2")
    changes = await gather_fact([host1, host2], SimulateOperationWillChange, "dist-upgrade")
    assert changes == {"web1": DIST_UPGRADE_CHANGES, "web2": None}


async def test_gather_fact_simulate_over_canned_shells():
    """The fan-out drives every host's real-transport path with the same
    rendered command; a host printing no summary line answers None."""
    host1 = CannedShellHost("\n".join(SIM_UPGRADE_OUTPUT))
    host1.name = "web1"
    host2 = CannedShellHost("")
    host2.name = "web2"
    changes = await gather_fact([host1, host2], SimulateOperationWillChange, "upgrade")
    assert changes == {"web1": SIM_UPGRADE_FACT, "web2": None}
    assert host1.last_shell == SIMULATE_COMMAND
    assert host2.last_shell == SIMULATE_COMMAND


# --- apt.dist_upgrade operation (baseline parity) ------------------------------

# The ``commands`` field of the baseline's ``apt.dist_upgrade/dist_upgrade.json``
# fixture -- the bare dist-upgrade, never ``--autoremove`` (the split).
DIST_UPGRADE_SHELL = (
    "DEBIAN_FRONTEND=noninteractive apt-get -y "
    '-o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" '
    "dist-upgrade"
)

# The ``commands`` field of the baseline's ``dist_upgrade_wait_for_lock.yaml``
# fixture: the lock timeout inserted before the dpkg options.
DIST_UPGRADE_LOCK_SHELL = (
    "DEBIAN_FRONTEND=noninteractive apt-get -y -o DPkg::Lock::Timeout=60 "
    '-o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" '
    "dist-upgrade"
)


async def test_apt_dist_upgrade_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    strips the ``name``/``sudo`` meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h", apt_simulations={"dist-upgrade": DIST_UPGRADE_CHANGES})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.dist_upgrade(ctx, future_flag=True)]
    assert commands == [AptDistUpgradeCommand()]


def test_apt_dist_upgrade_command_shell_matches_baseline():
    """The descriptor renders the baseline's dist_upgrade.json command verbatim
    -- never ``--autoremove`` (split into apt.auto_remove) -- and elevates
    as a whole under sudo/su."""
    assert AptDistUpgradeCommand().shell() == DIST_UPGRADE_SHELL
    assert "--autoremove" not in AptDistUpgradeCommand().shell()
    assert AptDistUpgradeCommand(wait_for_lock=True).shell() == DIST_UPGRADE_LOCK_SHELL
    assert command_shell(AptDistUpgradeCommand(), sudo=True) == f"sudo {DIST_UPGRADE_SHELL}"
    assert command_shell(AptDistUpgradeCommand(), su=True) == (
        f"su -c {shlex.quote(DIST_UPGRADE_SHELL)}"
    )


async def test_apt_dist_upgrade_simulated_seam_mutates_state():
    """``send_command`` applies the pending upgrades into ``apt_packages``,
    clears ``apt_upgradable`` and zeroes the dist-upgrade simulation."""
    host = SimulatedHost(
        name="h",
        apt_simulations={"dist-upgrade": DIST_UPGRADE_CHANGES},
        apt_packages={"vim": ["2:9.1.0016-1ubuntu7.4"]},
        apt_upgradable=[
            {"name": "vim", "installed": "2:9.1.0016-1ubuntu7.4", "candidate": "2:9.1.0016-1ubuntu7.6"}
        ],
    )
    await send_command(host, AptDistUpgradeCommand())
    assert host.apt_packages == {"vim": ["2:9.1.0016-1ubuntu7.6"]}
    assert host.apt_upgradable == []
    assert host.apt_simulations["dist-upgrade"] == SIM_ZERO_FACT


async def test_apt_dist_upgrade_end_to_end_upgrade_then_noop():
    """Through run(): the first apply dist-upgrades the simulated state;
    a second run sees the zeroed simulation and is a no-op."""

    def upgrade_deploy(host):
        yield op(apt.dist_upgrade, name="Dist-upgrade all packages", sudo=True)

    host = SimulatedHost(
        name="h",
        apt_simulations={"dist-upgrade": DIST_UPGRADE_CHANGES},
        apt_upgradable=[{"name": "vim", "installed": "2:9.1-1", "candidate": "2:9.1-2"}],
    )

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's upgrade

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], upgrade_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (AptDistUpgradeCommand(),)
    assert host.apt_packages == {"vim": ["2:9.1-2"]}
    log = format_log(report, show_commands=True)
    assert f"sudo {DIST_UPGRADE_SHELL}" in log

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], upgrade_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == "dist-upgrade skipped, no changes would be performed"


async def test_apt_dist_upgrade_dry_run_sends_nothing():
    """dry=True materializes the plan (changed, one command) but mutates no
    simulated state -- the upgrade is only planned, never sent."""

    def upgrade_deploy(host):
        yield op(apt.dist_upgrade, name="Dist-upgrade", sudo=True)

    host = SimulatedHost(name="h", apt_simulations={"dist-upgrade": DIST_UPGRADE_CHANGES})
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        upgrade_deploy,
        dry=True,
        host_factory=lambda entry: host,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].commands == (AptDistUpgradeCommand(),)
    assert host.apt_simulations["dist-upgrade"] == DIST_UPGRADE_CHANGES


# --- apt.auto_remove operation (a reemote original standalone) ---------------

# The autoremove rendering: the same non-interactive prefix as the baseline's
# dist-upgrade fixtures, with the standalone ``autoremove`` subcommand.
AUTOREMOVE_SHELL = (
    "DEBIAN_FRONTEND=noninteractive apt-get -y "
    '-o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" '
    "autoremove"
)


async def test_apt_auto_remove_absorbs_unknown_kwargs():
    """``**kwargs`` absorbs the baseline's global arguments."""
    host = SimulatedHost(name="h", apt_autoremovable=AUTOREMOVABLE_PACKAGES)
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.auto_remove(ctx, future_flag=True)]
    assert commands == [AptAutoRemoveCommand()]


def test_apt_auto_remove_command_shell_and_elevation():
    """The descriptor renders the non-interactive autoremove and elevates
    as a whole under sudo/su."""
    assert AptAutoRemoveCommand().shell() == AUTOREMOVE_SHELL
    assert command_shell(AptAutoRemoveCommand(), sudo=True) == f"sudo {AUTOREMOVE_SHELL}"
    assert command_shell(AptAutoRemoveCommand(), su=True) == (
        f"su -c {shlex.quote(AUTOREMOVE_SHELL)}"
    )


async def test_apt_auto_remove_simulated_seam_mutates_state():
    """``send_command`` pops the removable names from ``apt_packages``,
    clears ``apt_autoremovable`` and zeroes the autoremove simulation;
    packages still in use stay installed."""
    host = SimulatedHost(
        name="h",
        apt_autoremovable=list(AUTOREMOVABLE_PACKAGES),
        apt_packages={
            entry["name"]: ["1.0"] for entry in [*AUTOREMOVABLE_PACKAGES, {"name": "vim"}]
        },
    )
    await send_command(host, AptAutoRemoveCommand())
    assert host.apt_packages == {"vim": ["1.0"]}
    assert host.apt_autoremovable == []
    assert host.apt_simulations["autoremove"] == SIM_ZERO_FACT


async def test_apt_auto_remove_end_to_end_remove_then_noop():
    """Through run(): the first apply autoremoves the simulated orphans;
    a second run sees the empty list and is a no-op."""

    def cleanup_deploy(host):
        yield op(apt.auto_remove, name="Remove orphaned dependencies", sudo=True)

    host = SimulatedHost(
        name="h",
        apt_autoremovable=list(AUTOREMOVABLE_PACKAGES),
        apt_packages={entry["name"]: ["1.0"] for entry in AUTOREMOVABLE_PACKAGES},
    )

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], cleanup_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (AptAutoRemoveCommand(),)
    assert host.apt_packages == {}
    log = format_log(report, show_commands=True)
    assert f"sudo {AUTOREMOVE_SHELL}" in log

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], cleanup_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == "no autoremovable packages"


async def test_apt_dist_upgrade_then_auto_remove_in_one_deploy():
    """The upgrade-then-cleanup composition the split enables: the apply
    phase's fresh per-step fact cache sees the upgrade before the
    autoremove materializes, and both land in lockstep order."""

    def upgrade_and_clean(host):
        yield op(apt.dist_upgrade, name="Dist-upgrade all packages", sudo=True)
        yield op(apt.auto_remove, name="Remove orphaned dependencies", sudo=True)

    host = SimulatedHost(
        name="h",
        apt_simulations={"dist-upgrade": DIST_UPGRADE_CHANGES},
        apt_upgradable=[{"name": "vim", "installed": "2:9.1-1", "candidate": "2:9.1-2"}],
        apt_autoremovable=list(AUTOREMOVABLE_PACKAGES),
        apt_packages={
            "vim": ["2:9.1-1"],
            **{entry["name"]: ["1.0"] for entry in AUTOREMOVABLE_PACKAGES},
        },
    )
    runtimes, plans = await run_prepare([host], upgrade_and_clean)
    assert plans["h"][0].changed  # upgrade: changes proposed
    assert plans["h"][1].changed  # cleanup: orphans already present in pre-state
    report = await run_apply(runtimes, plans=plans)
    upgrade, cleanup = report.log
    assert upgrade.changed
    assert upgrade.commands == (AptDistUpgradeCommand(),)
    assert cleanup.changed
    assert cleanup.commands == (AptAutoRemoveCommand(),)
    assert host.apt_packages == {"vim": ["2:9.1-2"]}
    assert host.apt_upgradable == []
    assert host.apt_autoremovable == []
    log = format_log(report, show_commands=True)
    assert log.index(f"sudo {DIST_UPGRADE_SHELL}") < log.index(f"sudo {AUTOREMOVE_SHELL}")


# --- apt.clean / apt.autoclean operations --------------------------------------


def test_apt_clean_command_renders_both_ansible_modes():
    clean = AptCleanCommand()
    autoclean = AptCleanCommand(autoclean=True)
    assert clean.command_phrase == "clean"
    assert clean.shell() == "apt-get clean"
    assert autoclean.command_phrase == "autoclean"
    assert autoclean.shell() == "apt-get autoclean"
    assert command_shell(clean, sudo=True) == "sudo apt-get clean"
    assert command_shell(autoclean, sudo=True) == "sudo apt-get autoclean"


async def test_apt_clean_absorbs_unknown_kwargs():
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    assert [c async for c in apt.clean(ctx, future_flag=True)] == [AptCleanCommand()]
    assert ctx.changed
    assert ctx.reason == "apt clean"


async def test_apt_cache_cleaning_simulation_does_not_change_installed_packages():
    host = SimulatedHost(
        name="h",
        apt_packages={"hello": ["2.10"]},
        apt_autoclean_pending=True,
    )
    await send_command(host, AptCleanCommand(autoclean=True))
    assert host.apt_packages == {"hello": ["2.10"]}
    assert host.apt_autoclean_pending is False


async def test_apt_clean_remains_stateless_on_every_run():
    def clean_cache(host):
        yield op(apt.clean, name="Clear apt package cache", sudo=True)

    host = SimulatedHost(name="h", apt_packages={"hello": ["2.10"]})
    inventory = [{"host": "h", "family": "Ubuntu", "connection": {}}]
    for _ in range(2):
        _plans, report, _hosts = await run(
            inventory, clean_cache, host_factory=lambda entry: host
        )
        clean = report.log[0]
        assert clean.changed
        assert clean.commands == (AptCleanCommand(),)
    assert host.apt_packages == {"hello": ["2.10"]}


async def test_apt_autoclean_end_to_end_remove_then_noop():
    def cleanup_deploy(host):
        yield op(apt.autoclean, name="Clear obsolete apt package cache", sudo=True)
        yield op(apt.autoclean, name="Clear obsolete apt package cache", sudo=True)

    host = SimulatedHost(
        name="h",
        apt_packages={"hello": ["2.10"]},
        apt_autoclean_pending=True,
    )
    runtimes, plans = await run_prepare([host], cleanup_deploy)
    assert [plan.changed for plan in plans["h"]] == [True, True]
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert first.commands == (AptCleanCommand(autoclean=True),)
    assert not second.changed
    assert second.commands == ()
    assert host.apt_autoclean_pending is False
    assert host.apt_packages == {"hello": ["2.10"]}

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        cleanup_deploy,
        host_factory=lambda entry: host,
    )
    assert len(report.log) == 2
    assert all(not entry.changed and entry.commands == () for entry in report.log)


@pytest.mark.parametrize(
    ("operation_name", "operation"),
    (("clean", apt_module.clean), ("autoclean", apt_module.autoclean)),
)
def test_apt_cache_cleaning_public_exports(operation_name, operation):
    assert operation_name in apt.__all__
    assert getattr(apt, operation_name) is operation
    assert "AptCleanCommand" in apt.__all__
    assert apt.AptCleanCommand is AptCleanCommand
    assert "AptAutocleanPending" in apt.__all__
    assert apt.AptAutocleanPending is AptAutocleanPending


# --- Broken-package facts and apt.fix_broken ------------------------------------

BROKEN_PACKAGES = [
    {
        "name": "libc6:i386",
        "version": "2.39-0ubuntu8",
        "status": "install ok half-configured",
    },
    {
        "name": "nginx",
        "version": "1.24.0-2ubuntu7",
        "status": "install reinstreq half-installed",
    },
]

async def test_apt_broken_packages_real_transport_and_simulated_seam():
    simulated = SimulatedHost(name="h", apt_broken_packages=BROKEN_PACKAGES)
    result = await AptBrokenPackages.process(simulated)
    assert result == BROKEN_PACKAGES
    result[0]["name"] = "mutated"
    assert simulated.apt_broken_packages == BROKEN_PACKAGES
    assert await AptBrokenPackages.process(SimulatedHost(name="healthy")) == []


async def test_apt_broken_dependencies_real_transport_and_simulated_seam():
    assert await AptBrokenDependencies.process(SimulatedHost(name="h")) is False
    assert (
        await AptBrokenDependencies.process(
            SimulatedHost(name="broken", apt_broken_dependencies=True)
        )
        is True
    )


async def test_apt_broken_dependencies_missing_apt_get_is_not_silenced():
    host = CannedShellHost(
        "sh: apt-get: not found\n__REEMOTE_APT_CHECK_RC__:127\n"
    )
    with pytest.raises(CommandNotFoundError) as excinfo:
        await AptBrokenDependencies.process(host)
    assert excinfo.value.exit_status == 127
    assert excinfo.value.command == AptBrokenDependencies.COMMAND


async def test_apt_fix_broken_yields_repair_and_absorbs_unknown_kwargs():
    host = SimulatedHost(
        name="h", apt_broken_packages=BROKEN_PACKAGES, apt_broken_dependencies=True
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.fix_broken(ctx, wait_for_lock=30, future_flag=True)]
    assert ctx.changed
    assert ctx.reason == (
        "apt repair needed (broken packages: libc6:i386, nginx; broken dependencies)"
    )
    assert commands == [AptInstallFixCommand(wait_for_lock=30)]
    assert "install -f" in commands[0].shell()
    assert "-o DPkg::Lock::Timeout=30" in commands[0].shell()


async def test_apt_fix_broken_simulated_mutation_converges():
    host = SimulatedHost(
        name="h", apt_broken_packages=BROKEN_PACKAGES, apt_broken_dependencies=True
    )
    await send_command(host, AptInstallFixCommand())
    assert host.apt_broken_packages == []
    assert host.apt_broken_dependencies is False

    def repair(host):
        yield op(apt.fix_broken, name="Repair broken packages", sudo=True)
        yield op(apt.fix_broken, name="Repair again (no-op)", sudo=True)

    host = SimulatedHost(
        name="h", apt_broken_packages=BROKEN_PACKAGES, apt_broken_dependencies=True
    )
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        repair,
        host_factory=lambda entry: host,
    )
    assert all(step.changed for step in plans["h"])
    first, second = report.log
    assert first.changed
    assert first.commands == (AptInstallFixCommand(),)
    assert not second.changed
    assert second.reason == "no broken packages or dependencies"
    assert host.apt_broken_packages == []
    assert host.apt_broken_dependencies is False


def test_apt_broken_repair_public_exports():
    for name in (
        "AptBrokenPackage",
        "AptBrokenPackages",
        "AptBrokenDependencies",
        "fix_broken",
    ):
        assert name in apt.__all__
        assert getattr(apt, name) is getattr(apt_module, name)


# --- apt.build_dep operation --------------------------------------------------

BUILD_DEP_CHANGES = {
    "upgraded": 1,
    "newly_installed": 23,
    "removed": 0,
    "not_upgraded": 2,
}


def test_apt_build_dep_command_quotes_package_and_renders_lock_timeout():
    command = AptBuildDepCommand(package="hello; echo unsafe", wait_for_lock=15)
    assert command.command_phrase == "build-dep 'hello; echo unsafe'"
    assert command.shell() == (
        "DEBIAN_FRONTEND=noninteractive apt-get -y -o DPkg::Lock::Timeout=15 "
        '-o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" '
        "build-dep 'hello; echo unsafe'"
    )
    assert command_shell(command, sudo=True) == f"sudo {command.shell()}"


async def test_apt_build_dep_absorbs_unknown_kwargs():
    host = SimulatedHost(
        name="h", apt_simulations={"build-dep hello": BUILD_DEP_CHANGES}
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.build_dep(ctx, "hello", future_flag=True)]
    assert ctx.changed
    assert ctx.reason == (
        "build dependencies will change packages (1 upgraded, "
        "23 newly installed, 0 to remove)"
    )
    assert commands == [AptBuildDepCommand(package="hello")]


async def test_apt_build_dep_simulated_mutation_retires_simulation():
    host = SimulatedHost(
        name="h", apt_simulations={"build-dep hello": BUILD_DEP_CHANGES}
    )
    await send_command(host, AptBuildDepCommand(package="hello"))
    assert host.apt_simulations["build-dep hello"] == SIM_ZERO_FACT


async def test_apt_build_dep_end_to_end_install_then_noop():
    def install_build_deps(host):
        yield op(
            apt.build_dep,
            package="hello",
            name="Install build dependencies",
            sudo=True,
        )
        yield op(
            apt.build_dep,
            package="hello",
            name="Build dependencies already present",
            sudo=True,
        )

    host = SimulatedHost(
        name="h", apt_simulations={"build-dep hello": BUILD_DEP_CHANGES}
    )
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        install_build_deps,
        host_factory=lambda entry: host,
    )
    assert all(step.changed for step in plans["h"])
    first, second = report.log
    assert first.changed
    assert first.commands == (AptBuildDepCommand(package="hello"),)
    assert not second.changed
    assert second.reason == "build dependencies already present"
    assert host.apt_simulations["build-dep hello"] == SIM_ZERO_FACT


def test_apt_build_dep_public_exports():
    assert "AptBuildDepCommand" in apt.__all__
    assert apt.AptBuildDepCommand is AptBuildDepCommand
    assert "build_dep" in apt.__all__
    assert apt.build_dep is apt_module.build_dep


# --- apt.key operation (the baseline apt.key, install half) ------------------------

# A stand-in ASCII-armored GPG public key. apt.key installs the *content* of an
# IO stream (never a path), so the tests only need opaque, stable bytes; the
# simulated host stores them verbatim at the keyring path (it models no gpg
# --dearmor conversion).
GPG_KEY_BYTES = (
    b"-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
    b"mQIN reemote test key material\n"
    b"-----END PGP PUBLIC KEY BLOCK-----\n"
)

# The keyring path a relative dest="docker.gpg" resolves to, the baseline's
# /etc/apt/keyrings/ convention for signed-by= references.
KEYRING_DEST = "/etc/apt/keyrings/docker.gpg"

# The spool now lives inside a sha1-derived /tmp directory keyed on the dest;
# the install rm -rf's the whole directory rather than the bare file.
KEY_SPOOL = _key_spool_path(KEYRING_DEST)
KEY_SPOOL_DIR = KEY_SPOOL.rsplit("/", 1)[0]


async def test_apt_key_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already strips
    the name/sudo meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    stream = io.BytesIO(GPG_KEY_BYTES)
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in apt.key(ctx, src=stream, dest="docker.gpg", future_flag=True)
    ]
    assert commands == [
        AptKeyUploadCommand(src=stream, dest=KEY_SPOOL),
        AptKeyInstallCommand(spool=KEY_SPOOL, dest=KEYRING_DEST),
    ]


def test_apt_key_upload_command_renders_as_an_unprivileged_scp():
    """The spool transfer has no shell(); it renders via __str__ and -- being a
    TransferCommand -- is never elevated, even though apt.key's request is
    sudo=True for the install half: the log shows a plain ``scp ...``, never a
    misleading ``sudo scp ...``."""
    stream = io.BytesIO(GPG_KEY_BYTES)
    cmd = AptKeyUploadCommand(src=stream, dest=KEY_SPOOL)
    assert not hasattr(cmd, "shell")
    assert str(cmd) == f"scp <stream> -> {KEY_SPOOL}"
    assert command_shell(cmd) == f"scp <stream> -> {KEY_SPOOL}"
    assert command_shell(cmd, sudo=True) == f"scp <stream> -> {KEY_SPOOL}"


def test_apt_key_install_command_shell_and_elevation():
    """The install wraps mkdir, the dearmor-or-copy sniff, chmod and the spool
    cleanup in one ``sh -c`` so every step runs under the elevated shell (a
    bare ``sudo ... && rm`` would leave the cleanup unprivileged). The
    dearmor carries ``--yes`` so an existing keyring is overwritten -- the
    non-idempotent install must succeed on repeat runs, which ``--batch``
    alone would refuse. The paths are safe tokens, so shlex.quote leaves
    them unquoted; the armor marker carries spaces and is quoted."""
    cmd = AptKeyInstallCommand(spool=KEY_SPOOL, dest=KEYRING_DEST)
    shell = cmd.shell()
    assert shell.startswith("sh -c ")
    inner = shlex.split(shell)[2]
    assert inner == (
        "mkdir -p /etc/apt/keyrings && "
        f"if grep -q 'BEGIN PGP PUBLIC KEY BLOCK' {KEY_SPOOL}; then "
        f"gpg --batch --yes --dearmor -o {KEYRING_DEST} {KEY_SPOOL}; "
        f"else cp {KEY_SPOOL} {KEYRING_DEST}; fi && "
        f"chmod 0644 {KEYRING_DEST} && rm -rf {KEY_SPOOL_DIR}"
    )
    assert command_shell(cmd, sudo=True).startswith("sudo sh -c ")


def test_apt_key_install_command_quotes_unsafe_paths():
    """A dest carrying shell metacharacters is quoted everywhere it appears --
    the -o target, the cp destination, the chmod operand and the mkdir
    parent."""
    dest = "/etc/apt/keyrings/my key;rm.gpg"
    spool = _key_spool_path(dest)
    cmd = AptKeyInstallCommand(spool=spool, dest=dest)
    inner = shlex.split(cmd.shell())[2]
    quoted = shlex.quote(dest)
    assert f"gpg --batch --yes --dearmor -o {quoted} {spool}" in inner
    assert f"cp {spool} {quoted}" in inner
    assert f"chmod 0644 {quoted}" in inner
    assert "mkdir -p /etc/apt/keyrings" in inner


async def test_apt_key_simulated_seam_spools_then_installs():
    """send_command maps the transfer onto remote_files (via put_file) and the
    install onto the keyring path while clearing the spool file -- the two-step
    effect of one apt.key request. The keyring also lands in existing_files and
    file_stats (root, mode 644), so the file facts stay consistent."""
    host = SimulatedHost(name="h")
    stream = io.BytesIO(GPG_KEY_BYTES)
    await send_command(host, AptKeyUploadCommand(src=stream, dest=KEY_SPOOL))
    assert host.remote_files[KEY_SPOOL] == GPG_KEY_BYTES
    await send_command(
        host, AptKeyInstallCommand(spool=KEY_SPOOL, dest=KEYRING_DEST)
    )
    assert host.remote_files[KEYRING_DEST] == GPG_KEY_BYTES
    assert KEY_SPOOL not in host.remote_files
    assert KEYRING_DEST in host.existing_files
    assert host.file_stats[KEYRING_DEST] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(GPG_KEY_BYTES),
    }


async def test_apt_key_end_to_end_installs_over_run():
    """Through run(): the apply phase spools the stream by scp then installs it,
    so the simulated host holds the keyring file and the spool file is gone.
    The stream is one object captured by the deploy closure, so both phases
    pass the identical object and the determinism guard holds. The log shows
    the transfer unprivileged and only the install elevated."""
    stream = io.BytesIO(GPG_KEY_BYTES)

    def key_deploy(host):
        yield op(apt.key, name="Add Docker apt GPG key", src=stream, dest="docker.gpg", sudo=True)

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], key_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        AptKeyUploadCommand(src=stream, dest=KEY_SPOOL),
        AptKeyInstallCommand(spool=KEY_SPOOL, dest=KEYRING_DEST),
    )
    assert host.remote_files[KEYRING_DEST] == GPG_KEY_BYTES
    assert KEY_SPOOL not in host.remote_files
    log = format_log(report, show_commands=True)
    assert f"    $ scp <stream> -> {KEY_SPOOL}" in log
    assert "    $ sudo sh -c " in log


async def test_apt_key_dry_run_plans_without_installing():
    """dry=True materializes the plan (non-idempotent -> changed, two commands)
    but sends nothing, so no keyring file and no spool file is written."""
    stream = io.BytesIO(GPG_KEY_BYTES)

    def key_deploy(host):
        yield op(apt.key, name="Add Docker apt GPG key", src=stream, dest="docker.gpg", sudo=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        key_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert len(planned.commands) == 2
    assert host.remote_files == {}
    assert host.existing_files == set()


async def test_apt_key_fresh_stream_per_phase_trips_determinism():
    """The stream is compared by identity, so a deploy that builds a new one per
    invocation diverges between the prepare and apply phases and the guard
    raises -- the reason the example hoists its stream to a module constant."""

    def key_deploy(host):
        yield op(
            apt.key,
            name="Add Docker apt GPG key",
            src=io.BytesIO(GPG_KEY_BYTES),
            dest="docker.gpg",
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], key_deploy)
    with pytest.raises(DeterminismError):
        await run_apply(runtimes, plans=plans)


# --- apt.key keyid gate (issue #53, Ansible apt_key state=present parity) ------

# The Docker Release (CE deb) signing key that the live key fixture
# (``tests/fixtures/live/apt/key/install_armored_key_with_keyid.yaml``)
# installs, in the shape ``AptKeys`` reports it: gpg's colon records give the
# 16-hex long id on the ``pub`` line and the full fingerprint on the ``fpr``
# line that follows, so a caller may pin any of the three forms.
DOCKER_KEY_ENTRY: AptKey = {
    "id": "8D81803C0EBFCD88",
    "validity": "-",
    "length": 4096,
    "fingerprint": "9DC858229FC7DD38854AE2D88D81803C0EBFCD88",
    "subkeys": [],
}

# The same key's subkey, which ``AptKeys`` nests inside the primary entry.
DOCKER_SUBKEY = {
    "id": "7EA0A9C3F273FCD8",
    "validity": "-",
    "length": 4096,
    "fingerprint": "D3306A018370199E527AE7997EA0A9C3F273FCD8",
}


def test_clean_keyid_normalizes_the_ansible_spellings():
    """An ``0x`` prefix, surrounding space and either case all reduce to gpg's
    uppercase bare hex, so the reason and the comparison are stable."""
    assert _clean_keyid("0x0ebfcd88") == "0EBFCD88"
    assert _clean_keyid("  8D81803C0EBFCD88  ") == "8D81803C0EBFCD88"


def test_matches_keyid_accepts_every_id_form():
    """The short id, the long id and the full fingerprint each name the key,
    while an unrelated id matches nothing."""
    for wanted in ("0EBFCD88", "8D81803C0EBFCD88", DOCKER_KEY_ENTRY["fingerprint"]):
        assert _matches_keyid(DOCKER_KEY_ENTRY, wanted), wanted
    assert not _matches_keyid(DOCKER_KEY_ENTRY, "C0B21F32")


def test_matches_keyid_includes_the_nested_subkeys():
    """A keyring trusts the whole key, so a subkey's id or fingerprint gates the
    install too -- ``AptKeys`` nests subkeys instead of listing them."""
    entry = {**DOCKER_KEY_ENTRY, "subkeys": [dict(DOCKER_SUBKEY)]}
    assert _matches_keyid(entry, "F273FCD8")
    assert _matches_keyid(entry, DOCKER_SUBKEY["fingerprint"])


async def test_apt_key_keyid_second_deploy_is_noop():
    """Through ``run()``, twice over one persistent host: the first deploy
    installs (the simulated seam records a stub key whose id is the content
    hash's last 16 digits), and the identical second deploy is a full no-op --
    no transfer, no install, ``changed=False``. This is what makes an
    ``rpm_key``/``apt_key`` role's second pass converge instead of
    re-dearmoring the key on every run."""
    stub_id = hashlib.sha256(GPG_KEY_BYTES).hexdigest().upper()[:40][-16:]
    stream = io.BytesIO(GPG_KEY_BYTES)

    def key_deploy(host):
        yield op(
            apt.key,
            name="Install the vendor key",
            src=stream,
            dest="docker.gpg",
            keyid=stub_id,
            update_cache=True,
            sudo=True,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        key_deploy,
        host_factory=factory,
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        AptKeyUploadCommand(src=stream, dest=KEY_SPOOL),
        AptKeyInstallCommand(spool=KEY_SPOOL, dest=KEYRING_DEST),
        AptUpdateCommand(),
    )
    assert [key["id"] for key in host.apt_keys] == [stub_id]
    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        key_deploy,
        host_factory=factory,
    )
    (entry,) = report.log
    assert not entry.changed
    assert entry.commands == ()
    assert entry.reason == f"GPG key {stub_id} already in an apt keyring"
    assert len(host.apt_keys) == 1
    assert host.apt_update_stamp is not None


async def test_apt_key_keyid_dry_run_plans_noop_when_present():
    """``dry=True`` with the key already in a keyring plans the no-op
    (``changed=False``, zero commands) and sends nothing -- the plan a
    converged host sees."""
    stream = io.BytesIO(GPG_KEY_BYTES)

    def key_deploy(host):
        yield op(
            apt.key,
            name="Install the vendor key",
            src=stream,
            dest="docker.gpg",
            keyid="0EBFCD88",
            sudo=True,
        )

    host = SimulatedHost(name="h", apt_keys=[dict(DOCKER_KEY_ENTRY)])
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        key_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert not planned.changed
    assert planned.commands == ()
    assert host.remote_files == {}
    assert host.existing_files == set()


# --- apt.mark operation (a reemote original) ----------------------------------

# The hold/unhold renderings: bare ``apt-mark`` verbs with shell-quoted
# names -- no non-interactive wrapper, since ``apt-mark`` is not ``apt-get``.
HOLD_SHELL = "apt-mark hold docker-ce linux-image-generic"
UNHOLD_SHELL = "apt-mark unhold docker-ce"


def test_apt_mark_command_shell_and_elevation():
    """Both descriptors render the bare ``apt-mark`` verb and elevate as a
    whole under sudo/su; the names are shell-quoted."""
    hold = AptMarkHoldCommand(packages=("docker-ce", "linux-image-generic"))
    unhold = AptMarkUnholdCommand(packages=("docker-ce",))
    assert hold.shell() == HOLD_SHELL
    assert unhold.shell() == UNHOLD_SHELL
    assert command_shell(hold, sudo=True) == f"sudo {HOLD_SHELL}"
    assert command_shell(hold, su=True) == f"su -c {shlex.quote(HOLD_SHELL)}"
    assert command_shell(unhold, sudo=True) == f"sudo {UNHOLD_SHELL}"
    assert command_shell(unhold, su=True) == f"su -c {shlex.quote(UNHOLD_SHELL)}"
    assert AptMarkHoldCommand(packages=("weird pkg",)).shell() == (
        "apt-mark hold 'weird pkg'"
    )


async def test_apt_mark_absorbs_unknown_kwargs():
    """``**kwargs`` absorbs the baseline's global arguments."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.mark(ctx, packages=("docker-ce",), future_flag=True)]
    assert commands == [AptMarkHoldCommand(packages=("docker-ce",))]


async def test_apt_mark_simulated_hold_seam_mutates_state():
    """``send_command`` merges the names into ``apt_held_packages`` sorted
    and de-duplicated, and ``AptHeldPackages`` reads the mutation back;
    holding never touches the installed versions."""
    installed = {"docker-ce": ["5:27.0"], "vim": ["2:9.1"]}
    host = SimulatedHost(
        name="h",
        apt_held_packages=[{"name": "vim", "versions": []}],
        apt_packages=dict(installed),
    )
    await send_command(host, AptMarkHoldCommand(packages=("docker-ce", "vim", "libc6:i386")))
    assert host.apt_held_packages == [
        {"name": "docker-ce", "versions": []},
        {"name": "libc6:i386", "versions": []},
        {"name": "vim", "versions": []},
    ]
    assert host.apt_packages == installed
    assert await AptHeldPackages.process(host) == [
        {"name": "docker-ce", "versions": []},
        {"name": "libc6:i386", "versions": []},
        {"name": "vim", "versions": []},
    ]


async def test_apt_mark_simulated_unhold_seam_tolerates_absent():
    """``send_command`` drops the held marks; an unheld name is tolerated
    (the real ``apt-mark unhold`` exits 0 on one)."""
    host = SimulatedHost(
        name="h",
        apt_held_packages=[
            {"name": "docker-ce", "versions": []},
            {"name": "vim", "versions": []},
        ],
    )
    await send_command(host, AptMarkUnholdCommand(packages=("docker-ce", "nginx")))
    assert host.apt_held_packages == [{"name": "vim", "versions": []}]
    assert await AptHeldPackages.process(host) == [{"name": "vim", "versions": []}]


async def test_apt_mark_end_to_end_hold_then_noop():
    """Through run(): the same hold request twice -- the prepare phase plans
    both as changes (nothing is sent, the cache persists), the apply phase
    holds on the first and reports the second as a no-op through the fresh
    per-step fact cache."""

    def hold_deploy(host):
        yield op(
            apt.mark,
            name="Hold critical packages",
            packages=("docker-ce", "linux-image-generic"),
            sudo=True,
        )
        yield op(
            apt.mark,
            name="Re-run hold (no-op)",
            packages=("docker-ce", "linux-image-generic"),
            sudo=True,
        )

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], hold_deploy, host_factory=lambda entry: host
    )
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    first, second = report.log
    assert first.changed
    assert first.commands == (
        AptMarkHoldCommand(packages=("docker-ce", "linux-image-generic")),
    )
    assert not second.changed
    assert second.reason == "all packages held"
    assert second.commands == ()
    assert host.apt_held_packages == [
        {"name": "docker-ce", "versions": []},
        {"name": "linux-image-generic", "versions": []},
    ]
    log = format_log(report, show_commands=True)
    assert f"sudo {HOLD_SHELL}" in log


async def test_apt_mark_hold_then_unhold_in_one_deploy():
    """The apply phase's fresh per-step fact cache sees the hold before the
    unhold materializes -- even though the prepare phase planned the unhold
    as a no-op against the nothing-held pre-state -- and both land in
    lockstep order, leaving the host as it started."""

    def cycle_deploy(host):
        yield op(apt.mark, name="Hold docker-ce", packages=("docker-ce",), sudo=True)
        yield op(
            apt.mark,
            name="Release docker-ce",
            packages=("docker-ce",),
            held=False,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], cycle_deploy)
    assert plans["h"][0].changed  # hold: nothing held pre-deploy
    assert not plans["h"][1].changed  # unhold: pre-state holds nothing
    report = await run_apply(runtimes, plans=plans)
    hold, unhold = report.log
    assert hold.changed
    assert hold.commands == (AptMarkHoldCommand(packages=("docker-ce",)),)
    assert unhold.changed
    assert unhold.commands == (AptMarkUnholdCommand(packages=("docker-ce",)),)
    assert host.apt_held_packages == []
    log = format_log(report, show_commands=True)
    assert log.index("sudo apt-mark hold docker-ce") < log.index(f"sudo {UNHOLD_SHELL}")


async def test_apt_mark_dry_run_plans_without_holding():
    """dry=True materializes the plan (changed, one hold command) but sends
    nothing, so no name is marked held."""

    def hold_deploy(host):
        yield op(apt.mark, name="Hold docker-ce", packages=("docker-ce",), sudo=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        hold_deploy,
        host_factory=lambda entry: host,
        dry=True,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert planned.commands == (AptMarkHoldCommand(packages=("docker-ce",)),)
    assert host.apt_held_packages == []


# --- apt.packages operation (baseline parity) ---------------------------------

# The non-interactive prefix every baseline apt.packages fixture command
# shares (its ``noninteractive_apt`` wrapper, without the dropped ``force``).
APT_GET_PREFIX = (
    "DEBIAN_FRONTEND=noninteractive apt-get -y "
    '-o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" '
)


def test_version_glob_pin_helpers():
    """The pure comparison behind the gate: only ``*``, ``?`` and ``[`` mark a
    pattern (none can occur in a Debian version), the match is a case-sensitive
    ``fnmatch`` of the whole string, and a pattern is tested against every
    installed version."""
    assert _is_version_glob("16.*")
    assert _is_version_glob("16.20.?")
    assert _is_version_glob("16.[0-9]")
    assert not _is_version_glob("16.20.2-1nodesource1")
    assert not _is_version_glob("2:9.1-1")
    assert _pin_satisfied_by("16.*", "16.20.2-1nodesource1")
    assert not _pin_satisfied_by("16.*", "18.19.0-1nodesource1")
    assert _pin_satisfied_by("16.20.?", "16.20.2")
    assert _pin_satisfied_by("16.[0-9].0", "16.2.0")
    # A literal pin is plain equality, never a prefix match.
    assert _pin_satisfied_by("16.20.2", "16.20.2")
    assert not _pin_satisfied_by("16.20", "16.20.2")
    assert _pin_satisfied_by_any("16.*", ["15.14.0", "16.20.2"])
    assert not _pin_satisfied_by_any("16.*", ["15.14.0", "18.19.0"])
    assert not _pin_satisfied_by_any("16.*", [])


async def test_apt_packages_latest_second_apply_is_a_noop():
    """Issue #13's acceptance, end to end: the first run upgrades to the
    candidate (the simulated install retires the pending entry, as real
    apt does), and a second full run reports no change -- the ``latest``
    request converges instead of churn."""

    def latest_deploy(host):
        yield op(
            apt.packages, name="latest", packages=("git",), latest=True, sudo=True
        )

    host = SimulatedHost(
        name="h",
        apt_packages={"git": ["1.0"]},
        apt_upgradable=[{"name": "git", "installed": "1.0", "candidate": "2.0"}],
    )

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], latest_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (AptInstallCommand(packages=("git",)),)
    assert host.apt_packages == {"git": ["2.0"]}
    assert host.apt_upgradable == []

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], latest_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == "all packages present"
    assert entry2.commands == ()


async def test_apt_install_seam_retires_the_pending_upgrade():
    """The simulated ``apt-get install`` of an unpinned name applies its
    pending candidate and clears the ``apt_upgradable`` entry -- the
    subsystem bridge the fact-gated ``latest`` converges through."""
    host = SimulatedHost(
        name="h",
        apt_packages={"git": ["1.0"]},
        apt_upgradable=[{"name": "git", "installed": "1.0", "candidate": "2.0"}],
    )
    await send_command(host, AptInstallCommand(packages=("git",)))
    assert host.apt_packages == {"git": ["2.0"]}
    assert host.apt_upgradable == []


async def test_apt_install_seam_pin_retires_only_the_candidate_pin():
    """A pinned install records the pin; the pending upgrade is retired only
    when the pin names the candidate version -- any other pin leaves the
    package still upgradable, as real apt would."""
    host = SimulatedHost(
        name="h",
        apt_packages={"git": ["1.0"]},
        apt_upgradable=[{"name": "git", "installed": "1.0", "candidate": "2.0"}],
    )
    await send_command(host, AptInstallCommand(packages=("git=1.5",)))
    assert host.apt_packages == {"git": ["1.5"]}
    assert host.apt_upgradable == [
        {"name": "git", "installed": "1.0", "candidate": "2.0"}
    ]
    await send_command(host, AptInstallCommand(packages=("git=2.0",)))
    assert host.apt_packages == {"git": ["2.0"]}
    assert host.apt_upgradable == []


async def test_apt_install_seam_glob_pin_resolves_the_matching_candidate():
    """Issue #41's seam: a wildcard install applies the pending candidate when
    the pattern matches it (what real apt resolves the glob to) and retires the
    entry; a pattern naming another line records the pattern itself and leaves
    the package still upgradable."""
    pending = {
        "name": "nodejs",
        "installed": "16.19.0-1nodesource1",
        "candidate": "16.20.2-1nodesource1",
    }
    host = SimulatedHost(
        name="h",
        apt_packages={"nodejs": ["16.19.0-1nodesource1"]},
        apt_upgradable=[pending],
    )
    await send_command(host, AptInstallCommand(packages=("nodejs=18.*",)))
    assert host.apt_packages == {"nodejs": ["18.*"]}
    assert host.apt_upgradable == [pending]
    await send_command(host, AptInstallCommand(packages=("nodejs=16.*",)))
    assert host.apt_packages == {"nodejs": ["16.20.2-1nodesource1"]}
    assert host.apt_upgradable == []


async def test_apt_packages_simulated_seam_glob_pin_removal():
    """A wildcard removal drops every version the pattern matches -- the same
    ``_pin_satisfied_by`` comparison the operation's presence gate makes -- and
    leaves the rest of the name's versions installed."""
    host = SimulatedHost(
        name="h", apt_packages={"nodejs": ["16.19.0", "16.20.2", "18.19.0"]}
    )
    await send_command(host, AptRemoveCommand(packages=("nodejs=16.*",)))
    assert host.apt_packages == {"nodejs": ["18.19.0"]}
    await send_command(host, AptRemoveCommand(packages=("nodejs=18.*",)))
    assert host.apt_packages == {}


async def test_apt_packages_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    strips the ``name``/``sudo`` meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.packages(ctx, packages=["git"], future_flag=True)]
    assert commands == [AptInstallCommand(packages=("git",))]


def test_apt_packages_command_shells_and_elevation():
    """All four descriptors elevate as a whole under sudo/su, and package
    names and a ``default_release`` needing it are shell-quoted."""
    install = AptInstallCommand(packages=("git",))
    assert command_shell(install, sudo=True) == f"sudo {APT_GET_PREFIX}install git"
    assert command_shell(install, su=True) == (
        f"su -c {shlex.quote(f'{APT_GET_PREFIX}install git')}"
    )
    assert AptInstallCommand(packages=("my pkg",)).shell().endswith(
        "install 'my pkg'"
    )
    assert AptInstallCommand(
        packages=("git",), default_release="a b; rm"
    ).shell().endswith("install -t 'a b; rm' git")
    assert command_shell(AptUpdateCommand(), sudo=True) == "sudo apt-get update"
    upgrade = AptUpgradeCommand()
    assert command_shell(upgrade, sudo=True) == f"sudo {APT_GET_PREFIX}upgrade"
    remove = AptRemoveCommand(packages=("git",))
    assert command_shell(remove, sudo=True) == f"sudo {APT_GET_PREFIX}remove git"


async def test_apt_packages_simulated_seam_install_and_remove():
    """``send_command`` records installs into ``apt_packages`` (pins at their
    exact version, unpinned names with the fixtures' empty-string version
    placeholder)
    and removes them again; a pinned removal drops only that version."""
    host = SimulatedHost(name="h")
    await send_command(host, AptInstallCommand(packages=("git", "something=1.0")))
    assert host.apt_packages == {"git": [""], "something": ["1.0"]}
    await send_command(host, AptInstallCommand(packages=("something=2.0",)))
    assert host.apt_packages["something"] == ["2.0"]
    await send_command(host, AptRemoveCommand(packages=("something=2.0",)))
    assert "something" not in host.apt_packages
    await send_command(host, AptRemoveCommand(packages=("git",)))
    assert host.apt_packages == {}


async def test_apt_packages_simulated_seam_upgrade_and_update():
    """The upgrade arm applies pending candidates and zeroes the ``upgrade``
    simulation; the update arm refreshes ``apt_update_stamp`` to wall-clock
    now (real apt touches the stamp on success) but leaves every other seam
    alone."""
    host = SimulatedHost(
        name="h",
        apt_simulations={"upgrade": DIST_UPGRADE_CHANGES},
        apt_packages={"vim": ["2:9.1-1"]},
        apt_upgradable=[{"name": "vim", "installed": "2:9.1-1", "candidate": "2:9.1-2"}],
    )
    assert host.apt_update_stamp is None
    before = datetime.now(UTC).replace(tzinfo=None)
    await send_command(host, AptUpdateCommand())
    assert host.apt_simulations["upgrade"] == DIST_UPGRADE_CHANGES
    assert host.apt_update_stamp is not None
    assert host.apt_update_stamp >= before
    assert host.apt_update_stamp.tzinfo is None
    await send_command(host, AptUpgradeCommand())
    assert host.apt_packages == {"vim": ["2:9.1-2"]}
    assert host.apt_upgradable == []
    assert host.apt_simulations["upgrade"] == SIM_ZERO_FACT


async def test_apt_packages_end_to_end_install_then_noop():
    """Through run(): the first apply installs into the simulated state; a
    second run sees the packages present and is a no-op."""

    def packages_deploy(host):
        yield op(
            apt.packages,
            name="Install Asterisk and Vim",
            packages=("asterisk", "vim"),
            update=True,
            sudo=True,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's install

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], packages_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        AptUpdateCommand(),
        AptInstallCommand(packages=("asterisk", "vim")),
    )
    assert host.apt_packages == {"asterisk": [""], "vim": [""]}
    log = format_log(report, show_commands=True)
    assert "sudo apt-get update" in log
    assert f"sudo {APT_GET_PREFIX}install asterisk vim" in log

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], packages_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    # update stays stateless (always changed); the install half converges.
    assert entry2.changed
    assert entry2.reason == "apt update; all packages present"
    assert entry2.commands == (AptUpdateCommand(),)


async def test_apt_packages_pinned_end_to_end_converges():
    """A pinned install records exactly that version, so a repeat run with
    no stateless options is a full no-op."""

    def pin_deploy(host):
        yield op(apt.packages, name="Pin something", packages=("something=1.0",), sudo=True)

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], pin_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert host.apt_packages == {"something": ["1.0"]}

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], pin_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == "all packages present"
    assert entry2.commands == ()


async def test_apt_packages_glob_pin_end_to_end_converges():
    """Issue #41's acceptance, end to end: a wildcard pin on a host already at
    a matching 16.x is a no-op from the first pass, and on a host at another
    line the install lands once and the second run converges -- the role's
    ``nodejs=16.*`` request neither churns nor re-fires its handler."""

    def glob_deploy(host):
        yield op(
            apt.packages,
            name="Install any Node 16.x",
            packages=("nodejs=16.*",),
            sudo=True,
        )

    satisfied = SimulatedHost(name="h", apt_packages={"nodejs": ["16.20.2-1nodesource1"]})
    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        glob_deploy,
        host_factory=lambda entry: satisfied,
    )
    (entry,) = report.log
    assert not entry.changed
    assert entry.reason == "all packages present"
    assert entry.commands == ()

    other = SimulatedHost(name="h", apt_packages={"nodejs": ["18.19.0-1nodesource1"]})

    def factory(entry):
        return other

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], glob_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert entry2.changed
    assert entry2.commands == (AptInstallCommand(packages=("nodejs=16.*",)),)
    log = format_log(report2, show_commands=True)
    assert f"sudo {APT_GET_PREFIX}install 'nodejs=16.*'" in log

    _plans3, report3, _hosts3 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], glob_deploy, host_factory=factory
    )
    (entry3,) = report3.log
    assert not entry3.changed
    assert entry3.reason == "all packages present"
    assert entry3.commands == ()


async def test_apt_packages_default_release_end_to_end_then_noop():
    """Through run(): the elevated install log carries ``-t <release>``; a
    second run sees the package present (the comparison stays name-based) and
    is a no-op."""

    def release_deploy(host):
        yield op(
            apt.packages,
            name="Install nginx from a target release",
            packages=("nginx",),
            default_release="bookworm",
            sudo=True,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's install

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], release_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        AptInstallCommand(packages=("nginx",), default_release="bookworm"),
    )
    log = format_log(report, show_commands=True)
    assert f"sudo {APT_GET_PREFIX}install -t bookworm nginx" in log

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], release_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == "all packages present"
    assert entry2.commands == ()


async def test_apt_packages_upgrade_end_to_end_then_noop():
    """Through run(): the first apply upgrades the simulated state and zeroes
    the ``upgrade`` simulation; a second run is a no-op."""

    def upgrade_deploy(host):
        yield op(apt.packages, name="Upgrade all packages", upgrade=True, sudo=True)

    host = SimulatedHost(
        name="h",
        apt_simulations={"upgrade": DIST_UPGRADE_CHANGES},
        apt_upgradable=[{"name": "vim", "installed": "2:9.1-1", "candidate": "2:9.1-2"}],
    )

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], upgrade_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (AptUpgradeCommand(),)
    assert host.apt_packages == {"vim": ["2:9.1-2"]}
    log = format_log(report, show_commands=True)
    assert f"sudo {APT_GET_PREFIX}upgrade" in log

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], upgrade_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == "upgrade skipped, no changes would be performed"


async def test_apt_packages_dry_run_sends_nothing():
    """dry=True materializes the plan (changed, one install) but mutates no
    simulated state."""

    def packages_deploy(host):
        yield op(apt.packages, name="Install git", packages=("git",), sudo=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        packages_deploy,
        dry=True,
        host_factory=lambda entry: host,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].commands == (AptInstallCommand(packages=("git",)),)
    assert host.apt_packages == {}


async def test_apt_packages_remove_after_install_in_one_deploy():
    """The apply phase's fresh per-step fact cache sees the install, so a
    following present=False removes it -- while the prepare plan (which
    never sends) still shows the removal as a no-op."""

    def packages_deploy(host):
        yield op(apt.packages, name="install", packages=("git",))
        yield op(apt.packages, name="remove", packages=("git",), present=False)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], packages_deploy)
    assert plans["h"][0].changed  # install: absent during prepare
    assert not plans["h"][1].changed  # remove: still absent during prepare
    report = await run_apply(runtimes, plans=plans)
    install, remove = report.log
    assert install.changed
    assert remove.changed
    assert remove.reason == "1 package(s) to remove"
    assert host.apt_packages == {}


# --- apt.update / apt.upgrade operations (baseline parity) ----------------------

async def test_apt_update_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    strips the ``name``/``sudo`` meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.update(ctx, future_flag=True)]
    assert commands == [AptUpdateCommand()]


def test_apt_update_command_shell_and_elevation():
    """The shared descriptor elevates as a whole under sudo/su."""
    assert command_shell(AptUpdateCommand(), sudo=True) == "sudo apt-get update"
    assert command_shell(AptUpdateCommand(), su=True) == (
        f"su -c {shlex.quote('apt-get update')}"
    )


async def test_apt_update_simulated_seam_refreshes_stamp_only():
    """The update arm refreshes ``apt_update_stamp`` (real apt touches the
    stamp on success) but tracks no package-list metadata: no simulation,
    no installed-package state, no upgradable listing is disturbed."""
    host = SimulatedHost(name="h", apt_simulations={"upgrade": SIM_UPGRADE_FACT})
    assert host.apt_update_stamp is None
    await send_command(host, AptUpdateCommand())
    assert host.apt_simulations["upgrade"] == SIM_UPGRADE_FACT
    assert host.apt_packages == {}
    assert host.apt_update_stamp is not None
    assert host.apt_update_stamp.tzinfo is None


# --- AptUpdateStamp fact and cache_valid_time freshness gate -------------------

# The stamp path apt itself writes on a successful ``apt-get update``; the
# fact hardcodes it and the SimulatedHost ``AptUpdateCommand`` arm refreshes
# the matching seam.
STAMP_EPOCH = 1_731_523_200  # 2024-11-13T20:26:40+00:00
STAMP_DATETIME = datetime.fromtimestamp(STAMP_EPOCH, UTC).replace(tzinfo=None)


def test_apt_update_stamp_command_targets_the_standard_path():
    """The command stats apt's own stamp path with ``-c %Y`` (epoch mtime),
    swallowing a missing file's non-zero exit and stderr so an absent stamp
    reads as empty output rather than a CommandError."""
    assert AptUpdateStamp.PATH == "/var/lib/apt/periodic/update-success-stamp"
    assert AptUpdateStamp.COMMAND == (
        "stat -c %Y /var/lib/apt/periodic/update-success-stamp 2>/dev/null || true"
    )


async def test_apt_update_stamp_simulated_seam_reads_the_field():
    """The SimulatedHost seam is a ``datetime | None`` field: absent (None,
    the default) reads as a missing stamp, a seeded datetime is returned
    verbatim."""
    host = SimulatedHost(name="h")
    assert await AptUpdateStamp.process(host) is None
    host.apt_update_stamp = STAMP_DATETIME
    assert await AptUpdateStamp.process(host) == STAMP_DATETIME


async def test_apt_update_stamp_gather_fact_fans_out():
    """``gather_fact`` returns a host-name-keyed mapping of the parsed stamp,
    including the None answer for a host without one."""
    host_a = SimulatedHost(name="a", apt_update_stamp=STAMP_DATETIME)
    host_b = SimulatedHost(name="b")
    results = await gather_fact([host_a, host_b], AptUpdateStamp)
    assert results == {"a": STAMP_DATETIME, "b": None}


async def test_apt_update_cache_valid_time_end_to_end_second_run_skips():
    """Through run(): the first apply refreshes the stamp (real apt touches
    it on success, mirrored by the SimulatedHost ``AptUpdateCommand`` arm);
    a second run within the window sees the fresh stamp and skips."""

    def update_deploy(host):
        yield op(
            apt.update,
            name="Update apt repositories",
            cache_valid_time=3600,
            sudo=True,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], update_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.reason == "apt update"
    assert entry.commands == (AptUpdateCommand(),)
    assert host.apt_update_stamp is not None

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], update_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == "apt update skipped, cache is fresh"
    assert entry2.commands == ()


async def test_apt_packages_cache_valid_time_end_to_end_second_run_skips_update():
    """Through run(): the first apply installs (and refreshes the stamp via
    the yielded update); a second run within the window skips the update
    prefix and reports the packages as present -- the whole request is a
    no-op."""

    def packages_deploy(host):
        yield op(
            apt.packages,
            name="Install git with a fresh-cache gate",
            packages=("git",),
            update=True,
            cache_valid_time=3600,
            sudo=True,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], packages_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        AptUpdateCommand(),
        AptInstallCommand(packages=("git",)),
    )
    assert host.apt_update_stamp is not None
    assert host.apt_packages == {"git": [""]}

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], packages_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    # The stamp is fresh AND git is installed, so nothing yields and the
    # whole entry is a no-op -- exactly the Ansible role's "skip a
    # redundant apt-get update within 24 h" behaviour the issue asked for.
    assert not entry2.changed
    assert entry2.reason == "apt update skipped, cache is fresh; all packages present"
    assert entry2.commands == ()


async def test_apt_update_end_to_end_stays_non_idempotent():
    """Through run(): the elevated update lands in the log, and a second
    run still reports a change -- there is no state to converge on."""

    def update_deploy(host):
        yield op(apt.update, name="Update apt repositories", sudo=True)

    host = SimulatedHost(name="h")

    def factory(entry):
        return host  # reuse ONE host across both runs

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], update_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (AptUpdateCommand(),)
    assert "$ sudo apt-get update" in format_log(report, show_commands=True)

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], update_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert entry2.changed
    assert entry2.reason == "apt update"


async def test_apt_update_dry_run_sends_nothing():
    """dry=True materializes the plan (changed, one command) but sends
    nothing -- report is None."""

    def update_deploy(host):
        yield op(apt.update, name="Update apt repositories", sudo=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        update_deploy,
        dry=True,
        host_factory=lambda entry: host,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].commands == (AptUpdateCommand(),)


async def test_apt_upgrade_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    strips the ``name``/``sudo`` meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h", apt_simulations={"upgrade": SIM_UPGRADE_FACT})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.upgrade(ctx, future_flag=True)]
    assert commands == [AptUpgradeCommand()]


def test_apt_upgrade_command_shell_and_elevation():
    """The shared descriptor renders the baseline's upgrade.json command and
    elevates as a whole under sudo/su."""
    upgrade = AptUpgradeCommand()
    assert upgrade.shell() == f"{APT_GET_PREFIX}upgrade"
    assert command_shell(upgrade, sudo=True) == f"sudo {APT_GET_PREFIX}upgrade"
    assert command_shell(upgrade, su=True) == (
        f"su -c {shlex.quote(f'{APT_GET_PREFIX}upgrade')}"
    )


async def test_apt_upgrade_simulated_seam_mutates_state():
    """``send_command`` applies the pending upgrades into ``apt_packages``,
    clears ``apt_upgradable`` and zeroes the upgrade simulation -- the same
    arm ``apt.packages(upgrade=True)`` uses."""
    host = SimulatedHost(
        name="h",
        apt_simulations={"upgrade": SIM_UPGRADE_FACT},
        apt_packages={"vim": ["2:9.1-1"]},
        apt_upgradable=[{"name": "vim", "installed": "2:9.1-1", "candidate": "2:9.1-2"}],
    )
    await send_command(host, AptUpgradeCommand())
    assert host.apt_packages == {"vim": ["2:9.1-2"]}
    assert host.apt_upgradable == []
    assert host.apt_simulations["upgrade"] == SIM_ZERO_FACT


async def test_apt_upgrade_end_to_end_upgrade_then_noop():
    """Through run(): the first apply upgrades the simulated state; a
    second run sees the zeroed simulation and is a no-op."""

    def upgrade_deploy(host):
        yield op(apt.upgrade, name="Upgrade apt packages", sudo=True)

    host = SimulatedHost(
        name="h",
        apt_simulations={"upgrade": SIM_UPGRADE_FACT},
        apt_upgradable=[{"name": "vim", "installed": "2:9.1-1", "candidate": "2:9.1-2"}],
    )

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's upgrade

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], upgrade_deploy, host_factory=factory
    )
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (AptUpgradeCommand(),)
    assert host.apt_packages == {"vim": ["2:9.1-2"]}
    assert f"$ sudo {APT_GET_PREFIX}upgrade" in format_log(report, show_commands=True)

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], upgrade_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == "upgrade skipped, no changes would be performed"


async def test_apt_update_then_upgrade_in_one_deploy():
    """The classic patch pair composes in lockstep: the update lands first,
    then the upgrade, each elevated as its own request."""

    def patch_deploy(host):
        yield op(apt.update, name="Update apt repositories", sudo=True)
        yield op(apt.upgrade, name="Upgrade apt packages", sudo=True)

    host = SimulatedHost(
        name="h",
        apt_simulations={"upgrade": SIM_UPGRADE_FACT},
        apt_upgradable=[{"name": "vim", "installed": "2:9.1-1", "candidate": "2:9.1-2"}],
    )
    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        patch_deploy,
        host_factory=lambda entry: host,
    )
    update_entry, upgrade_entry = report.log
    assert update_entry.commands == (AptUpdateCommand(),)
    assert upgrade_entry.commands == (AptUpgradeCommand(),)
    assert host.apt_packages == {"vim": ["2:9.1-2"]}
    log = format_log(report, show_commands=True)
    assert log.index("$ sudo apt-get update") < log.index(
        f"$ sudo {APT_GET_PREFIX}upgrade"
    )


async def test_apt_upgrade_dry_run_sends_nothing():
    """dry=True materializes the plan (changed, one command) but mutates no
    simulated state -- the upgrade is only planned, never sent."""

    def upgrade_deploy(host):
        yield op(apt.upgrade, name="Upgrade apt packages", sudo=True)

    host = SimulatedHost(name="h", apt_simulations={"upgrade": SIM_UPGRADE_FACT})
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        upgrade_deploy,
        dry=True,
        host_factory=lambda entry: host,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].commands == (AptUpgradeCommand(),)
    assert host.apt_simulations["upgrade"] == SIM_UPGRADE_FACT


# --- apt.ppa operation (idempotent on AptSources) ------------------------------

# The baseline's apt.ppa/add.json renders ``apt-add-repository -y ppa:some-repo``;
# the deadsnakes PPA is what the example targets (a ``ppa:user/repo`` name whose
# Launchpad archive publishes a Release for every supported Ubuntu codename).
# ``shlex.quote`` leaves the safe ``ppa:deadsnakes/ppa`` token unquoted.
PPA_SRC = "ppa:deadsnakes/ppa"
PPA_URL = "http://ppa.launchpad.net/deadsnakes/ppa/ubuntu"
PPA_ADD_SHELL = "apt-add-repository -y ppa:deadsnakes/ppa"
PPA_REMOVE_SHELL = "apt-add-repository -y --remove ppa:deadsnakes/ppa"
# The AptSource the simulated add appends (codename from the lsb_release seam,
# filename the .list file apt-add-repository would write).
PPA_SOURCE = {
    "type": "deb",
    "url": PPA_URL,
    "distribution": "noble",
    "components": ["main"],
    "options": {},
    "filename": "/etc/apt/sources.list.d/deadsnakes-ubuntu-ppa-noble.list",
}


def test_apt_ppa_command_shell_matches_baseline():
    """The descriptor renders the baseline's add/remove commands and shell-quotes the
    src (the baseline's add_quotes_injection.json), elevating as a whole."""
    assert AptPpaCommand(src=PPA_SRC).shell() == PPA_ADD_SHELL
    assert AptPpaCommand(src=PPA_SRC, present=False).shell() == PPA_REMOVE_SHELL
    # The baseline's add_quotes_injection.json: 'x"; reboot #' stays one quoted token.
    assert AptPpaCommand(src='x"; reboot #').shell() == (
        "apt-add-repository -y 'x\"; reboot #'"
    )
    assert command_shell(AptPpaCommand(src=PPA_SRC), sudo=True) == (
        f"sudo {PPA_ADD_SHELL}"
    )
    assert command_shell(AptPpaCommand(src=PPA_SRC), su=True) == (
        f"su -c '{PPA_ADD_SHELL}'"
    )


async def test_apt_ppa_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already strips
    the ``name``/``sudo`` meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.ppa(ctx, src=PPA_SRC, future_flag=True)]
    assert commands == [AptPpaCommand(src=PPA_SRC)]


async def test_apt_ppa_simulated_seam_add_and_remove():
    """``send_command`` appends the PPA's Launchpad source to ``apt_sources``
    (codename from lsb_release), a repeat add is a no-op, and the removal drops
    it -- tolerating an absent PPA."""
    host = SimulatedHost(name="h", lsb_release={"Codename": "noble"})
    await send_command(host, AptPpaCommand(src=PPA_SRC))
    assert host.apt_sources == [PPA_SOURCE]
    # A repeat add of the same URL adds nothing.
    await send_command(host, AptPpaCommand(src=PPA_SRC))
    assert host.apt_sources == [PPA_SOURCE]
    await send_command(host, AptPpaCommand(src=PPA_SRC, present=False))
    assert host.apt_sources == []
    # Removing an absent PPA is tolerated (the real command would exit non-zero).
    await send_command(host, AptPpaCommand(src=PPA_SRC, present=False))
    assert host.apt_sources == []


async def test_apt_ppa_seam_default_codename():
    """With no lsb_release codename seeded, the simulated source's distribution
    is the empty string (the simulation models no release detection)."""
    host = SimulatedHost(name="h")
    await send_command(host, AptPpaCommand(src=PPA_SRC))
    assert host.apt_sources == [
        {
            **PPA_SOURCE,
            "distribution": "",
            "filename": "/etc/apt/sources.list.d/deadsnakes-ubuntu-ppa-.list",
        }
    ]


async def test_apt_ppa_end_to_end_over_run():
    """Through run(): the add elevates under sudo in the log and mutates the
    simulated sources; being idempotent, a second run reports no change."""

    def ppa_deploy(host):
        yield op(apt.ppa, name="Add the deadsnakes ppa", src=PPA_SRC, sudo=True)

    host = SimulatedHost(name="h", lsb_release={"Codename": "noble"})

    def factory(entry):
        return host

    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], ppa_deploy, host_factory=factory
    )
    assert plans["h"][0].changed
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (AptPpaCommand(src=PPA_SRC),)
    assert host.apt_sources == [PPA_SOURCE]
    log = format_log(report, show_commands=True)
    assert f"$ sudo {PPA_ADD_SHELL}" in log

    # Idempotent: a second run reads the now-configured source and is a no-op.
    plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], ppa_deploy, host_factory=factory
    )
    assert not plans2["h"][0].changed
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == f"ppa {PPA_SRC} exists"
    assert entry2.commands == ()
    assert host.apt_sources == [PPA_SOURCE]


async def test_apt_ppa_dry_run_sends_nothing():
    """dry=True materializes the plan (changed, one command) but mutates no
    simulated state."""

    def ppa_deploy(host):
        yield op(apt.ppa, name="Add the deadsnakes ppa", src=PPA_SRC, sudo=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        ppa_deploy,
        dry=True,
        host_factory=lambda entry: host,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].commands == (AptPpaCommand(src=PPA_SRC),)
    assert host.apt_sources == []


async def test_apt_ppa_add_then_remove_in_one_deploy():
    """The prepare phase never mutates, so it plans the add (PPA absent) as a
    change and the remove (still absent in prepare) as a no-op. The apply
    phase recreates the fact cache per step, so the remove sees the source the
    add just wrote and reports a change -- the plan/apply divergence a
    fact-reading operation depending on a prior op in the same deploy shows.
    Either way the apply leaves the simulated sources empty."""

    def ppa_deploy(host):
        yield op(apt.ppa, name="add", src=PPA_SRC, sudo=True)
        yield op(apt.ppa, name="remove", src=PPA_SRC, present=False, sudo=True)

    host = SimulatedHost(name="h", lsb_release={"Codename": "noble"})
    runtimes, plans = await run_prepare([host], ppa_deploy)
    assert plans["h"][0].changed
    assert not plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    add, remove = report.log
    assert add.changed
    assert remove.changed
    assert remove.reason == f"ppa {PPA_SRC} will be removed"
    assert host.apt_sources == []


# --- apt.repo operation (baseline parity, spool-and-install write) --------------

# The baseline's apt.repo fixtures all use the Canonical partner repo line; the
# AptSource below is their ``apt.AptSources`` fact entry in reemote's shape
# (options always list-valued -- here empty).
REPO_SRC = "deb http://archive.canonical.com/ubuntu hardy partner"
REPO_SOURCE = {
    "type": "deb",
    "url": "http://archive.canonical.com/ubuntu",
    "distribution": "hardy",
    "components": ["partner"],
    "options": {},
    "filename": "/etc/apt/sources.list",
}
# A second repository, so the transforms' keep-the-other-lines semantics and
# the content refresh of the ``apt_sources`` seam stay visible.
OTHER_SRC = "deb http://archive.ubuntu.com/ubuntu noble main"
OTHER_SOURCE = {
    "type": "deb",
    "url": "http://archive.ubuntu.com/ubuntu",
    "distribution": "noble",
    "components": ["main"],
    "options": {},
    "filename": "/etc/apt/sources.list",
}
SOURCES_LIST = "/etc/apt/sources.list"
LISTS_PATH = "/etc/apt/sources.list.d/somefile.list"
# The spool path apt.repo uploads to, derived from the managed file -- the
# tests spell the same call the operation makes. The spool file now lives
# inside a sha1-derived /tmp directory; the install rm -rf's the directory.
REPO_SPOOL = _repo_spool_path(SOURCES_LIST)
REPO_SPOOL_DIR = REPO_SPOOL.rsplit("/", 1)[0]
LISTS_SPOOL = _repo_spool_path(LISTS_PATH)
# The install's inner script: create the parent directory, overlay the
# protected file with the spooled text, reset apt's mode, drop the spool dir.
REPO_INSTALL_INNER = (
    f"mkdir -p /etc/apt && cp {REPO_SPOOL} {SOURCES_LIST} && "
    f"chmod 0644 {SOURCES_LIST} && rm -rf {REPO_SPOOL_DIR}"
)


def test_apt_repo_descriptors_render_the_spool_and_install_pair():
    """The write is the family ``apt.key`` shows: an unprivileged scp of the
    transformed text to the ``/tmp`` spool, then the elevated ``sh -c``
    install overlaying the protected file. The baseline's ``echo >>``/``sed -i``
    in-place mutation is gone with the ``files.line`` delegation."""
    upload = AptRepoUploadCommand(content=f"{REPO_SRC}\n", dest=REPO_SPOOL)
    assert str(upload) == f"scp <apt sources> -> {REPO_SPOOL}"
    # Transfers never elevate, so sudo leaves the scp line alone.
    assert command_shell(upload) == f"scp <apt sources> -> {REPO_SPOOL}"
    assert command_shell(upload, sudo=True) == f"scp <apt sources> -> {REPO_SPOOL}"
    install = AptRepoInstallCommand(spool=REPO_SPOOL, dest=SOURCES_LIST)
    # The outer shlex quoting escapes the inner script, so assert on the
    # recovered script, never a raw substring.
    assert install.shell() == f"sh -c {shlex.quote(REPO_INSTALL_INNER)}"
    assert shlex.split(install.shell())[2] == REPO_INSTALL_INNER
    # Elevation covers the whole wrapper, and so every step of the ``&&``
    # chain inside it (a bare ``sudo`` prefix would root only the first).
    assert command_shell(install, sudo=True) == f"sudo {install.shell()}"
    assert command_shell(install, su=True) == f"su -c {shlex.quote(install.shell())}"


def test_apt_repo_spool_path_is_deterministic_per_dest():
    """The spool name is derived from the managed file's sha1: the same dest
    always maps to the same name (both deploy phases agree), two files never
    share one spool, and every path the install touches is quoted."""
    path = "/etc/apt/sources list.d/we ird.list"
    spool = _repo_spool_path(path)
    assert spool == _repo_spool_path(path)
    assert spool.startswith("/tmp/reemote-apt-repo-")
    assert spool != REPO_SPOOL
    spool_dir = spool.rsplit("/", 1)[0]
    inner = shlex.split(AptRepoInstallCommand(spool=spool, dest=path).shell())[2]
    assert inner.startswith("mkdir -p '/etc/apt/sources list.d' && ")
    assert f"cp {shlex.quote(spool)} {shlex.quote(path)} && " in inner
    assert f"chmod 0644 {shlex.quote(path)} && rm -rf {shlex.quote(spool_dir)}" in inner


def test_apt_repo_add_transform_is_pure_and_idempotent():
    """``_add_repo_line`` appends exactly once: an absent file becomes the
    single line, a file already carrying the line (surrounding text included,
    the baseline's contains match) comes back verbatim, and re-applying the
    transform to its own result changes nothing."""
    assert _add_repo_line(None, REPO_SRC) == f"{REPO_SRC}\n"
    assert _add_repo_line("", REPO_SRC) == f"{REPO_SRC}\n"
    new = _add_repo_line(f"{OTHER_SRC}\n", REPO_SRC)
    assert new == f"{OTHER_SRC}\n{REPO_SRC}\n"
    assert _add_repo_line(new, REPO_SRC) == new
    assert _add_repo_line(f"{OTHER_SRC}\n{REPO_SRC} # partner\n", REPO_SRC) == (
        f"{OTHER_SRC}\n{REPO_SRC} # partner\n"
    )
    # Content with no trailing newline gains its separator before the line.
    assert _add_repo_line("# note", REPO_SRC) == f"# note\n{REPO_SRC}\n"


def test_apt_repo_remove_transform_keeps_other_lines():
    """``_remove_repo_line`` deletes exactly the lines the append would have
    skipped (the same anchored, escaped pattern), keeps the rest of the file
    and its newline style, and is a fixpoint on an absent or unmatched file."""
    assert _remove_repo_line(
        f"{OTHER_SRC}\n{REPO_SRC} # partner\n", REPO_SRC
    ) == f"{OTHER_SRC}\n"
    # Deleting the only line leaves an empty file, not a lone newline.
    assert _remove_repo_line(f"{REPO_SRC}\n", REPO_SRC) == ""
    assert _remove_repo_line(None, REPO_SRC) == ""
    assert _remove_repo_line(f"{OTHER_SRC}\n", REPO_SRC) == f"{OTHER_SRC}\n"
    # A file with no trailing newline stays without one.
    assert _remove_repo_line(f"{OTHER_SRC}\n{REPO_SRC}", REPO_SRC) == OTHER_SRC


# --- apt.repo emptied-file unlinking (issue #120) -------------------------------


async def test_apt_repo_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    strips the ``name``/``sudo`` meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.repo(ctx, src=REPO_SRC, future_flag=True)]
    assert commands == [
        AptRepoUploadCommand(content=f"{REPO_SRC}\n", dest=REPO_SPOOL),
        AptRepoInstallCommand(spool=REPO_SPOOL, dest=SOURCES_LIST),
    ]


async def test_apt_repo_simulated_seam_spool_then_install():
    """``send_command`` writes the spool bytes with the transfer (nothing at
    the managed path yet, no sources entry), then the install moves them
    onto the file, drops the spool and refreshes existence, stats and the
    parsed ``apt_sources`` seam."""
    host = SimulatedHost(name="h")
    await send_command(
        host, AptRepoUploadCommand(content=f"{REPO_SRC}\n", dest=REPO_SPOOL)
    )
    assert host.remote_files[REPO_SPOOL] == f"{REPO_SRC}\n".encode()
    assert SOURCES_LIST not in host.remote_files
    assert host.apt_sources == []
    await send_command(
        host, AptRepoInstallCommand(spool=REPO_SPOOL, dest=SOURCES_LIST)
    )
    assert REPO_SPOOL not in host.remote_files
    assert host.remote_files[SOURCES_LIST] == f"{REPO_SRC}\n".encode()
    assert SOURCES_LIST in host.existing_files
    assert host.file_stats[SOURCES_LIST] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(f"{REPO_SRC}\n"),
    }
    assert host.apt_sources == [REPO_SOURCE]


async def test_apt_repo_simulated_seam_install_replaces_previous_entries():
    """The seam refresh is provenance-based, not append-only: every entry
    whose filename is the installed file goes, the new text's entries are
    kept once, so a repeat install never duplicates a sources entry."""
    host = SimulatedHost(
        name="h",
        apt_sources=[dict(REPO_SOURCE)],
        remote_files={SOURCES_LIST: f"{OTHER_SRC}\n{REPO_SRC}\n".encode()},
    )
    for _ in range(2):
        await send_command(
            host, AptRepoUploadCommand(content=f"{OTHER_SRC}\n", dest=REPO_SPOOL)
        )
        await send_command(
            host, AptRepoInstallCommand(spool=REPO_SPOOL, dest=SOURCES_LIST)
        )
        assert host.remote_files[SOURCES_LIST] == f"{OTHER_SRC}\n".encode()
        assert host.apt_sources == [OTHER_SOURCE]


async def test_apt_repo_simulated_seam_install_without_its_spool():
    """The install of an absent spool (a skipped or failed transfer) leaves
    every seam as it was -- the paired ``apt.key``/``apt.sources_file``
    mutators' tolerance."""
    host = SimulatedHost(name="h")
    await send_command(
        host, AptRepoInstallCommand(spool=REPO_SPOOL, dest=SOURCES_LIST)
    )
    assert SOURCES_LIST not in host.remote_files
    assert SOURCES_LIST not in host.existing_files
    assert host.apt_sources == []


async def test_apt_repo_end_to_end_add_then_noop():
    """Through run(): the apply spools the new text by scp and installs it
    under sudo; a second run reads the fresh sources back as configured."""

    def repo_deploy(host):
        yield op(apt.repo, name="Add the partner repo", src=REPO_SRC, sudo=True)

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], repo_deploy, host_factory=factory
    )
    assert plans["h"][0].changed
    (entry,) = report.log
    assert entry.changed
    upload = AptRepoUploadCommand(content=f"{REPO_SRC}\n", dest=REPO_SPOOL)
    install = AptRepoInstallCommand(spool=REPO_SPOOL, dest=SOURCES_LIST)
    assert entry.commands == (upload, install)
    assert host.remote_files[SOURCES_LIST] == f"{REPO_SRC}\n".encode()
    assert host.apt_sources == [REPO_SOURCE]
    log = format_log(report, show_commands=True)
    # The transfer rides unprivileged scp; only the install elevates.
    assert f"    $ scp <apt sources> -> {REPO_SPOOL}" in log
    assert f"    $ sudo {install.shell()}" in log

    # Idempotent: the fresh fact read sees the installed entry -> no change.
    plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], repo_deploy, host_factory=factory
    )
    assert not plans2["h"][0].changed
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == f'apt repo "{REPO_SRC}" exists'


async def test_apt_repo_end_to_end_filename_then_remove():
    """A filename-scoped add installs the .list file (its own spool, cleaned
    up); a later present=False run unlinks the emptied file (issue #120) and
    drops the sources entry."""

    def add_deploy(host):
        yield op(apt.repo, name="add", src=REPO_SRC, filename="somefile", sudo=True)

    def remove_deploy(host):
        yield op(
            apt.repo,
            name="remove",
            src=REPO_SRC,
            filename="somefile",
            present=False,
            sudo=True,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    _plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], add_deploy, host_factory=factory
    )
    assert report.log[0].changed
    assert host.remote_files[LISTS_PATH] == f"{REPO_SRC}\n".encode()
    assert LISTS_SPOOL not in host.remote_files

    _plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], remove_deploy, host_factory=factory
    )
    (entry2,) = report2.log
    assert entry2.changed
    # Deleting the only line empties the managed .list, so the file itself
    # goes (issue #120) -- one elevated ``rm -f``, no spool pair, no stub.
    assert entry2.commands == (AptSourcesFileRemoveCommand(path=LISTS_PATH),)
    (remove,) = entry2.commands
    assert f"$ sudo {remove.shell()}" in format_log(report2, show_commands=True)
    assert LISTS_PATH not in host.remote_files
    assert LISTS_PATH not in host.existing_files
    assert host.apt_sources == []

    # Converged: the unlinked file leaves no provenance, so a repeat removal
    # reads the repository as absent and plans nothing.
    _plans3, report3, _hosts3 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], remove_deploy, host_factory=factory
    )
    (entry3,) = report3.log
    assert not entry3.changed
    assert entry3.reason == f'apt repo "{REPO_SRC}" does not exist'


async def test_apt_repo_dry_run_sends_nothing():
    """dry=True materializes the plan (changed, the spool/install pair) but
    mutates no simulated state -- no spool and no sources file."""

    def repo_deploy(host):
        yield op(apt.repo, name="Add the partner repo", src=REPO_SRC, sudo=True)

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        repo_deploy,
        dry=True,
        host_factory=lambda entry: host,
    )
    assert report is None
    assert plans["h"][0].changed
    assert plans["h"][0].commands == (
        AptRepoUploadCommand(content=f"{REPO_SRC}\n", dest=REPO_SPOOL),
        AptRepoInstallCommand(spool=REPO_SPOOL, dest=SOURCES_LIST),
    )
    assert host.apt_sources == []
    assert host.remote_files == {}


async def test_apt_repo_repeat_add_in_one_deploy_apply_noop():
    """Two identical adds: the prepare plan shows both changed (its fact
    cache persists), but the apply log shows the second as a no-op -- the
    per-step fresh cache sees the file the first pair installed."""

    def repo_deploy(host):
        yield op(apt.repo, name="add once", src=REPO_SRC, sudo=True)
        yield op(apt.repo, name="add twice", src=REPO_SRC, sudo=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], repo_deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == f'apt repo "{REPO_SRC}" exists'
    # Only the first pair ran, so the file holds exactly one line.
    assert host.remote_files[SOURCES_LIST] == f"{REPO_SRC}\n".encode()
    assert host.apt_sources == [REPO_SOURCE]


async def test_apt_repo_add_then_remove_in_one_deploy():
    """Add then remove in one deploy: the apply's fresh facts see the
    appended entry, so the removal fires and leaves the file empty."""

    def repo_deploy(host):
        yield op(apt.repo, name="add", src=REPO_SRC, sudo=True)
        yield op(apt.repo, name="remove", src=REPO_SRC, present=False, sudo=True)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], repo_deploy)
    assert plans["h"][0].changed
    # Prepare never sends, so the removal sees the pre-deploy absence.
    assert not plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    add, remove = report.log
    assert add.changed
    assert remove.changed
    assert remove.reason == f'apt repo "{REPO_SRC}" present, will be removed from {SOURCES_LIST}'
    assert host.remote_files[SOURCES_LIST] == b""
    assert host.apt_sources == []


# --- apt.repo global removal (issue #15: filename=None consults provenance) ----


async def test_apt_repo_global_removal_second_pass_is_a_noop():
    """issue #15 acceptance: after the removal installs the edited file the
    provenance entry is gone, so a second present=False pass reads the
    repository as absent and no-ops."""
    whatever = "/etc/apt/sources.list.d/whatever.list"
    host = SimulatedHost(
        name="h",
        apt_sources=[{**REPO_SOURCE, "filename": whatever}],
        remote_files={whatever: f"{REPO_SRC}\n".encode()},
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.repo(ctx, src=REPO_SRC, present=False)]
    assert ctx.changed
    # The file held only this line, so issue #120 unlinks it outright.
    assert commands == [AptSourcesFileRemoveCommand(path=whatever)]
    for command in commands:
        await send_command(host, command)
    assert whatever not in host.remote_files
    assert whatever not in host.existing_files
    assert host.apt_sources == []
    ctx2 = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands2 = [c async for c in apt.repo(ctx2, src=REPO_SRC, present=False)]
    assert not ctx2.changed
    assert ctx2.reason == f'apt repo "{REPO_SRC}" does not exist'
    assert commands2 == []


# --- apt.sources_file operation (baseline parity) -------------------------------

# The baseline's create.json kwargs: the Docker deb822 repository from its docstring
# example. The content below is the fixture's upload payload verbatim and the
# source entry its apt.AptSources fact holds in reemote's list-valued shape.
DOCKER_KWARGS = {
    "filename": "docker",
    "types": ["deb"],
    "uris": ["https://download.docker.com/linux/debian"],
    "suites": ["bookworm"],
    "components": ["stable"],
    "architectures": ["amd64"],
    "signed_by": "/etc/apt/keyrings/docker.gpg",
}
DOCKER_DEST = "/etc/apt/sources.list.d/docker.sources"
DOCKER_CONTENT = (
    "Types: deb\n"
    "URIs: https://download.docker.com/linux/debian\n"
    "Suites: bookworm\n"
    "Components: stable\n"
    "Architectures: amd64\n"
    "Signed-By: /etc/apt/keyrings/docker.gpg\n"
)
DOCKER_SOURCE = {
    "type": "deb",
    "url": "https://download.docker.com/linux/debian",
    "distribution": "bookworm",
    "components": ["stable"],
    "options": {"arch": ["amd64"], "signed-by": ["/etc/apt/keyrings/docker.gpg"]},
    "filename": DOCKER_DEST,
}
# The spool now lives inside a sha1-derived /tmp directory keyed on the dest;
# the install rm -rf's the whole directory rather than the bare file.
SOURCES_SPOOL = _sources_spool_path(DOCKER_DEST)
SOURCES_SPOOL_DIR = SOURCES_SPOOL.rsplit("/", 1)[0]


# --- AptSourcesFile fact (the DnfRepoFile pattern in this namespace) -----------


async def test_apt_sources_file_fact_reads_the_simulated_seam():
    """A SimulatedHost stores sources-file content in ``remote_files``; the
    fact decodes it back, and an absent path reads as None."""
    host = SimulatedHost(
        name="h", remote_files={DOCKER_DEST: DOCKER_CONTENT.encode()}
    )
    assert await AptSourcesFile.process(host, DOCKER_DEST) == DOCKER_CONTENT
    assert await AptSourcesFile.process(host, "/etc/apt/sources.list.d/absent.sources") is None


def test_apt_sources_file_fact_command_guards_on_existence():
    """The real-transport command cats the file only behind a ``test -e``
    guard and leads with the marker, so absence is distinguishable from
    empty (``DnfRepoFile.command``'s form)."""
    command = AptSourcesFile.command(DOCKER_DEST)
    assert command.startswith(f"test -e {DOCKER_DEST}")
    assert AptSourcesFile.MARKER in command
    assert f"cat -- {DOCKER_DEST}" in command


# --- apt.sources_file operation cases -----------------------------------------


async def test_apt_sources_file_absorbs_unknown_kwargs():
    """``**kwargs`` mirrors the baseline's global-arguments slot; op() already
    strips the ``name``/``sudo`` meta-parameters, the rest is ignored."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.sources_file(ctx, **DOCKER_KWARGS, future_flag=True)]
    assert commands == [
        AptSourcesFileUploadCommand(content=DOCKER_CONTENT, dest=SOURCES_SPOOL),
        AptSourcesFileInstallCommand(spool=SOURCES_SPOOL, dest=DOCKER_DEST),
    ]


def test_apt_sources_file_upload_command_renders_as_an_unprivileged_scp():
    """The spool transfer has no shell(); it renders via __str__ and -- being
    a TransferCommand -- is never elevated, even though the request is
    sudo=True for the install half."""
    cmd = AptSourcesFileUploadCommand(content=DOCKER_CONTENT, dest=SOURCES_SPOOL)
    assert not hasattr(cmd, "shell")
    assert str(cmd) == f"scp <deb822 sources> -> {SOURCES_SPOOL}"
    assert command_shell(cmd) == f"scp <deb822 sources> -> {SOURCES_SPOOL}"
    assert command_shell(cmd, sudo=True) == f"scp <deb822 sources> -> {SOURCES_SPOOL}"


def test_apt_sources_file_install_command_shell_and_elevation():
    """The install wraps mkdir, cp, chmod 0644 (the baseline's fixed mode) and the
    spool cleanup in one sh -c so every step runs under the elevated shell.
    The paths are safe tokens, so shlex.quote leaves them unquoted."""
    cmd = AptSourcesFileInstallCommand(spool=SOURCES_SPOOL, dest=DOCKER_DEST)
    shell = cmd.shell()
    assert shell.startswith("sh -c ")
    inner = shlex.split(shell)[2]
    assert inner == (
        "mkdir -p /etc/apt/sources.list.d && "
        f"cp {SOURCES_SPOOL} {DOCKER_DEST} && "
        f"chmod 0644 {DOCKER_DEST} && rm -rf {SOURCES_SPOOL_DIR}"
    )
    assert command_shell(cmd, sudo=True) == f"sudo {shell}"
    assert command_shell(cmd, su=True) == f"su -c {shlex.quote(shell)}"


def test_apt_sources_file_install_command_quotes_unsafe_paths():
    """A dest carrying shell metacharacters is quoted everywhere it appears:
    the cp destination, the chmod operand and the mkdir parent."""
    dest = "/etc/apt/sources.list.d/my repo;rm.sources"
    cmd = AptSourcesFileInstallCommand(spool=SOURCES_SPOOL, dest=dest)
    inner = shlex.split(cmd.shell())[2]
    quoted = shlex.quote(dest)
    assert f"cp {SOURCES_SPOOL} {quoted}" in inner
    assert f"chmod 0644 {quoted}" in inner
    assert "mkdir -p /etc/apt/sources.list.d" in inner


def test_apt_sources_file_remove_command_shell_matches_baseline():
    """The baseline's remove.json command verbatim (the path is a safe token),
    elevated as a whole; an unsafe filename is shell-quoted."""
    cmd = AptSourcesFileRemoveCommand(path=DOCKER_DEST)
    assert cmd.shell() == f"rm -f {DOCKER_DEST}"
    assert command_shell(cmd, sudo=True) == f"sudo rm -f {DOCKER_DEST}"
    unsafe = AptSourcesFileRemoveCommand(path="/etc/apt/sources.list.d/my repo.sources")
    assert unsafe.shell() == f"rm -f {shlex.quote('/etc/apt/sources.list.d/my repo.sources')}"


# The same repository with tuple containers -- what a deploy passes, since
# OperationRequest prefers immutable kwargs (lists remain accepted by the
# operation itself, as the baseline's fixtures use them).
DOCKER_DEPLOY_KWARGS = {
    "filename": "docker",
    "types": ("deb",),
    "uris": ("https://download.docker.com/linux/debian",),
    "suites": ("bookworm",),
    "components": ("stable",),
    "architectures": ("amd64",),
    "signed_by": "/etc/apt/keyrings/docker.gpg",
}


async def test_apt_sources_file_simulated_seam_spools_then_installs():
    """send_command maps the transfer onto remote_files (via put_file) and the
    install onto the sources path while clearing the spool file. The file also
    lands in existing_files and file_stats (root, mode 644), and its parsed
    entry lands in apt_sources so the AptSources fact sees it."""
    host = SimulatedHost(name="h")
    await send_command(
        host, AptSourcesFileUploadCommand(content=DOCKER_CONTENT, dest=SOURCES_SPOOL)
    )
    assert host.remote_files[SOURCES_SPOOL] == DOCKER_CONTENT.encode()
    await send_command(
        host, AptSourcesFileInstallCommand(spool=SOURCES_SPOOL, dest=DOCKER_DEST)
    )
    assert host.remote_files[DOCKER_DEST] == DOCKER_CONTENT.encode()
    assert SOURCES_SPOOL not in host.remote_files
    assert DOCKER_DEST in host.existing_files
    assert host.file_stats[DOCKER_DEST] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(DOCKER_CONTENT.encode()),
    }
    assert host.apt_sources == [DOCKER_SOURCE]


async def test_apt_sources_file_simulated_seam_rewrite_replaces_entries():
    """A rewrite drops the entries the previous content parsed into and adds
    the new ones, so apt_sources never accumulates stale repositories."""
    host = SimulatedHost(name="h")
    await send_command(
        host, AptSourcesFileUploadCommand(content=DOCKER_CONTENT, dest=SOURCES_SPOOL)
    )
    await send_command(
        host, AptSourcesFileInstallCommand(spool=SOURCES_SPOOL, dest=DOCKER_DEST)
    )
    updated = DOCKER_CONTENT.replace("bookworm", "bookworm-updates")
    await send_command(
        host, AptSourcesFileUploadCommand(content=updated, dest=SOURCES_SPOOL)
    )
    await send_command(
        host, AptSourcesFileInstallCommand(spool=SOURCES_SPOOL, dest=DOCKER_DEST)
    )
    assert host.remote_files[DOCKER_DEST] == updated.encode()
    assert host.apt_sources == [{**DOCKER_SOURCE, "distribution": "bookworm-updates"}]


async def test_apt_sources_file_simulated_seam_remove():
    """The removal drops the content, existence marker, stats row and parsed
    entries together, and tolerates an absent path (rm -f exits 0)."""
    host = SimulatedHost(name="h")
    await send_command(
        host, AptSourcesFileUploadCommand(content=DOCKER_CONTENT, dest=SOURCES_SPOOL)
    )
    await send_command(
        host, AptSourcesFileInstallCommand(spool=SOURCES_SPOOL, dest=DOCKER_DEST)
    )
    await send_command(host, AptSourcesFileRemoveCommand(path=DOCKER_DEST))
    assert DOCKER_DEST not in host.remote_files
    assert DOCKER_DEST not in host.existing_files
    assert DOCKER_DEST not in host.file_stats
    assert host.apt_sources == []
    # A second removal of the now-absent file is tolerated.
    await send_command(host, AptSourcesFileRemoveCommand(path=DOCKER_DEST))
    assert host.apt_sources == []


async def test_apt_sources_file_end_to_end_write_then_noop():
    """Through run(): the apply phase spools the content by scp then installs
    it elevated; the log shows the transfer unprivileged and only the install
    with sudo. A second run is a no-op with the baseline's noop_description."""

    def sources_deploy(host):
        yield op(
            apt.sources_file,
            name="Add Docker apt repository (deb822)",
            sudo=True,
            **DOCKER_DEPLOY_KWARGS,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], sources_deploy, host_factory=factory
    )
    assert plans["h"][0].changed
    assert "[changed: " in format_plan(plans)
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        AptSourcesFileUploadCommand(content=DOCKER_CONTENT, dest=SOURCES_SPOOL),
        AptSourcesFileInstallCommand(spool=SOURCES_SPOOL, dest=DOCKER_DEST),
    )
    assert host.remote_files[DOCKER_DEST] == DOCKER_CONTENT.encode()
    assert SOURCES_SPOOL not in host.remote_files
    assert host.apt_sources == [DOCKER_SOURCE]
    log = format_log(report, show_commands=True)
    assert f"    $ scp <deb822 sources> -> {SOURCES_SPOOL}" in log
    assert "    $ sudo sh -c " in log

    # Idempotent: the fresh fact read sees the installed entries -> no change.
    plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], sources_deploy, host_factory=factory
    )
    assert not plans2["h"][0].changed
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == f'apt sources file "{DOCKER_DEST}" is already configured'


async def test_apt_sources_file_end_to_end_update_replaces():
    """A second run with a changed suite rewrites the file and the sources
    seam holds only the new repository -- the outdated entry is gone."""

    def deploy_for(suite):
        def sources_deploy(host):
            yield op(
                apt.sources_file,
                name="Add Docker apt repository (deb822)",
                sudo=True,
                **{**DOCKER_DEPLOY_KWARGS, "suites": (suite,)},
            )

        return sources_deploy

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    _plans, _report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], deploy_for("bookworm"), host_factory=factory
    )
    plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        deploy_for("bookworm-updates"),
        host_factory=factory,
    )
    assert plans2["h"][0].changed
    (entry2,) = report2.log
    assert entry2.changed
    assert host.apt_sources == [{**DOCKER_SOURCE, "distribution": "bookworm-updates"}]
    assert b"Suites: bookworm-updates\n" in host.remote_files[DOCKER_DEST]


async def test_apt_sources_file_dry_run_sends_nothing():
    """dry=True materializes the plan (changed, two commands) but mutates no
    simulated state -- no spool file, no sources file, no entries."""

    def sources_deploy(host):
        yield op(
            apt.sources_file,
            name="Add Docker apt repository (deb822)",
            sudo=True,
            **DOCKER_DEPLOY_KWARGS,
        )

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        sources_deploy,
        dry=True,
        host_factory=lambda entry: host,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert len(planned.commands) == 2
    assert host.remote_files == {}
    assert host.apt_sources == []


async def test_apt_sources_file_repeat_write_in_one_deploy_apply_noop():
    """Two identical writes: the prepare plan shows both changed (its fact
    cache persists), but the apply log shows the second as a no-op -- the
    per-step fresh cache sees the installed entries."""

    def sources_deploy(host):
        yield op(apt.sources_file, name="write once", sudo=True, **DOCKER_DEPLOY_KWARGS)
        yield op(apt.sources_file, name="write twice", sudo=True, **DOCKER_DEPLOY_KWARGS)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], sources_deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == f'apt sources file "{DOCKER_DEST}" is already configured'
    assert host.apt_sources == [DOCKER_SOURCE]
    assert SOURCES_SPOOL not in host.remote_files


async def test_apt_sources_file_write_then_remove_in_one_deploy():
    """Write then remove in one deploy: the removal is fact-gated, so the
    prepare plan (which never sends) shows it as a no-op while the apply
    phase's fresh per-step fact cache sees the write and removes the file,
    leaving every store empty -- apt.repo/dnf.repo's remove-after-write
    semantics."""

    def sources_deploy(host):
        yield op(apt.sources_file, name="write", sudo=True, **DOCKER_DEPLOY_KWARGS)
        yield op(
            apt.sources_file, name="remove", filename="docker", present=False, sudo=True
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], sources_deploy)
    assert plans["h"][0].changed
    assert not plans["h"][1].changed  # still absent during prepare
    report = await run_apply(runtimes, plans=plans)
    write, remove = report.log
    assert write.changed
    assert remove.changed
    assert remove.commands == (AptSourcesFileRemoveCommand(path=DOCKER_DEST),)
    assert f"$ sudo rm -f {DOCKER_DEST}" in format_log(report, show_commands=True)
    assert host.remote_files == {}
    assert host.existing_files == set()
    assert host.apt_sources == []


async def test_apt_sources_file_fresh_containers_per_phase_stay_deterministic():
    """Unlike apt.key's identity-compared stream, the content is generated
    inside the operation from value-compared kwargs, so a deploy building
    fresh -- but hashable -- tuples on every invocation still passes the
    determinism guard."""

    def sources_deploy(host):
        yield op(
            apt.sources_file,
            name="Add Docker apt repository (deb822)",
            filename="docker",
            types=("deb",),
            uris=("https://download.docker.com/linux/debian",),
            suites=("bookworm",),
            components=("stable",),
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], sources_deploy)
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert DOCKER_DEST in host.remote_files


# --- update_cache on the repository operations (issue #14) ---------------------

# Ansible's ``apt_repository`` ``update_cache: true`` spelling, added to
# ``apt.repo``, ``apt.ppa``, ``apt.key`` and ``apt.sources_file``. The refresh
# (one ``AptUpdateCommand``) is appended *after* the write, and only on a real
# change; ``cache_valid_time`` is accepted for parity but inert, because a
# sources change always forces the refresh (a fresh ``AptUpdateStamp`` predates
# the change, so gating on it would skip the refresh exactly when needed).


def test_repository_operations_expose_update_cache_as_named_parameters():
    """issue #14: ``update_cache`` and ``cache_valid_time`` are first-class
    named parameters on all four repository operations, no longer swallowed by
    ``**kwargs`` -- so the Ansible spelling has an effect instead of being
    silently absorbed."""
    for operation in (apt.repo, apt.ppa, apt.key, apt.sources_file):
        params = inspect.signature(operation).parameters
        assert "update_cache" in params, operation.__name__
        assert params["update_cache"].default is False, operation.__name__
        assert "cache_valid_time" in params, operation.__name__
        assert params["cache_valid_time"].default == 0, operation.__name__


async def test_apt_repo_update_cache_end_to_end_then_noop():
    """Through run(): the apply spools, installs and refreshes (``sudo apt-get
    update`` last), the stamp is touched; a second run is a converged no-op
    that queues no refresh -- the change contract handler notification relies
    on."""

    def repo_deploy(host):
        yield op(
            apt.repo,
            name="Add the partner repo",
            src=REPO_SRC,
            update_cache=True,
            sudo=True,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], repo_deploy, host_factory=factory
    )
    assert plans["h"][0].changed
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        AptRepoUploadCommand(content=f"{REPO_SRC}\n", dest=REPO_SPOOL),
        AptRepoInstallCommand(spool=REPO_SPOOL, dest=SOURCES_LIST),
        AptUpdateCommand(),
    )
    assert host.apt_sources == [REPO_SOURCE]
    assert host.apt_update_stamp is not None
    log = format_log(report, show_commands=True)
    assert f"    $ scp <apt sources> -> {REPO_SPOOL}" in log
    assert "    $ sudo apt-get update" in log

    # Idempotent: the fresh fact read sees the installed entry -> no change,
    # and update_cache rides the change, so no refresh is queued either.
    plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], repo_deploy, host_factory=factory
    )
    assert not plans2["h"][0].changed
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.commands == ()
    assert entry2.reason == f'apt repo "{REPO_SRC}" exists'


# --- apt.deb update_cache (issue #54, #14's uncovered half) --------------------

# Ansible pairs a ``deb=``/``rpm`` file-package task with an index refresh, and
# the file it installs is usually a repository-configuration package whose whole
# purpose is to make new indexes available. ``apt.deb`` gained the same
# ``update_cache`` / inert ``cache_valid_time`` pair as the four repository
# operations: one ``AptUpdateCommand`` appended *after* the install sequence or
# the removal, on a real change only -- so the converged second pass carries
# neither the install nor the refresh, which a standalone (stateless)
# ``apt.update`` request could never do.


def test_apt_deb_exposes_update_cache_as_a_named_parameter():
    """issue #54: ``update_cache`` and ``cache_valid_time`` are first-class
    named parameters on ``apt.deb``, no longer swallowed by ``**kwargs``."""
    params = inspect.signature(apt.deb).parameters
    assert "update_cache" in params
    assert params["update_cache"].default is False
    assert "cache_valid_time" in params
    assert params["cache_valid_time"].default == 0


async def test_apt_deb_update_cache_end_to_end_then_noop():
    """Through run(): the apply installs and then refreshes (``sudo apt-get
    update`` last) and touches the stamp; a second run is a converged no-op that
    queues neither -- the property the standalone ``apt.update`` workaround
    could never provide."""

    def deb_deploy(host):
        yield op(
            apt.deb,
            name="Add the vendor repository",
            src=DEB_FILE_PATH,
            update_cache=True,
            sudo=True,
        )

    host = SimulatedHost(name="h", deb_files={DEB_FILE_PATH: DEB_FILE_INFO})

    def factory(entry):
        return host  # reuse ONE host so the second run sees the first's install

    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        deb_deploy,
        host_factory=factory,
    )
    assert plans["h"][0].changed
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (*INSTALL_COMMANDS, AptUpdateCommand())
    assert host.apt_packages == {DEB_FILE_NAME: [DEB_FILE_VERSION]}
    assert host.apt_update_stamp is not None
    log = format_log(report, show_commands=True)
    assert f"sudo {DPKG_INSTALL_SHELL}" in log
    assert "sudo apt-get update" in log

    plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        deb_deploy,
        host_factory=factory,
    )
    assert not plans2["h"][0].changed
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.commands == ()
    assert entry2.reason == f"deb {DEB_FILE_PATH} is installed"


# --- URL signed_by (issue #17, Ansible deb822_repository parity) ---------------

# A ``signed_by`` URL is fetched control-side once per phase and installed as
# the repo-named keyring /etc/apt/keyrings/<filename>.asc through the same
# spool-and-install descriptor pair; the sources file's Signed-By references
# that path. The key gate (content idempotence via AptSourcesFile) and the
# repository-identity gate (AptSources) are independent. The single network
# read (``_fetch_url_bytes``, this namespace's own copy) is monkeypatched to
# a canned-armored-key stub -- the files.download_url seam pattern.

KEY_URL = "https://download.docker.com/linux/debian/gpg"
KEY_TEXT = (
    "-----BEGIN PGP PUBLIC KEY BLOCK-----\n"
    "\n"
    "mQINBFakeCannedArmoredKeyBodyForOfflineTests0000000000000000000\n"
    "-----END PGP PUBLIC KEY BLOCK-----\n"
)
KEY_BYTES = KEY_TEXT.encode()
KEYRING = "/etc/apt/keyrings/docker.asc"
GPG_KEYRING = "/etc/apt/keyrings/docker.gpg"
KEY_SPOOL_ASC = _sources_spool_path(KEYRING)
URL_KWARGS = {**DOCKER_KWARGS, "signed_by": KEY_URL}
URL_DEPLOY_KWARGS = {**DOCKER_DEPLOY_KWARGS, "signed_by": KEY_URL}
URL_DOCKER_CONTENT = DOCKER_CONTENT.replace(
    "Signed-By: /etc/apt/keyrings/docker.gpg", f"Signed-By: {KEYRING}"
)
URL_DOCKER_SOURCE = {
    **DOCKER_SOURCE,
    "options": {"arch": ["amd64"], "signed-by": [KEYRING]},
}


@pytest.fixture
def canned_key_fetch(monkeypatch):
    """Replace apt's control-side network read with a canned-armored-key stub.

    ``apt.sources_file`` looks ``_fetch_url_bytes`` up as a module global at
    call time (through ``asyncio.to_thread``), so patching the module
    attribute redirects the fetch -- the ``files.download_url`` seam pattern, in
    this namespace's own copy. Returns the list of URLs the stub was called
    with, so a test can assert the fetch happened once per materialization
    -- and never on the removal path.
    """
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        return KEY_BYTES

    monkeypatch.setattr(apt_module, "_fetch_url_bytes", fake_fetch)
    return fetched


def test_apt_fetch_url_bytes_sends_the_project_user_agent(monkeypatch):
    """This namespace's copy of the control-side fetch seam names its client:
    vendor key CDNs answer ``urllib``'s default ``Python-urllib/3.x`` agent with
    ``403 Forbidden``, and NodeSource discriminates the ``deb822`` module's
    agent, so the request carries ``_FETCH_USER_AGENT``. The check patches
    ``urllib.request.urlopen`` -- the call the seam makes -- not the seam. The
    stub records the request and raises in place of a response, so nothing is
    fetched."""
    seen: list[urllib.request.Request] = []

    class _NotAnswered(Exception):
        """Raised instead of a response, which keeps the test offline."""

    def fake_urlopen(request, *args, **kwargs):
        seen.append(request)
        raise _NotAnswered

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(_NotAnswered):
        apt_module._fetch_url_bytes(KEY_URL)

    assert len(seen) == 1
    # ``Request`` title-cases its header keys, which is how urllib stores them.
    assert seen[0].full_url == KEY_URL
    assert seen[0].get_header("User-agent") == apt_module._FETCH_USER_AGENT


@pytest.mark.parametrize(
    "key_url", [KEY_URL, "http://download.docker.com/linux/debian/gpg"]
)
async def test_apt_sources_file_url_signed_by_installs_key_then_sources(
    key_url, canned_key_fetch
):
    """Both http(s) schemes are detected: an unconfigured repo with an absent
    key yields four descriptors -- the key's spool pair first, then the
    sources file's -- and Signed-By references the installed keyring path,
    never the URL."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in apt.sources_file(ctx, **{**DOCKER_KWARGS, "signed_by": key_url})
    ]
    assert ctx.changed
    assert ctx.reason == (
        f'signing key from {key_url} will be installed at "{KEYRING}"; '
        f'apt sources file "{DOCKER_DEST}" missing or outdated, will be written'
    )
    assert commands == [
        AptSourcesFileUploadCommand(content=KEY_TEXT, dest=KEY_SPOOL_ASC),
        AptSourcesFileInstallCommand(spool=KEY_SPOOL_ASC, dest=KEYRING),
        AptSourcesFileUploadCommand(content=URL_DOCKER_CONTENT, dest=SOURCES_SPOOL),
        AptSourcesFileInstallCommand(spool=SOURCES_SPOOL, dest=DOCKER_DEST),
    ]
    assert canned_key_fetch == [key_url]


async def test_apt_sources_file_url_signed_by_converged_is_noop(canned_key_fetch):
    """The acceptance no-op: the repo is configured with the keyring path and
    the key content matches -- zero commands. The URL is still fetched (once)
    to make the content comparison."""
    host = SimulatedHost(
        name="h",
        apt_sources=[dict(URL_DOCKER_SOURCE)],
        remote_files={KEYRING: KEY_BYTES},
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.sources_file(ctx, **URL_KWARGS)]
    assert not ctx.changed
    assert ctx.reason == f'apt sources file "{DOCKER_DEST}" is already configured'
    assert commands == []
    assert canned_key_fetch == [KEY_URL]


async def test_apt_sources_file_url_signed_by_key_only_gate(canned_key_fetch):
    """The gates are independent: a configured repo with an absent key still
    writes -- only the key's spool pair."""
    host = SimulatedHost(name="h", apt_sources=[dict(URL_DOCKER_SOURCE)])
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.sources_file(ctx, **URL_KWARGS)]
    assert ctx.changed
    assert ctx.reason == f'signing key from {KEY_URL} will be installed at "{KEYRING}"'
    assert commands == [
        AptSourcesFileUploadCommand(content=KEY_TEXT, dest=KEY_SPOOL_ASC),
        AptSourcesFileInstallCommand(spool=KEY_SPOOL_ASC, dest=KEYRING),
    ]


async def test_apt_sources_file_url_signed_by_stale_key_rewritten(canned_key_fetch):
    """Key idempotence is on content: a configured repo whose keyring holds
    different text re-installs the key (and only the key)."""
    host = SimulatedHost(
        name="h",
        apt_sources=[dict(URL_DOCKER_SOURCE)],
        remote_files={KEYRING: b"-----BEGIN PGP PUBLIC KEY BLOCK-----\nstale\n"},
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.sources_file(ctx, **URL_KWARGS)]
    assert ctx.changed
    assert commands == [
        AptSourcesFileUploadCommand(content=KEY_TEXT, dest=KEY_SPOOL_ASC),
        AptSourcesFileInstallCommand(spool=KEY_SPOOL_ASC, dest=KEYRING),
    ]


async def test_apt_sources_file_url_signed_by_sources_only_gate(canned_key_fetch):
    """The mirror gate: an installed, matching key with an unconfigured repo
    writes only the sources pair, with the path-form reason verbatim."""
    host = SimulatedHost(name="h", remote_files={KEYRING: KEY_BYTES})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.sources_file(ctx, **URL_KWARGS)]
    assert ctx.changed
    assert (
        ctx.reason
        == f'apt sources file "{DOCKER_DEST}" missing or outdated, will be written'
    )
    assert commands == [
        AptSourcesFileUploadCommand(content=URL_DOCKER_CONTENT, dest=SOURCES_SPOOL),
        AptSourcesFileInstallCommand(spool=SOURCES_SPOOL, dest=DOCKER_DEST),
    ]


async def test_apt_sources_file_url_signed_by_update_cache(canned_key_fetch):
    """issue #14 semantics carry over: a real change with update_cache=True
    appends one AptUpdateCommand after both installs."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in apt.sources_file(ctx, **URL_KWARGS, update_cache=True)
    ]
    assert ctx.changed
    assert ctx.reason.endswith("; apt update")
    assert commands == [
        AptSourcesFileUploadCommand(content=KEY_TEXT, dest=KEY_SPOOL_ASC),
        AptSourcesFileInstallCommand(spool=KEY_SPOOL_ASC, dest=KEYRING),
        AptSourcesFileUploadCommand(content=URL_DOCKER_CONTENT, dest=SOURCES_SPOOL),
        AptSourcesFileInstallCommand(spool=SOURCES_SPOOL, dest=DOCKER_DEST),
        AptUpdateCommand(),
    ]


async def test_apt_sources_file_url_signed_by_update_cache_noop(canned_key_fetch):
    """A converged key+repo queues no refresh even with update_cache=True."""
    host = SimulatedHost(
        name="h",
        apt_sources=[dict(URL_DOCKER_SOURCE)],
        remote_files={KEYRING: KEY_BYTES},
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in apt.sources_file(ctx, **URL_KWARGS, update_cache=True)
    ]
    assert not ctx.changed
    assert commands == []


async def test_apt_sources_file_url_signed_by_remove_removes_sources_and_keys(
    canned_key_fetch,
):
    """present=False with a URL removes the sources file and both managed
    keyring extensions, each existence-gated -- and never fetches."""
    host = SimulatedHost(name="h")
    for path, data in (
        (DOCKER_DEST, URL_DOCKER_CONTENT.encode()),
        (KEYRING, KEY_BYTES),
        (GPG_KEYRING, b"binary-keyring"),
    ):
        host.remote_files[path] = data
        host.existing_files.add(path)
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in apt.sources_file(
            ctx, filename="docker", signed_by=KEY_URL, present=False
        )
    ]
    assert ctx.changed
    assert ctx.reason == (
        f'apt sources file "{DOCKER_DEST}" will be removed; '
        f'signing key "{KEYRING}" will be removed; '
        f'signing key "{GPG_KEYRING}" will be removed'
    )
    assert commands == [
        AptSourcesFileRemoveCommand(path=DOCKER_DEST),
        AptSourcesFileRemoveCommand(path=KEYRING),
        AptSourcesFileRemoveCommand(path=GPG_KEYRING),
    ]
    assert canned_key_fetch == []


async def test_apt_sources_file_url_signed_by_remove_key_only(canned_key_fetch):
    """An absent sources file with a leftover keyring still removes the key:
    the removal reasons are per-path, not all-or-nothing."""
    host = SimulatedHost(name="h", remote_files={KEYRING: KEY_BYTES})
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in apt.sources_file(
            ctx, filename="docker", signed_by=KEY_URL, present=False
        )
    ]
    assert ctx.changed
    assert ctx.reason == f'signing key "{KEYRING}" will be removed'
    assert commands == [AptSourcesFileRemoveCommand(path=KEYRING)]
    assert canned_key_fetch == []


async def test_apt_sources_file_url_signed_by_remove_absent_noop(canned_key_fetch):
    """The acceptance no-op: neither the sources file nor any managed keyring
    exists -- nothing is yielded and nothing is fetched."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in apt.sources_file(
            ctx, filename="docker", signed_by=KEY_URL, present=False
        )
    ]
    assert not ctx.changed
    assert ctx.reason == f'apt sources file "{DOCKER_DEST}" already absent'
    assert commands == []
    assert canned_key_fetch == []


async def test_apt_sources_file_remove_without_url_keeps_keyrings(canned_key_fetch):
    """A path-form (or absent) signed_by removal keeps the prior behavior: it
    touches only the sources file, never the keyrings, and never fetches."""
    host = SimulatedHost(
        name="h",
        remote_files={
            DOCKER_DEST: DOCKER_CONTENT.encode(),
            KEYRING: KEY_BYTES,
            GPG_KEYRING: b"binary-keyring",
        },
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c async for c in apt.sources_file(ctx, filename="docker", present=False)
    ]
    assert ctx.changed
    assert commands == [AptSourcesFileRemoveCommand(path=DOCKER_DEST)]
    assert KEYRING in host.remote_files
    assert GPG_KEYRING in host.remote_files
    assert canned_key_fetch == []


async def test_apt_sources_file_url_signed_by_rejects_binary_body(monkeypatch):
    """A binary .gpg body is rejected with a clear error naming the apt.key +
    path alternative -- before any descriptor is yielded."""
    monkeypatch.setattr(
        apt_module, "_fetch_url_bytes", lambda url: b"\x99\x01\x00binary-key"
    )
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    with pytest.raises(ValueError, match="not valid UTF-8 text"):
        _ = [c async for c in apt.sources_file(ctx, **URL_KWARGS)]
    assert host.remote_files == {}


async def test_apt_sources_file_url_signed_by_rejects_non_armored_text(monkeypatch):
    """UTF-8 text without the armor marker (an HTML error page, say) is
    rejected too -- the URL must serve an ASCII-armored PGP public key."""
    monkeypatch.setattr(
        apt_module, "_fetch_url_bytes", lambda url: b"<html>not a key</html>\n"
    )
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    with pytest.raises(ValueError, match="ASCII-armored PGP public key"):
        _ = [c async for c in apt.sources_file(ctx, **URL_KWARGS)]
    assert host.remote_files == {}


def test_apt_sources_file_keyring_install_command_renders_the_keyrings_dir():
    """The reused install descriptor derives its mkdir parent from dest, so
    the keyring install creates /etc/apt/keyrings; the key spool is keyed on
    the keyring path, distinct from the sources spool."""
    assert KEY_SPOOL_ASC != SOURCES_SPOOL
    cmd = AptSourcesFileInstallCommand(spool=KEY_SPOOL_ASC, dest=KEYRING)
    inner = shlex.split(cmd.shell())[2]
    assert inner == (
        "mkdir -p /etc/apt/keyrings && "
        f"cp {KEY_SPOOL_ASC} {KEYRING} && "
        f"chmod 0644 {KEYRING} && rm -rf {KEY_SPOOL_ASC.rsplit('/', 1)[0]}"
    )


async def test_apt_sources_file_url_signed_by_simulated_seam(canned_key_fetch):
    """send_command drives the whole four-descriptor sequence: the armored
    key lands verbatim at the keyring path (root, mode 644) and parses to
    zero deb822 entries, so apt_sources holds only the repository."""
    host = SimulatedHost(name="h")
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.sources_file(ctx, **URL_KWARGS)]
    for cmd in commands:
        await send_command(host, cmd)
    assert host.remote_files[KEYRING] == KEY_BYTES
    assert host.remote_files[DOCKER_DEST] == URL_DOCKER_CONTENT.encode()
    assert KEY_SPOOL_ASC not in host.remote_files
    assert SOURCES_SPOOL not in host.remote_files
    assert KEYRING in host.existing_files
    assert host.file_stats[KEYRING] == {
        "user": "root",
        "group": "root",
        "mode": 644,
        "size": len(KEY_BYTES),
    }
    assert host.apt_sources == [URL_DOCKER_SOURCE]


async def test_apt_sources_file_url_signed_by_end_to_end_write_then_noop(
    canned_key_fetch,
):
    """Through run(): prepare and apply fetch once each and yield the
    identical four-descriptor sequence (no DeterminismError); the log shows
    both scp transfers unprivileged and both installs elevated. A second run
    is the converged no-op."""

    def sources_deploy(host):
        yield op(
            apt.sources_file,
            name="Add Docker apt repository (deb822, URL key)",
            sudo=True,
            **URL_DEPLOY_KWARGS,
        )

    host = SimulatedHost(name="h")

    def factory(entry):
        return host

    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], sources_deploy, host_factory=factory
    )
    assert plans["h"][0].changed
    (entry,) = report.log
    assert entry.changed
    assert entry.commands == (
        AptSourcesFileUploadCommand(content=KEY_TEXT, dest=KEY_SPOOL_ASC),
        AptSourcesFileInstallCommand(spool=KEY_SPOOL_ASC, dest=KEYRING),
        AptSourcesFileUploadCommand(content=URL_DOCKER_CONTENT, dest=SOURCES_SPOOL),
        AptSourcesFileInstallCommand(spool=SOURCES_SPOOL, dest=DOCKER_DEST),
    )
    assert host.remote_files[KEYRING] == KEY_BYTES
    assert host.apt_sources == [URL_DOCKER_SOURCE]
    log = format_log(report, show_commands=True)
    assert f"    $ scp <deb822 sources> -> {KEY_SPOOL_ASC}" in log
    assert f"    $ scp <deb822 sources> -> {SOURCES_SPOOL}" in log
    assert "    $ sudo sh -c " in log

    plans2, report2, _hosts2 = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}], sources_deploy, host_factory=factory
    )
    assert not plans2["h"][0].changed
    (entry2,) = report2.log
    assert not entry2.changed
    assert entry2.reason == f'apt sources file "{DOCKER_DEST}" is already configured'
    # One fetch per materialization: prepare + apply, twice.
    assert canned_key_fetch == [KEY_URL] * 4


async def test_apt_sources_file_url_signed_by_dry_run_sends_nothing(canned_key_fetch):
    """dry=True plans the four commands (the prepare-phase fetch still runs)
    but mutates no simulated state."""

    def sources_deploy(host):
        yield op(
            apt.sources_file,
            name="Add Docker apt repository (deb822, URL key)",
            sudo=True,
            **URL_DEPLOY_KWARGS,
        )

    host = SimulatedHost(name="h")
    plans, report, _hosts = await run(
        [{"host": "h", "family": "Ubuntu", "connection": {}}],
        sources_deploy,
        dry=True,
        host_factory=lambda entry: host,
    )
    assert report is None
    (planned,) = plans["h"]
    assert planned.changed
    assert len(planned.commands) == 4
    assert host.remote_files == {}
    assert host.apt_sources == []
    assert canned_key_fetch == [KEY_URL]


async def test_apt_sources_file_url_signed_by_repeat_write_apply_noop(
    canned_key_fetch,
):
    """Two identical URL-form writes: the prepare plan shows both changed,
    the apply log shows the second as a no-op -- the fresh per-step cache
    sees both the installed key and the configured repository."""

    def sources_deploy(host):
        yield op(apt.sources_file, name="write once", sudo=True, **URL_DEPLOY_KWARGS)
        yield op(apt.sources_file, name="write twice", sudo=True, **URL_DEPLOY_KWARGS)

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], sources_deploy)
    assert plans["h"][0].changed
    assert plans["h"][1].changed
    report = await run_apply(runtimes, plans=plans)
    first, second = report.log
    assert first.changed
    assert not second.changed
    assert second.reason == f'apt sources file "{DOCKER_DEST}" is already configured'
    assert host.apt_sources == [URL_DOCKER_SOURCE]
    assert host.remote_files[KEYRING] == KEY_BYTES
    assert KEY_SPOOL_ASC not in host.remote_files
    assert SOURCES_SPOOL not in host.remote_files


async def test_apt_sources_file_url_signed_by_write_then_remove_in_one_deploy(
    canned_key_fetch,
):
    """Write then remove in one deploy: the removal is fact-gated (a prepare
    no-op), and in apply it removes the sources file and the installed .asc
    keyring -- the .gpg twin was never created -- leaving every store empty.
    The removal path never fetches."""

    def sources_deploy(host):
        yield op(apt.sources_file, name="write", sudo=True, **URL_DEPLOY_KWARGS)
        yield op(
            apt.sources_file,
            name="remove",
            filename="docker",
            signed_by=KEY_URL,
            present=False,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], sources_deploy)
    assert plans["h"][0].changed
    assert not plans["h"][1].changed  # still absent during prepare
    report = await run_apply(runtimes, plans=plans)
    write, remove = report.log
    assert write.changed
    assert remove.changed
    assert remove.commands == (
        AptSourcesFileRemoveCommand(path=DOCKER_DEST),
        AptSourcesFileRemoveCommand(path=KEYRING),
    )
    assert f"$ sudo rm -f {KEYRING}" in format_log(report, show_commands=True)
    assert host.remote_files == {}
    assert host.existing_files == set()
    assert host.apt_sources == []
    assert canned_key_fetch == [KEY_URL, KEY_URL]  # write phases only


async def test_apt_sources_file_url_signed_by_fresh_containers_stay_deterministic(
    canned_key_fetch,
):
    """The URL is a plain str kwarg and the fetched content is generated
    inside the operation, so a deploy building fresh tuples on every
    invocation still passes the determinism guard across both phases."""

    def sources_deploy(host):
        yield op(
            apt.sources_file,
            name="Add Docker apt repository (deb822, URL key)",
            filename="docker",
            types=("deb",),
            uris=("https://download.docker.com/linux/debian",),
            suites=("bookworm",),
            components=("stable",),
            signed_by=KEY_URL,
            sudo=True,
        )

    host = SimulatedHost(name="h")
    runtimes, plans = await run_prepare([host], sources_deploy)
    report = await run_apply(runtimes, plans=plans)
    (entry,) = report.log
    assert entry.changed
    assert DOCKER_DEST in host.remote_files
    assert KEYRING in host.remote_files


# --- Virtual Provides: presence in apt.packages ---------------------------------


class _VirtualAptShellHost(CannedShellHost):
    """Canned apt-list / dpkg-query answers for the real-transport path."""

    def __init__(self, apt_list: str, dpkg_provides: str):
        super().__init__("")
        self.apt_list = apt_list
        self.dpkg_provides = dpkg_provides
        self.shells: list[str] = []

    async def run_shell(self, shell: str) -> str:
        self.shells.append(shell)
        if shell == AptPackages.COMMAND:
            return self.apt_list
        if shell == apt_module._AptProvides.COMMAND:
            return self.dpkg_provides
        raise AssertionError(f"unexpected shell: {shell}")


def _postgresql_host() -> _VirtualAptShellHost:
    # Ubuntu 26.04: ``postgresql`` Provides ``postgresql-contrib (= 18)`` and
    # ``postgresql-contrib`` itself is a virtual name with no candidate.
    return _VirtualAptShellHost(
        apt_list="postgresql/resolute,now 18+290ubuntu1 all [installed]\n",
        dpkg_provides=(
            "#reemote-provides\n"
            "ii \tpostgresql\tpostgresql-contrib (= 18)\n"
        ),
    )


def test_apt_provides_parse_reads_marked_installed_rows_only():
    rows = apt_module._AptProvides.parse(
        [
            "#reemote-provides",
            "ii \tpostgresql\tpostgresql-contrib (= 18)",
            "ii\tlibfoo\tfoo (>= 1.0), bar (= 2:1.5-1)",
            "rc \toldpkg\told-cap (= 1.0)",
            "un \tnever-installed\tother-cap",
            "ii\tempty\t",
            "garbage line",
        ]
    )
    assert rows == [
        {"capability": "bar", "name": "libfoo", "version": "2:1.5-1"},
        {"capability": "foo", "name": "libfoo", "version": ""},
        {"capability": "postgresql-contrib", "name": "postgresql", "version": "18"},
    ]


def test_apt_provides_parse_ignores_unmarked_canned_output():
    assert apt_module._AptProvides.parse([]) == []
    assert apt_module._AptProvides.parse(
        ["ii\tpostgresql\tpostgresql-contrib (= 18)"]
    ) == []


async def test_apt_provides_process_canned_mismatch_and_simulated_seam():
    # A canned shell answering a fixed string for every command must not
    # masquerade as dpkg provides output.
    canned = CannedShellHost("postgresql-contrib (= 18)\n")
    assert await apt_module._AptProvides.process(canned) == []
    assert apt_module._AptProvides.COMMAND in canned.last_shell

    host = SimulatedHost(
        name="h",
        apt_provides=[
            {"capability": "cap-b", "name": "pkg", "version": "2"},
            {"capability": "cap-a", "name": "pkg"},
        ],
    )
    rows = await apt_module._AptProvides.process(host)
    assert rows == [
        {"capability": "cap-a", "name": "pkg", "version": ""},
        {"capability": "cap-b", "name": "pkg", "version": "2"},
    ]
    rows[0]["version"] = "mutated"
    assert "version" not in host.apt_provides[1]
    assert host.apt_provides[0]["version"] == "2"


async def test_apt_packages_virtual_provide_converges_postgresql_contrib():
    host = _postgresql_host()
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in apt.packages(
            ctx, packages=("postgresql", "postgresql-contrib")
        )
    ]
    assert not ctx.changed
    assert ctx.reason == "all packages present"
    assert commands == []
    assert host.shells.count(apt_module._AptProvides.COMMAND) == 1


async def test_apt_packages_skips_provides_read_when_real_names_cover_all():
    host = _postgresql_host()
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.packages(ctx, packages=("postgresql",))]
    assert not ctx.changed
    assert commands == []
    assert apt_module._AptProvides.COMMAND not in host.shells


async def test_apt_packages_simulated_seam_satisfies_virtual_provide():
    host = SimulatedHost(
        name="h",
        apt_packages={"postgresql": ["18+290ubuntu1"]},
        apt_provides=[
            {"capability": "postgresql-contrib", "name": "postgresql", "version": "18"}
        ],
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in apt.packages(
            ctx, packages=("postgresql", "postgresql-contrib")
        )
    ]
    assert not ctx.changed
    assert commands == []


@pytest.mark.parametrize(
    ("spec", "provides_version", "converged"),
    [
        ("postgresql-contrib=18", "18", True),
        ("postgresql-contrib=17", "18", False),
        ("postgresql-contrib=18", "", False),
        ("postgresql-contrib=18*", "18", True),
        ("postgresql-contrib=17*", "18", False),
    ],
)
async def test_apt_packages_pinned_virtual_spec_matches_provide_version(
    spec, provides_version, converged
):
    host = SimulatedHost(
        name="h",
        apt_packages={"postgresql": ["18+290ubuntu1"]},
        apt_provides=[
            {
                "capability": "postgresql-contrib",
                "name": "postgresql",
                "version": provides_version,
            }
        ],
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [c async for c in apt.packages(ctx, packages=(spec,))]
    assert ctx.changed is not converged
    expected = [] if converged else [AptInstallCommand(packages=(spec,))]
    assert commands == expected


async def test_apt_packages_unprovided_virtual_still_installs():
    host = _postgresql_host()
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in apt.packages(
            ctx, packages=("postgresql", "postgresql-contrib-99")
        )
    ]
    assert ctx.changed
    assert commands == [AptInstallCommand(packages=("postgresql-contrib-99",))]


async def test_apt_packages_remove_virtual_removes_providers_once():
    host = SimulatedHost(
        name="h",
        apt_packages={"postgresql": ["18+290ubuntu1"]},
        apt_provides=[
            {"capability": "pg-cap", "name": "postgresql", "version": "18"},
            {"capability": "pg-other", "name": "postgresql", "version": ""},
            {"capability": "other-cap", "name": "other-pkg", "version": ""},
        ],
    )
    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in apt.packages(
            ctx,
            packages=("pg-cap", "pg-other", "other-cap", "absent-cap"),
            present=False,
        )
    ]
    assert ctx.changed
    assert commands == [AptRemoveCommand(packages=("postgresql", "other-pkg"))]

    ctx = OpContext(host=host, facts=FactCache(host, phase="prepare"))
    commands = [
        c
        async for c in apt.packages(ctx, packages=("absent-cap",), present=False)
    ]
    assert not ctx.changed
    assert ctx.reason == "no packages to remove"
    assert commands == []


def test_apt_provides_is_private():
    assert "_AptProvides" not in apt_module.__all__
    assert "_AptProvide" not in apt_module.__all__
    assert not hasattr(apt, "_AptProvides")
