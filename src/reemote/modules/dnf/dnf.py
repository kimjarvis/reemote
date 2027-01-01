# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# """The ``dnf`` module: facts and operations in one source.
#
# Fact side (design doc section 5): ``DnfPackages``, the fact read by
# ``dnf.packages`` to learn which packages are already installed (sorted
# ``DnfPackageInfo`` entries grouping each name's installed versions),
# ``DnfUpgradable``, the pending name/installed/candidate rows that gate
# ``dnf.packages(latest=True)``, ``DnfRepositories``, the configured dnf
# repositories (``DnfRepository``
# entries with their open-ended config options in an ``options`` sub-dict),
# ``DnfRepoFile``, the raw content of a single ``.repo`` file (read by
# ``dnf.repo``), ``DnfRepoList``, the runtime repository list (enabled and
# disabled, as plain ``DnfRepoListEntry`` TypedDict-shaped dicts),
# ``DnfEnabledModules``, ``DnfDisabledModules`` and ``DnfInstalledModules``, the
# enabled, disabled and installed dnf modules (shared ``DnfModule``
# name-and-stream entries), and
# ``DnfGroups``/``DnfAvailableGroups``, the installed and available package
# groups (shared ``DnfGroup`` entries), ``RpmPackage``, the
# name/version (``RpmPackageInfo``) of a ``.rpm`` file or an
# installed package that ``dnf.rpm`` reads to decide idempotence,
# ``RpmProvides``, the installed package behind each requested capability
# (``RpmProvide`` rows) that ``dnf.packages`` consults for a name the
# installed-names index misses, and
# ``RpmGpgKeys``, the GPG keys imported into the rpm keyring (``RpmGpgKey``
# entries) that both ``dnf.key`` directions read. Like every
# fact they are phase-unaware: each ``process`` coroutine just gathers the raw
# value.
#
# Operation side (design doc section 6): ``dnf.packages``, ``dnf.update``,
# ``dnf.makecache``, ``dnf.clean``, ``dnf.repo``,
# ``dnf.rpm``, ``dnf.key``, ``dnf.module`` and ``dnf.group`` plus the typed
# command descriptors
# they yield (``DnfInstallCommand``/``DnfDowngradeCommand``/``DnfRemoveCommand``/
# ``DnfUpdateCommand``/
# ``DnfCleanCommand``/``DnfMakecacheCommand``/``DnfRepoUploadCommand``/``DnfRepoInstallCommand``/
# ``DnfRepoRemoveCommand``/``RpmInstallCommand``/
# ``DnfKeyUploadCommand``/``DnfKeyImportCommand``/``DnfKeyRemoveCommand``/
# ``DnfModuleEnableCommand``/
# ``DnfModuleDisableCommand``/
# ``DnfGroupInstallCommand``/``DnfGroupRemoveCommand``/
# ``DnfGroupMarkRemoveCommand``). Operations are
# async generators that receive an ``OpContext``, await facts, set
# ``ctx.changed``/``ctx.reason``, and yield command descriptors; they never touch
# the host directly.
#
# ``dnf.packages`` covers the usual option set (``present``, ``latest``, ``update``,
# ``clean``, ``nobest``, ``extra_install_args``, ``extra_uninstall_args``) with the same
# names and semantics, plus a first-class ``repos`` scope (``--disablerepo='*'
# --enablerepo=<id>``) on the install/remove it yields, a first-class ``disable_repos``
# (bare ``--disablerepo=<id>`` per id, distinct from ``repos``' disable-all-then-
# enable-named) so the ansible-datadog role's ``disablerepo: appstream`` does not have
# to be smuggled through ``extra_install_args``, a first-class ``enable_repos`` (bare
# ``--enablerepo=<id>`` per id, the additive mirror of ``disable_repos`` -- Ansible's
# ``yum: enablerepo=``, the postgresql role's ``postgresql_enablerepo``), a first-class
# ``exclude`` (one ``--exclude=<pkg>`` per name on the install/downgrade/ update
# transactions -- Ansible's ``yum: exclude=``, the postgresql role's ``exclude:
# python-unversioned-command``), a first-class ``allowerasing`` (``--allowerasing`` on
# the install -- Ansible's ``yum: allowerasing``, dnf's own suggestion for a ``conflicts
# with`` depsolve abort, so a closure whose members collide -- the EL9 ``flatpak`` pull
# of both ``pulseaudio-daemon`` and ``pipewire-pulseaudio`` -- is swapped rather than
# refused), and an ``update_cache`` flag that yields a scoped ``DnfMakecacheCommand``
# ahead of the install/remove work -- the role's ``update_cache: true`` -- so a metadata
# refresh is first-class rather than a separate ``dnf.makecache`` request. A pinned
# ``<pkg>=<version>`` is present only when that *exact* version is installed (the
# ``DnfPackages`` fact already reports each name's versions -- the ``apt.packages``
# precedent -- so the comparison is version-aware rather than name-only), and
# ``allow_downgrade`` renders ``dnf downgrade --allowerasing`` for a pinned package
# whose name is already installed at a different version, since ``dnf install`` alone
# will not cross from a newer installed version to an older requested one. A requested
# name the installed-packages index does not carry is still present when an installed
# package *provides* it (the ``RpmProvides`` read, resolved only for the residual
# misses), so a RedHat package list inherited from a distro that renamed subpackages
# converges rather than reinstalling on every run -- and ``present=False`` removes such
# a name through its provider. ``dnf.repo`` constructs a repo file for the
# manual-construction case (``present``, ``baseurl``, ``description``, ``enabled``,
# ``gpgcheck``, ``gpgkey``) and extends it with the ansible-datadog role's
# ``yum_repository`` fields (``includepkgs``, ``repo_gpgcheck``, ``proxy``,
# ``proxy_username``, ``proxy_password``) plus the packagecloud pair
# ``module_hotfixes``/ ``priority`` the varnish role's repo file needs; a URL source is
# dropped, since ``dnf.repo`` constructs the file -- place a vendor's ``.repo``
# byte-for-byte with ``files.download_url`` instead. ``dnf.rpm`` (``src``, ``present``)
# installs a ``.rpm`` file already on the target host; a URL source -- which downloads
# the file mid-deploy -- is dropped for the same reason, so a URL ``src`` raises
# ``ValueError``. ``dnf.key`` takes the GPG key content as an IO-like *stream* --
# reemote has no controller-side file locations -- spooling it to a ``/tmp`` path over
# scp and running an elevated ``rpm --import`` on it, so a ``str`` ``src`` raises
# ``ValueError``. The import direction is idempotent when ``keyid`` names the key (the
# ``gpg.import_key`` precedent, matching Ansible's ``rpm_key state=present``): it reads
# ``RpmGpgKeys`` and skips the upload/import pair when a matching ``gpg-pubkey`` entry
# is already imported; without ``keyid`` it stays stateless (the stream's key id is
# unknown controller-side). ``dnf.key``'s ``present=False`` direction is a reemote
# extension (import alone would not cover removal), mirroring Ansible's ``rpm_key
# state=absent``: it reads ``RpmGpgKeys`` and erases the named key's ``gpg-pubkey``
# pseudo-package with an elevated ``rpm -e`` only when the key is present.
# ``dnf.update`` is non-idempotent: it reads no fact and always runs ``dnf update -y``
# over every package. ``dnf.group`` is the group-side companion (the reason
# ``DnfGroups`` exists): it reads ``DnfGroups`` and yields ``dnf group install -y
# --setopt=group_package_types=<types> '<name>'`` only when the named group is absent --
# a group is not a package, so ``dnf.packages`` can neither see nor install one. Removal
# is two commands on dnf 4 and ``remove_packages`` picks between them: ``dnf group
# remove -y '<name>'`` (the default) erases the group and the packages that came with
# it, ``dnf group mark remove -y '<name>'`` erases only the group record and leaves
# every package installed. There is no ``--remove-packages`` flag to render; dnf 4's
# ``group`` subcommand rejects it as an unrecognized argument (). """

import hashlib
import io
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import cmp_to_key
from pathlib import PurePosixPath
from typing import IO, Any, NotRequired, TypedDict
from urllib.parse import urlparse

from ...commands import Command, TransferCommand
from ...core import OpContext
from ...hosts import CommandError, CommandNotFoundError, Host, PrivilegeUnavailableError
from ...trace import load_fact

# --- Facts -------------------------------------------------------------------


async def _dnf_listing_stdout(host: Host, command: str) -> str:
    """Run a dnf listing unprivileged, re-reading elevated on non-zero exit.

    Unprivileged ``dnf`` exits non-zero when cached metadata or a repository's
      metadata GPG check needs root (for example a root-owned cache or a packagecloud
      signing-key prompt). Parsing that empty stdout as ``[]`` hides installed groups
      and pending upgrades, breaking operation idempotence and teardown. A non-zero
      login-tier exit therefore gets one elevated re-read via ``run_shell_privileged_auto`` (wrapped in
      ``sh -c`` so sudo/doas elevates a compound command whole), which raises ``CommandError`` or
      ``PrivilegeError`` on failure. Exit 127 raises ``CommandNotFoundError`` without retrying, and a host with no
      escalation tool raises ``CommandError`` for the original non-zero exit rather than
      returning a false empty listing.

    Args:
        host (Host): The ``host`` parameter.
        command (str): The ``command`` parameter.

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        CommandError: When a yielded command exits with a non-zero status.
    """
    result = await host.run_shell_result(command, tolerated_exit=True)
    if result.exit_status == 127:
        raise CommandNotFoundError(host.name, command, 127, result.stderr)
    if result.exit_status == 0:
        return result.stdout or ""
    try:
        return await host.run_shell_privileged_auto(f"sh -c {shlex.quote(command)}")
    except PrivilegeUnavailableError:
        raise CommandError(host.name, command, result.exit_status, result.stderr) from None


def _split_rpm_version(version: str) -> tuple[int, str, str]:
    """Split an RPM version string into epoch, version and release.

    Args:
        version (str): The ``version`` parameter.
    """
    epoch = 0
    if ":" in version:
        candidate, remainder = version.split(":", 1)
        if candidate.isdigit():
            epoch = int(candidate)
            version = remainder
    if "-" in version:
        version, release = version.rsplit("-", 1)
    else:
        release = ""
    return epoch, version, release


def _rpmvercmp(left: str, right: str) -> int:
    """Compare two RPM version/release segments using rpm's ordering rules.

    Args:
        left (str): The ``left`` parameter.
        right (str): The ``right`` parameter.
    """
    left_index = right_index = 0
    while left_index < len(left) or right_index < len(right):
        while (
            left_index < len(left)
            and not left[left_index].isalnum()
            and left[left_index] not in "~^"
        ):
            left_index += 1
        while (
            right_index < len(right)
            and not right[right_index].isalnum()
            and right[right_index] not in "~^"
        ):
            right_index += 1

        left_tilde = left_index < len(left) and left[left_index] == "~"
        right_tilde = right_index < len(right) and right[right_index] == "~"
        if left_tilde or right_tilde:
            if left_tilde != right_tilde:
                return -1 if left_tilde else 1
            left_index += 1
            right_index += 1
            continue

        left_caret = left_index < len(left) and left[left_index] == "^"
        right_caret = right_index < len(right) and right[right_index] == "^"
        if left_caret or right_caret:
            if left_caret != right_caret:
                # A caret snapshot sorts above end-of-string and above any
                # remaining ordinary segment.
                if left_index >= len(left):
                    return -1
                if right_index >= len(right):
                    return 1
                return 1 if left_caret else -1
            left_index += 1
            right_index += 1
            continue

        if left_index >= len(left) or right_index >= len(right):
            break

        left_start, right_start = left_index, right_index
        numeric = left[left_index].isdigit()
        if numeric:
            while left_index < len(left) and left[left_index].isdigit():
                left_index += 1
            while right_index < len(right) and right[right_index].isdigit():
                right_index += 1
        else:
            while left_index < len(left) and left[left_index].isalpha():
                left_index += 1
            while right_index < len(right) and right[right_index].isalpha():
                right_index += 1

        left_segment = left[left_start:left_index]
        right_segment = right[right_start:right_index]
        if not left_segment:
            return -1
        if not right_segment:
            return 1 if numeric else -1
        if numeric:
            left_segment = left_segment.lstrip("0")
            right_segment = right_segment.lstrip("0")
            if len(left_segment) != len(right_segment):
                return -1 if len(left_segment) < len(right_segment) else 1
        if left_segment != right_segment:
            return -1 if left_segment < right_segment else 1

    if left_index >= len(left) and right_index >= len(right):
        return 0
    return -1 if left_index >= len(left) else 1


def _compare_rpm_versions(left: str, right: str) -> int:
    """Compare complete RPM ``[epoch:]version-release`` strings.

    Args:
        left (str): The ``left`` parameter.
        right (str): The ``right`` parameter.
    """
    left_epoch, left_version, left_release = _split_rpm_version(left)
    right_epoch, right_version, right_release = _split_rpm_version(right)
    if left_epoch != right_epoch:
        return -1 if left_epoch < right_epoch else 1
    version_result = _rpmvercmp(left_version, right_version)
    if version_result:
        return version_result
    return _rpmvercmp(left_release, right_release)


def _sort_rpm_versions(versions: Iterable[str]) -> list[str]:
    """Return unique versions in deterministic RPM ascending order.

    Args:
        versions (Iterable[str]): The ``versions`` parameter.
    """
    return sorted(sorted(set(versions)), key=cmp_to_key(_compare_rpm_versions))


def _newest_rpm_version(versions: Iterable[str]) -> str:
    """Return the newest version using RPM ordering, with a stable tie-break.

    Args:
        versions (Iterable[str]): The ``versions`` parameter.
    """
    return max(sorted(set(versions)), key=cmp_to_key(_compare_rpm_versions))


class DnfPackageInfo(TypedDict):
    """``DnfPackageInfo`` response fields.

    Returned by [`DnfPackages`][reemote.modules.dnf.dnf.DnfPackages].

    Attributes:
        name (str): The package name, exactly as ``rpm -qa`` prints it.
        versions (list[str]): The package's installed versions (rpm's ``VERSION-RELEASE``),
            de-duplicated and sorted in RPM version order -- every version groups under
            one name, so a multi-version package (``kernel``) carries all its installed
            versions here.

    Note: Implementation details
        The package entry of [`DnfPackages`][reemote.modules.dnf.dnf.DnfPackages] -- the dnf counterpart of apt's ``AptPackageInfo``: one
          shape grouping every installed version under one name, where apk's ``ApkPackageVersion``
          entries carry one name-and-version pair each.

        A TypedDict rather than a class instance, like ``AptPackageInfo``: entries are ordinary
          dicts, so equality against a literal dict works and ``json.dumps`` serializes them
          directly. The ``Info`` suffix follows the ``AptPackageInfo`` / ``ApkPackageInfo`` precedent.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # The package entry of ``DnfPackages`` -- the dnf counterpart of apt's
    # ``AptPackageInfo``: one shape grouping every installed version under
    # one name, where apk's ``ApkPackageVersion`` entries carry one
    # name-and-version pair each.
    #
    # A TypedDict rather than a class instance, like ``AptPackageInfo``:
    # entries are ordinary dicts, so equality against a literal dict works
    # and ``json.dumps`` serializes them directly. The ``Info`` suffix
    # follows the ``AptPackageInfo`` / ``ApkPackageInfo`` precedent.

    name: str
    versions: list[str]


class DnfPackages:
    """The installed dnf packages, as a sorted list of ``DnfPackageInfo`` dicts.

    **Commands:**

    ```bash
    rpm -qa --queryformat '%{NAME} %{VERSION}-%{RELEASE}\\n'
    ```

    **Returns:**

    ``list[DnfPackageInfo]``

    ::: reemote.modules.dnf.dnf.DnfPackageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The installed-package listing, with one deliberate extension: a names-only
          query drops versions, while the query format here also prints each package's
          ``VERSION-RELEASE`` (the same version string [`RpmPackage`][reemote.modules.dnf.dnf.RpmPackage] reports), so every installed version
          is kept in the entry's ``versions`` list rather than dropped. Names are
          de-duplicated and sorted, versions grouped per name in RPM version order
          rather than lexical order, so multi-digit releases sort correctly and reads
          stay deterministic and JSON-printable for ``gather_fact``.

        Transport uses ``run_shell`` transport. ``parse`` works by sorting results,
          deduplicating entries.
    """

    # The installed-package listing, with one deliberate extension:
    # a names-only query drops versions, while the query format here also
    # prints each package's ``VERSION-RELEASE`` (the same version string
    # ``RpmPackage`` reports), so every installed version is kept in the
    # entry's ``versions`` list rather than dropped. Names are
    # de-duplicated and sorted, versions grouped per name in RPM version order
    # rather than lexical order, so multi-digit releases sort correctly and
    # reads stay deterministic and JSON-printable for ``gather_fact``.

    #: Shell used to list installed package names and versions over SSH.
    COMMAND = "rpm -qa --queryformat '%{NAME} %{VERSION}-%{RELEASE}\n'"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[DnfPackageInfo]:
        """Parse ``rpm -qa`` rows into sorted, unique entries.

        Each non-blank line carries one package name and its ``VERSION-RELEASE``,
          whitespace-separated; versions group under their name, de-duplicated and sorted in
          RPM version order, and the entries are sorted by name. Pure and testable.
        """
        versions_by_name: dict[str, set[str]] = {}
        for line in output:
            tokens = line.split()
            if len(tokens) != 2:
                continue
            name, version = tokens
            versions_by_name.setdefault(name, set()).add(version)
        return [
            {"name": name, "versions": _sort_rpm_versions(versions_by_name[name])}
            for name in sorted(versions_by_name)
        ]

    @classmethod
    async def process(cls, host: Host) -> list[DnfPackageInfo]:
        packages = getattr(host, "packages", None)
        if packages is not None:
            # SimulatedHost seam: the name -> versions state store the
            # mutators edit, projected into sorted entries (the
            # ``apt_packages`` precedent). Copy each versions list so
            # callers never mutate simulated state.
            return [
                {"name": name, "versions": _sort_rpm_versions(versions)}
                for name, versions in sorted(packages.items())
            ]
        # Real transport: gather over asyncssh from the host's connection.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class DnfPackageUpgrade(TypedDict):
    """``DnfPackageUpgrade`` response fields.

    Returned by [`DnfUpgradable`][reemote.modules.dnf.dnf.DnfUpgradable].

    Attributes:
        name (str): The package name, without dnf's architecture suffix.
        installed (str): The currently installed rpm ``VERSION-RELEASE``.
        candidate (str): The version ``dnf update`` would move the package to, including an
            epoch prefix when one is present.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    name: str
    installed: str
    candidate: str


class DnfUpgradable:
    """Packages with a pending upgrade, as ``DnfPackageUpgrade`` dicts.

    **Commands:**

    ```bash
        LC_ALL=C dnf check-update 2>/dev/null; status=$?; test "$status" -eq 0 || test "$status" -eq 100 || exit "$status"
        rpm -qa --queryformat '%{NAME} %{VERSION}-%{RELEASE}
    '
    ```

    **Returns:**

    ``list[DnfPackageUpgrade]``

    ::: reemote.modules.dnf.dnf.DnfPackageUpgrade
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``dnf check-update`` exits 100 when upgrades are available, unlike most read-only commands.
          Normalize that one status to success while preserving genuine errors, then
          join the candidate rows with [`DnfPackages`][reemote.modules.dnf.dnf.DnfPackages] for the installed side of each jump.
          Entries sort by name and omit architecture, matching the package-operation
          request vocabulary.

        Transport uses fact composition over sibling reads. ``parse`` works by matching
          rows with ``PACKAGE_REGEX``, sorting results.
    """

    # ``dnf check-update`` exits 100 when upgrades are available, unlike most
    # read-only commands. Normalize that one status to success while preserving
    # genuine errors, then join the candidate rows with ``DnfPackages`` for the
    # installed side of each jump. Entries sort by name and omit architecture,
    # matching the package-operation request vocabulary.
    COMMAND = (
        'LC_ALL=C dnf check-update 2>/dev/null; status=$?; '
        'test "$status" -eq 0 || test "$status" -eq 100 || exit "$status"'
    )
    PACKAGE_REGEX = re.compile(
        r"^([a-zA-Z0-9+_.-]+)\.([a-zA-Z0-9_]+)\s+"
        r"([a-zA-Z0-9:~^._+-]+)\s+\S+(?:\s+.*)?$"
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[DnfPackageUpgrade]:
        """Parse dnf's ``check-update`` rows into sorted entries.

        DNF 4 prints bare ``name.arch candidate-version repository`` rows; some versions wrap them in an ``Available Upgrades:`` section. The
          architecture is dropped, duplicate names keep the last row, and the installed
          version remains blank until ``process`` joins [`DnfPackages`][reemote.modules.dnf.dnf.DnfPackages]. Other sections, such as
          ``Obsoleting Packages:``, and dnf's progress output are ignored.
        """
        upgrades: dict[str, DnfPackageUpgrade] = {}
        # ``check-update`` is headerless on DNF 4, so rows are eligible until a
        # different section begins. Accept the optional header for compatibility
        # with output shapes that include it.
        in_upgrades = True
        for raw in output:
            line = raw.strip()
            section = line.removesuffix(":")
            if section == "Available Upgrades":
                in_upgrades = True
                continue
            if line.endswith(":") or section == "Obsoleting Packages":
                in_upgrades = False
                continue
            if not in_upgrades:
                continue
            matches = cls.PACKAGE_REGEX.match(line)
            if matches:
                name = matches.group(1)
                upgrades[name] = {
                    "name": name,
                    "installed": "",
                    "candidate": matches.group(3),
                }
        return [upgrades[name] for name in sorted(upgrades)]

    @classmethod
    async def process(cls, host: Host) -> list[DnfPackageUpgrade]:
        dnf_upgradable = getattr(host, "dnf_upgradable", None)
        if dnf_upgradable is not None:
            return [
                {**upgrade}
                for upgrade in sorted(dnf_upgradable, key=lambda item: item["name"])
            ]
        stdout = await _dnf_listing_stdout(host, cls.COMMAND)
        upgrades = cls.parse(stdout.splitlines())
        if not upgrades:
            return []
        installed = {
            entry["name"]: entry["versions"]
            for entry in await load_fact(DnfPackages, host)
        }
        result: list[DnfPackageUpgrade] = []
        for upgrade in upgrades:
            versions = installed.get(upgrade["name"])
            if versions:
                upgrade["installed"] = _newest_rpm_version(versions)
                result.append(upgrade)
        return result


class DnfRepository(TypedDict):
    """``DnfRepository`` response fields.

    Returned by [`DnfRepositories`][reemote.modules.dnf.dnf.DnfRepositories].

    Attributes:
        repoid (str): The repository id (the ``[section]`` header).
        name (str): The human-readable repository name (the ``name=`` option,
            defaulting to the section id).
        filename (str): The config/``.repo`` file the section was read from; absent
            when no filename marker preceded it.
        options (dict[str, str]): The section's remaining ``key=value`` options (``baseurl``,
            ``enabled``, ``gpgcheck``, ...) verbatim -- repo options are open-ended, so they ride
            in a sub-dict rather than as fixed fields (the ``AptSource`` precedent).

    Note: Implementation details
        One configured repository ([`DnfRepositories`][reemote.modules.dnf.dnf.DnfRepositories]' entry).

        A TypedDict rather than a class instance, like ``AptSource``: entries are ordinary
          dicts, so equality against a literal dict works and ``json.dumps`` serializes them
          directly. The identifying fields are fixed; the open-ended ``key=value`` config
          lines a closed TypedDict cannot express stay verbatim in ``options``.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising. Optional keys (``filename``) are only present when the source
          output reports them.
    """

    # One configured repository (``DnfRepositories``' entry).
    #
    # A TypedDict rather than a class instance, like ``AptSource``: entries
    # are ordinary dicts, so equality against a literal dict works and
    # ``json.dumps`` serializes them directly. The identifying fields are
    # fixed; the open-ended ``key=value`` config lines a closed TypedDict
    # cannot express stay verbatim in ``options``.

    repoid: str
    name: str
    filename: NotRequired[str]
    options: dict[str, str]


class DnfRepositories:
    """The configured dnf repositories, as a list of ``DnfRepository`` dicts.

    **Commands:**

    ```bash
    for f in /etc/dnf.conf /etc/dnf.repos.d/*.repo /etc/yum.repos.d/*.repo; do [ -f "$f" ] && { printf "#reemote-filename: %s\\n" "$f"; cat "$f"; }; done || true
    ```

    **Returns:**

    ``list[DnfRepository]``

    ::: reemote.modules.dnf.dnf.DnfRepository
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Every ``[section]`` of the dnf config and ``.repo`` files becomes one ``DnfRepository`` entry
          with ``repoid``/``name`` (both defaulting to the section id), the source ``filename``,
          and each remaining ``key=value`` option in ``options``. : Marker prefixing each cat'd
          file in ``COMMAND``'s output, naming the : source file so ``parse`` can attribute a
          repository to its ``.repo`` : file.

        Transport uses ``run_shell`` transport.
    """

    # Every ``[section]`` of the dnf
    # config and ``.repo`` files becomes one ``DnfRepository`` entry with
    # ``repoid``/``name`` (both defaulting to the section id), the source
    # ``filename``, and each remaining ``key=value`` option in ``options``.

    #: Marker prefixing each cat'd file in ``COMMAND``'s output, naming the
    #: source file so ``parse`` can attribute a repository to its ``.repo``
    #: file.
    FILENAME_MARKER = "#reemote-filename:"

    #: Cat the dnf config and every ``.repo`` file, each prefixed by a marker
    #: line naming the source file. The shell expands the globs and skips
    #: missing files (including unexpanded globs); the trailing ``|| true``
    #: keeps a non-zero exit from failing the gather.
    COMMAND = (
        "for f in /etc/dnf.conf /etc/dnf.repos.d/*.repo /etc/yum.repos.d/*.repo; do "
        f'[ -f "$f" ] && {{ printf "{FILENAME_MARKER} %s\\n" "$f"; cat "$f"; }}; '
        "done || true"
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[DnfRepository]:
        """Parse INI-style repo config lines into a list of repository dicts.

        A ``[section]`` header starts a new repository whose ``repoid`` and ``name`` default to the
          section id; a preceding filename-marker line supplies its ``filename``; ``key=value`` lines
          fill in ``options`` (a ``name=`` line overrides the default name); ``#`` comments and
          blank lines are ignored.
        """
        repos: list[DnfRepository] = []
        current: DnfRepository | None = None
        current_file: str | None = None

        for raw in output:
            line = raw.strip()
            if not line:
                continue

            if line.startswith(cls.FILENAME_MARKER):
                if current is not None:
                    repos.append(current)
                    current = None
                current_file = line[len(cls.FILENAME_MARKER) :].strip() or None
                continue

            if line.startswith("#"):
                continue

            if line.startswith("["):
                if current is not None:
                    repos.append(current)
                section = line[1:-1]
                current = {"repoid": section, "name": section, "options": {}}
                if current_file is not None:
                    current["filename"] = current_file

            if current is not None and "=" in line:
                key, value = re.split(r"\s*=\s*", line, maxsplit=1)
                if key == "name":
                    current["name"] = value
                else:
                    current["options"][key] = value

        if current is not None:
            repos.append(current)

        return repos

    @classmethod
    async def process(cls, host: Host) -> list[DnfRepository]:
        repositories = getattr(host, "repositories", None)
        if repositories is not None:
            # SimulatedHost seam: read the in-memory state directly. Copy
            # each entry (and its options dict) so callers never mutate
            # simulated state.
            copies: list[DnfRepository] = []
            for repo in repositories:
                copy = dict(repo)
                copy["options"] = dict(repo["options"])
                copies.append(copy)
            return copies
        # Real transport: cat the repo files over asyncssh and parse the INI.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class DnfRepoFile:
    """The current content of one ``.repo`` file, or None when it is absent.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Path of the `.repo` file to read. | <em>required</em> |

    **Commands:**

    ```bash
    test -e <path> && { printf '#reemote-repofile\\n'; cat -- <path>; }
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The fact [`dnf.repo`][reemote.modules.dnf.dnf.repo] reads to make its write idempotent: where [`DnfRepositories`][reemote.modules.dnf.dnf.DnfRepositories] parses
          *every* configured repository into option dicts, this reports the raw text of
          a *single* file so the operation can compare it against the content it would
          write. Absence is reported as ``None`` -- never the empty string -- so a file
          that exists but is empty stays distinguishable from one that is missing, which
          is what lets ``dnf.repo(present=False)`` remove an empty leftover. : Marker printed before the
          ``cat``'d content, only when ``test -e`` : passes, so ``process`` can tell an existing
          (possibly empty) file from : a missing one (no marker on stdout).

        Transport uses ``run_shell`` transport.
    """

    # The fact ``dnf.repo`` reads to make its write idempotent: where
    # ``DnfRepositories`` parses *every* configured repository into option
    # dicts, this reports the raw text of a *single* file so the operation can
    # compare it against the content it would write. Absence is reported as
    # ``None`` -- never the empty string -- so a file that exists but is empty
    # stays distinguishable from one that is missing, which is what lets
    # ``dnf.repo(present=False)`` remove an empty leftover.

    #: Marker printed before the ``cat``'d content, only when ``test -e``
    #: passes, so ``process`` can tell an existing (possibly empty) file from
    #: a missing one (no marker on stdout).
    MARKER = "#reemote-repofile"

    @classmethod
    def command(cls, path: str) -> str:
        """Shell printing ``MARKER`` then the file's content, only if it exists.

        The ``test -e`` guard means a missing file produces no output at all (not even the
          marker), while an existing one -- empty or not -- always leads with the marker
          line.
        """
        quoted = shlex.quote(path)
        return f"test -e {quoted} && {{ printf '{cls.MARKER}\\n'; cat -- {quoted}; }}"

    @classmethod
    async def process(cls, host: Host, path: str) -> str | None:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            # SimulatedHost seam: decode the content the simulated remote
            # filesystem holds at the path (None when absent). The same store
            # backs files.put/files.get, so a simulated dnf.repo write -- which
            # stores its content here -- reads back through this fact.
            data = remote_files.get(path)
            return data.decode("utf-8") if data is not None else None
        # Real transport: cat the file over asyncssh behind the marker, so a
        # missing file (no marker) reads as None rather than empty content.
        stdout = await host.run_shell(cls.command(path))
        prefix = f"{cls.MARKER}\n"
        if not stdout.startswith(prefix):
            return None
        return stdout[len(prefix) :]


class DnfModule(TypedDict):
    """``DnfModule`` response fields.

    Returned by [`DnfDisabledModules`][reemote.modules.dnf.dnf.DnfDisabledModules], [`DnfEnabledModules`][reemote.modules.dnf.dnf.DnfEnabledModules] and [`DnfInstalledModules`][reemote.modules.dnf.dnf.DnfInstalledModules].

    Attributes:
        name (str): The dnf module name (an application-stream family).
        stream (str): The module stream the row's flag applies to. For [`DnfDisabledModules`][reemote.modules.dnf.dnf.DnfDisabledModules] a
            simulated whole-module disable carries ``""`` -- ``dnf module disable`` names no stream,
            so the simulation has none to report (the real listing's rows always carry
            one).

    Note: Implementation details
        One module-and-stream row -- the shared entry of every dnf module fact:
          [`DnfEnabledModules`][reemote.modules.dnf.dnf.DnfEnabledModules], [`DnfDisabledModules`][reemote.modules.dnf.dnf.DnfDisabledModules] and [`DnfInstalledModules`][reemote.modules.dnf.dnf.DnfInstalledModules] all return ``list[DnfModule]``, so one typed shape answers
          every module-state question the namespace asks (the ``ApkPackageVersion`` shared-entry
          precedent).

        A TypedDict rather than a class instance: entries are ordinary dicts, so
          equality against a literal dict works and ``json.dumps`` serializes them directly. A
          module disabled across several streams contributes one entry per flagged row,
          keeping each stream rather than collapsing to the bare name.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One module-and-stream row -- the shared entry of every dnf module
    # fact: ``DnfEnabledModules``, ``DnfDisabledModules`` and
    # ``DnfInstalledModules`` all return ``list[DnfModule]``, so one typed
    # shape answers every module-state question the namespace asks (the
    # ``ApkPackageVersion`` shared-entry precedent).
    #
    # A TypedDict rather than a class instance: entries are ordinary dicts,
    # so equality against a literal dict works and ``json.dumps`` serializes
    # them directly. A module disabled across several streams contributes
    # one entry per flagged row, keeping each stream rather than collapsing
    # to the bare name.

    name: str
    stream: str


class DnfEnabledModules:
    """The enabled dnf modules, as a sorted list of ``DnfModule`` dicts.

    **Commands:**

    ```bash
    dnf module list --enabled
    ```

    **Returns:**

    ``list[DnfModule]``

    ::: reemote.modules.dnf.dnf.DnfModule
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Every row of the ``dnf module list --enabled`` table carrying an ``[e]`` flag becomes a ``DnfModule``
          entry naming the module and its enabled stream; headers, blank lines and the
          trailing hint line are ignored.

        Transport uses fact composition over sibling reads. ``parse`` works by sorting
          results, deduplicating entries.
    """

    # Every row of the
    # ``dnf module list --enabled`` table carrying an ``[e]`` flag becomes a
    # ``DnfModule`` entry naming the module and its enabled stream; headers,
    # blank lines and the trailing hint line are ignored.

    #: Shell used to list the enabled modules over SSH.
    COMMAND = "dnf module list --enabled"

    #: Matches the ``[e]`` enabled flag on a stream but not the ``[e]nabled``
    #: word in the table's trailing ``Hint:`` line.
    ENABLED_FLAG = re.compile(r"\[e\](?!\w)")

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[DnfModule]:
        """Parse ``dnf module list --enabled`` rows into sorted entries.

        Only lines carrying the ``[e]`` flag are kept; the first two whitespace-separated
          tokens of such a line are the module name and its enabled stream. Entries are
          de-duplicated and sorted by name, then stream.
        """
        seen: set[tuple[str, str]] = set()
        for line in output:
            if not cls.ENABLED_FLAG.search(line):
                continue
            tokens = line.split()
            if len(tokens) < 2:
                continue
            seen.add((tokens[0], tokens[1]))
        return [{"name": name, "stream": stream} for name, stream in sorted(seen)]

    @classmethod
    async def process(cls, host: Host) -> list[DnfModule]:
        enabled_modules = getattr(host, "enabled_modules", None)
        if enabled_modules is not None:
            # SimulatedHost seam: the name -> stream state store the
            # mutators edit, projected into sorted entries. Freshly built
            # dicts so callers never mutate simulated state.
            return [
                {"name": name, "stream": stream}
                for name, stream in sorted(enabled_modules.items())
            ]
        # Real transport: list the enabled modules over asyncssh and parse.
        stdout = await _dnf_listing_stdout(host, cls.COMMAND)
        return cls.parse(stdout.splitlines())


class DnfDisabledModules:
    """The disabled dnf modules, as a sorted list of ``DnfModule`` dicts.

    **Commands:**

    ```bash
    dnf module list --disabled
    ```

    **Returns:**

    ``list[DnfModule]``

    ::: reemote.modules.dnf.dnf.DnfModule
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Every row of the ``dnf module list --disabled`` table carrying an ``[x]`` flag becomes a ``DnfModule``
          entry naming the module and the flagged stream; a module disabled across
          several streams contributes one entry per row, and the entries are
          de-duplicated and sorted by name, then stream. Headers, blank lines and the
          trailing hint line are ignored.

        Transport uses fact composition over sibling reads. ``parse`` works by sorting
          results, deduplicating entries.
    """

    # Every row of the
    # ``dnf module list --disabled`` table carrying an ``[x]`` flag becomes a
    # ``DnfModule`` entry naming the module and the flagged stream; a module
    # disabled across several streams contributes one entry per row, and the
    # entries are de-duplicated and sorted by name, then stream. Headers,
    # blank lines and the trailing hint line are ignored.

    #: Shell used to list the disabled modules over SSH.
    COMMAND = "dnf module list --disabled"

    #: Matches the ``[x]`` disabled flag on a stream but not the ``[x]disabled``
    #: word in the table's trailing ``Hint:`` line.
    DISABLED_FLAG = re.compile(r"\[x\](?!\w)")

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[DnfModule]:
        """Parse ``dnf module list --disabled`` rows into sorted entries.

        Only lines carrying the ``[x]`` flag are kept; the first two whitespace-separated
          tokens of such a line are the module name and the flagged stream. Entries are
          de-duplicated across repeated rows and sorted by name, then stream.
        """
        seen: set[tuple[str, str]] = set()
        for line in output:
            if not cls.DISABLED_FLAG.search(line):
                continue
            tokens = line.split()
            if len(tokens) < 2:
                continue
            seen.add((tokens[0], tokens[1]))
        return [{"name": name, "stream": stream} for name, stream in sorted(seen)]

    @classmethod
    async def process(cls, host: Host) -> list[DnfModule]:
        disabled_modules = getattr(host, "disabled_modules", None)
        if disabled_modules is not None:
            # SimulatedHost seam: the disabled-name state store the
            # mutators edit, projected into sorted entries. A simulated
            # ``dnf module disable`` names no stream (it disables the whole
            # module), so each entry carries "" -- the placeholder the
            # real listing's per-stream rows never need.
            return [
                {"name": name, "stream": ""} for name in sorted(disabled_modules)
            ]
        # Real transport: list the disabled modules over asyncssh and parse.
        stdout = await _dnf_listing_stdout(host, cls.COMMAND)
        return cls.parse(stdout.splitlines())


class DnfInstalledModules:
    """The installed dnf modules, as a sorted list of ``DnfModule`` dicts.

    **Commands:**

    ```bash
    dnf module list --installed
    ```

    **Returns:**

    ``list[DnfModule]``

    ::: reemote.modules.dnf.dnf.DnfModule
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The counterpart of [`DnfEnabledModules`][reemote.modules.dnf.dnf.DnfEnabledModules]: where that fact reports the streams dnf has
          *enabled* (``[e]``), this one reports the streams that actually have packages
          *installed* (``[i]``) out of the ``dnf module list --installed`` table. A module can be enabled
          without any of its packages installed, or installed on a stream that is not
          the enabled default, so the two facts answer different questions. Every
          ``[i]``-flagged row becomes a ``DnfModule`` entry naming the module and its
          installed stream; headers, blank lines and the trailing hint line are ignored.

        Transport uses fact composition over sibling reads. ``parse`` works by sorting
          results, deduplicating entries.
    """

    # The counterpart of ``DnfEnabledModules``: where that fact reports the
    # streams dnf has *enabled* (``[e]``), this one reports the streams that
    # actually have packages *installed* (``[i]``) out of the
    # ``dnf module list --installed`` table. A module can be enabled without any
    # of its packages installed, or installed on a stream that is not the enabled
    # default, so the two facts answer different questions. Every ``[i]``-flagged
    # row becomes a ``DnfModule`` entry naming the module and its installed
    # stream; headers, blank lines and the trailing hint line are ignored.

    #: Shell used to list the installed modules over SSH.
    COMMAND = "dnf module list --installed"

    #: Matches the ``[i]`` installed flag on a stream but not the ``[i]nstalled``
    #: word in the table's trailing ``Hint:`` line.
    INSTALLED_FLAG = re.compile(r"\[i\](?!\w)")

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[DnfModule]:
        """Parse ``dnf module list --installed`` rows into sorted entries.

        Only lines carrying the ``[i]`` flag are kept; the first two whitespace-separated
          tokens of such a line are the module name and its installed stream. Entries are
          de-duplicated and sorted by name, then stream.
        """
        seen: set[tuple[str, str]] = set()
        for line in output:
            if not cls.INSTALLED_FLAG.search(line):
                continue
            tokens = line.split()
            if len(tokens) < 2:
                continue
            seen.add((tokens[0], tokens[1]))
        return [{"name": name, "stream": stream} for name, stream in sorted(seen)]

    @classmethod
    async def process(cls, host: Host) -> list[DnfModule]:
        installed_modules = getattr(host, "installed_modules", None)
        if installed_modules is not None:
            # SimulatedHost seam: the name -> stream state store, projected
            # into sorted entries. Freshly built dicts so callers never
            # mutate simulated state.
            return [
                {"name": name, "stream": stream}
                for name, stream in sorted(installed_modules.items())
            ]
        # Real transport: list the installed modules over asyncssh and parse.
        stdout = await _dnf_listing_stdout(host, cls.COMMAND)
        return cls.parse(stdout.splitlines())


class DnfGroup(TypedDict):
    """``DnfGroup`` response fields.

    Returned by [`DnfAvailableGroups`][reemote.modules.dnf.dnf.DnfAvailableGroups] and [`DnfGroups`][reemote.modules.dnf.dnf.DnfGroups].

    Attributes:
        name (str): The package-group name, exactly as ``dnf group list`` prints it
            (environment groups and regular groups alike).

    Note: Implementation details
        One package group -- the shared entry of [`DnfGroups`][reemote.modules.dnf.dnf.DnfGroups] and [`DnfAvailableGroups`][reemote.modules.dnf.dnf.DnfAvailableGroups]: one typed shape
          answers both group-list questions (the ``DnfModule`` shared-entry precedent).

        A TypedDict rather than a class instance: entries are ordinary dicts, so
          equality against a literal dict works and ``json.dumps`` serializes them directly.
          ``dnf group list`` prints names only, so the entry carries just the name.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One package group -- the shared entry of ``DnfGroups`` and
    # ``DnfAvailableGroups``: one typed shape answers both group-list
    # questions (the ``DnfModule`` shared-entry precedent).
    #
    # A TypedDict rather than a class instance: entries are ordinary dicts,
    # so equality against a literal dict works and ``json.dumps`` serializes
    # them directly. ``dnf group list`` prints names only, so the entry
    # carries just the name.

    name: str


def _parse_group_list(output: Iterable[str], *, section: str) -> list[DnfGroup]:
    """Collect the group names listed under ``section`` headers.

    ``dnf group list`` prints its section headers at column 0, each ending in a colon (``Installed Groups:``,
      ``Available Environment Groups:``, ...), and lists every group name on its own *indented* line beneath the
      header it belongs to. A group name is kept only while the current header starts
      with ``section`` (``"Installed"`` for [`DnfGroups`][reemote.modules.dnf.dnf.DnfGroups], ``"Available"`` for [`DnfAvailableGroups`][reemote.modules.dnf.dnf.DnfAvailableGroups]); any other header -- or a
      blank line, or a stray non-indented prompt line -- switches collection off, so
      environment-group and regular-group names are gathered together while names from
      the unwanted sections are not. Names are de-duplicated and returned as ``DnfGroup``
      entries sorted by name (the apt-side determinism/JSON convention, not a runtime
      set).

    Args:
        output (Iterable[str]): The ``output`` parameter.
        section (str): The ``section`` parameter.
    """
    names: set[str] = set()
    in_section = False
    for raw in output:
        if not raw.strip():
            continue
        # A header sits at column 0 and ends with a colon; a group name is
        # indented beneath it, so indentation alone tells the two apart.
        if not raw[0].isspace():
            header = raw.strip()
            in_section = header.endswith(":") and header.startswith(section)
            continue
        if in_section:
            names.add(raw.strip())
    return [{"name": name} for name in sorted(names)]


class DnfGroups:
    """The installed dnf groups, as a sorted list of ``DnfGroup`` dicts.

    **Commands:**

    ```bash
    dnf group list --installed
    ```

    **Returns:**

    ``list[DnfGroup]``

    ::: reemote.modules.dnf.dnf.DnfGroup
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Fills a gap: there is no other way to ask which package *groups* are already
          installed, so a ``dnf group install`` cannot be made idempotent. This fact parses ``dnf group list --installed``
          and returns the installed group names -- both environment groups (``Installed Environment Groups:``) and
          regular groups (``Installed Groups:``) -- as sorted ``DnfGroup`` entries, so a later group
          operation can skip the ones already present.

        Transport uses fact composition over sibling reads.
    """

    # Fills a gap: there is no other way to ask which package
    # *groups* are already installed, so a ``dnf group install`` cannot be made
    # idempotent. This fact parses ``dnf group list --installed`` and returns the
    # installed group names -- both environment groups (``Installed Environment
    # Groups:``) and regular groups (``Installed Groups:``) -- as sorted
    # ``DnfGroup`` entries, so a later group operation can skip the ones already
    # present.

    #: Shell used to list the installed groups over SSH.
    COMMAND = "dnf group list --installed"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[DnfGroup]:
        """Parse ``dnf group list --installed`` into sorted entries.

        Only the names indented under an ``Installed ... Groups:`` header are kept; the ``Available`` sections
          (and any prompt or blank line) are ignored. Pure and testable.
        """
        return _parse_group_list(output, section="Installed")

    @classmethod
    async def process(cls, host: Host) -> list[DnfGroup]:
        installed_groups = getattr(host, "installed_groups", None)
        if installed_groups is not None:
            # SimulatedHost seam: the group-name state store, projected
            # into sorted entries. Freshly built dicts so callers never
            # mutate simulated state.
            return [{"name": name} for name in sorted(installed_groups)]
        # Real transport: list the installed groups over asyncssh and parse.
        stdout = await _dnf_listing_stdout(host, cls.COMMAND)
        return cls.parse(stdout.splitlines())


class DnfAvailableGroups:
    """The available (not-yet-installed) dnf groups, as ``DnfGroup`` dicts.

    **Commands:**

    ```bash
    dnf group list --available
    ```

    **Returns:**

    ``list[DnfGroup]``

    ::: reemote.modules.dnf.dnf.DnfGroup
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The counterpart of [`DnfGroups`][reemote.modules.dnf.dnf.DnfGroups]: parses ``dnf group list --available`` and returns the group names dnf
          could install -- both environment groups (``Available Environment Groups:``) and regular groups
          (``Available Groups:``) -- as sorted ``DnfGroup`` entries. Useful to check that a group name is
          valid before installing it, and to decide whether an install is needed at all.

        Transport uses fact composition over sibling reads.
    """

    # The counterpart of ``DnfGroups``: parses ``dnf group list --available`` and
    # returns the group names dnf could install -- both environment groups
    # (``Available Environment Groups:``) and regular groups (``Available
    # Groups:``) -- as sorted ``DnfGroup`` entries. Useful to check that a group
    # name is valid before installing it, and to decide whether an install is
    # needed at all.

    #: Shell used to list the available groups over SSH.
    COMMAND = "dnf group list --available"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[DnfGroup]:
        """Parse ``dnf group list --available`` into sorted entries.

        Only the names indented under an ``Available ... Groups:`` header are kept; the ``Installed`` sections
          (and any prompt or blank line) are ignored. Pure and testable.
        """
        return _parse_group_list(output, section="Available")

    @classmethod
    async def process(cls, host: Host) -> list[DnfGroup]:
        available_groups = getattr(host, "available_groups", None)
        if available_groups is not None:
            # SimulatedHost seam: the group-name state store, projected
            # into sorted entries. Freshly built dicts so callers never
            # mutate simulated state.
            return [{"name": name} for name in sorted(available_groups)]
        # Real transport: list the available groups over asyncssh and parse.
        stdout = await _dnf_listing_stdout(host, cls.COMMAND)
        return cls.parse(stdout.splitlines())


class DnfRepoListEntry(TypedDict):
    """``DnfRepoListEntry`` response fields.

    Returned by [`DnfRepoList`][reemote.modules.dnf.dnf.DnfRepoList].

    Attributes:
        repoid (str): The repository id (the row's first column).
        name (str): The human-readable repository name (possibly multi-word).
        status (str): ``"enabled"`` or ``"disabled"`` when the listing carries a status column;
            absent for a two-column ``dnf repolist``.

    Note: Implementation details
        One runtime repository row ([`DnfRepoList`][reemote.modules.dnf.dnf.DnfRepoList]'s entry), as a plain dict.

        A TypedDict rather than a class instance, like ``AptSource``: entries are ordinary
          dicts, so equality against a literal dict works and ``json.dumps`` serializes them
          directly. ([`DnfRepositories`][reemote.modules.dnf.dnf.DnfRepositories]' entries are ``DnfRepository`` dicts: their open-ended ``key=value`` config
          options ride in an ``options`` sub-dict a closed TypedDict expresses only that
          way.)

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising. Optional keys (``status``) are only present when the source
          output reports them.
    """

    # One runtime repository row (``DnfRepoList``'s entry), as a plain dict.
    #
    # A TypedDict rather than a class instance, like ``AptSource``: entries
    # are ordinary dicts, so equality against a literal dict works and
    # ``json.dumps`` serializes them directly. (``DnfRepositories``' entries
    # are ``DnfRepository`` dicts: their open-ended ``key=value`` config
    # options ride in an ``options`` sub-dict a closed TypedDict expresses
    # only that way.)

    repoid: str
    name: str
    status: NotRequired[str]


class DnfRepoList:
    """The runtime dnf repositories, as a list of ``DnfRepoListEntry`` dicts.

    **Commands:**

    ```bash
    dnf repolist --all
    ```

    **Returns:**

    ``list[DnfRepoListEntry]``

    ::: reemote.modules.dnf.dnf.DnfRepoListEntry
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Where [`DnfRepositories`][reemote.modules.dnf.dnf.DnfRepositories] parses the ``.repo`` *configuration* files -- and so cannot tell
          which repositories dnf actually has loaded, or whether a configured repo is
          enabled -- this fact reports the *runtime* list from ``dnf repolist --all``: every repository
          dnf knows about, enabled or disabled. Each row becomes a dict with the
          ``repoid``, its human-readable ``name`` and, when the listing carries one, its
          ``status`` (``enabled`` or ``disabled``).

        Transport uses fact composition over sibling reads.
    """

    # Where ``DnfRepositories`` parses the ``.repo`` *configuration* files -- and
    # so cannot tell which repositories dnf actually has loaded, or whether a
    # configured repo is enabled -- this fact reports the *runtime* list from
    # ``dnf repolist --all``: every repository dnf knows about, enabled or
    # disabled. Each row becomes a dict with the ``repoid``, its human-readable
    # ``name`` and, when the listing carries one, its ``status`` (``enabled`` or
    # ``disabled``).

    #: Shell used to list every repository (enabled and disabled) over SSH.
    COMMAND = "dnf repolist --all"

    #: The status literals ``dnf repolist --all`` puts in its last column. A
    #: trailing token matching one is the status; anything else stays part of
    #: the repository name (so a two-column ``dnf repolist`` still parses).
    STATUSES = ("enabled", "disabled")

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[DnfRepoListEntry]:
        """Parse ``dnf repolist --all`` rows into a list of repository dicts.

        The first whitespace-separated token is the ``repoid`` and the last -- when it is one
          of ``STATUSES`` -- is the ``status``; everything in between is the (possibly multi-word)
          ``name``. The ``repo id`` header row and blank lines are skipped. Pure and testable.
        """
        repos: list[DnfRepoListEntry] = []
        for raw in output:
            line = raw.strip()
            if not line:
                continue
            tokens = line.split()
            if tokens[:2] == ["repo", "id"]:  # the table header row
                continue
            if len(tokens) < 2:
                continue
            repoid, rest = tokens[0], tokens[1:]
            status = None
            if rest[-1] in cls.STATUSES:
                status = rest.pop()
            if not rest:
                continue
            repo: DnfRepoListEntry = {"repoid": repoid, "name": " ".join(rest)}
            if status is not None:
                repo["status"] = status
            repos.append(repo)
        return repos

    @classmethod
    async def process(cls, host: Host) -> list[DnfRepoListEntry]:
        repo_list = getattr(host, "repo_list", None)
        if repo_list is not None:
            # SimulatedHost seam: read the in-memory state directly. Copy
            # each entry dict so callers never mutate simulated state.
            return [dict(repo) for repo in repo_list]
        # Real transport: list the repositories over asyncssh and parse.
        stdout = await _dnf_listing_stdout(host, cls.COMMAND)
        return cls.parse(stdout.splitlines())


class RpmPackageInfo(TypedDict):
    """``RpmPackageInfo`` response fields.

    Returned by [`RpmPackage`][reemote.modules.dnf.dnf.RpmPackage].

    Attributes:
        name (str): The package name rpm reports for the queried name/file.
        version (str): The package's version -- rpm's ``VERSION-RELEASE``.

    Note: Implementation details
        The name-and-version detail of one queried package ([`RpmPackage`][reemote.modules.dnf.dnf.RpmPackage]'s answer). The
          ``Info`` suffix follows the ``ApkPackageInfo`` / ``DebPackageInfo`` precedent: the bare singular slot
          is taken by the fact class itself.

        A TypedDict rather than a class instance: the entry is an ordinary dict, so
          equality against a literal dict works and ``json.dumps`` serializes it directly.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # The name-and-version detail of one queried package (``RpmPackage``'s
    # answer). The ``Info`` suffix follows the ``ApkPackageInfo`` /
    # ``DebPackageInfo`` precedent: the bare singular slot is taken by the
    # fact class itself.
    #
    # A TypedDict rather than a class instance: the entry is an ordinary
    # dict, so equality against a literal dict works and ``json.dumps``
    # serializes it directly.

    name: str
    version: str


class RpmPackage:
    """The name and version of a ``.rpm`` file or an installed package.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `package` | `str` | Name of an installed package or path to a `.rpm` file. | <em>required</em> |

    **Commands:**

    ```bash
    rpm --queryformat '%{NAME} %{VERSION}-%{RELEASE}\\n' -q <package> || ! test -e <package> || rpm --queryformat '%{NAME} %{VERSION}-%{RELEASE}\\n' -qp <package> 2> /dev/null
    ```

    **Returns:**

    ``RpmPackageInfo`` | None

    ::: reemote.modules.dnf.dnf.RpmPackageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Given a package *name* or a ``.rpm`` file *path*, returns a ``RpmPackageInfo`` entry
          (``version`` is rpm's ``VERSION-RELEASE``), or None when the name is not installed and the
          path is not an existing file. [`dnf.rpm`][reemote.modules.dnf.dnf.rpm] reads it twice -- once for the ``.rpm``
          file, once for the installed package of that file's name -- and compares the
          two versions to decide whether the file's package is already installed at that
          version. : rpm query format printing ``NAME VERSION-RELEASE`` on one line.

        Transport uses ``run_shell`` transport. ``parse`` works by matching rows with ``RPM_REGEX``,
          returning ``None`` when input is empty or unmatched.
    """

    # Given a package *name* or a ``.rpm``
    # file *path*, returns a ``RpmPackageInfo`` entry (``version`` is
    # rpm's ``VERSION-RELEASE``), or None when the name is not installed and the
    # path is not an existing file. ``dnf.rpm`` reads it twice -- once for the
    # ``.rpm`` file, once for the installed package of that file's name -- and
    # compares the two versions to decide whether the file's package is already
    # installed at that version.

    #: rpm query format printing ``NAME VERSION-RELEASE`` on one line.
    QUERY_FORMAT = "%{NAME} %{VERSION}-%{RELEASE}\\n"

    #: Matches the ``NAME VERSION-RELEASE`` line ``QUERY_FORMAT`` prints.
    RPM_REGEX = re.compile(r"^(\S+)\s+(\S+)$")

    @classmethod
    def command(cls, package: str) -> str:
        """Shell reporting ``package``'s name and version.

        Queries the *installed* package ``package`` by name first (``rpm -q``); if that fails and
          ``package`` is an existing file, queries the *file* (``rpm -qp``). A name that is neither
          installed nor an existing file produces no output -- the ``! test -e`` guard
          short-circuits the chain -- so ``process`` reports None rather than empty metadata.
        """
        query_format = shlex.quote(cls.QUERY_FORMAT)
        quoted = shlex.quote(package)
        return (
            f"rpm --queryformat {query_format} -q {quoted} || "
            f"! test -e {quoted} || "
            f"rpm --queryformat {query_format} -qp {quoted} 2> /dev/null"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> RpmPackageInfo | None:
        """Parse ``rpm``'s ``NAME VERSION-RELEASE`` output into an entry.

        Returns the first matching line as a ``RpmPackageInfo`` dict, or None when no line matches
          (an unknown name, or an absent ``.rpm`` file).
        """
        for line in output:
            match = cls.RPM_REGEX.match(line.strip())
            if match:
                return {"name": match.group(1), "version": match.group(2)}
        return None

    @classmethod
    async def process(cls, host: Host, package: str) -> RpmPackageInfo | None:
        rpm_files = getattr(host, "rpm_files", None)
        if rpm_files is not None:
            # SimulatedHost seam: an installed name (``rpm_packages``) is
            # queried before a ``.rpm`` file path (``rpm_files``), mirroring
            # ``command``'s installed-before-file precedence.
            rpm_packages = host.rpm_packages
            if package in rpm_packages:
                return {"name": package, "version": rpm_packages[package]}
            info = rpm_files.get(package)
            return dict(info) if info is not None else None
        # Real transport: query the installed package / .rpm file over asyncssh.
        stdout = await host.run_shell(cls.command(package))
        return cls.parse(stdout.splitlines())


class RpmProvide(TypedDict):
    """``RpmProvide`` response fields.

    Returned by [`RpmProvides`][reemote.modules.dnf.dnf.RpmProvides].

    Attributes:
        capability (str): The capability that was queried, verbatim -- the
            *requested* name (``clamav-update``), which is not necessarily a package name.
        name (str): The installed package carrying that capability, as rpm's real
            ``NAME`` (``clamav-freshclam``).
        version (str): The providing package's ``VERSION-RELEASE`` -- the same version string
            ``RpmPackageInfo`` reports.

    Note: Implementation details
        One provider row of [`RpmProvides`][reemote.modules.dnf.dnf.RpmProvides]. A TypedDict rather than a class instance, like
          ``RpmPackageInfo``: rows are ordinary dicts, so equality against a literal dict works and
          ``json.dumps`` serializes them directly. The singular of the plural fact ([`RpmGpgKeys`][reemote.modules.dnf.dnf.RpmGpgKeys] ->
          ``RpmGpgKey``) leaves the bare slot free, so no ``Info`` suffix is needed.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One provider row of ``RpmProvides``. A TypedDict rather than a class
    # instance, like ``RpmPackageInfo``: rows are ordinary dicts, so equality
    # against a literal dict works and ``json.dumps`` serializes them
    # directly. The singular of the plural fact (``RpmGpgKeys`` ->
    # ``RpmGpgKey``) leaves the bare slot free, so no ``Info`` suffix is
    # needed.

    capability: str
    name: str
    version: str


class RpmProvides:
    """The installed package behind each queried capability, as ``RpmProvide`` dicts.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `capabilities` | `Iterable[str]` | Capabilities (virtual provides or binary paths) to resolve to the installed packages that provide them; duplicates collapse and an empty iterable returns `[]`. | <em>required</em> |

    **Commands:**

    ```bash
    for capability in <name> ...; do printf "#reemote-capability: %s\\n" "$capability"; rpm --queryformat '%{NAME} %{VERSION}-%{RELEASE}\\n' -q --whatprovides "$capability" 2> /dev/null; done || true
    ```

    **Returns:**

    ``list[RpmProvide]``

    ::: reemote.modules.dnf.dnf.RpmProvide
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The provides-side companion to the names-only [`DnfPackages`][reemote.modules.dnf.dnf.DnfPackages] read. ``rpm -qa`` lists
          real RPM names, so a distro subpackage that was renamed and survives only as a
          ``Provides:`` value -- on EPEL9, ``clamav-update`` carried by ``clamav-freshclam`` and ``clamav-scanner-systemd`` carried by
          ``clamd`` -- is invisible to it even though ``dnf install`` accepts the spec. This fact
          asks rpm the same question dnf asks it and reports the provider's name and
          ``VERSION-RELEASE``, so an operation can settle a virtual spec (pinned or not) against the
          package that actually carries it. ``--whatprovides`` matches an installed *name* too, so
          one query answers both spellings.
        One shell answers the whole batch, each capability echoed behind a marker line
          ([`DnfRepositories`][reemote.modules.dnf.dnf.DnfRepositories]' filename-marker precedent): the query prints only the provider, so a
          package carrying two requested capabilities cannot otherwise be attributed to
          both. A list-everything-in-one-query rewrite is deliberately unavailable --
          ``%{NAMES}`` is not an rpm tag on EL9, and mixing the single-value ``%{NAME}`` with the
          multivalue ``%{PROVIDES}`` in one array iterator fails with "array iterator used with
          different sized arrays". ``2> /dev/null`` drops rpm's ``no package provides <name>`` complaint and the
          trailing ``|| true`` keeps the last query's non-zero exit from failing the gather,
          so an unresolvable capability simply yields no row. : Marker prefixing each
          capability in ``command``'s output, so ``parse`` : attributes every provider row to
          the capability it was queried for.

        Transport uses ``run_shell`` transport. ``parse`` works by sorting results,
          deduplicating entries.
    """

    # The provides-side companion to the names-only ``DnfPackages`` read
    # (issue #76). ``rpm -qa`` lists real RPM names, so a distro subpackage
    # that was renamed and survives only as a ``Provides:`` value -- on EPEL9,
    # ``clamav-update`` carried by ``clamav-freshclam`` and
    # ``clamav-scanner-systemd`` carried by ``clamd`` -- is invisible to it
    # even though ``dnf install`` accepts the spec. This fact asks rpm the
    # same question dnf asks it and reports the provider's name and
    # ``VERSION-RELEASE``, so an operation can settle a virtual spec (pinned
    # or not) against the package that actually carries it. ``--whatprovides``
    # matches an installed *name* too, so one query answers both spellings.
    #
    # One shell answers the whole batch, each capability echoed behind a
    # marker line (``DnfRepositories``' filename-marker precedent): the query
    # prints only the provider, so a package carrying two requested
    # capabilities cannot otherwise be attributed to both. A
    # list-everything-in-one-query rewrite is deliberately unavailable --
    # ``%{NAMES}`` is not an rpm tag on EL9, and mixing the single-value
    # ``%{NAME}`` with the multivalue ``%{PROVIDES}`` in one array iterator
    # fails with "array iterator used with different sized arrays".
    # ``2> /dev/null`` drops rpm's ``no package provides <name>`` complaint
    # and the trailing ``|| true`` keeps the last query's non-zero exit from
    # failing the gather, so an unresolvable capability simply yields no row.

    #: Marker prefixing each capability in ``command``'s output, so ``parse``
    #: attributes every provider row to the capability it was queried for.
    CAPABILITY_MARKER = "#reemote-capability:"

    #: rpm query format printing ``NAME VERSION-RELEASE`` per provider -- the
    #: same two fields and spelling ``RpmPackage`` queries.
    QUERY_FORMAT = "%{NAME} %{VERSION}-%{RELEASE}\\n"

    @classmethod
    def command(cls, capabilities: Iterable[str]) -> str:
        """Shell reporting the installed provider of each capability.

        One loop iteration per capability so the marker line can name it; every capability
          is shell-quoted, so a metacharacter in a name never reaches the remote shell
          unescaped. Caller order is preserved, so the rendered string is a deterministic
          function of the requested capabilities.
        """
        query_format = shlex.quote(cls.QUERY_FORMAT)
        names = " ".join(shlex.quote(capability) for capability in capabilities)
        return (
            f"for capability in {names}; do "
            f'printf "{cls.CAPABILITY_MARKER} %s\\n" "$capability"; '
            f"rpm --queryformat {query_format} -q --whatprovides \"$capability\" "
            "2> /dev/null; "
            "done || true"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[RpmProvide]:
        """Parse the marker-and-row listing into sorted, unique entries.

        A marker line names the capability every following ``NAME VERSION-RELEASE`` row belongs to; blank
          lines, rpm noise and rows appearing before the first marker are dropped, duplicate
          rows collapse, and the entries sort by capability, then provider name, then RPM
          version. Pure and testable.
        """
        versions_by_provider: dict[tuple[str, str], set[str]] = {}
        capability = ""
        for line in output:
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith(cls.CAPABILITY_MARKER):
                capability = stripped[len(cls.CAPABILITY_MARKER) :].strip()
                continue
            tokens = stripped.split()
            if len(tokens) != 2 or not capability:
                continue
            versions_by_provider.setdefault((capability, tokens[0]), set()).add(
                tokens[1]
            )
        return [
            {"capability": cap, "name": name, "version": version}
            for cap, name in sorted(versions_by_provider)
            for version in _sort_rpm_versions(versions_by_provider[(cap, name)])
        ]

    @classmethod
    async def process(
        cls, host: Host, capabilities: Iterable[str]
    ) -> list[RpmProvide]:
        # Order-stable de-duplication: the shell lists each capability once, and
        # the read must be a deterministic function of the request.
        names = tuple(dict.fromkeys(capabilities))
        if not names:
            # Nothing to resolve. ``dnf.packages`` only reads this fact for its
            # residual misses, and an empty ``for`` list would be a shell
            # syntax error.
            return []
        rpm_provides = getattr(host, "rpm_provides", None)
        if rpm_provides is not None:
            # SimulatedHost seam: the capability -> provider rows a test
            # seeds, sorted and copied so callers never mutate simulated
            # state. Only the requested capabilities answer, and
            # ``rpm --whatprovides`` reports an *installed* package, so a row
            # whose provider has left ``packages`` (a simulated removal) is
            # dropped -- that is what makes a virtual ``absent`` request
            # converge on its second pass. Project versions from ``packages``
            # so package mutations cannot leave a stale provider version; an
            # unknown ``""`` placeholder preserves the seeded version.
            wanted = set(names)
            installed = host.packages
            providers = sorted(
                {
                    (row["capability"], row["name"])
                    for row in rpm_provides
                    if row["capability"] in wanted and row["name"] in installed
                }
            )
            result: list[RpmProvide] = []
            for capability, name in providers:
                versions = [version for version in installed[name] if version]
                if not versions:
                    versions = [
                        row["version"]
                        for row in rpm_provides
                        if row["capability"] == capability and row["name"] == name
                    ]
                result.extend(
                    {"capability": capability, "name": name, "version": version}
                    for version in _sort_rpm_versions(versions)
                )
            return result
        # Real transport: query the rpm database over asyncssh.
        stdout = await host.run_shell(cls.command(names))
        return cls.parse(stdout.splitlines())


class RpmGpgKey(TypedDict):
    """``RpmGpgKey`` response fields.

    Returned by [`RpmGpgKeys`][reemote.modules.dnf.dnf.RpmGpgKeys].

    Attributes:
        keyid (str): The key's short id -- the last 8 hex digits of its GPG key id,
            lowercased exactly as rpm stores it in the pseudo-package's ``VERSION``.
        release (str): The pseudo-package's ``RELEASE`` -- the hex-encoded key creation
            timestamp rpm recorded when the key was imported.
        summary (str): The pseudo-package's ``SUMMARY`` -- rpm's ``gpg(<uid>)`` description of
            the imported key.

    Note: Implementation details
        One imported key ([`RpmGpgKeys`][reemote.modules.dnf.dnf.RpmGpgKeys]' entry). A TypedDict rather than a class instance,
          like ``RpmPackageInfo``: entries are ordinary dicts, so equality against a literal dict
          works and ``json.dumps`` serializes them directly. The bare singular slot is free
          (the fact is the plural [`RpmGpgKeys`][reemote.modules.dnf.dnf.RpmGpgKeys]), so no ``Info`` suffix is needed.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # One imported key (``RpmGpgKeys``' entry). A TypedDict rather than a
    # class instance, like ``RpmPackageInfo``: entries are ordinary dicts, so
    # equality against a literal dict works and ``json.dumps`` serializes
    # them directly. The bare singular slot is free (the fact is the plural
    # ``RpmGpgKeys``), so no ``Info`` suffix is needed.

    keyid: str
    release: str
    summary: str


class RpmGpgKeys:
    """The GPG keys imported into the rpm keyring, as ``RpmGpgKey`` dicts.

    **Commands:**

    ```bash
    rpm -qa gpg-pubkey --queryformat '%{VERSION} %{RELEASE} %{SUMMARY}\\n'
    ```

    **Returns:**

    ``list[RpmGpgKey]``

    ::: reemote.modules.dnf.dnf.RpmGpgKey
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        There is no other rpm-keyring fact, so it fills the
          observation gap both [`dnf.key`][reemote.modules.dnf.dnf.key] directions need. ``rpm --import`` stores each key in the
          rpm database as a ``gpg-pubkey-<keyid>-<release>`` pseudo-package -- invisible to ``dnf list installed`` and to the
          ``gpg`` namespace's keyring facts -- so the query selects that package name
          and prints its VERSION (the lowercased short key id), RELEASE (hex creation
          timestamp) and SUMMARY (``gpg(<uid>)``). Entries are de-duplicated and sorted by
          keyid then release so reads stay deterministic and JSON-printable for the
          ``gather_fact`` example scripts. Ansible's ``rpm_key state=absent`` consults the same pseudo-packages.

        Transport uses ``run_shell`` transport. ``parse`` works by sorting results.
    """

    # A reemote-original fact (there is no other rpm-keyring fact): it fills the
    # observation gap both ``dnf.key`` directions need.
    # ``rpm --import`` stores each key in the rpm database as a
    # ``gpg-pubkey-<keyid>-<release>`` pseudo-package -- invisible to
    # ``dnf list installed`` and to the ``gpg`` namespace's keyring facts --
    # so the query selects that package name and prints its VERSION (the
    # lowercased short key id), RELEASE (hex creation timestamp) and SUMMARY
    # (``gpg(<uid>)``). Entries are de-duplicated and sorted by keyid then
    # release so reads stay deterministic and JSON-printable for the
    # ``gather_fact`` example scripts. Ansible's ``rpm_key state=absent``
    # consults the same pseudo-packages.

    #: Shell listing the imported keys' id, release and summary over SSH.
    COMMAND = "rpm -qa gpg-pubkey --queryformat '%{VERSION} %{RELEASE} %{SUMMARY}\n'"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[RpmGpgKey]:
        """Parse ``rpm -qa gpg-pubkey`` rows into sorted, unique entries.

        Each non-blank line carries the key id, the release and the summary,
          whitespace-separated; the summary may contain spaces, so the line splits into at
          most three tokens. Key ids are lowercased, duplicate rows collapse, and the
          entries sort by keyid then release. Pure and testable.
        """
        summaries: dict[tuple[str, str], str] = {}
        for line in output:
            tokens = line.split(None, 2)
            if len(tokens) < 2:
                continue
            keyid, release = tokens[0].lower(), tokens[1]
            summary = tokens[2] if len(tokens) == 3 else ""
            summaries.setdefault((keyid, release), summary)
        return [
            {"keyid": keyid, "release": release, "summary": summary}
            for (keyid, release), summary in sorted(summaries.items())
        ]

    @classmethod
    async def process(cls, host: Host) -> list[RpmGpgKey]:
        rpm_gpg_keys = getattr(host, "rpm_gpg_keys", None)
        if rpm_gpg_keys is not None:
            # SimulatedHost seam: the entry list the mutators edit, sorted
            # and copied so callers never mutate simulated state.
            return [
                dict(entry)
                for entry in sorted(
                    rpm_gpg_keys,
                    key=lambda item: (item["keyid"], item["release"]),
                )
            ]
        # Real transport: query the rpm database over asyncssh.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


# --- Operations --------------------------------------------------------------


def _split_version(package: str) -> tuple[str, str | None]:
    """Split ``pkg=version`` into ``(name, version)``; version is None if absent.

    Splitting on the *last* ``=`` (``rsplit``) keeps a version string carrying ``=``
      intact -- the same split [`apt.packages`][reemote.modules.apt.apt.packages] uses.

    Args:
        package (str): The ``package`` parameter.
    """
    name, sep, version = package.rpartition("=")
    return (name, version) if sep else (package, None)


# The glob metacharacters a pinned version may carry (``nodejs=16.*``, the
# wildcard spelling Ansible's ``yum``/``dnf`` modules document). None of them
# can appear in an RPM version or release -- the format allows only
# alphanumerics and ``.+_~`` -- so a pin containing one is a pattern, never a
# literal version to compare (the ``apt.packages`` helpers for issue #41,
# mirrored here for issue #80).
_VERSION_GLOB_CHARS = "*?["


def _is_version_glob(pin: str) -> bool:
    """Whether a pinned version is a glob pattern (``16.*``) rather than a literal
      version.

    Bracket classes count as glob too, so ``16.[0-9]`` is read as the pattern it spells; a
      literal RPM version contains none of the three characters.

    Args:
        pin (str): The ``pin`` parameter.
    """
    return any(char in pin for char in _VERSION_GLOB_CHARS)


def _pin_satisfied_by(pin: str, version: str) -> bool:
    """Whether one installed ``version`` satisfies a pinned ``pin``.

    A literal pin must appear verbatim ('s exact-match rule); a glob pin is matched
      with ``fnmatch.fnmatchcase``, so ``16.*`` is satisfied by ``16.20.2-1.el9``. Case-sensitive on purpose, so
      the comparison never inherits the controller's path-case conventions.

    Args:
        pin (str): The ``pin`` parameter.
        version (str): The ``version`` parameter.
    """
    if _is_version_glob(pin):
        return fnmatchcase(version, pin)
    return version == pin


def _pin_satisfied_by_any(pin: str, versions: Iterable[str]) -> bool:
    """Whether any of a package's installed ``versions`` satisfies a ``pin``.

    The presence test [`dnf.packages`][reemote.modules.dnf.dnf.packages] runs against the per-name version lists of the [`DnfPackages`][reemote.modules.dnf.dnf.DnfPackages]
      fact: an installed version satisfying a wildcard pin makes the request present,
      which is what lets ``nodejs=16.*`` converge on the second pass instead of reinstalling
      every run (, mirroring the [`apt.packages`][reemote.modules.apt.apt.packages] fix for #41).

    Args:
        pin (str): The ``pin`` parameter.
        versions (Iterable[str]): The ``versions`` parameter.
    """
    return any(_pin_satisfied_by(pin, version) for version in versions)


def _dnf_package_spec(package: str) -> str:
    """Render a ``pkg=version`` pin as dnf's native ``pkg-version`` NEVRA spec.

    reemote spells a version pin ``pkg=version`` across every package module (the [`apt.packages`][reemote.modules.apt.apt.packages]
      convention, since apt-get's own CLI syntax is ``pkg=version``); dnf's CLI has no ``=``
      form and takes ``name-[epoch:]version[-release]`` instead, so the pin is rewritten to a dash-joined spec
      before it reaches the shell. An unpinned name passes through unchanged. A wildcard
      pin (``nodejs=16.*``) renders as ``nodejs-16.*`` -- dnf's own glob spec -- and the caller
      shell-quotes the whole spec, so the ``*`` reaches dnf intact and dnf resolves
      the pattern against its repo metadata.

    Args:
        package (str): The ``package`` parameter.
    """
    name, version = _split_version(package)
    return package if version is None else f"{name}-{version}"


def _repo_scope_args(
    repos: tuple[str, ...],
    disable_repos: tuple[str, ...] = (),
    enable_repos: tuple[str, ...] = (),
) -> str:
    """Render the repo-scoping flags shared by the package and cache descriptors.

    Three orthogonal knobs, any of which may be empty:

    * ``repos`` is enable-only-named scoping -- a non-empty tuple renders ``--disablerepo='*'``
      followed by one ``--enablerepo=<id>`` per id, the ansible-datadog role's ``--disablerepo="*" --enablerepo=datadog`` shape, so the
      command applies to *only* those repos.

    * ``disable_repos`` is bare per-id disabling -- a non-empty tuple renders one ``--disablerepo=<id>`` per id
      and nothing else, so the command applies to every configured repo *except* those
      ids (the role's ``disablerepo: appstream`` shape). Rendering the two together is allowed but rarely
      useful: dnf processes the flags in order, so a name appearing in both lists ends
      up disabled.

    * ``enable_repos`` is bare per-id enabling -- a non-empty tuple renders one ``--enablerepo=<id>`` per id
      and no ``--disablerepo='*``, so the named repos join every already-enabled repo for the command
      (Ansible's ``yum: enablerepo=<id>`` -- the additive mirror of ``disable_repos``). Rendered last, so a name
      appearing in both bare lists ends up enabled.

    Empty tuples on every side render nothing (the command applies to every configured
      repo). Each flag is shell-quoted whole, so the remote shell never globs the
      ``*``.

    Args:
        repos (tuple[str, ...]): The ``repos`` parameter.
        disable_repos (tuple[str, ...], optional): The ``disable_repos`` parameter. Defaults
            to ().
        enable_repos (tuple[str, ...], optional): The ``enable_repos`` parameter. Defaults to
            ().
    """
    parts: list[str] = []
    if repos:
        parts.append(shlex.quote("--disablerepo=*"))
        parts.extend(shlex.quote(f"--enablerepo={repo}") for repo in repos)
    parts.extend(shlex.quote(f"--disablerepo={repo}") for repo in disable_repos)
    parts.extend(shlex.quote(f"--enablerepo={repo}") for repo in enable_repos)
    if not parts:
        return ""
    return " " + " ".join(parts)


def _normalize_repos(repos: str | list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    """Normalize a repos-shaped argument: a bare string becomes a one-tuple, None an
      empty tuple, anything else a tuple -- the [`dnf.packages`][reemote.modules.dnf.dnf.packages] normalization shape shared by
      ``repos``, ``disable_repos``, ``enable_repos`` and ``exclude``.

    Args:
        repos (str | list[str] | tuple[str, ...] | None): The ``repos`` parameter.
    """
    if repos is None:
        return ()
    if isinstance(repos, str):
        return (repos,)
    return tuple(repos)


@dataclass(frozen=True)
class DnfInstallCommand(Command):
    """Command descriptor for [`packages`][reemote.modules.dnf.dnf.packages].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``nobest``, ``allowerasing``, ``extra_args``, ``repos``, ``disable_repos``, ``enable_repos``,
      ``exclude``.
    """
    packages: tuple[str, ...]
    nobest: bool = False
    allowerasing: bool = False
    extra_args: str | None = None
    repos: tuple[str, ...] = ()
    disable_repos: tuple[str, ...] = ()
    enable_repos: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    def shell(self) -> str:
        parts = ["dnf", "install", "-y"]
        if self.allowerasing:
            parts.append("--allowerasing")
        if self.nobest:
            parts.append("--nobest")
        if self.extra_args:
            parts.append(self.extra_args)
        scope = _repo_scope_args(self.repos, self.disable_repos, self.enable_repos).strip()
        if scope:
            parts.append(scope)
        parts.extend(shlex.quote(f"--exclude={pkg}") for pkg in self.exclude)
        parts.extend(shlex.quote(_dnf_package_spec(package)) for package in self.packages)
        return " ".join(parts)


@dataclass(frozen=True)
class DnfDowngradeCommand(Command):
    """``dnf downgrade --allowerasing <packages>``: downgrade already-installed packages to an explicitly requested older
      version.

    ``dnf install`` will not cross from a newer installed version to an older requested one;
      ``dnf downgrade`` is dnf's dedicated verb for that (there is no ``--allow-downgrades`` install flag
      equivalent, unlike apt), and ``--allowerasing`` lets it drop packages whose dependencies
      would otherwise block the downgrade. ``dnf.packages(allow_downgrade=True)`` yields this for a pinned ``<pkg>=<version>``
      whose *name* is already installed at a different version; a name that is not
      installed at all still goes through ``DnfInstallCommand``, since there is nothing to downgrade
      from. ``nobest``/``extra_args``/``repos`` render exactly as they do on the install descriptor.

    Yielded by [`packages`][reemote.modules.dnf.dnf.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``nobest``, ``extra_args``, ``repos``, ``disable_repos``, ``enable_repos``, ``exclude``.
    """

    packages: tuple[str, ...]
    nobest: bool = False
    extra_args: str | None = None
    repos: tuple[str, ...] = ()
    disable_repos: tuple[str, ...] = ()
    enable_repos: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    def shell(self) -> str:
        parts = ["dnf", "downgrade", "-y", "--allowerasing"]
        if self.nobest:
            parts.append("--nobest")
        if self.extra_args:
            parts.append(self.extra_args)
        scope = _repo_scope_args(self.repos, self.disable_repos, self.enable_repos).strip()
        if scope:
            parts.append(scope)
        parts.extend(shlex.quote(f"--exclude={pkg}") for pkg in self.exclude)
        parts.extend(shlex.quote(_dnf_package_spec(package)) for package in self.packages)
        return " ".join(parts)


@dataclass(frozen=True)
class DnfRemoveCommand(Command):
    """Command descriptor for [`packages`][reemote.modules.dnf.dnf.packages], [`rpm`][reemote.modules.dnf.dnf.rpm].

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``extra_args``, ``repos``, ``disable_repos``, ``enable_repos``.
    """
    packages: tuple[str, ...]
    extra_args: str | None = None
    repos: tuple[str, ...] = ()
    disable_repos: tuple[str, ...] = ()
    enable_repos: tuple[str, ...] = ()

    def shell(self) -> str:
        parts = ["dnf", "remove", "-y"]
        if self.extra_args:
            parts.append(self.extra_args)
        scope = _repo_scope_args(self.repos, self.disable_repos, self.enable_repos).strip()
        if scope:
            parts.append(scope)
        parts.extend(shlex.quote(_dnf_package_spec(package)) for package in self.packages)
        return " ".join(parts)


@dataclass(frozen=True)
class DnfUpdateCommand(Command):
    """``dnf update``: all packages when bare, just ``packages`` when given (the ``latest`` upgrade
      path). The bare form is what both [`dnf.update`][reemote.modules.dnf.dnf.update] and ``dnf.packages(update=True)`` yield. ``exclude`` renders one
      ``--exclude=<pkg>`` per name ahead of the package list; only [`dnf.packages`][reemote.modules.dnf.dnf.packages] sets it (the standalone
      [`dnf.update`][reemote.modules.dnf.dnf.update] does not expose it).

    Yielded by [`packages`][reemote.modules.dnf.dnf.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``packages``, ``exclude``.
    """

    packages: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    def shell(self) -> str:
        parts = ["dnf", "update", "-y"]
        parts.extend(shlex.quote(f"--exclude={pkg}") for pkg in self.exclude)
        parts.extend(shlex.quote(package) for package in self.packages)
        return " ".join(parts)


@dataclass(frozen=True)
class DnfCleanCommand(Command):
    """``dnf clean <what>``: ``all`` by default (the [`dnf.packages`][reemote.modules.dnf.dnf.packages] ``clean`` option), or one cache kind for
      [`dnf.clean`][reemote.modules.dnf.dnf.clean] -- optionally scoped to ``repos`` with ``--disablerepo='*' --enablerepo=<id>`` flags.

    Yielded by [`packages`][reemote.modules.dnf.dnf.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``what``, ``repos``.
    """

    what: str = "all"
    repos: tuple[str, ...] = ()

    def shell(self) -> str:
        return f"dnf clean {self.what}{_repo_scope_args(self.repos)}"


async def packages(
    ctx: OpContext,
    packages: str | list[str] | tuple[str, ...] | None = None,
    present: bool = True,
    latest: bool = False,
    update: bool = False,
    clean: bool = False,
    update_cache: bool = False,
    nobest: bool = False,
    allowerasing: bool = False,
    allow_downgrade: bool = False,
    extra_install_args: str | None = None,
    extra_uninstall_args: str | None = None,
    repos: str | list[str] | tuple[str, ...] | None = None,
    disable_repos: str | list[str] | tuple[str, ...] | None = None,
    enable_repos: str | list[str] | tuple[str, ...] | None = None,
    exclude: str | list[str] | tuple[str, ...] | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install/remove/update dnf packages.

    Args:
        ctx (OpContext): Execution context for the operation.
        packages (str | list[str] | tuple[str, ...] | None, optional): Packages to
            ensure. Prefer tuples when building requests via ``op()``, since ``OperationRequest``
            kwargs must stay hashable. Versions can be pinned as ``<pkg>=<version>``, and the pin
            may be a wildcard pattern (``nodejs=16.*``, the glob spelling Ansible's
            ``yum``/``dnf`` modules document) -- any installed version matching the
            pattern satisfies the request. A name that is not itself an installed
            package still counts as present when an installed package *provides* it
            (resolved with ``rpm -q --whatprovides``), so a distro's renamed subpackage kept alive as a
            virtual name -- EPEL9's ``clamav-update``, carried by ``clamav-freshclam`` -- converges instead of
            being reinstalled on every run, and ``present=False`` removes it via that provider.
            Defaults to None.
        present (bool, optional): Whether the packages should be installed. Defaults
            to True.
        latest (bool, optional): Upgrade installed, unpinned packages that have a
            pending update according to [`DnfUpgradable`][reemote.modules.dnf.dnf.DnfUpgradable] and are not excluded. A fully up-to-date
            package yields no command and does not report a change. Defaults to False.
        update (bool, optional): Run ``dnf update`` before installing packages. Defaults to
            False.
        clean (bool, optional): Run ``dnf clean all`` before installing packages. Defaults to
            False.
        update_cache (bool, optional): Refresh repository metadata with a scoped
            ``dnf -y makecache`` before the install/remove work -- Ansible's ``update_cache: true`` spelling, and a
            first-class alternative to a standalone [`dnf.makecache`][reemote.modules.dnf.dnf.makecache] request. Inherits the same
            ``repos``/``disable_repos``/``enable_repos`` scoping as the transaction that follows, is
            **non-idempotent** (always reports a change and always runs; dnf itself is
            cheap on a warm cache), and yields ahead of ``update``/install/remove so the
            metadata is fresh before dnf resolves anything. Defaults to False.
        nobest (bool, optional): Add the ``--nobest`` option to the install command.
            Defaults to False.
        allowerasing (bool, optional): Add the ``--allowerasing`` option to the install command
            so dnf may *replace* packages that conflict with the requested dependency
            closure instead of aborting the transaction -- Ansible's ``yum: allowerasing``, and the
            remedy dnf itself suggests for a ``conflicts with`` depsolve failure (``try to add '--allowerasing' to command line to replace conflicting packages``). The EL9
            ``flatpak`` closure is the concrete case: it pulls both ``pulseaudio-daemon`` and ``pipewire-pulseaudio``,
            which declare each other conflicting, so a plain install stops with a
            depsolve error and the flag lets dnf swap one for the other.
            Install-direction only -- like ``nobest`` it is a transaction flag, never a
            presence rule (the [`DnfPackages`][reemote.modules.dnf.dnf.DnfPackages]/[`RpmProvides`][reemote.modules.dnf.dnf.RpmProvides] comparison decides changes), the remove
            command takes no such flag, and the downgrade command already renders
            ``--allowerasing`` itself. Defaults to False.
        allow_downgrade (bool, optional): Allow a pinned ``<pkg>=<version>`` whose name is
            already installed at a *different* version to be downgraded to the requested
            one, rendering ``dnf downgrade --allowerasing`` instead of ``dnf install`` (dnf's own verb for crossing from
            a newer installed version to an older requested one, since ``dnf install`` will not
            do it and has no equivalent flag). Without this, a version mismatch is
            treated as "not present" and routed through ``DnfInstallCommand`` exactly like a missing
            name, leaving dnf's own default behavior (which refuses the downgrade) to
            decide the outcome -- the ``apt.packages(allow_downgrades=...)`` precedent. Defaults to False.
        extra_install_args (str | None, optional): Additional arguments to the dnf
            install command. Defaults to None.
        extra_uninstall_args (str | None, optional): Additional arguments to the dnf
            remove command. Defaults to None.
        repos (str | list[str] | tuple[str, ...] | None, optional): Repository ids
            to scope the install/remove to (``--disablerepo='*'`` plus one ``--enablerepo`` per id), so
            packages resolve only from the named repos. Prefer tuples when building
            requests via ``op()``, since ``OperationRequest`` kwargs must stay hashable. Defaults to
            None.
        disable_repos (str | list[str] | tuple[str, ...] | None, optional):
            Repository ids to disable *bare* on the install/downgrade/remove this
            operation yields (one ``--disablerepo=<id>`` per id, no ``--disablerepo='*'`` and no ``--enablerepo``), so
            packages resolve from every configured repo *except* the named ones --
            Ansible's ``disablerepo: <one>`` spelling and a first-class alternative to smuggling
            ``--disablerepo=appstream`` through ``extra_install_args``. Distinct from ``repos`` (which means
            disable-all-then-enable-named); passing both is allowed but rarely useful,
            since dnf processes the flags in order and a name appearing in both ends up
            disabled. Prefer tuples when building requests via ``op()``, since ``OperationRequest``
            kwargs must stay hashable. Defaults to None.
        enable_repos (str | list[str] | tuple[str, ...] | None, optional):
            Repository ids to enable *additively* on the install/downgrade/ remove this
            operation yields (one bare ``--enablerepo=<id>`` per id, no ``--disablerepo='*'``), so a
            configured-but-disabled repo joins every already-enabled repo for the
            transaction -- Ansible's ``yum: enablerepo=<id>`` spelling (the postgresql role's ``postgresql_enablerepo``)
            and the additive mirror of ``disable_repos``, a first-class alternative to smuggling
            ``--enablerepo=<id>`` through ``extra_install_args``. Distinct from ``repos`` (which means
            disable-all-then-enable-named); passing both is allowed, the bare enables
            simply widen the named-only scope. Rendered after ``disable_repos``, so a name
            appearing in both bare lists ends up enabled (dnf processes the flags in
            order). Also threads into the ``update_cache`` makecache so the refresh sees the same
            repos. Prefer tuples when building requests via ``op()``, since ``OperationRequest``
            kwargs must stay hashable. Defaults to None.
        exclude (str | list[str] | tuple[str, ...] | None, optional): Package names
            (globs allowed, dnf's own syntax) to exclude from the
            install/downgrade/update transactions this operation yields -- one ``--exclude=<pkg>``
            per name, so dnf never pulls an excluded name as a dependency side effect.
            Ansible's ``yum: exclude=`` spelling (the postgresql role's ``exclude: python-unversioned-command``) and a first-class
            alternative to smuggling ``--exclude=<pkg>`` through ``extra_install_args``. Rides the ``update=True`` full
            upgrade and the ``latest`` per-package upgrades too, but not the remove
            (Ansible scopes exclude to updates and installs) and not the ``update_cache``
            makecache (metadata is refreshed for every package). Command-scoping only:
            presence stays fact-based, so an already-installed package is never
            reinstalled just because ``exclude`` is set. Prefer tuples when building
            requests via ``op()``, since ``OperationRequest`` kwargs must stay hashable. Defaults to
            None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    rpm -q --whatprovides
    dnf update
    dnf clean all
    dnf -y makecache
    conflicts with
    ```

    Generated dnf package commands.

    Descriptor types yielded on changes: ``DnfCleanCommand``, ``DnfMakecacheCommand``, ``DnfUpdateCommand``, ``DnfRemoveCommand``, ``DnfInstallCommand``,
      ``DnfDowngradeCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, dnf

        # Install two packages (dnf writes the root-owned rpm DB, so elevate with sudo)
        yield op(
            dnf.packages,
            name="Install baseline packages",
            packages=("htop", "tree"),
            sudo=True,
        )

        # Remove packages  ->  dnf remove -y htop
        yield op(
            dnf.packages,
            name="Remove old packages",
            packages=("htop",),
            present=False,
            sudo=True,
        )

        # Upgrade an installed package to its latest version
        yield op(
            dnf.packages,
            name="Upgrade nginx",
            packages=("nginx",),
            latest=True,
            sudo=True,
        )

        # Pin a version range -- a wildcard pin converges on any installed 16.x
        # (Ansible's ``nodejs-16*`` glob spelling, normalized to the ``=`` form)
        yield op(
            dnf.packages,
            name="Install Node.js 16.x",
            packages=("nodejs=16.*",),
            sudo=True,
        )

        # Scope to named repos and exclude a dependency side effect
        #  ->  dnf install ... --disablerepo='*' --enablerepo=pgdg16 --exclude=python-unversioned-command
        yield op(
            dnf.packages,
            name="Install from the PGDG repo only",
            packages=("postgresql16",),
            repos=("pgdg16",),
            exclude=("python-unversioned-command",),
            sudo=True,
        )

        # Install a package whose dependency closure collides with the host's
        # audio stack -- ``--allowerasing`` lets dnf swap the conflicting
        # provider instead of aborting the transaction (the EL9 flatpak case:
        # its closure pulls both pulseaudio-daemon and pipewire-pulseaudio)
        yield op(
            dnf.packages,
            name="Install flatpak (EL9 audio-stack conflict)",
            packages=("flatpak",),
            allowerasing=True,
            sudo=True,
        )

        # A virtual provide counts as installed: on EPEL9 ``clamav-update`` and
        # ``clamav-scanner-systemd`` are carried by ``clamav-freshclam`` and
        # ``clamd``, so this reports no change once those packages are installed
        yield op(
            dnf.packages,
            name="Install ClamAV (upstream's EL package names)",
            packages=(
                "clamav",
                "clamav-update",
                "clamav-scanner-systemd",
                "clamav-data",
            ),
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`DnfPackages`][reemote.modules.dnf.dnf.DnfPackages], [`RpmProvides`][reemote.modules.dnf.dnf.RpmProvides], [`DnfUpgradable`][reemote.modules.dnf.dnf.DnfUpgradable].
        Early-return gates skip yielding when ``name in versions_by_name`` or ``version is None`` or ``version is not None`` holds,
          leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``DnfCleanCommand`` then ``DnfMakecacheCommand`` then ``DnfUpdateCommand``
          then ``DnfRemoveCommand`` then ``DnfInstallCommand`` then ``DnfDowngradeCommand``) and their ``shell()``/``transfer()`` methods
          render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # ``dnf.packages``: install, remove and update packages.
    #
    # ``clean``, ``update`` and ``update_cache`` are stateless (always yield,
    # like the other non-idempotent operations), in that order -- clean wipes
    # the cache, ``update_cache`` refreshes it, then ``update`` performs the
    # full system upgrade -- so a subsequent install/remove resolves against
    # whatever metadata the caller asked for. The ``DnfPackages`` fact reports
    # each name's installed versions, so the comparison is version-aware (the
    # ``apt.packages`` precedent): a pinned ``<pkg>=<version>`` is present
    # only when an installed version satisfies the pin -- verbatim for a
    # literal pin, or by ``fnmatch`` for a wildcard pin such as
    # ``nodejs=16.*`` (Ansible's ``nodejs-16*`` glob spelling, issue #80), so
    # "any 16.x" converges instead of reinstalling every run; and ``latest``
    # upgrades only installed, unpinned names with a pending ``DnfUpgradable``
    # entry, making a converged host a no-op (the ``AptUpgradable`` pattern).
    # ``allow_downgrade`` decides what a version mismatch
    # does when ``present=True``: with it, a pinned package whose name is
    # installed at a different version routes to ``DnfDowngradeCommand``
    # (``dnf downgrade --allowerasing``) instead of ``DnfInstallCommand``,
    # since ``dnf install`` alone refuses to cross that boundary; without it,
    # the mismatch is treated exactly like a missing name and left for dnf's
    # own default behavior to reject. ``repos`` scopes the
    # install/downgrade/remove this operation yields to named repos
    # (``--disablerepo='*' --enablerepo=<id>``), reusing the ``_repo_scope_args``
    # the cache descriptors render -- a first-class alternative to smuggling the
    # same flags through ``extra_install_args``/``extra_uninstall_args``.
    # ``disable_repos`` is the *bare* per-id counterpart (one
    # ``--disablerepo=<id>`` per name, no ``--disablerepo='*'``), so Ansible's
    # ``disablerepo: appstream`` -- "every repo except this one" -- is
    # first-class rather than smuggled through ``extra_install_args``; it
    # also threads into the ``update_cache`` makecache so the refresh skips
    # the same repos the transaction does. ``enable_repos`` is the additive
    # mirror (one bare ``--enablerepo=<id>`` per name, no ``--disablerepo='*'``),
    # so Ansible's ``enablerepo: <id>`` -- "these repos too, alongside every
    # enabled one" -- is first-class rather than smuggled through
    # ``extra_install_args``; it rides the same commands and the makecache,
    # rendered after ``disable_repos`` so a name in both bare lists ends up
    # enabled. ``exclude`` is the transaction
    # filter (one ``--exclude=<pkg>`` per name, Ansible's ``yum: exclude=``):
    # it rides the install/downgrade/update commands -- including the
    # ``update=True`` full upgrade and the ``latest`` upgrades -- but not the
    # remove or the makecache, and like the repo scopes it is command-scoping
    # only, never forcing a change on an already-present package. ``allowerasing``
    # is the one *destructive* transaction knob (``--allowerasing`` on the
    # install, Ansible's ``yum: allowerasing``): it does not widen or narrow what
    # is requested, it authorizes dnf to erase a conflicting package to reach it,
    # which is how a closure with mutually conflicting members -- the EL9
    # ``flatpak`` pull of both ``pulseaudio-daemon`` and ``pipewire-pulseaudio``
    # -- converges instead of dying in depsolve. Like the others it is opt-in and
    # presence-blind: the fact gate still decides whether a command is emitted.
    # ``kwargs`` absorbs any further keyword arguments (any further global arguments
    # are meta-parameters handled by ``op()`` here).
    #
    # Presence is a names-only test against ``DnfPackages``, while dnf itself
    # resolves an install spec against ``Provides:`` -- so a requested name that
    # survives only as a virtual provide used to be invisible to the gate (issue
    # #76). Such a spec is now settled by the ``RpmProvides`` read, issued only
    # for the names the index misses, and the removal direction hands dnf the
    # provider's real name.
    reasons: list[str] = []

    if clean:
        ctx.changed = True
        reasons.append("dnf clean")
        yield DnfCleanCommand()

    # ``update_cache`` is scoped by the same ``repos``/``disable_repos``/
    # ``enable_repos`` as the transaction that follows, so the refresh and
    # the install agree on which repos are in play. Yielded ahead of
    # ``update`` so a full system upgrade sees fresh metadata too.
    scoped = _normalize_repos(repos)
    scoped_disable = _normalize_repos(disable_repos)
    scoped_enable = _normalize_repos(enable_repos)
    excluded = _normalize_repos(exclude)
    if update_cache:
        ctx.changed = True
        reasons.append("dnf makecache")
        yield DnfMakecacheCommand(
            repos=scoped, disable_repos=scoped_disable, enable_repos=scoped_enable
        )

    if update:
        ctx.changed = True
        reasons.append("dnf update")
        yield DnfUpdateCommand(exclude=excluded)

    # Normalize: accept a bare string, a list, or None.
    if packages is None:
        requested: tuple[str, ...] = ()
    elif isinstance(packages, str):
        requested = (packages,)
    else:
        requested = tuple(packages)

    if requested:
        installed = await ctx.facts.get(DnfPackages)
        versions_by_name = {entry["name"]: entry["versions"] for entry in installed}

        def name_hit(package: str) -> bool:
            """Whether the names-only ``DnfPackages`` index settles ``package``."""
            name, version = _split_version(package)
            versions = versions_by_name.get(name)
            return versions is not None and (
                version is None or _pin_satisfied_by_any(version, versions)
            )

        # Virtual-provides fallback (issue #76): ``rpm -qa`` reports real RPM
        # names only, while dnf resolves an install spec against ``Provides:``.
        # A renamed distro subpackage that survives only as a provide --
        # EPEL9's ``clamav-update`` (carried by ``clamav-freshclam``) and
        # ``clamav-scanner-systemd`` (carried by ``clamd``) -- is therefore
        # absent from that index although the host satisfies it, which kept
        # ``present`` requests from ever converging (and re-fired their
        # handlers) and made ``absent`` a silent no-op. Only the residual
        # misses are resolved, so a host that already carries every requested
        # name costs no extra query; a capability nothing provides stays
        # unresolved, leaving the spec in the request for dnf itself to
        # report rather than silently dropping it.
        missed = tuple(
            dict.fromkeys(
                _split_version(package)[0]
                for package in requested
                if not name_hit(package)
            )
        )
        providers_by_capability: dict[str, list[RpmProvide]] = {}
        if missed:
            for row in await ctx.facts.get(RpmProvides, missed):
                providers_by_capability.setdefault(row["capability"], []).append(row)

        def is_installed(package: str) -> bool:
            name, version = _split_version(package)
            if name in versions_by_name:
                return version is None or _pin_satisfied_by_any(
                    version, versions_by_name[name]
                )
            providers = providers_by_capability.get(name, ())
            if version is None:
                return bool(providers)
            # A pinned virtual spec pins the *capability's* version, which rpm
            # records as the providing package's ``VERSION-RELEASE`` (the
            # ``RpmPackage`` spelling); a wildcard pin matches it the same
            # ``fnmatch`` way a real name's version is matched (issue #80).
            return any(_pin_satisfied_by(version, entry["version"]) for entry in providers)

        def removal_specs(package: str) -> tuple[str, ...]:
            """The names to hand ``dnf remove`` for a settled package.

            A real name is removed under the requested spelling (pin
            included); a virtual one under its provider's real name, since the
            provider is the package dnf would erase. Order-stable and
            de-duplicated by the caller, so two capabilities carried by one
            package yield one removal.
            """
            name, version = _split_version(package)
            if name in versions_by_name:
                return (package,)
            return tuple(
                f"{entry['name']}={version}" if version is not None else entry["name"]
                for entry in providers_by_capability.get(name, ())
                if version is None or _pin_satisfied_by(version, entry["version"])
            )

        def upgrade_names(package: str) -> tuple[str, ...]:
            """The real package names an installed, unpinned request can upgrade.

            ``DnfUpgradable`` is keyed by RPM package name, so a virtual request
            must be resolved through its installed providers before it can be
            intersected with pending upgrades. De-duplicate providers because
            two requested capabilities may be carried by the same package.
            """
            name, version = _split_version(package)
            if version is not None:
                return ()
            if name in versions_by_name:
                return (name,)
            return tuple(
                dict.fromkeys(
                    entry["name"] for entry in providers_by_capability.get(name, ())
                )
            )

        if present:
            to_install = tuple(pkg for pkg in requested if not is_installed(pkg))
            # ``latest``: intersect installed, unpinned requests with the
            # pending-upgrade fact. Reading it only when candidates exist keeps
            # ordinary presence checks from paying for a repository query.
            to_upgrade: tuple[str, ...] = ()
            candidates: dict[str, str] = {}
            if latest:
                installed_unpinned = tuple(
                    pkg
                    for pkg in requested
                    if _split_version(pkg)[1] is None and is_installed(pkg)
                )
                if installed_unpinned:
                    candidates = {
                        entry["name"]: entry["candidate"]
                        for entry in await ctx.facts.get(DnfUpgradable)
                    }
                    to_upgrade = tuple(
                        dict.fromkeys(
                            name
                            for pkg in installed_unpinned
                            for name in upgrade_names(pkg)
                            if name in candidates
                            and not any(
                                fnmatchcase(name, pattern) for pattern in excluded
                            )
                        )
                    )
            if to_install:
                ctx.changed = True
                # ``allow_downgrade``: a pinned package whose *name* is already
                # installed (but at a different version, so ``is_installed``
                # returned False) needs dnf's dedicated downgrade verb; a name
                # that is not installed at all has nothing to downgrade from
                # and stays a plain install.
                if allow_downgrade:
                    to_downgrade = tuple(
                        pkg
                        for pkg in to_install
                        if _split_version(pkg)[0] in versions_by_name
                    )
                    to_fresh_install = tuple(
                        pkg
                        for pkg in to_install
                        if _split_version(pkg)[0] not in versions_by_name
                    )
                else:
                    to_downgrade = ()
                    to_fresh_install = to_install
                if to_fresh_install:
                    reasons.append(f"{len(to_fresh_install)} package(s) to install")
                    yield DnfInstallCommand(
                        packages=to_fresh_install,
                        nobest=nobest,
                        allowerasing=allowerasing,
                        extra_args=extra_install_args,
                        repos=scoped,
                        disable_repos=scoped_disable,
                        enable_repos=scoped_enable,
                        exclude=excluded,
                    )
                if to_downgrade:
                    reasons.append(f"{len(to_downgrade)} package(s) to downgrade")
                    yield DnfDowngradeCommand(
                        packages=to_downgrade,
                        nobest=nobest,
                        extra_args=extra_install_args,
                        repos=scoped,
                        disable_repos=scoped_disable,
                        enable_repos=scoped_enable,
                        exclude=excluded,
                    )
            if to_upgrade:
                ctx.changed = True
                jumps = ", ".join(
                    f"{pkg} -> {candidates[pkg]}" for pkg in to_upgrade
                )
                reasons.append(f"{len(to_upgrade)} package(s) to upgrade ({jumps})")
                yield DnfUpdateCommand(packages=to_upgrade, exclude=excluded)
            if not to_install and not to_upgrade:
                reasons.append("all packages present")
        else:
            to_remove = tuple(
                dict.fromkeys(
                    spec
                    for package in requested
                    if is_installed(package)
                    for spec in removal_specs(package)
                )
            )
            if to_remove:
                ctx.changed = True
                reasons.append(f"{len(to_remove)} package(s) to remove")
                yield DnfRemoveCommand(
                    packages=to_remove,
                    extra_args=extra_uninstall_args,
                    repos=scoped,
                    disable_repos=scoped_disable,
                    enable_repos=scoped_enable,
                )
            else:
                reasons.append("no packages to remove")
    elif not reasons:
        reasons.append("no packages requested")

    ctx.reason = "; ".join(reasons)


# --- dnf.update --------------------------------------------------------------


async def update(ctx: OpContext, **kwargs: Any) -> AsyncGenerator[Command]:
    """Update every dnf package on the host.

    Args:
        ctx (OpContext): Execution context for the operation.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The dnf update command, always (the operation is stateless).

    Descriptor types yielded on changes: ``DnfUpdateCommand``.

    Examples:

        ```python
        from reemote import op, dnf

        # Upgrade every package on the host (stateless: always runs, needs root)
        yield op(dnf.update, name="Full system update", sudo=True)
        ```

    Note: Implementation details
        ``ctx.reason`` explains no-op or change decisions (for example ``dnf update``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``DnfUpdateCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # ``dnf.update``: upgrade every package.
    #
    # This is **non-idempotent**: it reads no
    # fact, so it always reports a change and yields one bare
    # ``DnfUpdateCommand`` (rendering ``dnf update -y``) on every run. The
    # stateless full-system verb is deliberate; callers that need convergence
    # use ``dnf.packages(latest=True)``, which gates named upgrades on
    # ``DnfUpgradable``. Updating the whole system needs root, so flag the request
    # ``sudo=True`` (or ``su=True``). ``**kwargs`` absorbs any further global
    # arguments (``op()`` already strips ``name``/``sudo``/``su``).
    ctx.changed = True
    ctx.reason = "dnf update"
    yield DnfUpdateCommand()


# --- dnf.repo ----------------------------------------------------------------

#: Directory dnf/yum reads ``.repo`` files from (the usual
#: ``repo_directory`` default).
_REPO_DIRECTORY = "/etc/yum.repos.d/"


def _repo_spool_path(dest: str) -> str:
    """The deterministic ``/tmp`` spool *file* path [`dnf.repo`][reemote.modules.dnf.dnf.repo] uploads to.

    Derived from the managed ``.repo`` file's sha1 ([`apt.repo`][reemote.modules.apt.apt.repo]'s ``_repo_spool_path``, itself [`files.install`][reemote.modules.files.files.install]'s
      ``_install_spool_path`` pattern) so two repository writes naming different files in one deploy
      never clobber each other's spool, while the same ``dest`` always yields the same
      name in both phases -- the request sequence stays deterministic. The generated
      text is spooled to a fixed ``repo`` file inside that directory rather than at the
      top level of ``/tmp``, and the elevated install ``rm -rf``s the whole directory
      afterwards, so no leftover lands in ``/tmp``. The name avoids *collisions*, not a
      hostile local user: it is predictable, so on a multi-tenant host the ``/tmp``
      spool is still a symlink-race exposure (the trade-off every spool-and-install
      operation here makes).

    Args:
        dest (str): The ``dest`` parameter.
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-dnf-repo-{digest}/repo"


@dataclass(frozen=True)
class DnfRepoUploadCommand(TransferCommand):
    """Spool the generated ``.repo`` content to a ``/tmp`` path on the target.

    The first half of [`dnf.repo`][reemote.modules.dnf.dnf.repo]'s write direction and a *non-shell* descriptor: it
      copies the content over the connection's scp channel via ``Host.upload_file`` rather than
      running shell text, so it has no ``shell()`` and its loggable form is the ``__str__``
      rendering ``command_shell`` falls back to. Like ``AptSourcesFileUploadCommand`` the content is not a caller-supplied
      stream but the repo text the operation itself generates, so the field is a plain
      ``str`` -- hashable and identical across phases -- wrapped in a fresh ``io.BytesIO`` only
      at transfer time. The copy rides as the login user (transfers are unprivileged, so
      the request's ``sudo`` does not apply to it), which is why the spool path is
      world-writable ``/tmp`` rather than the root-owned ``yum.repos.d`` directory.

    Yielded by [`repo`][reemote.modules.dnf.dnf.repo] when a change is planned.

    Dataclass fields: ``content``, ``dest``.
    """

    content: str  # the .repo text the operation generated
    dest: str  # spool path on the target host

    def __str__(self) -> str:
        return f"scp <repo file> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        # scp does not create parent directories, and the spool now lives
        # inside a sha1-derived /tmp directory rather than at the top level,
        # so mkdir -p it first. Unprivileged: /tmp is world-writable, so the
        # login user can create the directory, and a transfer never elevates.
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class DnfRepoInstallCommand(Command):
    """Install the spooled ``.repo`` file, then remove the spool file.

    The second half of [`dnf.repo`][reemote.modules.dnf.dnf.repo]'s write direction and the elevated one: writing under
      ``/etc/yum.repos.d/`` needs root, so the request is flagged ``sudo=True`` and the whole sequence is
      wrapped in ``sh -c`` -- a bare ``sudo`` prefix would elevate only the first command
      of the ``&&`` chain and leave the cleanup running as the login user, whereas
      ``sudo sh -c '...'`` runs every step as root, which can always remove the login-user spool
      file. The sequence creates the destination directory, copies the spooled content
      over the target file, chmods it to ``mode`` (``0644`` by default -- the mode a
      [`files.put`][reemote.modules.files.files.put]-style route would use; [`dnf.repo`][reemote.modules.dnf.dnf.repo] tightens it to ``0600`` when the content
      carries a ``proxy_password``) and removes the spool file -- the ``AptSourcesFileInstallCommand`` pattern. All paths
      are shell-quoted.

    Yielded by [`repo`][reemote.modules.dnf.dnf.repo] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``dest``, ``mode``.
    """

    spool: str  # where DnfRepoUploadCommand wrote the content
    dest: str  # the /etc/yum.repos.d/<src>.repo path
    mode: str = "0644"  # octal-digit text, as the chmod argument

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        # The spool file lives inside a sha1-derived /tmp directory; remove
        # the whole directory so no leftover lands in /tmp.
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        dest = shlex.quote(self.dest)
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        inner = (
            f"mkdir -p {parent} && "
            f"cp {spool} {dest} && "
            f"chmod {self.mode} {dest} && rm -rf {spool_dir}"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class DnfRepoRemoveCommand(Command):
    """``rm -f <path>``: delete a ``.repo`` file.

    The removal mutation ``dnf.repo(present=False)`` yields, only when the [`DnfRepoFile`][reemote.modules.dnf.dnf.DnfRepoFile] fact reports the file
      present. ``rm -f`` tolerates an absent path, and deleting under ``yum.repos.d`` needs root,
      so flag the request ``sudo=True`` (or ``su=True``). The path is shell-quoted.

    Yielded by [`repo`][reemote.modules.dnf.dnf.repo] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return f"rm -f {shlex.quote(self.path)}"


async def repo(
    ctx: OpContext,
    src: str,
    present: bool = True,
    baseurl: str | None = None,
    description: str | None = None,
    enabled: bool = True,
    gpgcheck: bool = True,
    gpgkey: str | None = None,
    includepkgs: str | None = None,
    repo_gpgcheck: bool | None = None,
    module_hotfixes: bool | None = None,
    priority: int | str | None = None,
    skip_if_unavailable: bool | None = None,
    proxy: str | None = None,
    proxy_username: str | None = None,
    proxy_password: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add/remove/update a dnf repository ``.repo`` file.

    Args:
        ctx (OpContext): Execution context for the operation.
        src (str): The repository name; the file is ``/etc/yum.repos.d/<src>.repo`` and ``<src>`` is its
            ``[section]`` id.
        present (bool, optional): Whether the ``.repo`` file should exist. Defaults to
            True.
        baseurl (str | None, optional): The repository's ``baseurl``; required when
            ``present=True``. Defaults to None.
        description (str | None, optional): The ``name=`` line. Defaults to None.
        enabled (bool, optional): Whether the repo is ``enabled=1`` (else ``enabled=0``).
            Defaults to True.
        gpgcheck (bool, optional): Whether to set ``gpgcheck=1`` (else ``gpgcheck=0``) --
            signature checking of the repo's *packages*. Defaults to True.
        gpgkey (str | None, optional): The ``gpgkey=`` value; each whitespace-separated
            token must be a URL or an absolute path. Defaults to None.
        includepkgs (str | None, optional): The ``includepkgs=`` value -- a space-separated
            list of package names/globs the repo may supply (e.g. ``datadog-agent``), so it cannot
            provide system packages. Defaults to None.
        repo_gpgcheck (bool | None, optional): The ``repo_gpgcheck=`` value -- signature
            checking of the repo's *metadata*, distinct from ``gpgcheck``. Defaults to None.
        module_hotfixes (bool | None, optional): The ``module_hotfixes=`` value -- when on, the
            modular solver does not filter this repo's packages against enabled module
            streams (dnf >= 4.2.19), which is why packagecloud emits the line in every
            repo file it generates. Defaults to None.
        priority (int | str | None, optional): The ``priority=`` value -- a repository
            priority read by ``dnf-plugin-priorities``; must be a non-negative integer (a ``str`` is
            accepted only when it is all ASCII digits). Defaults to None.
        skip_if_unavailable (bool | None, optional): The ``skip_if_unavailable=`` value -- when on,
            dnf skips this repo instead of failing the whole transaction if its metadata
            cannot be downloaded. This is what keeps a third-party repo (whose tree may
            not publish the host's ``$releasever``/``$basearch``) from breaking every unrelated
            install. Defaults to None.
        proxy (str | None, optional): The ``proxy=`` value -- a proxy URL, or ``_none_``
            to disable a proxy inherited from ``dnf.conf``. Defaults to None.
        proxy_username (str | None, optional): The ``proxy_username=`` value. Defaults to None.
        proxy_password (str | None, optional): The ``proxy_password=`` value. When set, the file
            is installed ``0600`` instead of ``0644`` so the password is not
            world-readable. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated dnf repository file commands.

    Descriptor types yielded on changes: ``DnfRepoUploadCommand``, ``DnfRepoInstallCommand``, ``DnfRepoRemoveCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, dnf

        # Add/construct a .repo file under /etc/yum.repos.d (writes as root, so elevate)
        yield op(
            dnf.repo,
            name="Add the PGDG repo",
            src="pgdg16",
            baseurl="https://download.postgresql.org/pub/repos/yum/16/redhat/rhel-$releasever-$basearch",
            description="PostgreSQL 16",
            gpgkey="https://download.postgresql.org/pub/repos/yum/RPM-GPG-KEY-PGDG",
            sudo=True,
        )

        # Add a packagecloud-style repo: module_hotfixes stops the modular
        # solver filtering the repo's packages, and priority orders it
        # against the other repos (both lines are omitted when unset)
        yield op(
            dnf.repo,
            name="Add the Varnish packagecloud.io yum repo",
            src="varnishcache_varnish76",
            baseurl="https://packagecloud.io/varnishcache/varnish76/el/9/$basearch",
            description="Varnish Cache packagecloud.io repository.",
            gpgkey="https://packagecloud.io/varnishcache/varnish76/gpgkey",
            repo_gpgcheck=False,
            module_hotfixes=True,
            priority=99,
            sudo=True,
        )

        # Remove the .repo file  ->  rm -f /etc/yum.repos.d/pgdg16.repo
        yield op(
            dnf.repo,
            name="Remove the PGDG repo",
            src="pgdg16",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`DnfRepoFile`][reemote.modules.dnf.dnf.DnfRepoFile].
        Early-return gates skip yielding when ``not present`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``DnfRepoUploadCommand`` then ``DnfRepoInstallCommand`` then ``DnfRepoRemoveCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # ``dnf.repo``: add, remove or update a repository file.
    #
    # The ``present`` case constructs the file content and writes it only when
    # it differs from what is already there (``DnfRepoFile``), so re-running is
    # a no-op; ``present=False`` removes the file when it exists. The write
    # yields *two* descriptors from the one request -- a
    # ``DnfRepoUploadCommand`` transfer spooling the generated text to a
    # ``/tmp`` path over scp, then a ``DnfRepoInstallCommand`` running the
    # elevated install: create the directory, copy the file, chmod it
    # (``0644``, the fixed default mode, or ``0600`` with a ``proxy_password``)
    # and remove the spool (the ``apt.sources_file``
    # pattern, replacing a ``files.put`` delegation -- reemote's
    # transfers are unprivileged scp and namespaces never reuse each other's
    # operations). Writing needs root -- ``/etc/yum.repos.d`` is root-owned --
    # so flag the request ``sudo=True`` (or ``su=True``); the transfer stays
    # unprivileged regardless.
    #
    # A URL ``src`` -- downloading a remote ``.repo`` file -- is
    # deliberately dropped: ``dnf.repo`` *constructs* the file from its
    # arguments, so a ``src`` with a URL scheme raises ``ValueError``. So does a
    # ``present`` request with no ``baseurl`` (there is nothing to construct the
    # file from), a ``gpgkey`` token that is neither a URL nor an absolute path,
    # a ``proxy`` that is neither a URL nor dnf's ``_none_`` disable token,
    # and a ``priority`` that is not a non-negative integer.
    # To place a vendor's ``.repo`` straight from a URL, use ``files.download_url``.
    # ``**kwargs`` absorbs any further global arguments (``op()`` already strips
    # ``name``/``sudo``/``su``).
    #
    # ``includepkgs``, ``repo_gpgcheck``, the ``proxy*`` options and the
    # packagecloud pair ``module_hotfixes``/``priority`` are a
    # reemote extension (a baseline ``dnf.repo`` has none of them),
    # mirroring the ansible-datadog and varnish roles' ``yum_repository``
    # fields. ``skip_if_unavailable`` (issue #107) is the same kind of
    # extension: a third-party repo whose ``$releasever``/``$basearch`` tree
    # does not exist makes dnf fail the *whole* transaction, poisoning every
    # later unrelated install, so the line lets the repo be skipped instead. Each is
    # omitted from the file when None, so a request that sets none of them
    # constructs exactly the baseline content and stays a no-op against
    # a file an older release wrote. They append in a fixed order after
    # ``gpgkey`` so the content -- and thus the idempotence compare -- stays
    # deterministic. A ``proxy_password`` installs the file ``0600`` rather
    # than ``0644``; like ``files.install``, idempotence is content-only, so a
    # mode-only drift does not re-install. ``module_hotfixes`` and ``priority``
    # (issue #84) append after the datadog block, so a request that sets
    # neither keeps constructing exactly the older content.
    if urlparse(src).scheme:
        raise ValueError(
            "dnf.repo does not support a URL src (it constructs the file from "
            "its arguments; use files.download_url to place a URL .repo); pass a "
            f"repository name and baseurl instead, got: {src}"
        )

    path = f"{_REPO_DIRECTORY}{src}.repo"
    current = await ctx.facts.get(DnfRepoFile, path)

    if not present:
        if current is None:
            ctx.reason = f"repo file already absent ({path})"
        else:
            ctx.changed = True
            ctx.reason = f"repo file {path} present, will remove"
            yield DnfRepoRemoveCommand(path=path)
        return

    if baseurl is None:
        raise ValueError(
            "dnf.repo requires baseurl when present=True and src is a "
            "repository name (there is otherwise nothing to write)"
        )

    if gpgkey:
        for token in gpgkey.split():
            if not urlparse(token).scheme and not token.startswith("/"):
                raise ValueError(
                    f"gpgkey must be a valid URL or an absolute path, got: {token}"
                )

    if proxy is not None and proxy != "_none_" and not urlparse(proxy).scheme:
        raise ValueError(f"proxy must be a URL or '_none_', got: {proxy}")

    prio: str | None = None
    if priority is not None:
        prio = str(priority)
        if not (prio.isascii() and prio.isdigit()):
            raise ValueError(
                f"priority must be a non-negative integer, got: {priority!r}"
            )

    lines = [
        f"[{src}]",
        f"name={description or src}",
        f"baseurl={baseurl}",
        f"enabled={1 if enabled else 0}",
        f"gpgcheck={1 if gpgcheck else 0}",
    ]
    if gpgkey:
        lines.append(f"gpgkey={gpgkey}")
    if repo_gpgcheck is not None:
        lines.append(f"repo_gpgcheck={1 if repo_gpgcheck else 0}")
    if includepkgs:
        lines.append(f"includepkgs={includepkgs}")
    if proxy is not None:
        lines.append(f"proxy={proxy}")
    if proxy_username is not None:
        lines.append(f"proxy_username={proxy_username}")
    if proxy_password is not None:
        lines.append(f"proxy_password={proxy_password}")
    if module_hotfixes is not None:
        lines.append(f"module_hotfixes={1 if module_hotfixes else 0}")
    if prio is not None:
        lines.append(f"priority={prio}")
    if skip_if_unavailable is not None:
        lines.append(f"skip_if_unavailable={1 if skip_if_unavailable else 0}")
    lines.append("")  # trailing newline, matching the constructed file
    content = "\n".join(lines)
    mode = "0600" if proxy_password is not None else "0644"

    if current == content:
        ctx.reason = f"repo file already up to date ({path})"
    else:
        ctx.changed = True
        ctx.reason = f"repo file {path} missing or differs from the desired content"
        spool = _repo_spool_path(path)
        yield DnfRepoUploadCommand(content=content, dest=spool)
        yield DnfRepoInstallCommand(spool=spool, dest=path, mode=mode)


# --- dnf.makecache / dnf.clean ------------------------------------------------

#: The cache kinds ``dnf clean`` accepts (dnf's own subcommand arguments).
_CLEAN_KINDS = ("all", "metadata", "packages", "dbcache", "expire-cache")


@dataclass(frozen=True)
class DnfMakecacheCommand(Command):
    """``dnf -y makecache``: download/refresh repository metadata, optionally scoped to ``repos`` with
      ``--disablerepo='*' --enablerepo=<id>`` flags (the ansible-datadog role's repo-scoped cache refresh), bare ``--disablerepo=<id>``
      flags from ``disable_repos`` (the role's ``disablerepo: appstream`` shape) and/or bare ``--enablerepo=<id>`` flags from
      ``enable_repos`` (the additive mirror, Ansible's ``enablerepo`` shape) -- the latter two also
      reached from ``dnf.packages(update_cache=True, ...)``. Never upgrades a package -- unlike ``DnfUpdateCommand`` -- and never
      touches another repo's cache when scoped.

    Yielded by [`packages`][reemote.modules.dnf.dnf.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``repos``, ``disable_repos``, ``enable_repos``.
    """

    repos: tuple[str, ...] = ()
    disable_repos: tuple[str, ...] = ()
    enable_repos: tuple[str, ...] = ()

    def shell(self) -> str:
        return f"dnf -y makecache{_repo_scope_args(self.repos, self.disable_repos, self.enable_repos)}"


async def makecache(
    ctx: OpContext,
    repos: str | list[str] | tuple[str, ...] | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Download/refresh dnf repository metadata, optionally scoped to repos.

    Args:
        ctx (OpContext): Execution context for the operation.
        repos (str | list[str] | tuple[str, ...] | None, optional): Repository ids
            to scope the refresh to (``--disablerepo='*'`` plus one ``--enablerepo`` per id). Prefer tuples
            when building requests via ``op()``, since ``OperationRequest`` kwargs must stay hashable.
            Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The makecache command, always (the operation is stateless).

    Descriptor types yielded on changes: ``DnfMakecacheCommand``.

    Examples:

        ```python
        from reemote import op, dnf

        # Refresh metadata for every enabled repo (stateless, needs root)
        yield op(dnf.makecache, name="Refresh dnf metadata", sudo=True)

        # Scope the refresh to named repos
        #  ->  dnf -y makecache --disablerepo='*' --enablerepo=datadog
        yield op(
            dnf.makecache,
            name="Refresh the Datadog repo metadata",
            repos=("datadog",),
            sudo=True,
        )
        ```

    Note: Implementation details
        Descriptors are constructed in code order (``DnfMakecacheCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (there is no other makecache operation), mirroring the
    # ansible-datadog role's `dnf -y makecache --disablerepo="*"
    # --enablerepo=datadog` step: after a repo file changes, its metadata must
    # be fetched before an install can resolve packages from it (dnf's own
    # expiry would otherwise serve a stale or absent cache).
    #
    # **Non-idempotent** like ``dnf.update``: it reads no fact, always reports
    # a change and always runs -- dnf itself is cheap on a warm cache. The
    # role gates the refresh on the repo task's `changed` flag; reemote
    # cannot gate on a same-deploy write without tripping the determinism
    # guard (the fact flips between prepare and apply), so the refresh is
    # unconditional and belongs right after the ``dnf.repo`` request in the
    # same deploy. The role also marks the step ``failed_when: false``;
    # reemote keeps its fail-fast convention instead -- a failing makecache
    # raises ``CommandError`` at apply. Writing the shared metadata cache
    # needs root, so flag the request ``sudo=True`` (or ``su=True``).
    scoped = _normalize_repos(repos)
    ctx.changed = True
    ctx.reason = f"dnf makecache ({', '.join(scoped)})" if scoped else "dnf makecache"
    yield DnfMakecacheCommand(repos=scoped)


async def clean(
    ctx: OpContext,
    what: str = "all",
    repos: str | list[str] | tuple[str, ...] | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Remove dnf cached data, optionally scoped to repos.

    Args:
        ctx (OpContext): Execution context for the operation.
        what (str, optional): The cache kind to remove: ``all``, ``metadata``, ``packages``,
            ``dbcache`` or ``expire-cache``. Defaults to 'all'.
        repos (str | list[str] | tuple[str, ...] | None, optional): Repository ids
            to scope the removal to (``--disablerepo='*'`` plus one ``--enablerepo`` per id). Prefer tuples
            when building requests via ``op()``, since ``OperationRequest`` kwargs must stay hashable.
            Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The clean command, always (the operation is stateless).

    Descriptor types yielded on changes: ``DnfCleanCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.

    Examples:

        ```python
        from reemote import op, dnf

        # Wipe every kind of dnf cache  ->  dnf clean all (stateless, needs root)
        yield op(dnf.clean, name="Clear all dnf caches", sudo=True)

        # Drop one repo's metadata cache
        #  ->  dnf clean metadata --disablerepo='*' --enablerepo=datadog
        yield op(
            dnf.clean,
            name="Clear the Datadog metadata cache",
            what="metadata",
            repos=("datadog",),
            sudo=True,
        )
        ```

    Note: Implementation details
        Descriptors are constructed in code order (``DnfCleanCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A reemote original (there is no other clean operation), mirroring the
    # ansible-datadog role's `dnf clean metadata --disablerepo="*"
    # --enablerepo=datadog` step: a repo whose *content* moved (e.g. an agent
    # major-version downgrade) keeps serving stale cached metadata until it
    # is explicitly dropped -- expiry alone will not fix a downgrade.
    # ``dnf.packages(clean=True)`` cannot express this: it is an unscoped
    # ``dnf clean all`` over every repo's metadata *and* packages.
    #
    # **Non-idempotent** like ``dnf.update``/``dnf.makecache``: no fact is
    # read, the command always runs (and is itself cheap when the cache is
    # already empty). Unlike the role's ``failed_when: false`` the command is
    # fail-fast -- reemote's convention. Removing cached data needs root, so
    # flag the request ``sudo=True`` (or ``su=True``).
    if what not in _CLEAN_KINDS:
        raise ValueError(
            f"what must be one of {', '.join(_CLEAN_KINDS)}, got: {what}"
        )
    scoped = _normalize_repos(repos)
    ctx.changed = True
    ctx.reason = (
        f"dnf clean {what} ({', '.join(scoped)})" if scoped else f"dnf clean {what}"
    )
    yield DnfCleanCommand(what=what, repos=scoped)


# --- dnf.rpm -----------------------------------------------------------------


@dataclass(frozen=True)
class RpmInstallCommand(Command):
    """``rpm -i <src>``: install a ``.rpm`` file already on the target host.

    ``src`` is shell-quoted. Unlike a defensive ``ensure_rpm`` -- which, for a file it could
      not read at plan time (a URL downloaded mid-deploy), emitted a defensive ``rpm -q \\`rpm -qp <src>\\` ... || rpm -i <src>``
      runtime check -- reemote always installs with a plain ``rpm -i``: it re-materializes
      the operation at apply time against a fresh fact cache, so a ``.rpm`` created
      earlier in the same deploy (e.g. by [`files.put`][reemote.modules.files.files.put]) is read then, and the
      installed-version idempotence check applies normally. A plain command also keeps
      elevation correct -- ``sudo rpm -i <src>`` elevates the whole install, whereas a
      ``sudo``-prefixed ``|| ...`` chain would leave its fallback arm unprivileged.

    Yielded by [`rpm`][reemote.modules.dnf.dnf.rpm] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``src``.
    """

    src: str

    def shell(self) -> str:
        return f"rpm -i {shlex.quote(self.src)}"


async def rpm(
    ctx: OpContext,
    src: str,
    present: bool = True,
    package: str | None = None,
    version: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add/remove a ``.rpm`` file package.

    Args:
        ctx (OpContext): Execution context for the operation.
        src (str): Path to the ``.rpm`` file on the *target host*.
        present (bool, optional): Whether the package should be installed. Defaults
            to True.
        package (str | None, optional): The name the ``.rpm`` provides -- an
            *identity hint* used only when the file itself answers nothing (absent,
            unreadable or cleaned up), so presence falls back to the installed rpm
            database instead of the artifact. Ignored when the file is readable, which
            stays authoritative. Spelled ``package`` rather than ``name`` because ``op()``
            consumes ``name`` as the request label. Defaults to None.
        version (str | None, optional): The version the ``package`` hint pins to, rpm's
            ``VERSION-RELEASE`` compared verbatim (``8.1-1.el9``). Without it any installed version of
            ``package`` satisfies the request; with it only that version does. Requires
            ``package``. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated dnf rpm package commands.

    Descriptor types yielded on changes: ``DnfRemoveCommand``, ``RpmInstallCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, dnf

        # Install a .rpm already staged on the host (e.g. via files.download_url/files.put)
        yield op(
            dnf.rpm,
            name="Install the vendored package",
            src="/tmp/datadog-installer.x86_64.rpm",
            sudo=True,
        )

        # Remove the package the .rpm names  ->  dnf remove -y <name>
        yield op(
            dnf.rpm,
            name="Remove the vendored package",
            src="/tmp/datadog-installer.x86_64.rpm",
            present=False,
            sudo=True,
        )

        # Name the package so the request still converges once the staged
        # spool is cleaned up: the installed rpm database answers.
        yield op(
            dnf.rpm,
            name="Install the vendor release package",
            src="/tmp/remi-release.rpm",
            package="remi-release",
            version="1.2-1.el9",
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`RpmPackage`][reemote.modules.dnf.dnf.RpmPackage].
        Descriptors are constructed in code order (``DnfRemoveCommand`` then ``RpmInstallCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # ``dnf.rpm``: install or remove a ``.rpm`` file package.
    #
    # ``src`` names a ``.rpm`` that already exists on the target host (upload
    # one from the controller with ``files.put`` first). The ``RpmPackage``
    # fact reads the file's ``name``/``version``, then reads the installed
    # package of that name; the package counts as present only when the
    # installed version matches the file's, so ``present=True`` installs
    # (``rpm -i``) when it does not and is otherwise a no-op, while
    # ``present=False`` removes it with ``dnf remove -y <name>`` only when that
    # exact version is installed. Installing needs root, so flag the request
    # ``sudo=True`` (or ``su=True``).
    #
    # A URL ``src`` -- downloading a remote ``.rpm`` mid-deploy -- is
    # deliberately dropped: ``dnf.rpm`` installs a *binary* package file that
    # must already be on the host, so a ``src`` with a URL scheme raises
    # ``ValueError`` (mirroring ``dnf.repo``). Stage a URL ``.rpm`` with
    # ``files.download_url`` first -- it fetches control-side and installs a
    # binary body intact (#23) -- then install from the staged path.
    #
    # What the ``package``/``version`` hint adds is Ansible's convergence
    # property across that staging boundary (issue #55, mirroring ``apt.deb``).
    # Ansible's presence test runs against the *installed package database*, so
    # ``yum: name=<url>`` converges and leaves no artifact behind; reemote reads
    # the staged file, so without a hint an artifact cleaned out of ``/tmp``
    # (a spool cleanup request, tmpreaper, an image-slimming step, a hand) left
    # the operation unable to name the package: ``present=True`` planned an
    # ``rpm -i`` on a path that is gone -- ``changed=True`` and a
    # ``CommandError`` on a host already in the desired state -- and
    # ``present=False`` silently no-opped a package that is installed. With the
    # hint the file's silence is answered by ``RpmPackage`` on the name instead,
    # the install direction reports the missing artifact honestly rather than
    # planning a command that cannot run, and the removal direction works. The
    # file stays authoritative whenever it answers, so ``package`` is a
    # fallback, never an override: an upgrade against a new file still fires.
    # ``**kwargs`` absorbs any further global arguments (``op()`` already strips
    # ``name``/``sudo``/``su``).
    if urlparse(src).scheme:
        raise ValueError(
            "dnf.rpm does not support a URL src (it installs a binary .rpm "
            "that must already be on the host); stage it with files.download_url "
            f"first, got: {src}"
        )
    if version is not None and package is None:
        raise ValueError(
            "dnf.rpm's version pins the package named by package=; pass "
            f"package= too, got version={version!r} with no package"
        )

    info = await ctx.facts.get(RpmPackage, src)

    # ``staged_absent`` marks the fallback path, where the identity came from
    # the hint and the reasons have to say so; ``wanted`` is the version the
    # installed package has to match -- the file's when it answers, the hint's
    # (or any installed version, when the hint gives none) when it does not.
    if info is not None:
        staged_absent = False
        name: str = info["name"]
        wanted: str | None = info["version"]
    elif package is not None:
        staged_absent = True
        name = package
        wanted = version
    else:
        # Neither the file nor a hint names the package, so nothing can be
        # resolved: report the honest no-op instead of planning an ``rpm -i``
        # on the absent path (issue #55). A file staged later in the same
        # deploy is still installed by the apply phase, which re-reads
        # ``RpmPackage`` against the file that exists by then.
        ctx.reason = f"rpm {src} is absent and no package= given, nothing to do"
        return

    # ``installed_name`` is set only when the wanted state already holds, so it
    # doubles as the ``exists`` flag and carries the name the removal needs.
    installed_name: str | None = None
    current = await ctx.facts.get(RpmPackage, name)
    if current is not None and (wanted is None or current["version"] == wanted):
        installed_name = name

    if present:
        if installed_name is not None:
            ctx.reason = (
                f"rpm {name} is installed (staged file {src} absent)"
                if staged_absent
                else f"rpm {src} is installed"
            )
        elif staged_absent:
            # The hint says the package is wanted and rpm's database says it is
            # not there, but the artifact to install is gone: name it rather
            # than run ``rpm -i`` on a missing path (issue #55).
            ctx.reason = (
                f"rpm {name} not installed and staged file {src} absent, "
                "cannot install"
            )
        else:
            ctx.changed = True
            ctx.reason = f"rpm {src} not installed, will install"
            yield RpmInstallCommand(src=src)
    else:
        if installed_name is not None:
            ctx.changed = True
            ctx.reason = (
                f"rpm {name} installed, will remove (staged file {src} absent)"
                if staged_absent
                else f"rpm {src} installed, will remove"
            )
            yield DnfRemoveCommand(packages=(installed_name,))
        elif staged_absent:
            ctx.reason = f"rpm {name} is not installed (staged file {src} absent)"
        else:
            ctx.reason = f"rpm {src} is not installed"


# --- dnf.key -----------------------------------------------------------------


def _key_spool_path() -> str:
    """The deterministic ``/tmp`` spool *file* path [`dnf.key`][reemote.modules.dnf.dnf.key] uploads to.

    [`dnf.key`][reemote.modules.dnf.dnf.key] imports the key into the rpm keyring rather than writing a managed file,
      so there is no destination path to derive a name from; the directory is keyed on a
      fixed constant instead, which keeps the value identical across the prepare and
      apply phases (a per-materialization temp name would diverge and trip the
      determinism guard). The stream is spooled to a fixed ``key.gpg`` file inside that
      directory rather than at the top level of ``/tmp``, and the elevated import
      ``rm -rf``s the whole directory afterwards, so no leftover lands in ``/tmp``.

    Args:
    """
    digest = hashlib.sha1(b"dnf.key").hexdigest()[:16]
    return f"/tmp/reemote-dnf-key-{digest}/key.gpg"


@dataclass(frozen=True)
class DnfKeyUploadCommand(TransferCommand):
    """Spool the GPG key stream to a ``/tmp`` path on the target host.

    The first half of [`dnf.key`][reemote.modules.dnf.dnf.key] and a *non-shell* descriptor: it copies the IO-like key
      content over the connection's scp channel via ``Host.upload_file`` rather than running shell
      text, so it has no ``shell()`` and its loggable form is the ``__str__`` rendering ``command_shell``
      falls back to. The copy rides as the login user -- transfers are unprivileged, so
      the request's ``sudo`` does not apply to it (and ``command_shell`` renders it without the
      prefix) -- which is why the spool path is world-writable ``/tmp`` rather than a
      root-owned directory. ``src`` is the IO-like object itself (never a path): ``OperationRequest``
      compares it by identity, so a deploy must pass the *same* stream object in every
      phase -- define it once (e.g. at module level), not inside the generator.

    Yielded by [`key`][reemote.modules.dnf.dnf.key] when a change is planned.

    Dataclass fields: ``src``, ``dest``.
    """

    src: IO[Any]  # IO-like GPG key content on the control machine
    dest: str  # spool path on the target host

    def __str__(self) -> str:
        return f"scp {getattr(self.src, 'name', '<stream>')} -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        # scp does not create parent directories, and the spool now lives
        # inside a sha1-derived /tmp directory rather than at the top level,
        # so mkdir -p it first. Unprivileged: /tmp is world-writable, so the
        # login user can create the directory, and a transfer never elevates.
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(self.src, self.dest)


@dataclass(frozen=True)
class DnfKeyImportCommand(Command):
    """``rpm --import`` the spooled key, then remove the spool file.

    The second half of [`dnf.key`][reemote.modules.dnf.dnf.key] and the elevated one: importing into the system rpm
      keyring needs root, so the request is flagged ``sudo=True`` and the import-and-remove is
      wrapped in ``sh -c``. A bare ``sudo rpm --import <path> && rm -rf <dir>`` would elevate only the import and leave the
      ``rm`` running as the login user, whereas ``sudo sh -c '...'`` runs both steps as root, which
      can always remove the login-user spool directory. The spool file lives inside a
      sha1-derived ``/tmp`` directory, so the cleanup removes the whole directory rather
      than the bare file. Both paths are shell-quoted.

    Yielded by [`key`][reemote.modules.dnf.dnf.key] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        quoted = shlex.quote(self.path)
        spool_dir = shlex.quote(str(PurePosixPath(self.path).parent))
        inner = f"rpm --import {quoted} && rm -rf {spool_dir}"
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class DnfKeyRemoveCommand(Command):
    """``rpm -e gpg-pubkey-<keyid>-<release>``: erase one imported key.

    The ``present=False`` half of [`dnf.key`][reemote.modules.dnf.dnf.key]. An imported key lives in the rpm database as a
      ``gpg-pubkey`` pseudo-package whose VERSION is the lowercased short key id and whose
      RELEASE is the hex creation timestamp, so removing it is a package erase, not
      keyring-file surgery. Erasing needs root, so the request is flagged ``sudo=True`` (or
      ``su=True``); this is a *single* command, so the driver's elevation prefix covers the
      whole shell and no ``sh -c`` wrapper is needed (unlike the import's ``&& rm`` chain).
      The pseudo-package name is shell-quoted as one argument.

    Yielded by [`key`][reemote.modules.dnf.dnf.key] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``keyid``, ``release``.
    """

    keyid: str
    release: str

    def shell(self) -> str:
        return f"rpm -e {shlex.quote(f'gpg-pubkey-{self.keyid}-{self.release}')}"


async def key(
    ctx: OpContext,
    src: IO[Any] | None = None,
    keyid: str | None = None,
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Import a GPG key into, or remove one from, the target's rpm keyring.

    Args:
        ctx (OpContext): Execution context for the operation.
        src (IO[Any] | None, optional): The key content as a seekable IO-like object
            on the control machine (an ``io.BytesIO``/``io.StringIO``, a file opened with ``open()``,
            ...), rewound to position 0 before it is read. Required when ``present=True``;
            rejected when ``present=False``. Defaults to None.
        keyid (str | None, optional): 8 hex digits (rpm's short key id) or 16 (the
            long form, matched by its last 8 digits), case-insensitive. Required when
            ``present=False``, naming the key to remove. Optional when ``present=True``, where it makes the
            import idempotent: a key already in the rpm keyring is not re-imported (the
            [`gpg.import_key`][reemote.modules.gpg.gpg.import_key] precedent); without it the import always runs. Defaults to None.
        present (bool, optional): ``True`` imports ``src`` into the rpm keyring;
            ``False`` removes the key ``keyid`` names from it. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The key transfer and import commands when ``present=True`` and the key is not already
      imported (always, when no ``keyid`` is given); the removal command only when ``present=False``
      and the key is in the rpm keyring.

    Descriptor types yielded on changes: ``DnfKeyUploadCommand``, ``DnfKeyImportCommand``, ``DnfKeyRemoveCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        import io

        from reemote import op, dnf

        # Define the key stream once at module level: OperationRequest compares
        # it by identity, so every phase must pass the same object.
        key_stream = io.BytesIO(open("RPM-GPG-KEY-PGDG", "rb").read())

        # Import a GPG key into the rpm keyring; keyid makes it idempotent
        # (a key already imported is skipped) and it needs root
        yield op(
            dnf.key,
            name="Import the PGDG signing key",
            src=key_stream,
            keyid="F8D4C64C",
            sudo=True,
        )

        # Remove an imported key  ->  rpm -e gpg-pubkey-<keyid>-<release>
        yield op(
            dnf.key,
            name="Remove the PGDG signing key",
            keyid="F8D4C64C",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`RpmGpgKeys`][reemote.modules.dnf.dnf.RpmGpgKeys].
        Early-return gates skip yielding when ``present`` or ``any((entry['keyid'] == wanted for entry in keys))`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``DnfKeyUploadCommand`` then ``DnfKeyImportCommand`` then ``DnfKeyRemoveCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # ``dnf.key`` -- import direction.
    #
    # The ``present=True`` direction is idempotent when ``keyid`` names the
    # key (the ``gpg.import_key`` keyid-gating precedent, Ansible's
    # ``rpm_key state=present`` parity): the same-namespace ``RpmGpgKeys``
    # fact reports the imported keys, and a matching entry short-circuits to
    # a no-op. Without ``keyid`` it stays **stateless** -- the stream's key
    # id is unknown controller-side (reading it would mean parsing OpenPGP
    # packets) -- so it always imports and always reports a change (rpm
    # itself deduplicates an already-imported key). It yields *two*
    # descriptors from the one request -- a ``DnfKeyUploadCommand`` transfer
    # that spools the stream to a ``/tmp`` path over scp, then a
    # ``DnfKeyImportCommand`` running the elevated ``rpm --import`` on that
    # spool file and removing it. Because
    # the import needs root, flag the request ``sudo=True`` (or ``su=True``);
    # the transfer stays unprivileged regardless (transfers ride the
    # connection as the login user), so the two commands of one request run at
    # different privilege levels -- the driver dispatches the transfer to scp
    # and elevates only the shell import.
    #
    # A baseline ``dnf.key`` takes a ``src`` that is a *filename or URL* the
    # target host reads directly (``rpm --import <src>``). reemote does not
    # support controller-side file locations, so ``src`` is an IO-like
    # *stream* of the key content instead, and the bytes reach the host over
    # the connection's scp channel rather than by naming a path rpm can open;
    # a ``str`` ``src`` raises ``ValueError``. ``**kwargs`` absorbs any
    # global arguments (``op()`` already strips ``name``/``sudo``/``su``).
    #
    # Removal direction -- a reemote extension (import alone would not
    # cover removal), mirroring Ansible's ``rpm_key
    # state=absent``: an imported key lives in the rpm database as a
    # ``gpg-pubkey-<keyid>-<release>`` pseudo-package, so removal is an
    # elevated ``rpm -e`` of that package. It IS idempotent -- the
    # same-namespace ``RpmGpgKeys`` fact reports which keys are imported, and
    # the erase is yielded only for a key actually present (the ``gpg.key``
    # precedent: an in-namespace fact lifts the apt.key-style
    # non-idempotence). The ``gpg`` namespace's removal operations are *not*
    # an alternative: they manage GPG keyring files, never the rpm database.
    if present:
        if src is None:
            raise ValueError(
                "dnf.key requires src (an IO stream of the key content) when "
                "present=True"
            )
        if isinstance(src, str):
            # ValueError (not TypeError) keeps dnf.key consistent with
            # dnf.repo and dnf.rpm, which also reject an unusable string
            # ``src`` with ValueError.
            raise ValueError(
                "dnf.key does not support a filename/URL src (reemote takes "
                "IO streams, not controller-side file locations); pass the "
                f"key content as an IO-like object, got: {src!r}"
            )
        if keyid and keyid.strip():
            # The keyid gate: same normalization as the removal direction --
            # rpm stores the short id lowercased, and a 16-digit long form
            # matches by its last 8 digits. Anything else matches no entry
            # and the import proceeds.
            wanted = keyid.strip().lower()
            if len(wanted) == 16:
                wanted = wanted[-8:]
            keys = await ctx.facts.get(RpmGpgKeys)
            if any(entry["keyid"] == wanted for entry in keys):
                ctx.reason = f"GPG key {wanted} already in the rpm keyring"
                return
        ctx.changed = True
        ctx.reason = f"import GPG key from {getattr(src, 'name', '<stream>')}"
        spool = _key_spool_path()
        yield DnfKeyUploadCommand(src=src, dest=spool)
        yield DnfKeyImportCommand(path=spool)
        return

    if keyid is None or not keyid.strip():
        raise ValueError("dnf.key requires keyid when present=False")
    if src is not None:
        raise ValueError(
            "dnf.key does not use src when present=False; name the key to "
            "remove with keyid instead"
        )
    # rpm stores the key id lowercased as the pseudo-package's VERSION; a
    # 16-digit long form matches by its last 8 digits (the short form rpm
    # records). Anything else simply matches no entry and plans a no-op.
    wanted = keyid.strip().lower()
    if len(wanted) == 16:
        wanted = wanted[-8:]
    keys = await ctx.facts.get(RpmGpgKeys)
    matches = [entry for entry in keys if entry["keyid"] == wanted]
    if matches:
        ctx.changed = True
        ctx.reason = f"GPG key {wanted} present in the rpm keyring, will remove"
        for entry in matches:
            yield DnfKeyRemoveCommand(keyid=entry["keyid"], release=entry["release"])
    else:
        ctx.reason = f"GPG key {wanted} not in the rpm keyring"


# --- dnf.module --------------------------------------------------------------


@dataclass(frozen=True)
class DnfModuleEnableCommand(Command):
    """``dnf module enable -y <module>:<stream>``: enable a module stream.

    ``module`` and ``stream`` are joined with ``:`` and shell-quoted as a single argument,
      so a stream name carrying shell metacharacters reaches dnf literally. Enabling a
      stream writes dnf's module state, so the request is flagged ``sudo=True`` (or ``su=True``)
      and the driver elevates it.

    Yielded by [`module`][reemote.modules.dnf.dnf.module] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``module``, ``stream``.
    """

    module: str
    stream: str

    def shell(self) -> str:
        return f"dnf module enable -y {shlex.quote(f'{self.module}:{self.stream}')}"


@dataclass(frozen=True)
class DnfModuleDisableCommand(Command):
    """``dnf module disable -y <module>``: disable a module (all its streams).

    ``module`` is shell-quoted. Disabling writes dnf's module state, so the request is
      flagged ``sudo=True`` (or ``su=True``) and the driver elevates it.

    Yielded by [`module`][reemote.modules.dnf.dnf.module] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``module``.
    """

    module: str

    def shell(self) -> str:
        return f"dnf module disable -y {shlex.quote(self.module)}"


async def module(
    ctx: OpContext,
    module: str,
    stream: str | None = None,
    enabled: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Enable/disable a dnf module stream.

    Args:
        ctx (OpContext): Execution context for the operation.
        module (str): Name of the dnf module (an application-stream family).
        stream (str | None, optional): The stream to enable; required when ``enabled=True``,
            ignored when ``enabled=False``. Defaults to None.
        enabled (bool, optional): ``True`` enables ``module:stream``; ``False`` disables the
            module, so every one of its streams becomes inactive. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated dnf module commands.

    Descriptor types yielded on changes: ``DnfModuleDisableCommand``, ``DnfModuleEnableCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, dnf

        # Enable an application-stream  ->  dnf module enable -y nodejs:18 (needs root)
        yield op(
            dnf.module,
            name="Enable the Node.js 18 stream",
            module="nodejs",
            stream="18",
            sudo=True,
        )

        # Disable a module  ->  dnf module disable -y nodejs
        yield op(
            dnf.module,
            name="Disable the Node.js module",
            module="nodejs",
            enabled=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`DnfDisabledModules`][reemote.modules.dnf.dnf.DnfDisabledModules], [`DnfEnabledModules`][reemote.modules.dnf.dnf.DnfEnabledModules].
        Early-return gates skip yielding when ``enabled`` or ``any((entry['name'] == module for entry in disabled))`` or ``current == stream`` holds,
          leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``DnfModuleDisableCommand`` then ``DnfModuleEnableCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # ``dnf.module``: enable or disable a module stream.
    #
    # ``enabled=True`` compares against ``DnfEnabledModules`` (a list of
    # ``DnfModule`` entries): when ``module`` is already enabled on exactly
    # ``stream`` the request is a no-op, otherwise it yields one ``dnf module
    # enable`` command -- so a ``module`` enabled on a *different* stream is
    # re-enabled onto the requested one. ``enabled=False`` compares against
    # ``DnfDisabledModules`` (also ``DnfModule`` entries): when ``module`` is
    # already disabled the request is a no-op, otherwise it yields one ``dnf
    # module disable`` command. Either way enabling
    # or disabling writes dnf's module state, so flag the request ``sudo=True``
    # (or ``su=True``).
    #
    # ``stream`` is required when ``enabled=True`` and a missing
    # one raises ``ValueError`` -- a house ``OperationValueError`` is
    # itself a ``ValueError`` subclass, so reemote uses the plain ``ValueError``
    # its sibling operations (``dnf.repo``/``dnf.rpm``/``dnf.key``) already raise.
    # The stream-switching caveat is inherited unchanged: ``dnf module
    # enable`` refuses to switch streams while packages from the active stream
    # are installed, so those must be removed (or the module ``dnf module
    # reset``) first -- this operation does not do that for you. ``**kwargs``
    # absorbs any further global arguments (``op()`` already strips
    # ``name``/``sudo``/``su``).
    if enabled:
        if stream is None:
            raise ValueError("stream is required when enabled=True")
        enabled_modules = await ctx.facts.get(DnfEnabledModules)
        current = next(
            (entry["stream"] for entry in enabled_modules if entry["name"] == module),
            None,
        )
        if current == stream:
            ctx.reason = f"dnf module {module}:{stream} is already enabled"
            return
        ctx.changed = True
        ctx.reason = (
            f"dnf module {module}:{stream} not enabled, will enable"
            if current is None
            else f"dnf module {module} is enabled on stream {current}, "
            f"will switch to {stream}"
        )
        yield DnfModuleEnableCommand(module=module, stream=stream)
        return

    disabled = await ctx.facts.get(DnfDisabledModules)
    if any(entry["name"] == module for entry in disabled):
        ctx.reason = f"dnf module {module} is already disabled"
        return
    ctx.changed = True
    ctx.reason = f"dnf module {module} not disabled, will disable"
    yield DnfModuleDisableCommand(module=module)


# --- dnf.group ---------------------------------------------------------------

# dnf's own ``group_package_types`` values -- which members of a group an
# install pulls in. ``dnf.group`` validates against this tuple (the
# ``_CLEAN_KINDS`` precedent above).
_GROUP_PACKAGE_TYPES = ("all", "default", "mandatory", "optional")


def _normalize_group_types(groups: str | tuple[str, ...]) -> tuple[str, ...]:
    """Normalise [`dnf.group`][reemote.modules.dnf.dnf.group]'s ``groups`` argument into a validated tuple.

    One string names a single type, a tuple several (the ``_normalize_repos`` normalisation, and
      the spelling an ``op()`` request can hash); every token is stripped, lower-cased
      and checked against ``_GROUP_PACKAGE_TYPES`` (the [`dnf.clean`][reemote.modules.dnf.dnf.clean] ``what=`` validation), since dnf rejects
      any other value of ``group_package_types``. An empty request raises too -- a bare ``--setopt=group_package_types=`` is not a
      valid transaction.

    Args:
        groups (str | tuple[str, ...]): The ``groups`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    tokens = (groups,) if isinstance(groups, str) else tuple(groups)
    kinds = tuple(token.strip().lower() for token in tokens if token.strip())
    if not kinds:
        raise ValueError("groups must name at least one package type")
    for kind in kinds:
        if kind not in _GROUP_PACKAGE_TYPES:
            raise ValueError(
                f"groups must each be one of {', '.join(_GROUP_PACKAGE_TYPES)}, "
                f"got: {kind}"
            )
    return kinds


@dataclass(frozen=True)
class DnfGroupInstallCommand(Command):
    """``dnf group install -y --setopt=group_package_types=<types> '<group>'``.

    ``group`` is shell-quoted whole because both environment and regular group names
      carry spaces (``Development Tools``, ``Server with GUI``), so a name stays one argument instead of a name
      plus stray operands. ``groups`` renders as dnf's own comma-separated ``group_package_types`` value,
      so the default ``("mandatory",)`` installs only the group's mandatory members. Installing
      writes the rpm database, so the request is flagged ``sudo=True`` (or ``su=True``) and the
      driver elevates it.

    Yielded by [`group`][reemote.modules.dnf.dnf.group] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``group``, ``groups``.
    """

    group: str
    groups: tuple[str, ...] = ("mandatory",)

    def shell(self) -> str:
        types = ",".join(self.groups)
        return (
            f"dnf group install -y --setopt=group_package_types={types} "
            f"{shlex.quote(self.group)}"
        )


@dataclass(frozen=True)
class DnfGroupRemoveCommand(Command):
    """``dnf group remove -y '<group>'``.

    ``group`` is shell-quoted whole, as in the install. dnf erases the group together
      with the packages that belong to no other installed group and were not installed
      explicitly by the user -- that is what ``dnf group remove`` means, and the subcommand takes no
      flag to switch it off: ``--remove-packages`` is dnf 5 spelling and dnf 4 fails the step with
      ``unrecognized arguments``. ``DnfGroupMarkRemoveCommand`` is the companion that keeps the packages. Removing writes the
      rpm database, so the request is flagged ``sudo=True`` (or ``su=True``) and the driver
      elevates it.

    Yielded by [`group`][reemote.modules.dnf.dnf.group] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``group``.
    """

    group: str

    def shell(self) -> str:
        return f"dnf group remove -y {shlex.quote(self.group)}"


@dataclass(frozen=True)
class DnfGroupMarkRemoveCommand(Command):
    """``dnf group mark remove -y '<group>'``.

    The record-only half of dnf 4's two group verbs: it marks the group removed and
      removes no packages at all, so a compiler set the group brought in stays
      installed. ``group`` is shell-quoted whole, as in the install. The group leaves
      ``dnf group list --installed`` -- what [`DnfGroups`][reemote.modules.dnf.dnf.DnfGroups] reads -- so the operation still converges. Marking writes
      the rpm database, so the request is flagged ``sudo=True`` (or ``su=True``) and the driver
      elevates it.

    Yielded by [`group`][reemote.modules.dnf.dnf.group] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``group``.
    """

    group: str

    def shell(self) -> str:
        return f"dnf group mark remove -y {shlex.quote(self.group)}"


async def group(
    ctx: OpContext,
    group: str,
    present: bool = True,
    groups: str | tuple[str, ...] = "mandatory",
    remove_packages: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install or remove a dnf package group.

    Args:
        ctx (OpContext): Execution context for the operation.
        group (str): The package-group name, exactly as ``dnf group list`` prints it (``"Development Tools"``,
            ``"Server with GUI"``).
        present (bool, optional): ``True`` installs the group, ``False`` removes it.
            Defaults to True.
        groups (str | tuple[str, ...], optional): Which members of the group to
            install -- ``mandatory``, ``default``, ``optional`` or ``all`` -- rendered as dnf's
            comma-separated ``group_package_types`` value. Ignored when ``present=False``. Prefer tuples when
            building requests via ``op()``, since ``OperationRequest`` kwargs must stay hashable.
            Defaults to 'mandatory'.
        remove_packages (bool, optional): With ``present=False``, how much dnf takes with the
            group -- dnf 4 splits this into two commands, so the flag selects the
            command rather than adding an argument. ``True`` (the default) runs ``dnf group remove``,
            which erases the group and the packages that came with it. ``False`` runs
            ``dnf group mark remove``, which erases only the group record and leaves every package
            installed. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    dnf group list
    dnf group remove
    ```

    The group install, remove or mark-remove command, only while the host differs from
      the wanted state.

    Descriptor types yielded on changes: ``DnfGroupMarkRemoveCommand``, ``DnfGroupInstallCommand``, ``DnfGroupRemoveCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, dnf

        # Install the group's mandatory members (needs root)
        #  ->  dnf group install -y --setopt=group_package_types=mandatory 'Development Tools'
        yield op(
            dnf.group,
            name="Install the Development Tools group",
            group="Development Tools",
            sudo=True,
        )

        # Install every member of the group  ->  ... --setopt=group_package_types=all ...
        yield op(
            dnf.group,
            name="Install the whole Container Management group",
            group="Container Management",
            groups="all",
            sudo=True,
        )

        # Remove the group and the packages it brought in (the default)
        #  ->  dnf group remove -y 'Development Tools'
        yield op(
            dnf.group,
            name="Remove the Development Tools group",
            group="Development Tools",
            present=False,
            sudo=True,
        )

        # Forget the group but keep every package installed
        #  ->  dnf group mark remove -y 'Development Tools'
        yield op(
            dnf.group,
            name="Unmark the Development Tools group",
            group="Development Tools",
            present=False,
            remove_packages=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`DnfGroups`][reemote.modules.dnf.dnf.DnfGroups].
        Early-return gates skip yielding when ``present`` or ``not any((entry['name'] == group for entry in installed))`` or ``remove_packages`` or ``any((entry['name'] == group for entry in installed))``
          holds, leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``DnfGroupMarkRemoveCommand`` then ``DnfGroupInstallCommand`` then ``DnfGroupRemoveCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # ``dnf.group``: install or remove a package group -- the operation the
    # ``DnfGroups``/``DnfAvailableGroups`` facts were added for, and the Ansible
    # ``yum: name="<Group Name>"`` shape ``dnf.packages`` cannot express. A group
    # is not a package: ``DnfPackages`` reports installed package *names* (plus
    # ``rpm -q --whatprovides`` for a virtual name), so a group never counts as
    # present there and ``dnf install`` does not resolve one either -- the request
    # re-fires on every run and then fails. This operation asks the right fact:
    # both directions compare against ``DnfGroups``, so a converged host yields no
    # command at all -- the property the group facts exist to enable.
    #
    # ``groups`` is validated ahead of the fact read (the ``dnf.module``
    # ``stream`` precedent), so a bad call raises on a converged host too.
    # Installing or removing writes the rpm database, so flag the request
    # ``sudo=True`` (or ``su=True``). Two caveats stay dnf's own: the name must be
    # the one ``dnf group list`` prints, because dnf also accepts a group *id*
    # (``development-tools``, with or without the ``@``) that the installed-names
    # fact cannot see, and an id would be re-installed every run; and a name no
    # repo carries fails at apply with ``CommandError`` rather than being
    # pre-checked against ``DnfAvailableGroups``, which would cost a second
    # listing on every install. ``**kwargs`` absorbs any further global arguments
    # (``op()`` already strips ``name``/``sudo``/``su``).
    #
    # Removal is where dnf 4 differs from a flag-shaped API: it offers two verbs,
    # not one verb plus a switch. ``dnf group remove`` always takes the group's
    # packages with it -- only the ones no other installed group needs and that
    # the user never installed explicitly, which is why a hand-installed toolchain
    # can survive the erase -- and ``dnf group mark remove`` drops the record and
    # keeps every package. ``remove_packages`` therefore selects the descriptor
    # instead of appending an argument: rendering ``--remove-packages`` asks dnf 4
    # for a dnf 5 option and fails the whole step.
    if present:
        types = _normalize_group_types(groups)
    installed = await ctx.facts.get(DnfGroups)
    if present:
        if any(entry["name"] == group for entry in installed):
            ctx.reason = f"dnf group {group} is already installed"
            return
        ctx.changed = True
        ctx.reason = f"dnf group {group} not installed, will install"
        yield DnfGroupInstallCommand(group=group, groups=types)
        return
    if not any(entry["name"] == group for entry in installed):
        ctx.reason = f"dnf group {group} is not installed"
        return
    ctx.changed = True
    if remove_packages:
        ctx.reason = f"dnf group {group} installed, will remove"
        yield DnfGroupRemoveCommand(group=group)
        return
    ctx.reason = (
        f"dnf group {group} installed, will mark removed (packages stay installed)"
    )
    yield DnfGroupMarkRemoveCommand(group=group)


__all__ = [
    "DnfAvailableGroups",
    "DnfCleanCommand",
    "DnfDisabledModules",
    "DnfEnabledModules",
    "DnfGroup",
    "DnfGroupInstallCommand",
    "DnfGroupMarkRemoveCommand",
    "DnfGroupRemoveCommand",
    "DnfGroups",
    "DnfInstallCommand",
    "DnfInstalledModules",
    "DnfKeyImportCommand",
    "DnfKeyRemoveCommand",
    "DnfKeyUploadCommand",
    "DnfMakecacheCommand",
    "DnfModule",
    "DnfModuleDisableCommand",
    "DnfModuleEnableCommand",
    "DnfPackageInfo",
    "DnfPackageUpgrade",
    "DnfPackages",
    "DnfRemoveCommand",
    "DnfRepoFile",
    "DnfRepoInstallCommand",
    "DnfRepoList",
    "DnfRepoListEntry",
    "DnfRepoRemoveCommand",
    "DnfRepoUploadCommand",
    "DnfRepositories",
    "DnfRepository",
    "DnfUpdateCommand",
    "DnfUpgradable",
    "RpmGpgKey",
    "RpmGpgKeys",
    "RpmInstallCommand",
    "RpmPackage",
    "RpmPackageInfo",
    "RpmProvide",
    "RpmProvides",
    "clean",
    "group",
    "key",
    "makecache",
    "module",
    "packages",
    "repo",
    "rpm",
    "update",
]
