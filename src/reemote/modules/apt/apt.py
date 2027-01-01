# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``apt`` module: facts and operations for Debian/Ubuntu APT and dpkg.
#
# Facts read host state without mutating it and return plain TypedDict-shaped
# dicts, lists, booleans or datetimes:
# - Installed, broken, held, autoremovable and upgradable packages:
#   ``AptPackages``, ``AptBrokenPackages``, ``AptHeldPackages``,
#   ``AptAutoremovable``, ``AptUpgradable`` (and dependency-graph health via
#   ``AptBrokenDependencies``).
# - Repository policy, configuration and refresh age: ``AptPolicy``,
#   ``AptSources`` (legacy ``.list`` and deb822 ``.sources``), ``AptSourcesFile``
#   (raw single-file text) and ``AptUpdateStamp``.
# - GPG keys, ``.deb`` metadata and dry-run simulations: ``AptKeys``,
#   ``DebPackage`` and ``SimulateOperationWillChange``.
#
# Operations are async generators that receive an ``OpContext``, await facts,
# set ``ctx.changed`` and ``ctx.reason``, and yield typed command descriptors;
# they never run transport commands directly:
# - Package state and cache: ``packages``, ``deb``, ``dist_upgrade``,
#   ``upgrade``, ``update``, ``auto_remove``, ``clean``, ``autoclean``,
#   ``fix_broken`` and ``build_dep``.
# - Holds, keys and repositories: ``mark``, ``key``, ``ppa``, ``repo`` and
#   ``sources_file``.

import asyncio
import hashlib
import io
import re
import shlex
import urllib.request
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import IO, Any, NotRequired, TypedDict
from urllib.parse import urlparse

from ...commands import Command, TransferCommand
from ...core import OpContext
from ...hosts import CommandError, CommandNotFoundError, Host

# --- Shared helpers ------------------------------------------------------------


def _apt_lock_timeout(wait_for_lock: bool | int) -> str:
    """Render the ``DPkg::Lock::Timeout`` option for ``wait_for_lock``.

    ``True`` maps to a 60-second timeout, an integer sets the timeout in
    seconds, and ``False`` renders ``-o DPkg::Lock::Timeout=0`` (callers skip
    this helper when ``wait_for_lock`` is falsy).
    """
    timeout = 60 if wait_for_lock is True else int(wait_for_lock)
    return f"-o DPkg::Lock::Timeout={timeout}"


def _noninteractive_apt(command: str, wait_for_lock: bool | int = False) -> str:
    """Prefix ``command`` with non-interactive ``apt-get`` options.

    Produces ``DEBIAN_FRONTEND=noninteractive apt-get -y``, an optional
    ``DPkg::Lock::Timeout`` option when ``wait_for_lock`` is truthy, the
    ``--force-confdef`` and ``--force-confold`` dpkg options (keep existing
    config files on upgrade), then ``command`` verbatim.

    Note: Implementation details
        The deprecated ``--force-yes`` flag is deliberately not offered; the
        confdef/confold options answer package-configuration prompts without
        bypassing package-manager safety checks. Shared by operation command
        descriptors and [`SimulateOperationWillChange`][reemote.modules.apt.apt.SimulateOperationWillChange]'s dry-run command.
    """
    args = ["DEBIAN_FRONTEND=noninteractive apt-get -y"]
    if wait_for_lock:
        args.append(_apt_lock_timeout(wait_for_lock))
    args.extend(
        (
            '-o Dpkg::Options::="--force-confdef"',
            '-o Dpkg::Options::="--force-confold"',
            command,
        )
    )
    return " ".join(args)


# --- Facts -------------------------------------------------------------------


class AptPackageInfo(TypedDict):
    """One package name with its versions, returned by [`AptPackages`][reemote.modules.apt.apt.AptPackages], [`AptAutoremovable`][reemote.modules.apt.apt.AptAutoremovable] and [`AptHeldPackages`][reemote.modules.apt.apt.AptHeldPackages].

    Attributes:
        name (str): The package name, architecture suffixes (``libc6:i386``)
            intact, exactly as the underlying apt command prints it.
        versions (list[str]): The package's versions, de-duplicated and sorted,
            epoch prefixes (``5:24.0.7-1~ubuntu.22.04~jammy``) intact:
            every installed version for [`AptPackages`][reemote.modules.apt.apt.AptPackages], the single
            bracketed ``Remv`` version for [`AptAutoremovable`][reemote.modules.apt.apt.AptAutoremovable], and
            ``[]`` for [`AptHeldPackages`][reemote.modules.apt.apt.AptHeldPackages] (``apt-mark showhold`` prints
            no version).

    Note: Implementation details
        Plain ``TypedDict`` dicts, so entries compare by value and serialize
        with ``json.dumps`` directly. Grouping versions under one name differs
        from one-entry-per-pair shapes; the ``versions`` list stays present
        (even when empty) so callers always find the key.
    """

    name: str
    versions: list[str]


class AptBrokenPackage(TypedDict):
    """One package in an incomplete or inconsistent dpkg state, returned by [`AptBrokenPackages`][reemote.modules.apt.apt.AptBrokenPackages].

    Attributes:
        name (str): The binary package name, architecture suffix intact.
        version (str): The version recorded in the dpkg database.
        status (str): The full dpkg status triplet, such as
            ``install ok half-configured`` or ``install reinstreq half-installed``.

    Note: Implementation details
        Plain ``TypedDict`` dicts built from ``dpkg-query`` rows whose state
        token or error flag marks an unfinished install or configuration.
    """

    name: str
    version: str
    status: str


class AptBrokenPackages:
    """Packages needing dpkg configuration or reinstallation.

    Reads ``dpkg-query`` and reports incomplete states (``unpacked``,
    ``half-installed``, ``half-configured``, ``triggers-awaited`` and
    ``triggers-pending``) plus any package whose error flag is not ``ok``.
    Normal ``installed``, ``config-files`` and ``not-installed`` rows are
    excluded. The result is sorted by package name; a healthy database
    returns ``[]``.

    **Commands:**

    ```bash
    dpkg-query -W -f='${binary:Package}\\t${Version}\\t${Status}\\n' 2>/dev/null
    ```

    **Returns:**

    ``list[AptBrokenPackage]``

    ::: reemote.modules.apt.apt.AptBrokenPackage
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When ``dpkg-query`` is not found on the host (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``parse`` splits each row on tab characters into at most three fields (name,
        version, status), strips whitespace and skips rows whose status is not
        a three-token dpkg triplet or whose last two tokens are ``ok`` plus a
        member of ``HEALTHY_STATES`` (so ``deinstall ok config-files`` is also
        excluded). Entries are collected in a name-keyed dict (last row per
        name wins) and returned in sorted-name order. On ``SimulatedHost``,
        ``process`` returns shallow copies of the seeded ``apt_broken_packages``
        entries in their seeded order without re-sorting.
    """

    COMMAND = (
        "dpkg-query -W -f='${binary:Package}\\t${Version}\\t${Status}\\n' 2>/dev/null"
    )
    HEALTHY_STATES = frozenset({"installed", "config-files", "not-installed"})

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[AptBrokenPackage]:
        """Parse tab-separated dpkg-query rows into broken-package entries."""
        broken: dict[str, AptBrokenPackage] = {}
        for line in output:
            fields = line.rstrip("\n").split("\t", 2)
            if len(fields) != 3:
                continue
            name, version, status = (field.strip() for field in fields)
            parts = status.split()
            if len(parts) != 3 or (parts[2] in cls.HEALTHY_STATES and parts[1] == "ok"):
                continue
            broken[name] = {"name": name, "version": version, "status": status}
        return [broken[name] for name in sorted(broken)]

    @classmethod
    async def process(cls, host: Host) -> list[AptBrokenPackage]:
        apt_broken_packages = getattr(host, "apt_broken_packages", None)
        if apt_broken_packages is not None:
            return [dict(entry) for entry in apt_broken_packages]
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class AptBrokenDependencies:
    """Whether apt reports an unsatisfied or inconsistent dependency graph.

    Runs a read-only ``apt-get -s check`` with a stable locale. The command's
    exit status is captured in a trailing marker rather than propagated,
    because a broken dependency graph is a fact value, not a transport error.
    A missing ``apt-get`` still raises ``CommandNotFoundError``. The check
    needs no root and never repairs anything.

    **Commands:**

    ```bash
    LC_ALL=C apt-get -s check 2>&1; printf '\\n__REEMOTE_APT_CHECK_RC__:%s\\n' "$?"
    ```

    **Returns:**

    ``bool``: ``True`` when the check exits non-zero or apt prints an ``E:`` diagnostic, otherwise ``False``.

    Raises:
        CommandNotFoundError: When ``apt-get`` is not found on the host (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Appending a ``printf`` of ``__REEMOTE_APT_CHECK_RC__:$?`` after a
        newline makes the shell's overall exit status 0 so ``Host.run_shell``
        never raises ``CommandError`` for a broken dependency graph;
        ``process`` inspects the trailing ``__REEMOTE_APT_CHECK_RC__:N``
        marker itself and raises ``CommandNotFoundError`` explicitly when
        that captured code is 127. ``parse`` returns ``True`` if the last
        marker records a non-zero code or any output line starts with ``E:``;
        without a marker (raw check output in unit tests) it checks for ``E:``
        lines alone. On ``SimulatedHost``, ``process`` reads the
        ``apt_broken_dependencies`` boolean seam when set.
    """

    COMMAND = (
        "LC_ALL=C apt-get -s check 2>&1; "
        "printf '\\n__REEMOTE_APT_CHECK_RC__:%s\\n' \"$?\""
    )
    RC_REGEX = re.compile(r"^__REEMOTE_APT_CHECK_RC__:(\d+)$", re.MULTILINE)

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        """Return whether a captured dependency check reports a problem."""
        lines = list(output)
        markers = list(cls.RC_REGEX.finditer("\n".join(lines)))
        if markers:
            failed = int(markers[-1].group(1)) != 0
            return failed or any(line.startswith("E:") for line in lines)
        # Also accept raw check output for callers testing the parser alone.
        return any(line.startswith("E:") for line in lines)

    @classmethod
    async def process(cls, host: Host) -> bool:
        apt_broken_dependencies = getattr(host, "apt_broken_dependencies", None)
        if apt_broken_dependencies is not None:
            return apt_broken_dependencies
        stdout = await host.run_shell(cls.COMMAND)
        markers = list(cls.RC_REGEX.finditer(stdout))
        if markers and int(markers[-1].group(1)) == 127:
            raise CommandNotFoundError(host.name, cls.COMMAND, 127, stdout)
        return cls.parse(stdout.splitlines())


class AptAutoremovable:
    """Packages ``apt autoremove`` would remove, as a list of ``AptPackageInfo`` dicts.

    Read-only simulation via ``apt-get --just-print autoremove``; the fact
    never removes anything. Unlike [`AptPackages`][reemote.modules.apt.apt.AptPackages] (all installed packages),
    this lists only orphaned dependencies nothing still requires. To remove
    them, yield [`apt.auto_remove`][reemote.modules.apt.apt.auto_remove] explicitly.

    **Commands:**

    ```bash
    apt-get --just-print autoremove 2>/dev/null
    ```

    **Returns:**

    ``list[AptPackageInfo]``

    ::: reemote.modules.apt.apt.AptPackageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When ``apt-get`` is not found on the host (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``apt-get --just-print autoremove`` prints one
        ``Remv <name> [<version>]`` row per package that would be removed; ``REMV_REGEX``
        matches only those rows, ignoring progress lines, the indented
        ``The following packages will be REMOVED:`` block and the summary
        count line. ``2>/dev/null`` suppresses unprivileged lock warnings.
        ``apt-mark showauto`` is deliberately not used because it also lists
        auto-installed packages that something still requires. ``parse``
        stores matches in a name-keyed dict (last row per name wins, with
        ``versions=[version]``) and returns them sorted by name:

        ```python
        [
            {"name": "libllvm17t64", "versions": ["1:17.0.6-9ubuntu1"]},
            {"name": "linux-headers-6.8.0-45", "versions": ["6.8.0-45.45"]},
        ]
        ```

        On ``SimulatedHost``, ``process`` copies the ``apt_autoremovable``
        entries (and their ``versions`` lists) in seeded order.
    """

    COMMAND = "apt-get --just-print autoremove 2>/dev/null"

    #: A simulation removal row: the ``Remv`` token followed by the
    #: package name (an optional ``:arch`` suffix included) and its
    #: bracketed version, both kept in the entry.
    REMV_REGEX = re.compile(r"^Remv\s+(\S+)\s+\[([^\]]+)\]")

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[AptPackageInfo]:
        """Parse autoremove-simulation rows into sorted, unique entries.

        Only lines starting with the ``Remv`` token contribute their
        package name and bracketed version (wrapped as the single-element
        ``versions`` list); every other line -- progress
        output, the indented removal summary, the count line, blank lines
        -- is skipped. A repeated name keeps its last row and the entries
        are sorted by name. Pure and testable.
        """
        removable: dict[str, AptPackageInfo] = {}
        for line in output:
            matches = cls.REMV_REGEX.match(line)
            if matches:
                removable[matches.group(1)] = {
                    "name": matches.group(1),
                    "versions": [matches.group(2)],
                }
        return [removable[name] for name in sorted(removable)]

    @classmethod
    async def process(cls, host: Host) -> list[AptPackageInfo]:
        apt_autoremovable = getattr(host, "apt_autoremovable", None)
        if apt_autoremovable is not None:
            # SimulatedHost seam: read the in-memory state directly. Copy
            # each entry dict (and its versions list) so callers never
            # mutate simulated state.
            return [
                {"name": entry["name"], "versions": list(entry["versions"])}
                for entry in apt_autoremovable
            ]
        # Real transport: simulate the autoremove over asyncssh.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class AptAutocleanPending:
    """Whether ``apt-get autoclean`` would remove cached package files.

    Read-only simulation. If an unprivileged run exits non-zero with a
    permission-denied message (the archive ``partial`` directory is root-only),
    ``process`` retries once with privilege escalation.

    **Commands:**

    ```bash
    LC_ALL=C apt-get --simulate autoclean
    ```

    **Returns:**

    ``bool``: ``True`` when the simulation prints at least one ``Del`` row, otherwise ``False``.

    Raises:
        CommandNotFoundError: When ``apt-get`` is not found on the host (exit status 127).
        CommandError: When the simulation fails for a reason other than a permission denial or missing command.
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``process`` uses ``run_shell_result`` so it can branch on exit status:
        127 raises ``CommandNotFoundError``; 0 parses stdout for ``Del`` rows;
        a non-zero exit whose combined stdout and stderr contains
        ``permission denied``, ``root privileges`` or ``needs root``
        (case-insensitive) triggers one elevated read-only re-run via
        ``host.run_shell_privileged_auto`` (which uses the host's configured
        sudo/su/doas privilege data and raises ``CommandNotFoundError`` or
        ``PrivilegeError`` on escalation failure); any other non-zero exit
        raises ``CommandError``. ``LC_ALL=C`` keeps the ``Del`` token stable
        across locales. On ``SimulatedHost``, ``process`` returns the
        ``apt_autoclean_pending`` boolean seam directly.
    """

    #: Read-only autoclean simulation over SSH.
    COMMAND = "LC_ALL=C apt-get --simulate autoclean"

    #: One cached archive the simulation proposes to delete.
    DEL_REGEX = re.compile(r"^Del\s+\S+")

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        """Return whether any autoclean-simulation row proposes a deletion.

        Only a line beginning with the ``Del`` token and a package name
        contributes. Progress output, the simulation notice and blank lines
        are ignored. Pure and testable.
        """
        return any(cls.DEL_REGEX.match(line) for line in output)

    @classmethod
    async def process(cls, host: Host) -> bool:
        pending = getattr(host, "apt_autoclean_pending", None)
        if pending is not None:
            # SimulatedHost seam: bool is immutable, so no copy is needed.
            return pending
        result = await host.run_shell_result(cls.COMMAND)
        if result.exit_status == 127:
            raise CommandNotFoundError(host.name, cls.COMMAND, 127, result.stderr)
        if result.exit_status == 0:
            return cls.parse((result.stdout or "").splitlines())
        combined = f"{result.stdout or ''} {result.stderr or ''}".lower()
        if any(
            marker in combined
            for marker in ("permission denied", "root privileges", "needs root")
        ):
            stdout = await host.run_shell_privileged_auto(
                f"sh -c {shlex.quote(cls.COMMAND)}"
            )
            return cls.parse(stdout.splitlines())
        raise CommandError(host.name, cls.COMMAND, result.exit_status, result.stderr)


class AptHeldPackages:
    """Packages marked as held with ``apt-mark hold``, as a sorted list of ``AptPackageInfo`` dicts.

    Read-only; only hold marks are reported (not ``apt-mark auto``/``manual``
    marks). To set or clear holds, yield [`apt.mark`][reemote.modules.apt.apt.mark] explicitly.

    **Commands:**

    ```bash
    apt-mark showhold
    ```

    **Returns:**

    ``list[AptPackageInfo]``

    ::: reemote.modules.apt.apt.AptPackageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When ``apt-mark`` is not found on the host (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``apt-mark showhold`` prints one package name per line without a
        version, so every entry has ``versions: []``. ``parse`` strips each
        line, skips blanks, deduplicates via a set and sorts by name, e.g.:

        ```python
        [
            {"name": "docker-ce", "versions": []},
            {"name": "libc6:i386", "versions": []},
        ]
        ```

        On ``SimulatedHost``, ``process`` copies the ``apt_held_packages``
        entries (and their ``versions`` lists) in seeded order.
    """

    #: Shell listing the held package names over SSH, one name per line.
    COMMAND = "apt-mark showhold"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[AptPackageInfo]:
        """Parse ``apt-mark showhold`` lines into sorted, unique entries.

        Each non-blank line is one package name, stripped of surrounding
        whitespace; duplicates collapse into one entry and the result is
        sorted. Every entry carries an empty ``versions`` list --
        ``showhold`` prints no version. Pure and testable.
        """
        names: set[str] = set()
        for line in output:
            name = line.strip()
            if name:
                names.add(name)
        return [{"name": name, "versions": []} for name in sorted(names)]

    @classmethod
    async def process(cls, host: Host) -> list[AptPackageInfo]:
        apt_held_packages = getattr(host, "apt_held_packages", None)
        if apt_held_packages is not None:
            # SimulatedHost seam: read the in-memory state directly. Copy
            # each entry dict (and its versions list) so callers never
            # mutate simulated state.
            return [
                {"name": entry["name"], "versions": list(entry["versions"])}
                for entry in apt_held_packages
            ]
        # Real transport: list the held package names over asyncssh.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class AptKey(TypedDict):
    """One GPG key entry, returned by [`AptKeys`][reemote.modules.apt.apt.AptKeys].

    Attributes:
        id (str): The key id (the last 16 hex digits of the fingerprint), the
            identity a keyring file lists the key under.
        validity (str): GPG's validity letter for the key (``-`` unknown,
            ``f`` fully trusted, ...), exactly as the colon record
            prints it.
        length (int): The key length in bits (e.g. 4096).
        fingerprint (str): The full fingerprint, when a ``fpr`` record
            attached one.
        uid_hash (str): The hash of the user id, when a ``uid`` record
            attached one.
        uid (str): The user id string (name, comment and email), when a
            ``uid`` record attached one.
        subkeys (list[AptKey]): Subkey entries as further ``AptKey`` dicts (at most one per
            primary key, the last ``sub`` record seen); present on primary
            keys (possibly ``[]``), absent on subkey entries.

    Note: Implementation details
        Plain ``TypedDict`` dicts. ``fingerprint``, ``uid_hash`` and ``uid``
        are ``NotRequired`` because a colon stream may omit ``fpr`` or ``uid``
        records; ``subkeys`` is ``NotRequired`` so subkey entries do not
        carry a nested key.
    """

    id: str
    validity: str
    length: int
    fingerprint: NotRequired[str]
    uid_hash: NotRequired[str]
    uid: NotRequired[str]
    subkeys: NotRequired[list["AptKey"]]


def _parse_key_records(output: Iterable[str]) -> list[AptKey]:
    """Parse one keyring's ``gpg --with-colons`` records into ``AptKey`` dicts.

    Pure helper (see GnuPG's ``doc/DETAILS`` for colon field positions).

    Note: Implementation details
        A ``pub`` record flushes any pending subkey and previous primary key
        and starts a new ``AptKey`` (``validity=bits[1]``, ``length=int(bits[2])``,
        ``id=bits[4]``, ``subkeys=[]``). A ``sub`` record overwrites
        ``current_subkey`` with a fresh dict, so at most one subkey (the last
        ``sub`` seen for that primary key) survives and is appended to
        ``subkeys`` on the next ``pub`` or at end of input. ``fpr`` and ``uid``
        records attach ``fingerprint=bits[9]`` or ``uid_hash=bits[7]`` and
        ``uid=bits[9]`` to ``current_subkey`` when set, otherwise to
        ``current_key`` — so ``fpr``/``uid`` lines appearing after a later
        ``sub`` attach to that latest subkey. Records with fewer than 5
        colon fields, a non-integer ``bits[2]``, or (for ``fpr``/``uid``)
        fewer than 10 fields are skipped, as are blank lines, non-key record
        types (``tru``, etc.) and records before the first valid ``pub``.
    """
    keys: list[AptKey] = []
    current_key: AptKey | None = None
    current_subkey: AptKey | None = None

    for line in output:
        if not line:
            continue

        bits = line.split(":")

        if bits[0] in ("pub", "sub"):
            # The key id is field 5 and the length field 3: a record cut
            # before them (or carrying a truncated, non-numeric length) is
            # not a usable key record, so it is skipped rather than indexed
            # off the end.
            if len(bits) < 5:
                continue
            try:
                length = int(bits[2])
            except ValueError:
                continue
            key_details: AptKey = {
                "validity": bits[1],
                "length": length,
                "id": bits[4],
            }

            if bits[0] == "pub":
                key_details["subkeys"] = []

                if current_key:
                    if current_subkey:
                        current_key["subkeys"].append(current_subkey)
                    keys.append(current_key)

                current_key = key_details
                current_subkey = None
            elif current_key:
                current_subkey = key_details

        elif current_subkey or current_key:
            target = current_subkey or current_key
            assert target is not None
            # Both attaching records carry their values at field 8 and 10;
            # a record cut before them attaches nothing to the key.
            if len(bits) < 10:
                continue
            if bits[0] == "fpr":
                target["fingerprint"] = bits[9]  # fingerprint = field 10
            elif bits[0] == "uid":
                target["uid_hash"] = bits[7]
                target["uid"] = bits[9]

    if current_key:
        if current_subkey:
            current_key["subkeys"].append(current_subkey)
        keys.append(current_key)

    return keys


class AptKeys:
    r"""The GPG keys available to APT, as a list of ``AptKey`` dicts.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `directories` | <code>str &#124; list[str] &#124; None</code> | Optional path or list of paths to search for keyring files; `None` uses `DIRECTORIES` (`/etc/apt/trusted.gpg.d`, `/etc/apt/keyrings` and `/usr/share/keyrings`). | `None` |

    **Commands:**

    ```bash
    find "/etc/apt/trusted.gpg.d" "/etc/apt/keyrings" "/usr/share/keyrings" -type f \( -name '*.gpg' -o -name '*.kbx' \) 2>/dev/null -exec sh -c 'echo "KEYRING:$1"; gpg --list-keys --with-colons --keyring "$1" --no-default-keyring 2>/dev/null || true' _ {} \; ; find "/etc/apt/trusted.gpg.d" "/etc/apt/keyrings" "/usr/share/keyrings" -type f -name '*.asc' 2>/dev/null -exec sh -c 'echo "KEYRING:$1"; gpg --with-colons "$1" 2>/dev/null || true' _ {} \;
    ```

    Uses ``gpg`` directly rather than the deprecated ``apt-key`` tool. A
    missing ``gpg`` or unreadable keyring file contributes no keys (masked by
    ``|| true``), while a missing ``find`` raises ``CommandNotFoundError``.

    **Returns:**

    ``list[AptKey]``

    ::: reemote.modules.apt.apt.AptKey
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When ``find`` is not found on the host (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Two ``find`` sweeps collect binary keyrings (``.gpg``/``.kbx``, read
        with ``gpg --list-keys --keyring ... --no-default-keyring``) then
        armored keyrings (``.asc``, read with ``gpg --with-colons``). Each
        file's output is prefixed by a ``KEYRING:<path>`` marker line.
        ``parse`` splits output into groups on ``KEYRING:`` lines, parses each
        group with ``_parse_key_records`` and merges them into a ``dict`` keyed
        by ``id`` via ``dict.update``: when the same key id appears in several
        keyrings the last one wins, while result order follows each id's first
        appearance. Per-keyring file paths and formats are not kept in the
        result; use ``gpg.GpgKeyrings`` when those per-keyring details are
        needed. Example entry:

        ```python
        [
            {
                "id": "3B4FE6ACC0B21F32",
                "validity": "-",
                "length": 4096,
                "subkeys": [],
                "fingerprint": "790BC7277767219C42C86F933B4FE6ACC0B21F32",
                "uid_hash": "B7A02867A0C1D32B594B36C00E20C8C57E397748",
                "uid": "Ubuntu Archive Automatic Signing Key (2012) <ftpmaster@ubuntu.com>",
            },
        ]
        ```

        On ``SimulatedHost``, ``process`` deep-copies the flattened
        ``apt_keys`` entries (and their ``subkeys`` dicts) without filtering
        by ``directories``.
    """

    #: APT's modern keyring directories, searched when ``directories`` is None.
    DIRECTORIES = (
        "/etc/apt/trusted.gpg.d",
        "/etc/apt/keyrings",
        "/usr/share/keyrings",
    )

    #: Marker prefixing each keyring's ``gpg`` output, naming the keyring file.
    KEYRING_MARKER = "KEYRING:"

    @classmethod
    def command(cls, directories: str | list[str] | None = None) -> str:
        """Shell listing every keyring under ``directories`` with ``gpg``.

        Two separate ``find``+``-exec`` calls avoid bash-specific syntax:
        binary keyrings (``.gpg``, ``.kbx``) are read with ``--keyring`` /
        ``--no-default-keyring``, armored keyrings (``.asc``) are passed
        directly to ``gpg``. Each file's output is prefixed with a
        ``KEYRING:`` marker line; a file ``gpg`` cannot read contributes its
        marker only (the ``|| true`` swallows the failure). None selects
        ``DIRECTORIES``; a single string is treated as one directory.
        """
        if directories is None:
            directories = list(cls.DIRECTORIES)
        elif isinstance(directories, str):
            directories = [directories]

        search_locations = " ".join(f'"{d}"' for d in directories)
        marker = cls.KEYRING_MARKER

        return (
            f"find {search_locations} -type f \\( -name '*.gpg' -o -name '*.kbx' \\) 2>/dev/null"
            f' -exec sh -c \'echo "{marker}$1";'
            f' gpg --list-keys --with-colons --keyring "$1" --no-default-keyring 2>/dev/null || true\' _ {{}} \\; ;'
            f" find {search_locations} -type f -name '*.asc' 2>/dev/null"
            f' -exec sh -c \'echo "{marker}$1"; gpg --with-colons "$1" 2>/dev/null || true\' _ {{}} \\;'
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[AptKey]:
        """Parse marker-grouped ``gpg --with-colons`` output into flat keys.

        Each ``KEYRING:`` line starts a new keyring group whose colon
        records are parsed by ``_parse_key_records``; the groups' keys are
        merged by id where a later keyring's key wins over an earlier one,
        and the entries keep the order their ids first appeared in. Lines
        before the first marker are ignored, and a keyring with a marker
        but no records (an unreadable file) contributes nothing. Pure and
        testable.
        """
        keys: dict[str, AptKey] = {}
        current_keyring: str | None = None
        current_output: list[str] = []

        for raw in output:
            line = raw.strip()
            if not line:
                continue

            if line.startswith(cls.KEYRING_MARKER):
                if current_keyring and current_output:
                    keys.update(
                        {key["id"]: key for key in _parse_key_records(current_output)}
                    )
                current_keyring = line[len(cls.KEYRING_MARKER) :]
                current_output = []
            else:
                current_output.append(line)

        if current_keyring and current_output:
            keys.update({key["id"]: key for key in _parse_key_records(current_output)})

        return list(keys.values())

    @classmethod
    async def process(
        cls, host: Host, directories: str | list[str] | None = None
    ) -> list[AptKey]:
        apt_keys = getattr(host, "apt_keys", None)
        if apt_keys is not None:
            # SimulatedHost seam: read the in-memory state directly. The seam
            # holds the already-flattened answer, so ``directories`` does not
            # filter it. Copy each entry dict (and its subkey dicts) so
            # callers never mutate the simulated state.
            copies: list[AptKey] = []
            for key in apt_keys:
                copy: AptKey = {**key}
                if "subkeys" in key:
                    copy["subkeys"] = [{**sub} for sub in key["subkeys"]]
                copies.append(copy)
            return copies
        # Real transport: sweep the keyring directories over asyncssh.
        stdout = await host.run_shell(cls.command(directories))
        return cls.parse(stdout.splitlines())


class AptPackages:
    """Installed apt packages, as a sorted list of ``AptPackageInfo`` dicts.

    Lists installed packages by exact package name (architecture suffixes
    such as ``libc6:i386`` intact). Virtual ``Provides:`` capabilities are not
    listed. Related facts report what this one does not: [`AptHeldPackages`][reemote.modules.apt.apt.AptHeldPackages]
    (hold marks), [`AptPolicy`][reemote.modules.apt.apt.AptPolicy] (candidate version and repository origins),
    [`AptUpgradable`][reemote.modules.apt.apt.AptUpgradable] (pending version jumps) and [`AptAutoremovable`][reemote.modules.apt.apt.AptAutoremovable]
    (orphaned dependencies).

    **Commands:**

    ```bash
    apt list --installed 2>/dev/null
    ```

    **Returns:**

    ``list[AptPackageInfo]``

    ::: reemote.modules.apt.apt.AptPackageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When ``apt`` is not found on the host (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``apt list --installed`` rows have the form
        ``name/source-info version arch [installed,...]``; ``PACKAGE_REGEX``
        matches that shape including the ``[installed`` tail so the stderr
        ``Listing...`` header (already redirected via ``2>/dev/null``) and
        non-installed rows never match.
        ``parse`` collects each matched version into a set per package name,
        sorts both names and versions for deterministic, JSON-printable output:

        ```python
        [
            {"name": "adduser", "versions": ["3.118ubuntu5"]},
            {"name": "docker-ce", "versions": ["5:24.0.7-1~ubuntu.22.04~jammy"]},
            {"name": "libc6:i386", "versions": ["2.35-0ubuntu3.4"]},
        ]
        ```

        On ``SimulatedHost``, ``process`` projects the ``apt_packages`` mapping
        (``name -> versions``) into name-sorted entries with copied version
        lists (version lists are not re-sorted).
    """

    #: Shell listing installed packages over SSH. ``2>/dev/null`` suppresses
    #: the ``Listing...`` progress notice modern apt writes to stderr.
    COMMAND = "apt list --installed 2>/dev/null"

    #: Package-line regex: ``name/source-info version arch [installed...``.
    #: The leading anchor and ``[installed`` tail filter out headers and noise.
    PACKAGE_REGEX = (
        r"^([a-zA-Z0-9\+\-\.]+(?::[a-zA-Z0-9]+)?)/\S+\s+"
        r"([a-zA-Z0-9:~\.\-\+]+)\s+\S+\s+\[installed"
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[AptPackageInfo]:
        """Parse ``apt list --installed`` rows into sorted package entries.

        Each matching line contributes its version to the name's version set;
        non-matching lines (the ``Listing...`` header, blank lines and rows
        not marked ``[installed``) are skipped. Pure and unit-testable.
        """
        packages: dict[str, set[str]] = {}
        for line in output:
            matches = re.match(cls.PACKAGE_REGEX, line)
            if matches:
                packages.setdefault(matches.group(1), set()).add(matches.group(2))
        return [
            {"name": name, "versions": sorted(versions)}
            for name, versions in sorted(packages.items())
        ]

    @classmethod
    async def process(cls, host: Host) -> list[AptPackageInfo]:
        apt_packages = getattr(host, "apt_packages", None)
        if apt_packages is not None:
            # SimulatedHost seam: the state store stays the name -> versions
            # dict the mutators edit; project it into the sorted entry list.
            # Copy the version lists so callers never mutate simulated state.
            return [
                {"name": name, "versions": list(versions)}
                for name, versions in sorted(apt_packages.items())
            ]
        # Real transport: list installed packages over asyncssh.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class _AptProvide(TypedDict):
    """One provided virtual capability row from ``_AptProvides`` (private).

    Attributes:
        capability (str): Virtual capability name declared by the package.
        name (str): Name of the installed package providing the capability.
        version (str): ``=``-pinned provide version, or ``""`` when unversioned.
    """

    capability: str
    name: str
    version: str


class _AptProvides:
    """Virtual capabilities provided by installed (``ii``) Debian packages.

    Internal companion to [`AptPackages`][reemote.modules.apt.apt.AptPackages] for [`apt.packages`][reemote.modules.apt.apt.packages]:
    ``apt list --installed`` lists real package names only, so a capability an
    installed package declares in ``Provides:`` (such as Ubuntu's
    ``postgresql`` providing ``postgresql-contrib``) is otherwise invisible to
    [`apt.packages`][reemote.modules.apt.apt.packages] and re-installed on every run.

    **Commands:**

    ```bash
    printf '#reemote-provides\\n'; dpkg-query -W -f='${db:Status-Abbrev}\\t${Package}\\t${Provides}\\n'
    ```

    **Returns:**

    ``list[_AptProvide]``: Rows of ``capability``, provider ``name`` and ``=``-pinned ``version`` (or ``""``).

    ::: reemote.modules.apt.apt._AptProvide
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When ``dpkg-query`` is not found on the host (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The leading ``#reemote-provides`` marker line guards against a canned
        or misrouted shell output being mistaken for provides: ``parse``
        returns ``[]`` if the first line is not the marker. Only ``ii``
        (installed) rows are read; each comma-separated ``Provides:`` item
        matching ``ITEM_REGEX`` (``cap`` optionally followed by
        ``(op ver)``) records ``version`` only when ``op`` is ``=`` (version
        ranges ``>=``/``<=``/``>>``/``<<`` map to ``""`` because callers check
        exact pin satisfaction). Rows are deduplicated per
        ``(capability, name, version)`` and sorted by that tuple. On
        ``SimulatedHost``, ``process`` normalizes missing ``version`` keys to
        ``""`` and returns sorted copies of the ``apt_provides`` seam.
    """

    MARKER = "#reemote-provides"
    COMMAND = (
        f"printf '{MARKER}\\n'; "
        "dpkg-query -W -f='${db:Status-Abbrev}\\t${Package}\\t${Provides}\\n'"
    )
    ITEM_REGEX = r"^([^\s(]+)\s*(?:\(\s*(>=|<=|=|>>|<<)\s*([^\s)]+)\s*\))?$"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[_AptProvide]:
        """Parse the marked ``dpkg-query`` rows into sorted provide rows.

        Output without the leading marker line parses to ``[]`` so a canned
        shell answering a different command never masquerades as provides.
        """
        lines = list(output)
        if not lines or lines[0].strip() != cls.MARKER:
            return []
        versions_by_pair: dict[tuple[str, str], set[str]] = {}
        for line in lines[1:]:
            parts = line.split("\t", 2)
            if len(parts) != 3 or parts[0].strip() != "ii":
                continue
            provider = parts[1].strip()
            if not provider:
                continue
            for item in parts[2].split(","):
                match = re.match(cls.ITEM_REGEX, item.strip())
                if not match:
                    continue
                cap, operator, ver = match.groups()
                version = ver if operator == "=" else ""
                versions_by_pair.setdefault((cap, provider), set()).add(version)
        return [
            {"capability": cap, "name": name, "version": version}
            for cap, name in sorted(versions_by_pair)
            for version in sorted(versions_by_pair[(cap, name)])
        ]

    @classmethod
    async def process(cls, host: Host) -> list[_AptProvide]:
        apt_provides = getattr(host, "apt_provides", None)
        if apt_provides is not None:
            # SimulatedHost read-only seam (the ``apt_policy`` precedent): a
            # test seeds the provide rows it wants installed packages to
            # declare; copied and sorted so callers never mutate it.
            return sorted(
                (
                    {
                        "capability": row["capability"],
                        "name": row["name"],
                        "version": row.get("version", ""),
                    }
                    for row in apt_provides
                ),
                key=lambda row: (row["capability"], row["name"], row["version"]),
            )
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class AptPolicyVersion(TypedDict):
    """One version-table row.

    Returned by [`AptPolicy`][reemote.modules.apt.apt.AptPolicy].

    Attributes:
        version (str): The version string, epoch prefixes (``5:24.0.7-1``)
            intact, exactly as ``apt-cache policy`` prints it.
        priority (int): The pin priority apt assigns the version (500 for a
            normal repository, 100 for the installed ``dpkg`` status
            entry; negative for ``Pin-Priority: -1`` blocks).
        origins (list[str]): The origin lines listed under the version, each with
            its leading priority stripped: a repository line like
            ``"http://archive.ubuntu.com/ubuntu noble/main amd64 Packages"``
            or the local ``"/var/lib/dpkg/status"`` for the installed copy.

    Note: Implementation details
        Plain ``TypedDict`` dicts built from ``apt-cache policy`` rows.
        ``priority`` is parsed with ``int()`` and may be negative.
    """

    version: str
    priority: int
    origins: list[str]


class AptPackagePolicy(TypedDict):
    """One package's ``apt-cache policy`` answer, returned by [`AptPolicy`][reemote.modules.apt.apt.AptPolicy].

    Attributes:
        installed (str | None): The installed version, or None when apt prints
            ``(none)`` (the package is known but not installed).
        candidate (str | None): The version ``apt install <package>`` would pick right
            now, or None when apt prints ``(none)`` (no installable
            version, e.g. every offering pinned below zero).
        versions (list[AptPolicyVersion]): The version table as ``AptPolicyVersion`` dicts, in the
            order apt prints them (highest-priority offering first).

    Note: Implementation details
        Plain ``TypedDict`` dicts, so results compare by value and serialize
        with ``json.dumps`` directly.
    """

    installed: str | None
    candidate: str | None
    versions: list[AptPolicyVersion]


class AptPolicy:
    """One package's install candidate and repository origins, as an ``AptPackagePolicy`` dict or ``None``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `package` | `str` | Name of the package to query. | <em>required</em> |

    Unlike [`AptPackages`][reemote.modules.apt.apt.AptPackages] (installed
    versions only), this also reports which version ``apt install`` would
    select and which repositories offer it. Returns ``None`` for an unknown
    package (``apt-cache`` writes "Unable to locate package" to stderr, leaving
    stdout empty); a known but uninstalled package returns ``installed=None``.

    **Commands:**

    ```bash
    LC_ALL=C apt-cache policy <package>
    ```

    **Returns:**

    ``AptPackagePolicy`` or ``None``.

    ::: reemote.modules.apt.apt.AptPackagePolicy
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When ``apt-cache`` is not found on the host (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``command`` ``shlex.quote``s the package name and prefixes ``LC_ALL=C``
        so ``Installed:``/``Candidate:`` labels stay untranslated. ``parse``
        maps ``(none)`` to ``None``, strips the ``***`` installed-row marker
        via ``VERSION_REGEX``, keeps versions in printed order and collects
        origin lines with ``ORIGIN_REGEX`` (group 2, dropping the leading
        origin priority). It returns ``None`` unless at least one of
        ``Installed:`` or ``Candidate:`` appeared before ``Version table:``.

        ```python
        {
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
            ],
        }
        ```

        On ``SimulatedHost``, ``process`` looks up ``package`` in the
        ``apt_policy`` dict (absent maps to ``None``) and deep-copies the
        version entries and their ``origins`` lists.
    """

    #: A version-table row: an optional ``***`` installed marker, the
    #: version, then its pin priority (which apt pinning can make
    #: negative).
    VERSION_REGEX = re.compile(r"^(?:\*\*\* )?(\S+) (-?\d+)$")

    #: An origin line under a version-table row: the origin's own
    #: priority followed by the repository description (or the local
    #: ``/var/lib/dpkg/status`` path).
    ORIGIN_REGEX = re.compile(r"^(-?\d+) (\S.*)$")

    @classmethod
    def command(cls, package: str) -> str:
        """Shell printing ``package``'s policy over SSH.

        The package name is ``shlex``-quoted, and ``LC_ALL=C`` keeps apt's
        field labels in English on localized hosts.
        """
        return f"LC_ALL=C apt-cache policy {shlex.quote(package)}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> AptPackagePolicy | None:
        """Parse ``apt-cache policy`` output into an ``AptPackagePolicy``.

        The ``Installed:`` and ``Candidate:`` header values map ``(none)``
        to None; after the ``Version table:`` line each version row
        starts a new entry and the origin lines below it append to that
        entry's origins (their leading priority stripped). The package
        name header and blank lines are ignored. Returns None when
        neither header line appears -- an unknown package prints nothing
        on stdout. Pure and testable.
        """
        installed: str | None = None
        candidate: str | None = None
        versions: list[AptPolicyVersion] = []
        current: AptPolicyVersion | None = None
        in_table = False
        found = False

        for raw in output:
            line = raw.strip()
            if not line:
                continue
            if not in_table:
                if line.startswith("Installed:"):
                    found = True
                    value = line[len("Installed:") :].strip()
                    installed = None if value == "(none)" else value
                elif line.startswith("Candidate:"):
                    found = True
                    value = line[len("Candidate:") :].strip()
                    candidate = None if value == "(none)" else value
                elif line == "Version table:":
                    in_table = True
                continue
            version_match = cls.VERSION_REGEX.match(line)
            if version_match:
                current = {
                    "version": version_match.group(1),
                    "priority": int(version_match.group(2)),
                    "origins": [],
                }
                versions.append(current)
                continue
            origin_match = cls.ORIGIN_REGEX.match(line)
            if origin_match and current is not None:
                current["origins"].append(origin_match.group(2))

        if not found:
            return None
        return {"installed": installed, "candidate": candidate, "versions": versions}

    @classmethod
    async def process(cls, host: Host, package: str) -> AptPackagePolicy | None:
        apt_policy = getattr(host, "apt_policy", None)
        if apt_policy is not None:
            # SimulatedHost seam: the package-keyed store holds the parsed
            # answers; a name absent from it reads as None, like an unknown
            # package. Copy the dict, each version entry and its origins
            # list so callers never mutate simulated state.
            policy = apt_policy.get(package)
            if policy is None:
                return None
            return {
                **policy,
                "versions": [
                    {**version, "origins": list(version["origins"])}
                    for version in policy["versions"]
                ],
            }
        # Real transport: query the package's policy over asyncssh.
        stdout = await host.run_shell(cls.command(package))
        return cls.parse(stdout.splitlines())


class AptSource(TypedDict):
    """One configured apt repository entry, returned by [`AptSources`][reemote.modules.apt.apt.AptSources].

    Attributes:
        type (str): ``"deb"`` (binary packages) or ``"deb-src"`` (source packages).
        url (str): The repository URL, e.g. ``"http://archive.ubuntu.com/ubuntu"``.
        distribution (str): The suite/distribution, e.g. ``"noble"`` or
            ``"jammy/mongodb-org/7.0"``; ``"/"`` for a flat repository.
        components (list[str]): The components, e.g. ``["main", "restricted"]``; empty
            for a flat repository.
        options (dict[str, list[str]]): The bracketed ``[key=value]`` options (``arch``,
            ``signed-by``, ``trusted``, ...). Every value is always a list
            of strings, even for a single value: ``options["arch"]`` is
            ``["amd64"]``, never ``"amd64"``. An inline armored ``Signed-By``
            PGP block stays one entry holding the whole key text.
        filename (str): The sources file the entry was read from (the absolute
            path named by the ``#reemote-aptsource`` marker, e.g.
            ``"/etc/apt/sources.list.d/datadog.list"``); absent when no
            filename marker preceded it. Records *where* a repository is
            configured (used by [`apt.repo`][reemote.modules.apt.apt.repo] to target removal); presence
            comparisons ignore it.

    Note: Implementation details
        Plain ``TypedDict`` dicts rather than a dataclass/dict hybrid, so
        entries compare by value and serialize with ``json.dumps`` directly.
        ``filename`` is ``NotRequired`` because synthetic entries need not
        come from a file; identity checks (``_same_repository``) compare only
        the five semantic keys ``type``, ``url``, ``distribution``,
        ``components`` and ``options``.
    """

    type: str
    url: str
    distribution: str
    components: list[str]
    options: dict[str, list[str]]
    filename: NotRequired[str]


class AptSources:
    """The configured apt sources, as a list of ``AptSource`` dicts.

    **Commands:**

    ```bash
    for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do [ -e "$f" ] || continue; printf "#reemote-aptsource %s\\n" "$f"; cat "$f"; echo; done
    ```

    Read-only; never modifies source files. Entries keep file order and
    carry ``filename`` recording which file each repository came from.

    **Returns:**

    ``list[AptSource]``

    ::: reemote.modules.apt.apt.AptSource
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When ``cat`` is not found on the host (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The shell loop uses only shell builtins, ``printf`` and ``cat`` — it
        never invokes ``apt`` — printing ``FILE_MARKER`` and the file path on
        a marker line before each existing file plus a trailing ``echo`` to
        terminate an unterminated last line. ``parse`` flushes a file's buffer
        at each new marker and chooses deb822 parsing only for filenames
        ending in ``.sources``; legacy ``.list`` files skip blank and ``#``
        lines and parse each line with ``_parse_list_line``. Entries are not
        sorted or deduplicated. Example entry:

        ```python
        [
            {
                "type": "deb",
                "url": "http://archive.ubuntu.com/ubuntu",
                "distribution": "noble",
                "components": ["main"],
                "options": {},
                "filename": "/etc/apt/sources.list",
            },
        ]
        ```

        On ``SimulatedHost``, ``process`` deep-copies the ``apt_sources``
        entries (copying ``components``, each ``options`` value list and
        preserving ``filename``).
    """

    #: Marker prefixing each cat'd file in ``COMMAND``'s output, naming the
    #: source file so ``parse`` can pick the format by extension.
    FILE_MARKER = "#reemote-aptsource"

    #: Cat the legacy sources file and every ``.list``/``.sources`` file,
    #: each prefixed by a marker line naming it and followed by a blank
    #: line (so a deb822 file's last stanza is flushed). The ``[ -e ]``
    #: guard skips missing files, including unexpanded globs.
    COMMAND = (
        "for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.list"
        " /etc/apt/sources.list.d/*.sources; do "
        f'[ -e "$f" ] || continue; printf "{FILE_MARKER} %s\\n" "$f"; cat "$f"; echo; '
        "done"
    )

    #: Legacy source-line regex: ``deb [options] url suite components``.
    #: Both the bracketed options group and the components group are
    #: optional (flat repositories use a suite ending in ``/`` and supply
    #: no components).
    LINE_REGEX = re.compile(
        r"^(deb(?:-src)?)(?:\s+\[([^\]]+)\])?\s+([^\s]+)\s+([^\s]+)"
        r"(?:\s+([a-z-\s\d]+))?\s*$"
    )

    @classmethod
    def _parse_list_line(cls, line: str, filename: str | None = None) -> AptSource | None:
        """Parse one legacy ``deb ...`` line, or None when it does not match.

        Each bracketed ``key=value`` option becomes a list: a comma-separated
        value splits into several entries, and a single value becomes a
        one-element list. ``filename`` is attached when given. Options are
        whitespace-separated, so an option token without ``=`` raises
        ``ValueError``. Pure and unit-testable.
        """
        matches = cls.LINE_REGEX.match(line)
        if matches is None:
            return None

        options: dict[str, list[str]] = {}
        if matches.group(2):
            for option in matches.group(2).split():
                key, value = option.split("=", 1)
                options[key] = value.split(",")

        entry: AptSource = {
            "type": matches.group(1),
            "url": matches.group(3),
            "distribution": matches.group(4),
            "components": matches.group(5).split() if matches.group(5) else [],
            "options": options,
        }
        if filename is not None:
            entry["filename"] = filename
        return entry

    @classmethod
    def _parse_deb822_stanza(
        cls, lines: list[str], filename: str | None = None
    ) -> list[AptSource]:
        """Parse one deb822 stanza into its expanded repository entries.

        Continuation lines (leading space/tab) fold into the current field
        with newlines, a bare ``.`` encoding an empty line; ``#`` comment
        lines never continue a field. Stanzas missing a required field or
        disabled with ``Enabled: no`` contribute nothing. ``Architectures``,
        ``Signed-By`` and ``Trusted`` become the list-valued ``arch``,
        ``signed-by`` and ``trusted`` options; an inline armored PGP block
        stays one ``signed-by`` entry, other ``Signed-By`` values split on
        whitespace, and ``Trusted`` is lowercased. Multi-valued ``Types``,
        ``URIs`` and ``Suites`` expand into one entry per combination in
        type-then-URI-then-suite loop order, each entry receiving its own
        copies of ``components`` and ``options``. Pure and unit-testable.
        """
        data: dict[str, str] = {}
        current_key: str | None = None
        for line in lines:
            if line.startswith("#"):
                continue
            if line and line[0] in (" ", "\t") and current_key is not None:
                continuation = line[1:]
                data[current_key] += "\n" + ("" if continuation == "." else continuation)
                continue
            if not line.strip():
                continue
            if ":" in line:
                key, value = line.split(":", 1)
                current_key = key.strip()
                data[current_key] = value.strip()

        if not all(field in data for field in ("Types", "URIs", "Suites")):
            return []
        if data.get("Enabled", "yes").lower() != "yes":
            return []

        options: dict[str, list[str]] = {}
        if data.get("Architectures"):
            options["arch"] = data["Architectures"].split()
        signed_by = data.get("Signed-By", "").strip()
        if signed_by:
            options["signed-by"] = (
                [signed_by] if "-----BEGIN PGP" in signed_by else signed_by.split()
            )
        if data.get("Trusted"):
            options["trusted"] = [data["Trusted"].lower()]

        components = data.get("Components", "").split()
        repos: list[AptSource] = [
            {
                "type": repo_type,
                "url": uri,
                "distribution": suite,
                # Copy per entry so combinations never share mutable state.
                "components": list(components),
                "options": {key: list(value) for key, value in options.items()},
            }
            for repo_type in data.get("Types", "").split()
            for uri in data.get("URIs", "").split()
            for suite in data.get("Suites", "").split()
        ]
        if filename is not None:
            for repo in repos:
                repo["filename"] = filename
        return repos

    @classmethod
    def _parse_deb822_file(cls, lines: list[str], filename: str | None = None) -> list[AptSource]:
        """Split a deb822 file on blank lines and parse each stanza."""
        repos: list[AptSource] = []
        stanza: list[str] = []
        for raw in [*lines, ""]:  # sentinel blank line flushes the last stanza
            if raw.strip():
                stanza.append(raw)
            elif stanza:
                repos.extend(cls._parse_deb822_stanza(stanza, filename))
                stanza = []
        return repos

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[AptSource]:
        """Parse marker-grouped sources files into repository entries.

        Each ``FILE_MARKER`` line starts a new file group; a ``.sources``
        group parses as deb822 stanzas, anything else as legacy lines
        (blank lines and ``#`` comments skipped, non-matching lines
        ignored). Lines before the first marker are ignored. Every entry
        carries ``filename`` set to the source file's path (the marker's
        path). Pure and testable.
        """
        repos: list[AptSource] = []
        current_file: str | None = None
        buffer: list[str] = []

        def flush() -> None:
            nonlocal buffer
            if current_file is not None and buffer:
                if current_file.endswith(".sources"):
                    repos.extend(cls._parse_deb822_file(buffer, current_file))
                else:
                    for raw in buffer:
                        line = raw.strip()
                        if not line or line.startswith("#"):
                            continue
                        repo = cls._parse_list_line(line, current_file)
                        if repo is not None:
                            repos.append(repo)
            buffer = []

        prefix = f"{cls.FILE_MARKER} "
        for line in output:
            if line.startswith(prefix):
                flush()
                current_file = line[len(prefix) :].strip()
                continue
            buffer.append(line)
        flush()
        return repos

    @classmethod
    async def process(cls, host: Host) -> list[AptSource]:
        apt_sources = getattr(host, "apt_sources", None)
        if apt_sources is not None:
            # SimulatedHost seam: read the in-memory entries directly. Copy
            # each dict, its components list and every option list so
            # callers never mutate the simulated state. ``**source`` carries
            # the optional ``filename`` source path through unchanged.
            return [
                {
                    **source,
                    "components": list(source["components"]),
                    "options": {key: list(value) for key, value in source["options"].items()},
                }
                for source in apt_sources
            ]
        # Real transport: cat the sources files over asyncssh and parse.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class AptSourcesFile:
    """The raw text of one apt sources file, or ``None`` when the file is absent.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Path of the `.list` or `.sources` file to read. | <em>required</em> |

    Reports the unparsed content of a single ``.list`` or ``.sources`` file,
    whereas [`AptSources`][reemote.modules.apt.apt.AptSources] parses all
    repositories into ``AptSource`` dicts.
    An existing but empty file returns ``""`` (distinct from ``None`` for a
    missing file), which lets ``apt.sources_file(present=False)`` remove an
    empty leftover and [`apt.repo`][reemote.modules.apt.apt.repo] compute file
    edits.

    **Commands:**

    ```bash
    test -e <path> && { printf '#reemote-sourcesfile\\n'; cat -- <path>; }
    ```

    **Returns:**

    ``str | None``: Raw file content (possibly ``""``) or ``None`` if absent.

    Raises:
        CommandNotFoundError: When ``cat`` is not found on an existing file's host (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``command`` quotes ``path`` with ``shlex.quote`` and runs ``test -e``
        before printing the ``#reemote-sourcesfile`` marker and ``cat --``ing
        the file, so a missing path prints nothing. ``process`` returns
        ``None`` unless stdout starts with ``MARKER + "\\n"``, otherwise
        returning the exact text after that prefix (no trailing-newline
        stripping). On ``SimulatedHost``, ``process`` reads ``remote_files``
        (the byte store shared with ``files`` operations), decoding UTF-8 or
        returning ``None`` when the path is absent.
    """

    #: Marker printed before the ``cat``'d content, only when ``test -e``
    #: passes, so ``process`` can tell an existing (possibly empty) file from
    #: a missing one (no marker on stdout).
    MARKER = "#reemote-sourcesfile"

    @classmethod
    def command(cls, path: str) -> str:
        """Shell printing ``MARKER`` then the file's content, only if it exists.

        The ``test -e`` guard means a missing file produces no output at all
        (not even the marker), while an existing one (empty or not) always
        leads with the marker line. ``test -e`` is a shell builtin, so its
        non-zero exit on a missing path is tolerated by ``run_shell``.
        """
        quoted = shlex.quote(path)
        return f"test -e {quoted} && {{ printf '{cls.MARKER}\\n'; cat -- {quoted}; }}"

    @classmethod
    async def process(cls, host: Host, path: str) -> str | None:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            # SimulatedHost seam: decode the content the simulated remote
            # filesystem holds at the path (None when absent). The same store
            # backs files.put/files.get, so a simulated apt.sources_file write
            # -- which stores its content here -- reads back through this fact.
            data = remote_files.get(path)
            return data.decode("utf-8") if data is not None else None
        # Real transport: cat the file over asyncssh behind the marker, so a
        # missing file (no marker) reads as None rather than empty content.
        stdout = await host.run_shell(cls.command(path))
        prefix = f"{cls.MARKER}\n"
        if not stdout.startswith(prefix):
            return None
        return stdout[len(prefix) :]


class AptUpdateStamp:
    """The mtime of apt's ``update-success-stamp`` file, or ``None`` when missing.

    Read-only; gates cache freshness in [`apt.update`][reemote.modules.apt.apt.update] and [`apt.packages`][reemote.modules.apt.apt.packages]
    when ``cache_valid_time`` is set. A missing or unreadable stamp returns
    ``None``, so callers treat the cache as stale and refresh it.

    **Commands:**

    ```bash
    stat -c %Y /var/lib/apt/periodic/update-success-stamp 2>/dev/null || true
    ```

    **Returns:**

    ``datetime | None``: Naive UTC mtime (e.g. ``datetime(2026, 11, 13, 19, 20, 0)``), or ``None``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``2>/dev/null || true`` masks both a missing stamp file and a missing
        ``stat`` binary (exit 127 becomes 0 with empty stdout), so neither
        raises ``CommandNotFoundError`` or ``CommandError``. ``parse`` reads
        only the first non-blank line, parses it as epoch seconds and returns
        ``datetime.fromtimestamp(seconds, UTC).replace(tzinfo=None)`` (naive
        UTC, comparable to ``datetime.now(UTC).replace(tzinfo=None)`` without
        tzinfo mismatch); ``ValueError``, ``OSError`` and ``OverflowError``
        map to ``None`` so a corrupt stamp forces an update rather than
        aborting. ``apt-get update`` touches this file itself on success, so
        no separate ``touch`` command is needed. On ``SimulatedHost``,
        ``process`` checks ``hasattr(host, "apt_update_stamp")`` (not
        ``is not None``) so a seeded ``None`` value still reads as ``None``
        on the simulated host instead of querying a fake shell.
    """

    #: Absolute path of the stamp ``apt-get update`` writes on success.
    PATH = "/var/lib/apt/periodic/update-success-stamp"

    #: Shell printing the stamp's mtime as an epoch-seconds int, or
    #: nothing when the file is missing (``stat``'s non-zero exit and
    #: stderr swallowed by ``2>/dev/null || true``).
    COMMAND = f"stat -c %Y {PATH} 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> datetime | None:
        """Parse ``stat -c %Y`` output into a naive UTC datetime, or None.

        The first non-blank line is parsed as an epoch-seconds int and
        converted to a naive UTC ``datetime``. Empty output, a non-integer
        line or an out-of-range timestamp all return ``None`` so a corrupt
        stamp forces an update instead of raising. Pure and unit-testable.
        """
        for line in output:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                seconds = int(stripped)
                return datetime.fromtimestamp(seconds, UTC).replace(tzinfo=None)
            except (ValueError, OSError, OverflowError):
                return None
        return None

    @classmethod
    async def process(cls, host: Host) -> datetime | None:
        # The seam value is itself Optional (None means "stamp absent"), so
        # ``getattr(...) is not None`` cannot distinguish a SimulatedHost
        # without a stamp from a real Host; ``hasattr`` is the seam check.
        if hasattr(host, "apt_update_stamp"):
            # SimulatedHost seam: read the in-memory mtime directly.
            # datetime is immutable, so no copy is needed; None (the field's
            # default) is the missing-stamp answer.
            return host.apt_update_stamp  # type: ignore[attr-defined]
        # Real transport: stat the stamp file over asyncssh. A missing file
        # produces empty stdout (the ``|| true`` short-circuits), which
        # parses to None.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class AptPackageUpgrade(TypedDict):
    """One pending package upgrade, returned by [`AptUpgradable`][reemote.modules.apt.apt.AptUpgradable].

    Attributes:
        name (str): The package name, architecture suffixes (``libc6:i386``)
            intact, exactly as ``apt list --upgradable`` prints it.
        installed (str): The currently installed version (the row's
            ``[upgradable from: ...]`` value), epoch prefixes
            (``2:9.1.0016-1ubuntu7.4``) intact, exactly as apt prints it.
        candidate (str): The version ``apt upgrade`` would move the package
            to, epoch prefixes intact.

    Note: Implementation details
        Plain ``TypedDict`` dicts. The ``installed`` and ``candidate`` key
        names match ``AptPackagePolicy`` so the two facts' answers line up.
    """

    name: str
    installed: str
    candidate: str


class AptUpgradable:
    """Packages with a pending upgrade, as a sorted list of ``AptPackageUpgrade`` dicts.

    Lists every package ``apt upgrade`` would move, with both ends of each
    version jump. Unlike [`AptPackages`][reemote.modules.apt.apt.AptPackages] (installed only) or [`AptPolicy`][reemote.modules.apt.apt.AptPolicy]
    (one package at a time), this audits pending version changes in one pass;
    ``apt.packages(latest=True)`` reads it to gate per-package upgrades.

    **Commands:**

    ```bash
    apt list --upgradable 2>/dev/null
    ```

    **Returns:**

    ``list[AptPackageUpgrade]``

    ::: reemote.modules.apt.apt.AptPackageUpgrade
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When ``apt`` is not found on the host (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``PACKAGE_REGEX`` matches ``apt list --upgradable`` rows of the form
        ``name/source-info version arch [upgradable from: old-version]``
        (modeled on ``AptPackages.PACKAGE_REGEX`` with an ``[upgradable from:``
        tail), keeping ``:arch`` suffixes and epoch prefixes while skipping
        the ``Listing...`` header and noise lines. The row's source-info and
        architecture columns are dropped ([`AptPolicy`][reemote.modules.apt.apt.AptPolicy] reports offering
        repositories). ``parse`` maps group 2 to ``candidate`` and group 3 to
        ``installed`` in a name-keyed dict (last row per name wins) and sorts
        by name:

        ```python
        [
            {
                "name": "libc6:i386",
                "installed": "2.39-0ubuntu8.3",
                "candidate": "2.39-0ubuntu8.4",
            },
        ]
        ```

        On ``SimulatedHost``, ``process`` shallow-copies the ``apt_upgradable``
        entries in their seeded order.
    """

    #: Shell listing the upgradable packages over SSH. ``2>/dev/null``
    #: suppresses the ``Listing...`` progress notice on stderr.
    COMMAND = "apt list --upgradable 2>/dev/null"

    #: Upgradable-row regex: ``name/source-info version arch [upgradable from:
    #: old-version]``. The leading anchor and ``[upgradable from:`` tail
    #: filter out headers and noise.
    PACKAGE_REGEX = (
        r"^([a-zA-Z0-9\+\-\.]+(?::[a-zA-Z0-9]+)?)/\S+\s+"
        r"([a-zA-Z0-9:~\.\-\+]+)\s+\S+\s+\[upgradable from: ([a-zA-Z0-9:~\.\-\+]+)\]"
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[AptPackageUpgrade]:
        """Parse ``apt list --upgradable`` rows into sorted upgrade entries.

        Each matching line contributes its candidate version (the row's
        main version column) and installed version (the value inside the
        ``[upgradable from: ...]`` bracket); non-matching lines (the
        ``Listing...`` header, blank lines, rows without the upgradable
        tail) are skipped, a repeated name keeps its last row and the
        entries are sorted by name. Pure and unit-testable.
        """
        upgrades: dict[str, AptPackageUpgrade] = {}
        for line in output:
            matches = re.match(cls.PACKAGE_REGEX, line)
            if matches:
                upgrades[matches.group(1)] = {
                    "name": matches.group(1),
                    "installed": matches.group(3),
                    "candidate": matches.group(2),
                }
        return [upgrades[name] for name in sorted(upgrades)]

    @classmethod
    async def process(cls, host: Host) -> list[AptPackageUpgrade]:
        apt_upgradable = getattr(host, "apt_upgradable", None)
        if apt_upgradable is not None:
            # SimulatedHost seam: read the in-memory state directly. Copy
            # each entry dict so callers never mutate simulated state.
            return [{**upgrade} for upgrade in apt_upgradable]
        # Real transport: list the upgradable packages over asyncssh.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class DebPackageInfo(TypedDict):
    """The name and version of a ``.deb`` file or installed package, returned by [`DebPackage`][reemote.modules.apt.apt.DebPackage].

    Attributes:
        name (str): The package name from the ``Package:`` control field.
        version (str): The package version from the ``Version:`` control
            field, epoch prefixes intact.

    Note: Implementation details
        Plain ``TypedDict`` dicts. The ``Info`` suffix is used because the
        bare [`DebPackage`][reemote.modules.apt.apt.DebPackage] name is the fact class.
    """

    name: str
    version: str


class DebPackage:
    """The name and version of a ``.deb`` file or an installed package, or ``None``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `package` | `str` | A target-host path to a `.deb` file or the name of an installed package. | <em>required</em> |

    If ``package`` is an existing file ending in ``.deb``, its archive metadata
    is read; otherwise the installed package database is queried. Returns
    ``None`` when neither answers (or when ``dpkg`` is missing, which
    ``|| true`` masks). [`apt.deb`][reemote.modules.apt.apt.deb] reads this for
    file metadata and compares against
    [`AptPackages`][reemote.modules.apt.apt.AptPackages].

    **Commands:**

    ```bash
    test -f <package> && case <package> in *.deb) dpkg -I <package> ;; *) dpkg -s <package> 2>/dev/null || true ;; esac || dpkg -s <package> 2>/dev/null || true
    ```

    **Returns:**

    ``DebPackageInfo`` or ``None``.

    ::: reemote.modules.apt.apt.DebPackageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The shell checks ``test -f`` and a ``*.deb`` suffix first so a file
        on disk wins over a same-named installed package; non-matching paths
        fall through ``esac ||`` to a second ``dpkg -s`` call. All ``dpkg``
        non-zero exits and exit 127 are masked by ``|| true``, producing
        empty stdout rather than ``CommandError`` or ``CommandNotFoundError``.
        ``parse`` strips each line (so ``dpkg -I``'s indented fields match)
        and keeps the last ``Package:`` and ``Version:`` matches; both are
        required for a non-``None`` result. On ``SimulatedHost``, ``process``
        checks the ``deb_files`` dict first, then falls back to
        ``host.apt_packages`` using its first listed version
        (``versions[0]``).
    """

    #: Matches the ``Package: <name>`` control field.
    NAME_REGEX = re.compile(r"^Package:\s+([a-zA-Z0-9\+\-\.]+)$")

    #: Matches the ``Version: <version>`` control field; allows epoch colons,
    #: tildes, dots, dashes and plus signs.
    VERSION_REGEX = re.compile(r"^Version:\s+([a-zA-Z0-9:~\.\-\+]+)$")

    @classmethod
    def command(cls, package: str) -> str:
        """Shell reporting ``package``'s name and version.

        Inspects the ``.deb`` archive (``dpkg -I``) when ``package`` is an
        existing file ending in ``.deb``; otherwise queries the installed
        package database (``dpkg -s``). The trailing ``|| true`` swallows a
        non-zero exit so an unknown name produces no output rather than
        failing the gather. The path is shell-quoted.
        """
        quoted = shlex.quote(package)
        return (
            f"test -f {quoted} && case {quoted} in "
            f"*.deb) dpkg -I {quoted} ;; "
            f"*) dpkg -s {quoted} 2>/dev/null || true ;; esac || "
            f"dpkg -s {quoted} 2>/dev/null || true"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> DebPackageInfo | None:
        """Parse ``dpkg``'s ``Package:``/``Version:`` control fields.

        Returns a ``DebPackageInfo`` from the matching lines (each line
        stripped first, so ``dpkg -I``'s tab-indented fields parse), or
        None when either field is missing -- an unknown name or an absent
        ``.deb`` file. Pure and testable.
        """
        name: str | None = None
        version: str | None = None
        for raw in output:
            line = raw.strip()
            name_match = cls.NAME_REGEX.match(line)
            if name_match:
                name = name_match.group(1)
                continue
            version_match = cls.VERSION_REGEX.match(line)
            if version_match:
                version = version_match.group(1)
        if name is None or version is None:
            return None
        return {"name": name, "version": version}

    @classmethod
    async def process(cls, host: Host, package: str) -> DebPackageInfo | None:
        deb_files = getattr(host, "deb_files", None)
        if deb_files is not None:
            # SimulatedHost seam: a ``.deb`` file path (``deb_files``) is
            # queried before an installed package name (``apt_packages``),
            # mirroring ``command``'s file-before-name precedence for ``.deb``
            # paths. Copy the dict so callers never mutate simulated state.
            info = deb_files.get(package)
            if info is not None:
                return dict(info)
            versions = host.apt_packages.get(package)
            if versions:
                return {"name": package, "version": versions[0]}
            return None
        # Real transport: query the .deb file / installed package over asyncssh.
        stdout = await host.run_shell(cls.command(package))
        return cls.parse(stdout.splitlines())


class AptSimulationDict(TypedDict):
    """Proposed change counts from a dry-run ``apt-get``, returned by [`SimulateOperationWillChange`][reemote.modules.apt.apt.SimulateOperationWillChange].

    Attributes:
        upgraded (int): Packages the simulated operation would upgrade.
        newly_installed (int): Packages the simulated operation would install
            anew (dependency pulls and dist-upgrade additions).
        removed (int): Packages the simulated operation would remove.
        not_upgraded (int): Packages the simulated operation would hold back.

    Note: Implementation details
        Plain ``TypedDict`` dicts with integer counts parsed from the
        summary line.
    """

    upgraded: int
    newly_installed: int
    removed: int
    not_upgraded: int


class SimulateOperationWillChange:
    """Proposed change counts of a simulated ``apt-get`` operation, or ``None``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `command` | `str` | The `apt-get` subcommand phrase to simulate, such as `dist-upgrade` (subcommand plus any flags), interpolated **verbatim** as a shell phrase rather than as a single shell-quoted argument. | <em>required</em> |

    Runs the phrase with ``--dry-run``; nothing is changed and no root is
    required. Returns ``None`` when no summary line appears (including when the
    dry-run fails with a non-127 exit status, whose non-zero exit ``run_shell``
    tolerates by default).

    **Commands:**

    ```bash
    LC_ALL=C DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" <command> --dry-run
    ```

    **Returns:**

    ``AptSimulationDict`` or ``None``.

    ::: reemote.modules.apt.apt.AptSimulationDict
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When ``apt-get`` is not found on the host (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``command`` appends ``--dry-run`` to ``command`` and runs it under
        ``LC_ALL=C`` plus ``_noninteractive_apt`` (the same prefix real
        operation commands use, so dependency resolution matches apply).
        ``CHANGES_REGEX`` matches
        ``N upgraded, N newly installed, N to remove and N not upgraded.``
        (note ``CHANGES_REGEX`` ends ``upgraded.$`` where ``.`` is an
        unescaped regex wildcard); ``parse`` returns the first match as ints
        and skips banners, progress and ``Inst``/``Conf``/``Remv`` rows.
        Returning ``None`` on a missing summary line lets callers branch on
        a value instead of exception control flow (e.g. running the real
        command anyway). [`apt.dist_upgrade`][reemote.modules.apt.apt.dist_upgrade] uses these counts to catch
        newly-installed and removed packages too, which [`AptUpgradable`][reemote.modules.apt.apt.AptUpgradable]
        cannot see.

        ```python
        {
            "upgraded": 15,
            "newly_installed": 0,
            "removed": 0,
            "not_upgraded": 0,
        }
        ```

        On ``SimulatedHost``, ``process`` looks up ``command`` in the
        ``apt_simulations`` dict (keyed by the raw subcommand phrase without
        ``--dry-run``) and returns a shallow copy or ``None``.
    """

    #: Regex matching the dry-run summary count line.
    CHANGES_REGEX = re.compile(
        r"^(\d+) upgraded, (\d+) newly installed, (\d+) to remove and (\d+) not upgraded.$"
    )

    @classmethod
    def command(cls, command: str) -> str:
        """Shell simulating ``command`` over SSH without changing anything.

        ``LC_ALL=C`` keeps apt's summary line in English; the
        ``_noninteractive_apt`` prefix matches real operation commands so the
        simulation and the apply resolve dependencies identically.
        """
        return "LC_ALL=C " + _noninteractive_apt(f"{command} --dry-run")

    @classmethod
    def parse(cls, output: Iterable[str]) -> AptSimulationDict | None:
        """Parse the simulation's summary line into change counts.

        The first line matching ``CHANGES_REGEX`` wins; every other line
        (banners, progress output and ``Inst``/``Conf``/``Remv`` detail rows)
        is skipped. Returns ``None`` when no summary line appears.
        Pure and unit-testable.
        """
        for line in output:
            matches = cls.CHANGES_REGEX.match(line)
            if matches:
                return {
                    "upgraded": int(matches.group(1)),
                    "newly_installed": int(matches.group(2)),
                    "removed": int(matches.group(3)),
                    "not_upgraded": int(matches.group(4)),
                }
        return None

    @classmethod
    async def process(cls, host: Host, command: str) -> AptSimulationDict | None:
        apt_simulations = getattr(host, "apt_simulations", None)
        if apt_simulations is not None:
            # SimulatedHost seam: the command-keyed store holds the parsed
            # answers; a phrase absent from it reads as None, like a
            # simulation with no summary line. Copy the dict so callers
            # never mutate simulated state.
            simulation = apt_simulations.get(command)
            return dict(simulation) if simulation is not None else None
        # Real transport: simulate the operation over asyncssh.
        stdout = await host.run_shell(cls.command(command))
        return cls.parse(stdout.splitlines())


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class DebInstallCommand(Command):
    """``dpkg --force-confdef --force-confold -i <src>``: install a ``.deb``.

    ``src`` is shell-quoted. ``ignore_deps_errors`` appends
    ``2> /dev/null || true`` for the first pass of [`apt.deb`][reemote.modules.apt.apt.deb]'s install
    sequence, which tolerates unmet dependencies so the following
    ``AptInstallFixCommand`` can resolve them; the final pass leaves it off so
    a still-broken package fails fast (``CommandError``). Requires root
    elevation (``sudo=True``). Yielded by [`apt.deb`][reemote.modules.apt.apt.deb].

    Note: Implementation details
        Frozen dataclass subclassing ``Command``; only ``shell()`` is
        defined, so apply execution runs through ``Host.run_shell`` with
        ``check=True`` (and host privilege escalation). With
        ``ignore_deps_errors=True`` the trailing ``|| true`` swallows both
        ``dpkg``'s failure exit and exit 127, so a missing ``dpkg`` in pass 1
        is caught by pass 3. The fallback runs ``true`` (a shell builtin),
        not a package manager, so wrapping the whole line in ``sudo`` never
        runs a fallback package install unprivileged.
    """

    src: str
    ignore_deps_errors: bool = False

    def shell(self) -> str:
        base = f"dpkg --force-confdef --force-confold -i {shlex.quote(self.src)}"
        if self.ignore_deps_errors:
            return f"{base} 2> /dev/null || true"
        return base


@dataclass(frozen=True)
class AptInstallFixCommand(Command):
    """``apt-get ... install -f``: resolve a ``.deb``'s unmet dependencies.

    The middle pass of [`apt.deb`][reemote.modules.apt.apt.deb]'s install sequence (also yielded standalone
    by [`apt.fix_broken`][reemote.modules.apt.apt.fix_broken]), between the tolerant and the final ``dpkg -i``.
    ``wait_for_lock`` adds the ``DPkg::Lock::Timeout`` option (``True`` -> 60s,
    an int -> that many seconds). Requires root elevation.

    Note: Implementation details
        Frozen dataclass rendered via ``_noninteractive_apt(\"install -f\", self.wait_for_lock)``,
        giving ``DEBIAN_FRONTEND=noninteractive apt-get -y`` plus confdef/confold
        options and the optional lock timeout.
    """

    wait_for_lock: bool | int = False

    def shell(self) -> str:
        return _noninteractive_apt("install -f", self.wait_for_lock)


@dataclass(frozen=True)
class AptRemoveCommand(Command):
    """``apt-get ... remove <names>``: remove installed packages by name.

    The ``present=False`` direction of [`apt.deb`][reemote.modules.apt.apt.deb] and [`apt.packages`][reemote.modules.apt.apt.packages].
    ``packages`` are shell-quoted; ``wait_for_lock`` adds the
    ``DPkg::Lock::Timeout`` option. ``purge`` switches the verb to
    ``apt-get purge`` (``apt.packages(purge=True)``), removing configuration
    files alongside the package, and ``extra_args`` inserts additional
    uninstall arguments verbatim before the shell-quoted names. Requires
    root elevation.
    """

    packages: tuple[str, ...]
    wait_for_lock: bool | int = False
    purge: bool = False
    extra_args: str | None = None

    def shell(self) -> str:
        command = "purge" if self.purge else "remove"
        if self.extra_args:
            command += f" {self.extra_args}"
        base = _noninteractive_apt(command, self.wait_for_lock)
        names = " ".join(shlex.quote(package) for package in self.packages)
        return f"{base} {names}"


async def deb(
    ctx: OpContext,
    src: str,
    present: bool = True,
    wait_for_lock: bool | int = False,
    package: str | None = None,
    version: str | None = None,
    update_cache: bool = False,
    cache_valid_time: int = 0,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install or remove a ``.deb`` file package already on the target host.

    ``src`` must be a path on the target host (upload or stage a remote URL
    first with ``files.put`` or ``files.download_url``); a ``src`` with a URL
    scheme raises ``ValueError``. The install runs a three-pass sequence
    (tolerant ``dpkg -i``, ``apt-get install -f`` to resolve dependencies,
    then a strict ``dpkg -i``) and needs root (``sudo=True``). ``present=False``
    removes the package only when the file's exact version is installed.
    If the staged file is absent and ``package`` is omitted, the operation
    is a no-op with a reason in ``ctx.reason`` rather than failing on a
    missing file.

    Args:
        ctx (OpContext): Execution context for the operation.
        src (str): Path to the ``.deb`` file on the *target host*.
        present (bool, optional): Whether the package should be installed.
            Defaults to True.
        wait_for_lock (bool | int, optional): Wait for the apt lock instead of
            failing instantly; ``True`` waits up to 60 seconds, an int sets
            the timeout in seconds. Defaults to False.
        package (str | None, optional): The name the ``.deb`` provides -- an
            *identity hint* used only when the file itself answers nothing
            (absent, unreadable or cleaned up), so presence falls back to the
            installed package database instead of the artifact. Ignored when
            the file is readable, which stays authoritative. Spelled
            ``package`` rather than ``name`` because ``op()`` consumes ``name``
            as the request label. Defaults to None.
        version (str | None, optional): The version the ``package`` hint pins
            to -- a literal version or a glob pattern (``16.*``) matched the
            [`apt.packages`][reemote.modules.apt.apt.packages] way. Without it any installed version of
            ``package`` satisfies the request; with it only that version does.
            Requires ``package``. Defaults to None.
        update_cache (bool, optional): Refresh the package index with
            ``apt-get update`` after the package is installed or removed.
            The ``AptUpdateCommand`` is yielded only on a real change
            and *after* the three-pass install sequence or the removal, so a
            converged host yields nothing at all. Defaults to False.
        cache_valid_time (int, optional): Accepted for compatibility but inert
            here: a package change always forces the refresh, because a fresh
            ``AptUpdateStamp`` predates the change and gating on it would skip
            the refresh exactly when it is needed. The stamp is never
            consulted (unlike [`apt.update`][reemote.modules.apt.apt.update] and [`apt.packages`][reemote.modules.apt.apt.packages]). Defaults to 0.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    dpkg --force-confdef --force-confold -i <src> 2> /dev/null || true
    DEBIAN_FRONTEND=noninteractive apt-get -y ... install -f
    dpkg --force-confdef --force-confold -i <src>
    # or on removal: apt-get ... remove <name>
    # optionally last when update_cache=True: apt-get update
    ```

    On an install when the file is readable and not yet installed at the
    file's version, yields ``DebInstallCommand`` (``ignore_deps_errors=True``),
    ``AptInstallFixCommand`` and ``DebInstallCommand`` (strict), plus
    ``AptUpdateCommand`` when ``update_cache=True``. On removal of an
    installed matching package, yields ``AptRemoveCommand`` (then
    ``AptUpdateCommand`` if ``update_cache=True``). When the file is absent
    and ``package`` is given, presence is checked against [`AptPackages`][reemote.modules.apt.apt.AptPackages]
    with ``version`` (if set) matched via ``_pin_satisfied_by_any``.

    Raises:
        ValueError: When ``src`` has a URL scheme, or ``version`` is given without ``package``.
        CommandNotFoundError: When a command run on the host is not found (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # Install a .deb already staged on the host (upload it first with files.put)
        yield op(
            apt.deb,
            name="Install the local package",
            src="/tmp/pkg.deb",
            sudo=True,
        )

        # Remove the package the .deb provides
        yield op(
            apt.deb,
            name="Remove the local package",
            src="/tmp/pkg.deb",
            present=False,
            sudo=True,
        )

        # Name the package so the request still converges once the staged
        # artifact is cleaned out of /tmp: the installed database answers.
        yield op(
            apt.deb,
            name="Install the vendor release package",
            src="/tmp/vendor-release.deb",
            package="vendor-release",
            version="1.2",
            sudo=True,
        )

        # Install a repository-configuration .deb and refresh the index in
        # the same request -- the update follows the install and a converged
        # host yields nothing, so no separate (stateless) apt.update is needed
        yield op(
            apt.deb,
            name="Add the vendor repository",
            src="/tmp/vendor-release.deb",
            package="vendor-release",
            update_cache=True,
            sudo=True,
        )
        ```

    Note: Implementation details
        Both validation checks run inside the generator body on first
        iteration, not at ``op()`` call time. The generator reads
        ``DebPackage(src)`` and [`AptPackages`][reemote.modules.apt.apt.AptPackages] before branching: when the
        file answers it is authoritative (``installed_name`` is set only if
        the file's exact version is in the installed ``versions`` list); only
        when ``info is None`` does it fall back to ``package`` (and optional
        ``version`` glob check via ``_pin_satisfied_by_any``). Without that
        fallback an artifact cleaned out of ``/tmp`` between phases would
        make ``present=True`` plan a ``dpkg -i`` on a missing file (which
        apply would fail on) and ``present=False`` miss an installed package.
        When ``info is None`` and no ``package`` hint is given, ``process``
        re-reads [`DebPackage`][reemote.modules.apt.apt.DebPackage] at apply phase anyway because facts are
        cached per phase and re-fetched when the operation re-runs after
        staging, but the plan phase reports the honest no-op immediately.
        ``AptInstallFixCommand`` and ``AptRemoveCommand`` receive ``deb``'s
        ``wait_for_lock``; ``DebInstallCommand`` and ``AptUpdateCommand`` take
        no lock-timeout option and are constructed with their defaults.
        ``cache_valid_time`` is intentionally never read: the change gate
        already forces the refresh, whereas a fresh stamp would predate the
        change and wrongly skip it.
    """
    if urlparse(src).scheme:
        raise ValueError(
            "apt.deb does not support a URL src (it installs a binary .deb "
            "that must already be on the host); stage it with files.download_url "
            f"first, got: {src}"
        )
    if version is not None and package is None:
        raise ValueError(
            "apt.deb's version pins the package named by package=; pass "
            f"package= too, got version={version!r} with no package"
        )

    info = await ctx.facts.get(DebPackage, src)
    current = await ctx.facts.get(AptPackages)
    installed = {entry["name"]: entry["versions"] for entry in current}

    # ``staged_absent`` marks the fallback path, where the identity came from
    # the hint and the reasons have to say so; ``installed_name`` is set only
    # when the package is already installed and carries the name removal uses.
    if info is not None:
        staged_absent = False
        name: str = info["name"]
        installed_name: str | None = (
            name if info["version"] in installed.get(name, []) else None
        )
    elif package is not None:
        staged_absent = True
        name = package
        versions = installed.get(package, [])
        satisfied = (
            bool(versions)
            if version is None
            else _pin_satisfied_by_any(version, versions)
        )
        installed_name = package if satisfied else None
    else:
        # Neither the file nor a hint names the package, so nothing can be
        # resolved: report the no-op instead of planning a ``dpkg -i``
        # whose final pass would fail on the absent path. A file
        # staged later in the same deploy is still installed by the apply
        # phase, which re-reads ``DebPackage`` against the file that exists by
        # then.
        ctx.reason = f"deb {src} is absent and no package= given, nothing to do"
        return

    if present:
        if installed_name is not None:
            ctx.reason = (
                f"deb {name} is installed (staged file {src} absent)"
                if staged_absent
                else f"deb {src} is installed"
            )
        elif staged_absent:
            # The hint says the package is wanted and the database says it is
            # not there, but the artifact to install is gone: name it rather
            # than run ``dpkg -i`` on a missing path.
            ctx.reason = (
                f"deb {name} not installed and staged file {src} absent, "
                "cannot install"
            )
        else:
            ctx.changed = True
            ctx.reason = f"deb {src} not installed, will install"
            yield DebInstallCommand(src=src, ignore_deps_errors=True)
            yield AptInstallFixCommand(wait_for_lock=wait_for_lock)
            yield DebInstallCommand(src=src)
            if update_cache:
                ctx.reason += "; apt update"
                yield AptUpdateCommand()
    else:
        if installed_name is not None:
            ctx.changed = True
            ctx.reason = (
                f"deb {name} installed, will remove (staged file {src} absent)"
                if staged_absent
                else f"deb {src} installed, will remove"
            )
            yield AptRemoveCommand(
                packages=(installed_name,), wait_for_lock=wait_for_lock
            )
            if update_cache:
                ctx.reason += "; apt update"
                yield AptUpdateCommand()
        elif staged_absent:
            ctx.reason = f"deb {name} is not installed (staged file {src} absent)"
        else:
            ctx.reason = f"deb {src} is not installed"


@dataclass(frozen=True)
class AptDistUpgradeCommand(Command):
    """``apt-get ... dist-upgrade``: upgrade every package, resolving deps.

    Yielded by [`apt.dist_upgrade`][reemote.modules.apt.apt.dist_upgrade] (and its ``shell()`` is elevated by the
    driver's ``sudo``/``su`` handling). Uses ``_noninteractive_apt``, which sets
    ``DEBIAN_FRONTEND=noninteractive`` and passes ``-y`` with the
    ``--force-confdef`` and ``--force-confold`` dpkg options plus
    ``wait_for_lock``'s ``DPkg::Lock::Timeout`` option (``True`` -> 60s, an int
    -> that many seconds).

    Note: Implementation details
        Rendered by ``_noninteractive_apt("dist-upgrade", self.wait_for_lock)``.
        ``dist-upgrade`` may install new dependencies and remove conflicting
        packages, unlike plain ``upgrade``.
    """

    wait_for_lock: bool | int = False

    def shell(self) -> str:
        return _noninteractive_apt("dist-upgrade", self.wait_for_lock)


async def dist_upgrade(
    ctx: OpContext,
    wait_for_lock: bool | int = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Upgrade all apt packages with ``dist-upgrade``, resolving dependencies.

    Simulates ``dist-upgrade`` first and skips when the simulation reports all
    zero counts. Unlike [`apt.upgrade`][reemote.modules.apt.apt.upgrade], ``dist-upgrade`` may install new
    dependencies and remove conflicting packages. This operation never passes
    ``--autoremove``; use [`apt.auto_remove`][reemote.modules.apt.apt.auto_remove] to remove orphaned dependencies.
    Pass ``sudo=True`` (or ``su=True``) because upgrading writes the root-owned
    dpkg database.

    Args:
        ctx (OpContext): Execution context for the operation.
        wait_for_lock (bool | int, optional): Wait for the apt lock instead of
            failing instantly; ``True`` waits up to 60 seconds, an int sets
            the timeout in seconds. Defaults to False.
        **kwargs: Additional keyword arguments (such as ``name``).

    **Commands yielded:**

    ```bash
    DEBIAN_FRONTEND=noninteractive apt-get -y ... dist-upgrade
    ```

    One ``AptDistUpgradeCommand`` when [`SimulateOperationWillChange`][reemote.modules.apt.apt.SimulateOperationWillChange] for
    ``"dist-upgrade"`` reports non-zero counts or returns ``None`` (failed
    simulation runs the real command anyway). Skips with no change when every
    simulation count -- including ``not_upgraded`` -- is zero.

    Raises:
        CommandNotFoundError: When ``apt-get`` is not found on the host (exit status 127).
        CommandError: When ``dist-upgrade`` exits non-zero during apply.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # Upgrade every package, resolving dependencies (apt-get dist-upgrade)
        yield op(
            apt.dist_upgrade,
            name="Full dist-upgrade",
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads [`SimulateOperationWillChange`][reemote.modules.apt.apt.SimulateOperationWillChange] with key ``"dist-upgrade"`` and
        tests ``changes is not None and not any(changes.values())`` for the
        no-op gate, so a non-zero ``not_upgraded`` count alone triggers the
        command. ``None`` (no summary line matched) yields the command with
        reason ``"dist-upgrade simulation failed, will run anyway"`` so the
        real command reports the underlying apt error. ``**kwargs`` absorbs
        extra global arguments.
    """
    changes = await ctx.facts.get(SimulateOperationWillChange, "dist-upgrade")
    if changes is not None and not any(changes.values()):
        ctx.reason = "dist-upgrade skipped, no changes would be performed"
    else:
        ctx.changed = True
        if changes is None:
            ctx.reason = "dist-upgrade simulation failed, will run anyway"
        else:
            ctx.reason = (
                f"dist-upgrade will change packages ({changes['upgraded']} upgraded, "
                f"{changes['newly_installed']} newly installed, "
                f"{changes['removed']} to remove, "
                f"{changes['not_upgraded']} not upgraded)"
            )
        yield AptDistUpgradeCommand(wait_for_lock=wait_for_lock)


@dataclass(frozen=True)
class AptAutoRemoveCommand(Command):
    """``apt-get ... autoremove``: remove no-longer-needed dependencies.

    Yielded by [`apt.auto_remove`][reemote.modules.apt.apt.auto_remove] when [`AptAutoremovable`][reemote.modules.apt.apt.AptAutoremovable] is non-empty.
    Rendered via ``_noninteractive_apt`` with noninteractive frontend, ``-y``,
    ``confdef``/``confold`` options and the optional ``DPkg::Lock::Timeout``
    from ``wait_for_lock`` (``True`` -> 60s, int -> seconds).
    """

    wait_for_lock: bool | int = False

    def shell(self) -> str:
        return _noninteractive_apt("autoremove", self.wait_for_lock)


async def auto_remove(
    ctx: OpContext,
    wait_for_lock: bool | int = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Remove transitive dependencies that are no longer needed.

    Reads [`AptAutoremovable`][reemote.modules.apt.apt.AptAutoremovable] and runs ``apt-get autoremove`` only when
    orphaned dependencies exist, so a converged host reports no change.
    Standalone cleanup that does not upgrade packages. Pass ``sudo=True`` (or
    ``su=True``) because removing packages needs root.

    Args:
        ctx (OpContext): Execution context for the operation.
        wait_for_lock (bool | int, optional): Wait for the apt lock instead of
            failing instantly; ``True`` waits up to 60 seconds, an int sets
            the timeout in seconds. Defaults to False.
        **kwargs: Additional keyword arguments (such as ``name``).

    **Commands yielded:**

    ```bash
    DEBIAN_FRONTEND=noninteractive apt-get -y ... autoremove
    ```

    One ``AptAutoRemoveCommand`` when [`AptAutoremovable`][reemote.modules.apt.apt.AptAutoremovable] returns a non-empty
    list; nothing otherwise.

    Raises:
        CommandNotFoundError: When ``apt-get`` is not found on the host (exit status 127).
        CommandError: When ``autoremove`` exits non-zero during apply.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # Remove no-longer-needed dependencies (apt-get autoremove)
        yield op(
            apt.auto_remove,
            name="Remove orphaned dependencies",
            sudo=True,
        )
        ```

    Note: Implementation details
        [`AptAutoremovable`][reemote.modules.apt.apt.AptAutoremovable] simulates ``apt-get --just-print autoremove`` and
        returns sorted ``AptPackageInfo`` entries; a non-empty list yields
        ``AptAutoRemoveCommand(wait_for_lock=wait_for_lock)`` with the sorted
        package names joined into ``ctx.reason`` (deterministic across phases),
        and an empty list sets ``ctx.reason = "no autoremovable packages"``.
    """
    removable = await ctx.facts.get(AptAutoremovable)
    if removable:
        ctx.changed = True
        names = ", ".join(entry["name"] for entry in removable)
        ctx.reason = f"autoremovable packages will be removed: {names}"
        yield AptAutoRemoveCommand(wait_for_lock=wait_for_lock)
    else:
        ctx.reason = "no autoremovable packages"


# --- apt.clean / apt.autoclean ------------------------------------------------


@dataclass(frozen=True)
class AptCleanCommand(Command):
    """``apt-get clean`` or ``apt-get autoclean``: remove cached package files.

    ``autoclean=False`` (the default) removes every retrieved package file;
    ``autoclean=True`` keeps files that are still downloadable from a
    configured repository. Neither form changes installed packages, and
    ``shell()`` renders the bare ``apt-get clean``/``apt-get autoclean`` (no
    ``-y``, noninteractive env or lock-timeout wrapper) -- flag the yielding
    request ``sudo=True`` to clear root-owned archives. Yielded by [`apt.clean`][reemote.modules.apt.apt.clean]
    and [`apt.autoclean`][reemote.modules.apt.apt.autoclean].
    """

    autoclean: bool = False

    @property
    def command_phrase(self) -> str:
        return "autoclean" if self.autoclean else "clean"

    def shell(self) -> str:
        return f"apt-get {self.command_phrase}"


async def clean(ctx: OpContext, **kwargs: Any) -> AsyncGenerator[Command]:
    """Remove all cached apt package files with ``apt-get clean``.

    Removes retrieved ``.deb`` files from apt's archives (including the
    ``partial`` directory) without uninstalling packages. The operation is
    stateless: it always reports ``ctx.changed = True`` and yields the command.
    Use [`apt.autoclean`][reemote.modules.apt.apt.autoclean] to remove only obsolete archives, or skip this
    operation when nothing needs cleaning. Pass ``sudo=True`` to clear
    root-owned archives.

    Args:
        ctx (OpContext): Execution context for the operation.
        **kwargs: Additional keyword arguments (such as ``name``).

    **Commands yielded:**

    ```bash
    apt-get clean
    ```

    Always yields one ``AptCleanCommand`` (``autoclean=False``).

    Raises:
        CommandNotFoundError: When ``apt-get`` is not found on the host (exit status 127).
        CommandError: When ``apt-get clean`` exits non-zero during apply.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # Remove every cached .deb file
        yield op(apt.clean, name="Clear apt package cache", sudo=True)
        ```

    Note: Implementation details
        Reads no facts: ``ctx.changed`` and ``ctx.reason = "apt clean"`` are set
        unconditionally before yielding ``AptCleanCommand()``.
    """

    ctx.changed = True
    ctx.reason = "apt clean"
    yield AptCleanCommand()


async def autoclean(ctx: OpContext, **kwargs: Any) -> AsyncGenerator[Command]:
    """Remove cached apt package files that are no longer downloadable.

    Unlike [`apt.clean`][reemote.modules.apt.apt.clean], keeps cached files still downloadable from a
    configured repository. [`AptAutocleanPending`][reemote.modules.apt.apt.AptAutocleanPending] simulates the cleanup first:
    a clean cache is a no-op, while proposed deletions run ``apt-get autoclean``
    and report a change. Pass ``sudo=True`` for the real cleanup; the read-only
    simulation retries elevated on its own only if apt denies archive access.

    Args:
        ctx (OpContext): Execution context for the operation.
        **kwargs: Additional keyword arguments (such as ``name``).

    **Commands yielded:**

    ```bash
    apt-get autoclean
    ```

    One ``AptCleanCommand(autoclean=True)`` when [`AptAutocleanPending`][reemote.modules.apt.apt.AptAutocleanPending] is
    ``True``; nothing otherwise.

    Raises:
        CommandNotFoundError: When ``apt-get`` is not found on the host (exit status 127).
        CommandError: When the fact's simulation or the apply command fails.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # Remove only obsolete cached .deb files
        yield op(apt.autoclean, name="Clear obsolete apt package cache", sudo=True)
        ```

    Note: Implementation details
        [`AptAutocleanPending`][reemote.modules.apt.apt.AptAutocleanPending] parses ``LC_ALL=C apt-get --simulate autoclean``
        for ``Del`` rows (escalating once via ``run_shell_privileged_auto`` on a
        permission-denied non-zero exit). ``False`` sets ``ctx.reason`` to
        ``"no obsolete cached apt packages"`` without yielding.
    """
    pending = await ctx.facts.get(AptAutocleanPending)
    if not pending:
        ctx.reason = "no obsolete cached apt packages"
        return
    ctx.changed = True
    ctx.reason = "obsolete cached apt packages will be removed"
    yield AptCleanCommand(autoclean=True)


async def fix_broken(
    ctx: OpContext,
    wait_for_lock: bool | int = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Repair broken packages and unsatisfied apt dependencies.

    Reads [`AptBrokenPackages`][reemote.modules.apt.apt.AptBrokenPackages] and [`AptBrokenDependencies`][reemote.modules.apt.apt.AptBrokenDependencies] and runs
    ``apt-get install -f`` only when either reports a problem. A healthy host
    is a no-op, so repeating the operation converges. Pass ``sudo=True``
    because dependency repair changes installed packages.

    Args:
        ctx (OpContext): Execution context for the operation.
        wait_for_lock (bool | int, optional): Wait for the apt lock instead of
            failing instantly; ``True`` waits up to 60 seconds, an int sets
            the timeout in seconds. Defaults to False.
        **kwargs: Additional keyword arguments (such as ``name``).

    **Commands yielded:**

    ```bash
    DEBIAN_FRONTEND=noninteractive apt-get -y ... install -f
    ```

    One ``AptInstallFixCommand`` when either broken-packages or
    broken-dependencies check is positive; nothing when both are clean.

    Raises:
        CommandNotFoundError: When ``apt-get`` or ``dpkg-query`` is not found (exit status 127).
        CommandError: When a fact's probe or the repair command fails during apply.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # Repair incomplete packages and unsatisfied dependencies
        yield op(
            apt.fix_broken,
            name="Repair broken packages",
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads both facts on every run; ``ctx.reason`` names broken package names
        (from [`AptBrokenPackages`][reemote.modules.apt.apt.AptBrokenPackages]) and/or ``"broken dependencies"`` joined by
        ``"; "`` inside ``"apt repair needed (...)"``. ``AptInstallFixCommand``
        is shared with [`apt.deb`][reemote.modules.apt.apt.deb]'s three-step install sequence.
    """

    broken = await ctx.facts.get(AptBrokenPackages)
    dependencies_broken = await ctx.facts.get(AptBrokenDependencies)
    if not broken and not dependencies_broken:
        ctx.reason = "no broken packages or dependencies"
        return
    ctx.changed = True
    reasons = []
    if broken:
        names = ", ".join(entry["name"] for entry in broken)
        reasons.append(f"broken packages: {names}")
    if dependencies_broken:
        reasons.append("broken dependencies")
    ctx.reason = f"apt repair needed ({'; '.join(reasons)})"
    yield AptInstallFixCommand(wait_for_lock=wait_for_lock)


@dataclass(frozen=True)
class AptBuildDepCommand(Command):
    """``apt-get ... build-dep <package>``: install a source package's build deps.

    ``package`` is shell-quoted (a single source package name or spec).
    ``command_phrase`` returns ``build-dep <quoted-package>``, used both for
    ``shell()`` via ``_noninteractive_apt`` (noninteractive frontend, ``-y``,
    ``confdef``/``confold`` options and ``wait_for_lock``'s lock timeout) and as
    the [`SimulateOperationWillChange`][reemote.modules.apt.apt.SimulateOperationWillChange] lookup key in [`apt.build_dep`][reemote.modules.apt.apt.build_dep].
    """

    package: str
    wait_for_lock: bool | int = False

    @property
    def command_phrase(self) -> str:
        """The matching [`SimulateOperationWillChange`][reemote.modules.apt.apt.SimulateOperationWillChange] cache key."""
        return f"build-dep {shlex.quote(self.package)}"

    def shell(self) -> str:
        return _noninteractive_apt(self.command_phrase, self.wait_for_lock)


async def build_dep(
    ctx: OpContext,
    package: str,
    update_cache: bool = False,
    cache_valid_time: int = 0,
    wait_for_lock: bool | int = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install the build dependencies of a source package.

    Runs ``apt-get build-dep`` only when its dry run proposes package changes,
    unless an index refresh is required first. The target must have source
    repositories (``deb-src``) enabled; this operation does not add them (see
    [`apt.sources_file`][reemote.modules.apt.apt.sources_file] with ``types="deb-src"``). Pass ``sudo=True`` because
    build-dep installs packages.

    Args:
        ctx (OpContext): Execution context for the operation.
        package (str): Source package whose build dependencies should be
            present; must be non-blank.
        update_cache (bool, optional): Refresh package indexes before resolving
            build dependencies. When a refresh is required, the build-dep
            command runs unconditionally after ``AptUpdateCommand`` without
            simulating against stale indexes (and ``ctx.changed`` is set even
            if build dependencies were already satisfied). Defaults to False.
        cache_valid_time (int, optional): With ``update_cache=True``, skip the
            refresh when apt's update stamp is younger than this many seconds.
            Defaults to 0 (always refresh).
        wait_for_lock (bool | int, optional): Wait for the apt lock instead of
            failing instantly; ``True`` waits up to 60 seconds, an int sets
            the timeout in seconds. Defaults to False.
        **kwargs: Additional keyword arguments (such as ``name``).

    **Commands yielded:**

    ```bash
    # when update_cache=True and stamp stale/missing:
    apt-get ... update
    DEBIAN_FRONTEND=noninteractive apt-get -y ... build-dep <package>
    # otherwise, only when the dry run proposes changes (or fails):
    DEBIAN_FRONTEND=noninteractive apt-get -y ... build-dep <package>
    ```

    Raises:
        ValueError: When ``package`` is empty or whitespace-only (raised when the generator is first iterated).
        CommandNotFoundError: When ``apt-get`` is not found on the host (exit status 127).
        CommandError: When a command run on the host exits non-zero.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # Install the build dependencies declared by the hello source package
        yield op(
            apt.build_dep,
            package="hello",
            name="Install build dependencies",
            sudo=True,
        )
        ```

    Note: Implementation details
        With ``update_cache=True`` and ``cache_valid_time > 0``, ``AptUpdateStamp``
        is compared against the controller's naive UTC clock (strictly less than
        ``cache_valid_time`` seconds). A stale/missing stamp yields
        ``AptUpdateCommand`` and ``AptBuildDepCommand`` immediately and returns,
        skipping [`SimulateOperationWillChange`][reemote.modules.apt.apt.SimulateOperationWillChange] because ``materialize`` collects
        all commands before running any, so the simulation would read pre-refresh
        indexes. Otherwise [`SimulateOperationWillChange`][reemote.modules.apt.apt.SimulateOperationWillChange] is queried with
        ``command.command_phrase`` and gated only on ``upgraded``,
        ``newly_installed`` and ``removed`` (ignoring ``not_upgraded`` so unrelated
        held-back packages do not cause perpetual changes). ``changes is None``
        runs the command anyway.
    """

    if not package.strip():
        raise ValueError("package must not be empty")

    # Refresh source-package metadata before resolving build dependencies.
    if update_cache:
        fresh = False
        if cache_valid_time > 0:
            stamp = await ctx.facts.get(AptUpdateStamp)
            now = datetime.now(UTC).replace(tzinfo=None)
            fresh = (
                stamp is not None
                and (now - stamp).total_seconds() < cache_valid_time
            )
        if fresh:
            ctx.reason = "apt update skipped, cache is fresh"
        else:
            ctx.changed = True
            ctx.reason = (
                "apt update; build dependencies will be installed after index refresh"
            )
            yield AptUpdateCommand(wait_for_lock=wait_for_lock)
            yield AptBuildDepCommand(package=package, wait_for_lock=wait_for_lock)
            return

    command = AptBuildDepCommand(package=package, wait_for_lock=wait_for_lock)
    changes = await ctx.facts.get(SimulateOperationWillChange, command.command_phrase)
    # ``not_upgraded`` counts unrelated packages held back across the host;
    # only proposed mutations make this operation non-idempotent.
    if changes is not None and not any(
        changes[key] for key in ("upgraded", "newly_installed", "removed")
    ):
        ctx.reason = (
            f"{ctx.reason}; " if ctx.reason else ""
        ) + "build dependencies already present"
        return

    ctx.changed = True
    reason = (
        "build-dependency simulation failed, will run anyway"
        if changes is None
        else (
            f"build dependencies will change packages ({changes['upgraded']} upgraded, "
            f"{changes['newly_installed']} newly installed, "
            f"{changes['removed']} to remove)"
        )
    )
    ctx.reason = f"{ctx.reason}; {reason}" if ctx.reason else reason
    yield command


# --- apt.key -------------------------------------------------------------------


def _key_spool_path(dest: str) -> str:
    """The deterministic ``/tmp`` spool *file* path [`apt.key`][reemote.modules.apt.apt.key] uploads to.

    The key stream is spooled inside a per-dest directory rather than at the
    top level of ``/tmp``: the directory name is derived from the resolved
    keyring path's sha1 so two keys targeting different paths never share
    (and clobber) one spool, while the same dest always yields the same name
    in both phases -- the request sequence stays deterministic. The stream is
    spooled to a fixed ``key.gpg`` file inside that directory, and the
    elevated install ``rm -rf``s the whole directory afterwards, so no
    leftover lands in ``/tmp``. The name avoids *collisions*, not a hostile
    local user: it is predictable, so on a multi-tenant host the ``/tmp``
    spool is still a symlink-race exposure (the same trade-off the other
    spool-and-install operations make).
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-apt-key-{digest}/key.gpg"


def _clean_keyid(keyid: str) -> str:
    """Normalize a GPG key id by removing ``0x``/``0X`` and uppercasing.

    Strips surrounding whitespace and every ``0x``/``0X`` occurrence, then
    uppercases hex digits so callers may pass short ids, long ids or full
    fingerprints with or without the prefix.
    """
    return keyid.strip().replace("0x", "").replace("0X", "").upper()


def _matches_keyid(entry: AptKey, clean_key: str) -> bool:
    """Whether one [`AptKeys`][reemote.modules.apt.apt.AptKeys] entry is the key ``clean_key`` names.

    Compares the normalized (uppercase) ``clean_key`` against the primary key's
    ``id`` and ``fingerprint`` (when present) and every subkey's ``id`` and
    ``fingerprint``. A candidate matches when it equals, ends with or is a
    suffix of ``clean_key`` -- covering 8-hex short ids, 16-hex long ids and
    40-hex fingerprints. Non-matching ids simply return ``False`` so the
    caller proceeds with installation.
    """
    candidates = [entry["id"]]
    fingerprint = entry.get("fingerprint")
    if fingerprint:
        candidates.append(fingerprint)
    for subkey in entry.get("subkeys", []):
        candidates.append(subkey["id"])
        if subkey.get("fingerprint"):
            candidates.append(subkey["fingerprint"])
    known = {candidate.upper() for candidate in candidates}
    return any(
        candidate == clean_key
        or candidate.endswith(clean_key)
        or clean_key.endswith(candidate)
        for candidate in known
    )


@dataclass(frozen=True)
class AptKeyUploadCommand(TransferCommand):
    """Spool the GPG key stream to a ``/tmp`` path on the target host.

    The first half of [`apt.key`][reemote.modules.apt.apt.key] and a *non-shell* descriptor: it copies the
    IO-like key content over the connection's scp channel via
    ``Host.upload_file`` rather than running shell text, so it has no
    ``shell()`` and its loggable form is the ``__str__`` rendering
    ``command_shell`` falls back to. The copy rides as the login user --
    transfers are unprivileged, so the request's ``sudo`` does not apply to it
    (and ``command_shell`` renders it without the prefix) -- which is why the
    spool path is world-writable ``/tmp`` rather than a root-owned directory.
    ``src`` is the IO-like object itself (never a path): ``OperationRequest``
    compares it by identity, so a deploy must pass the *same* stream object in
    every phase -- define it once (e.g. at module level), not inside the
    generator.

    Note: Implementation details
        ``transfer`` runs ``mkdir -p`` on the parent spool directory
        unprivileged via ``host.run_shell`` before ``host.upload_file`` (scp
        creates no parent directories). The parent directory is the
        sha1-derived ``/tmp/reemote-apt-key-<digest>`` directory, removed by
        ``AptKeyInstallCommand`` afterwards. ``__str__`` logs
        ``scp <src.name or '<stream>'> -> <dest>``.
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
class AptKeyInstallCommand(Command):
    """Install the spooled key as a binary keyring file, then remove the spool.

    The elevated second half of [`apt.key`][reemote.modules.apt.apt.key] (yield with ``sudo=True``).
    ``shell()`` wraps an ``&&`` chain in ``sh -c`` so every step runs elevated:
    create the destination directory, sniff the spool content for
    ``BEGIN PGP PUBLIC KEY BLOCK`` (ASCII-armored keys are dearmored with
    ``gpg --batch --yes --dearmor``; binary keys are copied verbatim), set mode
    ``0644`` and remove the spool directory. All paths are shell-quoted.

    Note: Implementation details
        Uses ``sh -c`` rather than a bare privilege prefix because the driver
        elevates the whole shell string, keeping cleanup of the login-user
        spool consistent with ``/tmp`` directory ownership. ``grep -q`` checks
        content rather than the ``dest`` extension so armored input to a
        ``.gpg`` path is still dearmored (which ``apt-key``-style ``signed-by``
        consumers expect). ``gpg --batch`` alone refuses to overwrite an
        existing output file; ``--yes`` is required so re-installing over an
        existing keyring succeeds. ``rm -rf`` removes the sha1-named parent
        spool directory rather than just ``spool`` so nothing is left in
        ``/tmp``.
    """

    spool: str  # where AptKeyUploadCommand wrote the key stream
    dest: str  # resolved keyring file path on the target host

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        # The spool file lives inside a sha1-derived /tmp directory; remove
        # the whole directory so no leftover lands in /tmp.
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        dest = shlex.quote(self.dest)
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        marker = shlex.quote("BEGIN PGP PUBLIC KEY BLOCK")
        inner = (
            f"mkdir -p {parent} && "
            f"if grep -q {marker} {spool}; then "
            f"gpg --batch --yes --dearmor -o {dest} {spool}; "
            f"else cp {spool} {dest}; fi && "
            f"chmod 0644 {dest} && rm -rf {spool_dir}"
        )
        return f"sh -c {shlex.quote(inner)}"


async def key(
    ctx: OpContext,
    src: IO[Any],
    dest: str,
    keyid: str | None = None,
    update_cache: bool = False,
    cache_valid_time: int = 0,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install a GPG keyring file for APT.

    Uploads the key stream to a temporary ``/tmp`` spool and installs it under
    ``dest`` (dearmoring ASCII-armored keys and copying binary keys verbatim,
    mode ``0644``). Only installing is supported; remove keyring files with the
    ``files`` module. Pass ``sudo=True`` (or ``su=True``) because writing under
    ``/etc/apt/keyrings/`` and running ``gpg`` on protected paths need root.

    Args:
        ctx (OpContext): Execution context for the operation.
        src (IO[Any]): The key content as a seekable IO-like object on the
            control machine (e.g. ``io.BytesIO`` or a binary file opened with
            ``open()``), rewound before upload; ASCII-armored and binary key
            content are both accepted. Must be a stream, not a filename or URL
            string, and must be the **same object** across deploy phases
            (define it once at module level) because requests compare it by
            identity.
        dest (str): Keyring filename or absolute path on the target host. A
            relative name is placed under ``/etc/apt/keyrings/`` so sources
            entries can reference it with ``signed-by=``; an explicit filename
            is used as given (no ``.gpg`` extension is appended). Required and
            non-empty.
        keyid (str | None, optional): Key id or fingerprint (8-hex short id,
            16-hex long id or 40-hex fingerprint; ``0x`` prefix and case
            ignored) making the install idempotent: if [`AptKeys`][reemote.modules.apt.apt.AptKeys] finds a
            matching key in any apt keyring directory, nothing is yielded.
            When ``None`` or blank, the install is stateless and runs every
            time (the stream's key id is not parsed on the controller and
            ``dest`` existence is not checked). Defaults to None.
        update_cache (bool, optional): Yield an ``apt-get update`` command
            after the keyring install on a real install (not on a
            ``keyid``-gated no-op). Defaults to False.
        cache_valid_time (int, optional): Accepted but inert: installing a key
            always forces the refresh, and a fresh update stamp would predate
            the change, so ``AptUpdateStamp`` is never consulted. Defaults to 0.
        **kwargs: Additional keyword arguments (such as ``name``).

    **Commands yielded:**

    ```bash
    # unprivileged scp upload of src to /tmp/reemote-apt-key-<digest>/key.gpg, then elevated:
    sh -c 'mkdir -p /etc/apt/keyrings && if grep -q ...; then gpg --batch --yes --dearmor ...; else cp ...; fi && chmod 0644 ... && rm -rf ...'
    # optionally last when update_cache=True: apt-get update
    ```

    Yields ``AptKeyUploadCommand`` then ``AptKeyInstallCommand`` (and
    ``AptUpdateCommand`` when ``update_cache=True``) unless ``keyid`` matches an
    already-installed key. The scp transfer runs unprivileged; the shell
    install runs elevated.

    Raises:
        ValueError: When ``src`` is a ``str`` (filename/URL) or ``dest`` is empty (raised on first generator iteration).
        CommandNotFoundError: When a host tool is missing (``find`` for ``keyid`` checks, or ``gpg`` during apply; exit status 127).
        CommandError: When a host command exits non-zero during apply.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # ``KEY_STREAM`` is a seekable IO stream of the key bytes, defined once at
        # module level -- OperationRequest compares it by identity across phases.

        # Install the key; a bare dest resolves under /etc/apt/keyrings/
        yield op(
            apt.key,
            name="Install the signing key",
            src=KEY_STREAM,
            dest="example.gpg",
            sudo=True,
        )

        # keyid makes it idempotent: a key already in an apt keyring is skipped
        # (no transfer, no install) instead of re-dearmored on every run
        yield op(
            apt.key,
            name="Install the signing key if missing",
            src=KEY_STREAM,
            dest="example.gpg",
            keyid="0EBFCD88",
            sudo=True,
        )

        # Install and refresh the index afterwards (update_cache appends apt-get update)
        yield op(
            apt.key,
            name="Install the key and update the index",
            src=KEY_STREAM,
            dest="example.gpg",
            keyid="0EBFCD88",
            update_cache=True,
            sudo=True,
        )
        ```

    Note: Implementation details
        The ``keyid`` gate cleans ``keyid`` via ``_clean_keyid`` and queries
        [`AptKeys`][reemote.modules.apt.apt.AptKeys] (searches ``/etc/apt/keyrings``, ``/usr/share/keyrings`` and
        ``/etc/apt/trusted.gpg.d``) with ``_matches_keyid``, comparing primary
        and subkey ids and fingerprints. An empty/whitespace ``keyid`` bypasses
        the fact read. ``dest`` existence is not used as a gate because the
        installed keyring is binary-dearmored while ``src`` may be armored text.
        ``_key_spool_path(dest)`` hashes the resolved ``dest`` with SHA-1
        (first 16 hex chars) so distinct targets never share a spool while both
        phases agree on the path. ``gpg`` is required on the host only when
        installing an armored key. ``AptUpdateCommand()`` for ``update_cache``
        is constructed with default lock settings (``wait_for_lock`` is not a
        ``key`` parameter). ``**kwargs`` absorbs extra global arguments.
    """

    # Transfer and install run at different privilege levels: the scp upload
    # rides unprivileged as the login user, while the driver elevates only the
    # shell install command (so callers still pass sudo=True on the request).
    # ``ValueError`` (not ``TypeError``) for a ``str`` ``src`` keeps validation
    # errors uniform across package/key operations.
    if isinstance(src, str):
        # ValueError (not TypeError) keeps apt.key consistent with apt.deb and
        # dnf.key, which also reject an unusable string ``src`` with
        # ValueError; TRY004 assumes any isinstance guard should raise
        # TypeError instead.
        raise ValueError(  # noqa: TRY004
            "apt.key does not support a filename/URL src (reemote takes IO "
            "streams, not controller-side file locations); pass the key content "
            f"as an IO-like object, got: {src!r}"
        )
    if not dest:
        raise ValueError("apt.key requires a non-empty dest keyring filename or path")
    if not dest.startswith("/"):
        dest = f"/etc/apt/keyrings/{dest}"
    if keyid and keyid.strip():
        # The keyid gate: normalize the requested id (``0x`` prefix, case,
        # surrounding space) and ask ``AptKeys`` which keys APT already
        # trusts. A blank keyid disables the gate, so the install simply runs.
        wanted = _clean_keyid(keyid)
        keys = await ctx.facts.get(AptKeys)
        if any(_matches_keyid(entry, wanted) for entry in keys):
            ctx.reason = f"GPG key {wanted} already in an apt keyring"
            return
    ctx.changed = True
    ctx.reason = f"install GPG key from {getattr(src, 'name', '<stream>')} to {dest}"
    spool = _key_spool_path(dest)
    yield AptKeyUploadCommand(src=src, dest=spool)
    yield AptKeyInstallCommand(spool=spool, dest=dest)
    if update_cache:
        ctx.reason += "; apt update"
        yield AptUpdateCommand()


# --- apt.mark ------------------------------------------------------------------


@dataclass(frozen=True)
class AptMarkHoldCommand(Command):
    """``apt-mark hold <names>``: keep packages out of upgrades.

    Yielded by ``apt.mark(held=True)`` for the subset of requested names not
    already held. Names are shell-quoted. Runs ``apt-mark`` directly (no
    noninteractive apt-get wrapper or ``DPkg::Lock::Timeout`` option); yield
    with ``sudo=True`` because hold marks live in the root-owned dpkg database.
    """

    packages: tuple[str, ...]

    def shell(self) -> str:
        names = " ".join(shlex.quote(package) for package in self.packages)
        return f"apt-mark hold {names}"


@dataclass(frozen=True)
class AptMarkUnholdCommand(Command):
    """``apt-mark unhold <names>``: let held packages upgrade again.

    Yielded by ``apt.mark(held=False)`` for the subset of requested names
    currently held. Names are shell-quoted; runs bare ``apt-mark unhold``.
    Yield with ``sudo=True``.
    """

    packages: tuple[str, ...]

    def shell(self) -> str:
        names = " ".join(shlex.quote(package) for package in self.packages)
        return f"apt-mark unhold {names}"


async def mark(
    ctx: OpContext,
    packages: str | list[str] | tuple[str, ...],
    held: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Hold packages back from upgrades, or release held ones.

    Manages ``apt-mark`` hold marks only (not ``apt-mark auto``/``manual``
    installation-reason marks). Idempotent on [`AptHeldPackages`][reemote.modules.apt.apt.AptHeldPackages]: only names
    not yet in the desired hold state are marked, and an empty delta is a no-op.
    Package names are compared verbatim against ``apt-mark showhold`` output, so
    multi-arch packages must include ``:arch`` (e.g. ``"libc6:i386"``) when that
    is what ``apt-mark showhold`` reports. Pass ``sudo=True`` (or ``su=True``)
    to write hold marks.

    Args:
        ctx (OpContext): Execution context for the operation.
        packages (str | list[str] | tuple[str, ...]): Package names to mark; a
            single string or a list/tuple. Prefer tuples when building requests
            via ``op()``, since ``OperationRequest`` kwargs must stay hashable.
            Empty sequences are a no-op.
        held (bool, optional): Whether the packages should be held
            (``apt-mark hold``, keeping them out of upgrades) or released
            (``apt-mark unhold``). Defaults to True.
        **kwargs: Additional keyword arguments (such as ``name``).

    **Commands yielded:**

    ```bash
    apt-mark hold <pkg> [<pkg> ...]
    # or, when held=False:
    apt-mark unhold <pkg> [<pkg> ...]
    ```

    At most one ``AptMarkHoldCommand`` or ``AptMarkUnholdCommand`` per call,
    carrying the filtered package names in their requested order.

    Raises:
        CommandNotFoundError: When ``apt-mark`` is not found on the host (exit status 127).
        CommandError: When ``apt-mark`` exits non-zero during apply.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # Hold packages back from upgrades (apt-mark hold)
        yield op(
            apt.mark,
            name="Hold nginx",
            packages=("nginx",),
            sudo=True,
        )

        # Release held packages again (apt-mark unhold)
        yield op(
            apt.mark,
            name="Unhold nginx",
            packages=("nginx",),
            held=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Normalizes a bare ``str`` to a one-element tuple and short-circuits
        empty requests before reading [`AptHeldPackages`][reemote.modules.apt.apt.AptHeldPackages]. Converts the fact's
        entries to a ``held_names`` set and filters ``requested`` in requested
        order (duplicates in ``requested`` are kept in the yielded tuple if
        repeated, though ``apt-mark`` tolerates them). Takes no
        ``wait_for_lock`` option because ``apt-mark`` is not ``apt-get`` and does
        not read ``DPkg::Lock::Timeout``.
    """

    # Normalize like apt.packages: a bare string is one name.
    requested = (packages,) if isinstance(packages, str) else tuple(packages)

    if not requested:
        ctx.reason = "no packages requested"
        return

    current = await ctx.facts.get(AptHeldPackages)
    held_names = {entry["name"] for entry in current}
    if held:
        to_hold = tuple(pkg for pkg in requested if pkg not in held_names)
        if to_hold:
            ctx.changed = True
            ctx.reason = f"{len(to_hold)} package(s) to hold"
            yield AptMarkHoldCommand(packages=to_hold)
        else:
            ctx.reason = "all packages held"
    else:
        to_unhold = tuple(pkg for pkg in requested if pkg in held_names)
        if to_unhold:
            ctx.changed = True
            ctx.reason = f"{len(to_unhold)} package(s) to unhold"
            yield AptMarkUnholdCommand(packages=to_unhold)
        else:
            ctx.reason = "no held packages to unhold"


# --- apt.packages --------------------------------------------------------------


def _split_version(package: str) -> tuple[str, str | None]:
    """Split ``pkg=version`` into ``(name, version)``; version is ``None`` if absent.

    Splits on the **last** ``=`` (``rpartition``) so a version string itself
    containing ``=`` stays intact.
    """
    name, sep, version = package.rpartition("=")
    return (name, version) if sep else (package, None)


# The glob metacharacters a pinned version may carry (``nodejs=16.*``, the
# wildcard spelling Ansible's ``apt`` module documents). None of them can
# appear in a Debian version -- policy allows only ``0-9A-Za-z.+~-`` -- so a
# pin containing one is a pattern, never a literal version to compare.
_VERSION_GLOB_CHARS = "*?["


def _is_version_glob(pin: str) -> bool:
    """Whether a pinned version is a glob pattern (``16.*``) rather than a
    literal version.

    Bracket classes count as glob too, so ``16.[0-9]`` is read as the pattern
    it spells; a literal Debian version contains none of the three characters.
    """
    return any(char in pin for char in _VERSION_GLOB_CHARS)


def _pin_satisfied_by(pin: str, version: str) -> bool:
    """Whether one installed ``version`` satisfies a pinned ``pin``.

    A literal pin must equal ``version`` verbatim; a pin containing ``*``, ``?``
    or ``[`` is matched with ``fnmatchcase``, so ``16.*`` is satisfied by
    ``16.20.2-1nodesource1``. Matching is case-sensitive regardless of the
    controller's filesystem case conventions.
    """
    if _is_version_glob(pin):
        return fnmatchcase(version, pin)
    return version == pin


def _pin_satisfied_by_any(pin: str, versions: Iterable[str]) -> bool:
    """Whether any of a package's installed ``versions`` satisfies a ``pin``.

    Presence helper for [`apt.packages`][reemote.modules.apt.apt.packages] over the per-name ``versions`` lists
    of [`AptPackages`][reemote.modules.apt.apt.AptPackages]: any matching installed version satisfies the pin, so
    a wildcard pin like ``nodejs=16.*`` converges on the second pass instead
    of reinstalling every run.
    """
    return any(_pin_satisfied_by(pin, version) for version in versions)


@dataclass(frozen=True)
class AptUpdateCommand(Command):
    """``apt-get update``: refresh the package lists.

    Yielded by [`apt.update`][reemote.modules.apt.apt.update], ``apt.packages(update=True)`` and the
    ``update_cache=True`` paths of [`apt.deb`][reemote.modules.apt.apt.deb], [`apt.key`][reemote.modules.apt.apt.key], [`apt.ppa`][reemote.modules.apt.apt.ppa],
    [`apt.repo`][reemote.modules.apt.apt.repo] and [`apt.sources_file`][reemote.modules.apt.apt.sources_file]. Renders the bare ``apt-get update``
    (no ``DEBIAN_FRONTEND`` or ``-y`` wrapper, since ``update`` is
    non-interactive) with ``-o DPkg::Lock::Timeout=N`` inserted when
    ``wait_for_lock`` is set (``True`` -> 60s, an int -> that many seconds).
    """

    wait_for_lock: bool | int = False

    def shell(self) -> str:
        if self.wait_for_lock:
            return f"apt-get {_apt_lock_timeout(self.wait_for_lock)} update"
        return "apt-get update"


@dataclass(frozen=True)
class AptUpgradeCommand(Command):
    """``apt-get ... upgrade``: upgrade every upgradable package.

    Yielded by ``apt.packages(upgrade=True)`` and [`apt.upgrade`][reemote.modules.apt.apt.upgrade] when the
    simulation proposes changes (or fails). Rendered via ``_noninteractive_apt``
    with noninteractive frontend, ``-y``, ``confdef``/``confold`` options and
    ``wait_for_lock``'s ``DPkg::Lock::Timeout`` option (``True`` -> 60s, an int
    -> that many seconds). Unlike ``dist-upgrade``, ``upgrade`` never installs
    new dependencies or removes conflicting packages.
    """

    wait_for_lock: bool | int = False

    def shell(self) -> str:
        return _noninteractive_apt("upgrade", self.wait_for_lock)


@dataclass(frozen=True)
class AptInstallCommand(Command):
    """``apt-get ... install <packages>``: install (or upgrade) packages.

    Yielded by [`apt.packages`][reemote.modules.apt.apt.packages] for installs (``to_install``) and ``latest=True``
    per-package upgrades (``to_upgrade``). Renders ``apt-get install`` via
    ``_noninteractive_apt`` followed by optional ``-t <default_release>``,
    ``--no-install-recommends``, ``--allow-downgrades`` and verbatim
    ``extra_args``, then the shell-quoted package names (``<pkg>=<version>``
    pins included).

    Note: Implementation details
        Package names and ``default_release`` are shell-quoted so a wildcard
        pin (``nodejs=16.*``) reaches apt unexpanded by the remote shell and apt
        resolves the pattern against its package lists, whereas ``extra_args``
        is intentionally appended unquoted. [`apt.packages`][reemote.modules.apt.apt.packages] passes
        ``extra_args=None`` on the ``to_upgrade`` (``latest=True``) call while
        keeping ``default_release``, ``no_recommends``,
        ``allow_downgrades`` and ``wait_for_lock``.
    """

    packages: tuple[str, ...]
    default_release: str | None = None
    no_recommends: bool = False
    allow_downgrades: bool = False
    extra_args: str | None = None
    wait_for_lock: bool | int = False

    def shell(self) -> str:
        command = "install"
        if self.default_release is not None:
            command += f" -t {shlex.quote(self.default_release)}"
        if self.no_recommends:
            command += " --no-install-recommends"
        if self.allow_downgrades:
            command += " --allow-downgrades"
        if self.extra_args:
            command += f" {self.extra_args}"
        base = _noninteractive_apt(command, self.wait_for_lock)
        names = " ".join(shlex.quote(package) for package in self.packages)
        return f"{base} {names}"


async def packages(
    ctx: OpContext,
    packages: str | list[str] | tuple[str, ...] | None = None,
    present: bool = True,
    latest: bool = False,
    update: bool = False,
    upgrade: bool = False,
    no_recommends: bool = False,
    allow_downgrades: bool = False,
    default_release: str | None = None,
    purge: bool = False,
    extra_install_args: str | None = None,
    extra_uninstall_args: str | None = None,
    wait_for_lock: bool | int = False,
    cache_valid_time: int = 0,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install, remove or upgrade apt packages, and optionally refresh indexes.

    Presence is checked against [`AptPackages`][reemote.modules.apt.apt.AptPackages] (and ``Provides:`` capabilities
    of installed packages), so only missing packages are installed. Supports
    ``<pkg>=<version>`` pins including wildcard patterns like ``nodejs=16.*``.
    Pass ``sudo=True`` (or ``su=True``) for install, upgrade, removal or index
    refresh operations.

    Args:
        ctx (OpContext): Execution context for the operation.
        packages (str | list[str] | tuple[str, ...] | None, optional): Packages
            to ensure; a single string, a list/tuple, or None. Prefer tuples
            when building requests via ``op()``, since ``OperationRequest``
            kwargs must stay hashable. A pinned version is present only when
            an installed version satisfies it (verbatim for literal pins,
            case-sensitive glob match for pins with ``*``/``?``/``[``). A name
            not installed directly also counts as present when an installed
            package declares it in ``Provides:`` (with a version pin, the
            provide's ``=`` version must satisfy the pin). Defaults to None.
        present (bool, optional): Whether the packages should be installed
            (``True``) or removed (``False``). Defaults to True.
        latest (bool, optional): With ``present=True``, also upgrade installed,
            **unpinned** requested packages that [`AptUpgradable`][reemote.modules.apt.apt.AptUpgradable] reports a
            pending upgrade for, using ``apt-get install <names>`` (not a full
            system upgrade). Pinned specs (including wildcard pins) are never
            in the ``latest`` set; converged packages are not touched. Ignored
            when ``present=False``. Defaults to False.
        update (bool, optional): Run ``apt-get update`` before installing or
            removing packages. Stateless (always runs and marks ``ctx.changed``)
            unless ``cache_valid_time`` is positive. Defaults to False.
        upgrade (bool, optional): Run ``apt-get upgrade`` (noninteractive,
            without ``--autoremove``) before package changes, gated on
            [`SimulateOperationWillChange`][reemote.modules.apt.apt.SimulateOperationWillChange] proposing changes (or failing).
            Defaults to False.
        no_recommends (bool, optional): Add ``--no-install-recommends`` to
            install and ``latest`` upgrade commands. Defaults to False.
        allow_downgrades (bool, optional): Add ``--allow-downgrades`` to
            install and ``latest`` upgrade commands. Defaults to False.
        default_release (str | None, optional): Pass ``-t <release>``
            (``--target-release``) to install and ``latest`` upgrade commands
            so unpinned candidates resolve from that release. Presence checks
            remain name/version based (a package already installed from
            another release still counts as present). Defaults to None.
        purge (bool, optional): With ``present=False``, run ``apt-get purge``
            instead of ``apt-get remove`` to also delete configuration files.
            Defaults to False.
        extra_install_args (str | None, optional): Extra arguments appended
            verbatim to install commands. **Not** passed to ``latest=True``
            upgrade commands (use ``default_release`` for release pinning
            that applies to both). Defaults to None.
        extra_uninstall_args (str | None, optional): Extra arguments appended
            verbatim to the remove/purge command. Defaults to None.
        wait_for_lock (bool | int, optional): Wait for the apt lock instead of
            failing instantly; ``True`` waits up to 60 seconds, an int sets
            the timeout in seconds. Defaults to False.
        cache_valid_time (int, optional): Skip the ``update=True`` prefix when
            ``/var/lib/apt/periodic/update-success-stamp`` is younger than this
            many seconds, compared against the controller's UTC clock (read via
            ``AptUpdateStamp``). ``0`` always updates; a missing or unreadable
            stamp counts as stale. Affects only the ``update=True`` prefix.
            Defaults to 0.
        **kwargs: Additional keyword arguments (such as ``name``).

    **Commands yielded:**

    ```bash
    # 1. optional index refresh when update=True and cache stale/disabled:
    apt-get ... update
    # 2. optional system upgrade when upgrade=True and simulation proposes changes:
    DEBIAN_FRONTEND=noninteractive apt-get -y ... upgrade
    # 3. present=True: one install command for missing names, then one for latest upgrades:
    DEBIAN_FRONTEND=noninteractive apt-get -y ... install [options] <missing...>
    DEBIAN_FRONTEND=noninteractive apt-get -y ... install [options] <to_upgrade...>
    # or, present=False: one remove/purge command for installed names:
    DEBIAN_FRONTEND=noninteractive apt-get -y ... remove [options] <installed...>
    ```

    Order is ``AptUpdateCommand`` (if needed), ``AptUpgradeCommand`` (if
    needed), then either ``AptInstallCommand`` for ``to_install`` and/or
    ``AptInstallCommand`` for ``to_upgrade`` (``present=True``), or a single
    ``AptRemoveCommand`` (``present=False``). Nothing is yielded when all
    requested states already hold and no refresh/upgrade prefix runs.

    Raises:
        CommandNotFoundError: When ``apt-get`` (or ``dpkg-query`` for ``Provides:`` lookups) is not found (exit status 127).
        CommandError: When an apt command exits non-zero during apply.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # Install packages (idempotent: only what is missing is installed)
        yield op(
            apt.packages,
            name="Install web tooling",
            packages=("nginx", "curl"),
            sudo=True,
        )

        # Pin a version -- a wildcard pin converges on any installed 16.x
        yield op(
            apt.packages,
            name="Install Node.js 16.x",
            packages=("nodejs=16.*",),
            default_release="bookworm",
            sudo=True,
        )

        # Upgrade installed, unpinned names that have a pending upgrade (state=latest)
        yield op(
            apt.packages,
            name="Upgrade curl to latest",
            packages=("curl",),
            latest=True,
            sudo=True,
        )

        # Remove a package and purge its configuration files
        yield op(
            apt.packages,
            name="Purge nginx",
            packages=("nginx",),
            present=False,
            purge=True,
            sudo=True,
        )
        ```

    Note: Implementation details
        Fact reads happen inside the generator before commands execute, so
        ``update=True`` or ``upgrade=True`` followed by ``packages=...`` in the
        same call checks [`AptPackages`][reemote.modules.apt.apt.AptPackages] against pre-command state (split index
        refresh and install into separate ``yield op(...)`` requests when the
        install depends on the refreshed index). ``latest`` reads
        [`AptUpgradable`][reemote.modules.apt.apt.AptUpgradable] only when at least one requested package is already
        installed and unpinned, and builds ``AptInstallCommand`` with
        ``extra_args=None``. The ``upgrade=True`` simulation gate uses
        ``not any(changes.values())``, so a non-zero ``not_upgraded`` count
        alone triggers ``apt-get upgrade`` (unlike [`apt.build_dep`][reemote.modules.apt.apt.build_dep]).
        Virtual ``Provides:`` matching queries ``_AptProvides`` only for
        package names missed by [`AptPackages`][reemote.modules.apt.apt.AptPackages]; ``removal_specs`` maps a
        virtual capability on removal to all matching providing package names
        (deduplicated, in provider order) and passes those to
        ``AptRemoveCommand``. ``default_release``, ``no_recommends``,
        ``allow_downgrades``, ``purge`` and the extra-args strings are rendered
        by their descriptors; ``ctx.reason`` joins all skipped/performed steps
        with ``"; "``. A legacy ``cache_time`` keyword passed via ``**kwargs``
        is ignored.
    """

    # Note: ``materialize`` drains this generator before executing any yielded
    # command, so ``AptPackages`` reads below reflect pre-run state when
    # ``update`` or ``upgrade`` also yields commands in the same call.

    reasons: list[str] = []

    if update:
        if cache_valid_time > 0:
            stamp = await ctx.facts.get(AptUpdateStamp)
            now = datetime.now(UTC).replace(tzinfo=None)
            fresh = (
                stamp is not None
                and (now - stamp).total_seconds() < cache_valid_time
            )
        else:
            fresh = False
        if fresh:
            reasons.append("apt update skipped, cache is fresh")
        else:
            ctx.changed = True
            reasons.append("apt update")
            yield AptUpdateCommand(wait_for_lock=wait_for_lock)

    if upgrade:
        changes = await ctx.facts.get(SimulateOperationWillChange, "upgrade")
        if changes is not None and not any(changes.values()):
            reasons.append("upgrade skipped, no changes would be performed")
        else:
            ctx.changed = True
            if changes is None:
                reasons.append("upgrade simulation failed, will run anyway")
            else:
                reasons.append(
                    f"upgrade will change packages ({changes['upgraded']} upgraded, "
                    f"{changes['newly_installed']} newly installed, "
                    f"{changes['removed']} to remove, "
                    f"{changes['not_upgraded']} not upgraded)"
                )
            yield AptUpgradeCommand(wait_for_lock=wait_for_lock)

    # Normalize: a bare string is one name; None means no package list.
    if packages is None:
        requested: tuple[str, ...] = ()
    elif isinstance(packages, str):
        requested = (packages,)
    else:
        requested = tuple(packages)

    if requested:
        installed = await ctx.facts.get(AptPackages)
        versions_by_name = {entry["name"]: entry["versions"] for entry in installed}

        def real_name_hit(package: str) -> bool:
            name, version = _split_version(package)
            versions = versions_by_name.get(name)
            if versions is None:
                return False
            return version is None or _pin_satisfied_by_any(version, versions)

        # Virtual-provides fallback: ``apt list --installed`` reports real
        # package names only, while ``apt-get install`` also satisfies a spec
        # an installed package declares in ``Provides:`` (Ubuntu 26.04's
        # ``postgresql`` provides ``postgresql-contrib``). Without this check
        # a virtual spec stayed in ``to_install`` on every run even though apt
        # installed nothing new. Only residual misses trigger the read; an
        # unprovided capability stays unresolved for apt itself to report.
        missed = tuple(
            dict.fromkeys(
                _split_version(package)[0]
                for package in requested
                if not real_name_hit(package)
            )
        )
        wanted = set(missed)
        providers_by_capability: dict[str, list[_AptProvide]] = {}
        if missed:
            for row in await ctx.facts.get(_AptProvides):
                if row["capability"] in wanted:
                    providers_by_capability.setdefault(row["capability"], []).append(row)

        def is_installed(package: str) -> bool:
            name, version = _split_version(package)
            if real_name_hit(package):
                return True
            providers = providers_by_capability.get(name, ())
            if version is None:
                return bool(providers)
            # A pinned virtual spec pins the provide's ``=`` version; an
            # unversioned or non-``=`` clause cannot satisfy a version pin.
            return any(
                bool(entry["version"])
                and _pin_satisfied_by(version, entry["version"])
                for entry in providers
            )

        def removal_specs(package: str) -> tuple[str, ...]:
            """The names to hand ``apt-get remove`` for a settled package."""
            name, version = _split_version(package)
            if name in versions_by_name:
                return (package,)
            return tuple(
                dict.fromkeys(
                    entry["name"]
                    for entry in providers_by_capability.get(name, ())
                    if not version
                    or (entry["version"] and _pin_satisfied_by(version, entry["version"]))
                )
            )

        if present:
            to_install = tuple(pkg for pkg in requested if not is_installed(pkg))
            # ``latest``: installed, unpinned packages are upgrade candidates,
            # but only those the ``AptUpgradable`` fact names as having a
            # pending upgrade are actually upgraded -- a converged host is a
            # no-op (Ansible's ``state=latest`` semantics). The fact is read
            # only when there is a candidate to check. A wildcard pin is a pin:
            # ``nodejs=16.*`` declares a version range, so the name never joins
            # the ``latest`` set (``_split_version`` reports its version).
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
                        for entry in await ctx.facts.get(AptUpgradable)
                    }
                    to_upgrade = tuple(
                        pkg for pkg in installed_unpinned if pkg in candidates
                    )
            if to_install:
                ctx.changed = True
                reasons.append(f"{len(to_install)} package(s) to install")
                yield AptInstallCommand(
                    packages=to_install,
                    default_release=default_release,
                    no_recommends=no_recommends,
                    allow_downgrades=allow_downgrades,
                    extra_args=extra_install_args,
                    wait_for_lock=wait_for_lock,
                )
            if to_upgrade:
                ctx.changed = True
                jumps = ", ".join(
                    f"{pkg} -> {candidates[pkg]}" for pkg in to_upgrade
                )
                reasons.append(f"{len(to_upgrade)} package(s) to upgrade ({jumps})")
                yield AptInstallCommand(
                    packages=to_upgrade,
                    default_release=default_release,
                    no_recommends=no_recommends,
                    allow_downgrades=allow_downgrades,
                    wait_for_lock=wait_for_lock,
                )
            if not to_install and not to_upgrade:
                reasons.append("all packages present")
        else:
            to_remove = tuple(
                dict.fromkeys(
                    spec
                    for pkg in requested
                    if is_installed(pkg)
                    for spec in removal_specs(pkg)
                )
            )
            if to_remove:
                ctx.changed = True
                reasons.append(f"{len(to_remove)} package(s) to remove")
                yield AptRemoveCommand(
                    packages=to_remove,
                    wait_for_lock=wait_for_lock,
                    purge=purge,
                    extra_args=extra_uninstall_args,
                )
            else:
                reasons.append("no packages to remove")
    elif not reasons:
        reasons.append("no packages requested")

    ctx.reason = "; ".join(reasons)


# --- apt.update / apt.upgrade ----------------------------------------------------


async def update(
    ctx: OpContext,
    wait_for_lock: bool | int = False,
    cache_valid_time: int = 0,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Update the apt package index with ``apt-get update``.

    Stateless by default: always runs and reports a change. With
    ``cache_valid_time > 0``, skips the update (reporting no change) when apt's
    update-success stamp is younger than that many seconds, making the
    operation idempotent within the freshness window. Pass ``sudo=True`` (or
    ``su=True``) because updating package lists writes under ``/var/lib/apt``.

    Args:
        ctx (OpContext): Execution context for the operation.
        wait_for_lock (bool | int, optional): Wait for the apt lock instead of
            failing instantly; ``True`` waits up to 60 seconds, an int sets
            the timeout in seconds. Defaults to False.
        cache_valid_time (int, optional): Skip the update when
            ``/var/lib/apt/periodic/update-success-stamp`` is younger than this
            many seconds (age compared against the controller's UTC clock via
            ``AptUpdateStamp``). ``0`` always updates; a missing or unreadable
            stamp counts as stale. Defaults to 0.
        **kwargs: Additional keyword arguments (such as ``name``).

    **Commands yielded:**

    ```bash
    apt-get [-o DPkg::Lock::Timeout=N] update
    ```

    One ``AptUpdateCommand`` unless ``cache_valid_time`` finds a fresh stamp.

    Raises:
        CommandNotFoundError: When ``apt-get`` is not found on the host during apply (exit status 127).
        CommandError: When ``apt-get update`` exits non-zero during apply.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # Refresh the package index (apt-get update; non-idempotent, always runs)
        yield op(
            apt.update,
            name="Update the package index",
            sudo=True,
        )

        # Skip the refresh when the index is less than 10 minutes old
        yield op(
            apt.update,
            name="Update the package index if stale",
            cache_valid_time=600,
            sudo=True,
        )
        ```

    Note: Implementation details
        Freshness uses a strict ``(now - stamp).total_seconds() < cache_valid_time``
        comparison between ``datetime.now(UTC).replace(tzinfo=None)`` and the
        naive UTC ``datetime`` returned by ``AptUpdateStamp``. ``apt-get update``
        itself writes ``update-success-stamp`` on success, so no separate
        ``touch`` command is yielded. ``AptUpdateStamp`` masks transport errors
        with ``|| true`` (returning ``None`` on missing ``stat`` or stamp), so
        ``CommandNotFoundError`` here comes only from the apply ``apt-get``.
        ``AptUpdateCommand`` renders bare ``apt-get update`` (no ``-y`` or
        noninteractive env needed) plus the optional lock timeout. A legacy
        ``cache_time`` keyword passed via ``**kwargs`` is ignored.
    """

    # ``cache_valid_time > 0`` is the only fact gate; the stamp mtime itself
    # is refreshed by ``apt-get update`` on a real host.
    if cache_valid_time > 0:
        stamp = await ctx.facts.get(AptUpdateStamp)
        now = datetime.now(UTC).replace(tzinfo=None)
        if stamp is not None and (now - stamp).total_seconds() < cache_valid_time:
            ctx.reason = "apt update skipped, cache is fresh"
            return
    ctx.changed = True
    ctx.reason = "apt update"
    yield AptUpdateCommand(wait_for_lock=wait_for_lock)


async def upgrade(
    ctx: OpContext,
    wait_for_lock: bool | int = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Upgrade all upgradable apt packages with ``apt-get upgrade``.

    Simulates ``upgrade`` first and skips when all proposed counts are zero.
    Unlike [`apt.dist_upgrade`][reemote.modules.apt.apt.dist_upgrade], never installs new dependencies or removes
    conflicting packages, and never passes ``--autoremove`` (use
    [`apt.auto_remove`][reemote.modules.apt.apt.auto_remove] to remove orphaned dependencies separately). Pass
    ``sudo=True`` (or ``su=True``) because upgrading writes the dpkg database.

    Args:
        ctx (OpContext): Execution context for the operation.
        wait_for_lock (bool | int, optional): Wait for the apt lock instead of
            failing instantly; ``True`` waits up to 60 seconds, an int sets
            the timeout in seconds. Defaults to False.
        **kwargs: Additional keyword arguments (such as ``name``).

    **Commands yielded:**

    ```bash
    DEBIAN_FRONTEND=noninteractive apt-get -y ... upgrade
    ```

    One ``AptUpgradeCommand`` when [`SimulateOperationWillChange`][reemote.modules.apt.apt.SimulateOperationWillChange] for
    ``"upgrade"`` reports non-zero counts or returns ``None`` (failed
    simulation runs the real command anyway). Skips with no change when every
    simulation count -- including ``not_upgraded`` -- is zero.

    Raises:
        CommandNotFoundError: When ``apt-get`` is not found on the host (exit status 127).
        CommandError: When ``apt-get upgrade`` exits non-zero during apply.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # Upgrade all packages without changing dependencies (apt-get upgrade)
        yield op(
            apt.upgrade,
            name="Upgrade all packages",
            sudo=True,
        )
        ```

    Note: Implementation details
        Uses the same [`SimulateOperationWillChange`][reemote.modules.apt.apt.SimulateOperationWillChange] gate as [`apt.dist_upgrade`][reemote.modules.apt.apt.dist_upgrade]
        (key ``"upgrade"`` and ``changes is not None and not any(changes.values())``),
        so a non-zero ``not_upgraded`` count alone triggers the command, and
        ``changes is None`` runs the real command so apt reports the true
        failure. ``auto_remove`` passed via ``**kwargs`` is silently absorbed
        and has no effect.
    """
    changes = await ctx.facts.get(SimulateOperationWillChange, "upgrade")
    if changes is not None and not any(changes.values()):
        ctx.reason = "upgrade skipped, no changes would be performed"
    else:
        ctx.changed = True
        if changes is None:
            ctx.reason = "upgrade simulation failed, will run anyway"
        else:
            ctx.reason = (
                f"upgrade will change packages ({changes['upgraded']} upgraded, "
                f"{changes['newly_installed']} newly installed, "
                f"{changes['removed']} to remove, "
                f"{changes['not_upgraded']} not upgraded)"
            )
        yield AptUpgradeCommand(wait_for_lock=wait_for_lock)


# --- apt.ppa -------------------------------------------------------------------


def _ppa_owner_name(src: str) -> str | None:
    """The ``user/repo`` Launchpad path a ``ppa:user/repo`` name carries.

    ``src`` is the full ``ppa:`` token ``apt-add-repository`` takes; strips
    the ``ppa:`` prefix and surrounding ``/`` to get the ``owner/repo`` path
    the PPA's sources URL is keyed on. Returns ``None`` for tokens without a
    ``ppa:`` prefix or without an ``owner/repo`` slash, which [`apt.ppa`][reemote.modules.apt.apt.ppa]
    treats as unresolvable for presence checks (stateless always-change).
    """
    if not src.startswith("ppa:"):
        return None
    owner_name = src[len("ppa:") :].strip("/")
    return owner_name if "/" in owner_name else None


def _source_is_ppa(url: str, owner_name: str) -> bool:
    """Whether a source URL is the Launchpad archive of ``owner_name``'s PPA.

    ``apt-add-repository ppa:user/repo`` writes a sources entry pointing at
    the PPA's Launchpad archive -- historically
    ``http://ppa.launchpad.net/user/repo/ubuntu``, on modern Ubuntu
    ``https://ppa.launchpadcontent.net/user/repo/ubuntu``. Match the host
    (either name, either scheme) and the ``user/repo/ubuntu`` path so the
    presence read is robust across releases instead of pinning one URL.
    """
    parsed = urlparse(url)
    if parsed.netloc not in ("ppa.launchpad.net", "ppa.launchpadcontent.net"):
        return False
    return parsed.path.strip("/").startswith(f"{owner_name}/ubuntu")


@dataclass(frozen=True)
class AptPpaCommand(Command):
    """``apt-add-repository -y [--remove] <src>``: add or remove a PPA.

    The mutation [`apt.ppa`][reemote.modules.apt.apt.ppa] yields. ``src`` (the full ``ppa:user/repo`` name)
    is shell-quoted; ``present=False`` inserts ``--remove`` to drop the
    repository instead of adding it. ``shell()`` renders
    ``apt-add-repository -y [--remove] <src>`` without a lock-timeout or
    noninteractive apt-get wrapper.
    """

    src: str
    present: bool = True

    def shell(self) -> str:
        parts = ["apt-add-repository", "-y"]
        if not self.present:
            parts.append("--remove")
        parts.append(shlex.quote(self.src))
        return " ".join(parts)


async def ppa(
    ctx: OpContext,
    src: str,
    present: bool = True,
    update_cache: bool = False,
    cache_valid_time: int = 0,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add or remove an Ubuntu PPA repository via ``apt-add-repository``.

    Requires ``apt-add-repository`` (from the ``software-properties-common``
    package) on the target host; this operation does not install it. Presence
    is checked against [`AptSources`][reemote.modules.apt.apt.AptSources] by matching the PPA's Launchpad archive
    URL, so adding an existing PPA or removing an absent one is a no-op.
    ``apt-add-repository`` manages the PPA's sources entry, signing key and
    distro codename itself. Pass ``sudo=True`` (or ``su=True``) because it
    writes under ``/etc/apt`` and apt's trusted keys.

    Args:
        ctx (OpContext): Execution context for the operation.
        src (str): Full PPA name in ``ppa:user/repo`` format. If ``src`` is not
            a resolvable ``ppa:owner/repo`` token (e.g. a raw URL), presence
            cannot be determined and the command runs unconditionally on
            every call.
        present (bool, optional): Whether the repository should exist.
            Defaults to True.
        update_cache (bool, optional): Yield ``apt-get update`` after the PPA
            is added or removed, **only on a real change** (never on a no-op
            and always after ``apt-add-repository``). Defaults to False.
        cache_valid_time (int, optional): Accepted but inert: a sources change
            always forces the refresh, and ``AptUpdateStamp`` is never
            consulted. Defaults to 0.
        **kwargs: Additional keyword arguments (such as ``name``).

    **Commands yielded:**

    ```bash
    apt-add-repository -y <ppa:user/repo>
    # or, when present=False:
    apt-add-repository -y --remove <ppa:user/repo>
    # optionally last when update_cache=True and a change occurred: apt-get update
    ```

    One ``AptPpaCommand`` (plus ``AptUpdateCommand`` when ``update_cache=True``)
    on a real change; nothing when presence already matches ``present``.

    Raises:
        CommandNotFoundError: When ``apt-add-repository`` is not found on the host during apply (exit status 127).
        CommandError: When ``apt-add-repository`` or ``apt-get update`` exits non-zero.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # Add an Ubuntu PPA and refresh the index (apt-add-repository -y + apt-get update)
        yield op(
            apt.ppa,
            name="Add the deadsnakes PPA",
            src="ppa:deadsnakes/ppa",
            update_cache=True,
            sudo=True,
        )

        # Remove the PPA again
        yield op(
            apt.ppa,
            name="Remove the deadsnakes PPA",
            src="ppa:deadsnakes/ppa",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads [`AptSources`][reemote.modules.apt.apt.AptSources] unconditionally, then computes ``owner_name`` via
        ``_ppa_owner_name(src)``. When ``owner_name`` is not ``None``, presence
        is ``any(_source_is_ppa(s["url"], owner_name) for s in sources)`` and a
        matching ``present`` returns early with ``ctx.reason`` set. When
        ``owner_name`` is ``None``, the presence branches are skipped entirely
        and the operation falls through to always-change. [`AptSources`][reemote.modules.apt.apt.AptSources] uses
        shell/``cat`` reads rather than ``apt-cache``, so fact gathering works
        even without ``apt-add-repository`` installed. ``apt-add-repository``
        is invoked directly instead of editing sources text because it also
        fetches the Launchpad signing key, writes ``deb-src`` lines and resolves
        the host's distro codename. The trailing ``AptUpdateCommand()`` for
        ``update_cache`` is constructed with default lock settings.
    """

    sources = await ctx.facts.get(AptSources)
    owner_name = _ppa_owner_name(src)
    if owner_name is not None:
        is_present = any(_source_is_ppa(source["url"], owner_name) for source in sources)
        if present and is_present:
            ctx.reason = f"ppa {src} exists"
            return
        if not present and not is_present:
            ctx.reason = f"ppa {src} does not exist"
            return

    ctx.changed = True
    if present:
        ctx.reason = f"ppa {src} will be added"
    else:
        ctx.reason = f"ppa {src} will be removed"
    yield AptPpaCommand(src=src, present=present)
    if update_cache:
        ctx.reason += "; apt update"
        yield AptUpdateCommand()


# --- apt.repo ------------------------------------------------------------------


def _repo_line_pattern(line: str) -> str:
    """Build a contains-match regex matching lines holding ``line``.

    Escapes regex metacharacters in ``line`` so the source string matches
    literally, then wraps it as ``^.*<escaped>.*$`` (anchored to the whole
    row, but matching surrounding text). Shared by ``_add_repo_line`` and
    ``_remove_repo_line`` so append skips and removal deletes the exact
    same set of rows.
    """
    escaped = re.sub(r"([\.\\\+\*\?\[\^\]\$\(\)\{\}\-])", r"\\\1", line)
    return f"^.*{escaped}.*$"


def _repo_spool_path(dest: str) -> str:
    """The deterministic ``/tmp`` spool *file* path [`apt.repo`][reemote.modules.apt.apt.repo] uploads to.

    Derived from the managed sources file path's sha1, because [`apt.repo`][reemote.modules.apt.apt.repo]
    can edit *several* distinct files in one request (``/etc/apt/sources.list``
    or any number of ``/etc/apt/sources.list.d/<filename>.list``) and edits
    targeting different files must never clobber each other's spool. The content is spooled to a fixed ``repo`` file inside that
    directory rather than at the top level of ``/tmp``, and the elevated
    install ``rm -rf``s the whole directory afterwards, so no leftover lands
    in ``/tmp``. The same ``dest`` always yields the same name in both
    phases, so the descriptors stay deterministic. The name avoids
    *collisions*, not a hostile local user: it is predictable, so on a
    multi-tenant host the ``/tmp`` spool is still a symlink-race exposure
    (the trade-off every spool-and-install operation here makes).
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-apt-repo-{digest}/repo"


def _add_repo_line(content: str | None, line: str) -> str:
    """The pure append transform: ``content`` carrying ``line`` exactly once.

    Pure line-append transform used by ``apt.repo(present=True)``: an absent
    or empty ``content`` (``None``/``""``) becomes ``line`` plus a newline; a
    file that already has any row matching ``_repo_line_pattern(line)`` is
    returned verbatim (so unparseable lines are still not duplicated);
    otherwise ``line`` is appended, adding a missing trailing newline before
    it. Side-effect free and idempotent (``f(f(x)) == f(x)``).
    """
    if not content:
        return f"{line}\n"
    regex = re.compile(_repo_line_pattern(line))
    if any(regex.match(row) for row in content.splitlines()):
        return content
    separator = "" if content.endswith("\n") else "\n"
    return f"{content}{separator}{line}\n"


def _remove_repo_line(content: str | None, line: str) -> str:
    """The pure remove transform: ``content`` without any line matching ``line``.

    Pure line-removal transform used by ``apt.repo(present=False)``: drops
    every row matching ``_repo_line_pattern(line)`` (including rows with
    extra surrounding text) and keeps the remaining rows in order with the
    file's original trailing-newline presence. Returns ``""`` when nothing
    would remain (or input was empty/``None``), so the transform is a
    fixpoint on repeated application.
    """
    if not content:
        return content or ""
    regex = re.compile(_repo_line_pattern(line))
    kept = [row for row in content.splitlines() if regex.match(row) is None]
    if not kept:
        return ""
    new = "\n".join(kept)
    if content.endswith("\n"):
        new += "\n"
    return new


def _same_repository(a: AptSource, b: AptSource) -> bool:
    """Whether two ``AptSource`` entries name the same repository.

    Compares the five semantic keys (``type``, ``url``, ``distribution``,
    ``components``, ``options``) and ignores ``filename`` (which file the
    entry was read from), so a repository is considered present regardless
    of which sources file or format defines it. Used by [`apt.repo`][reemote.modules.apt.apt.repo] and
    [`apt.sources_file`][reemote.modules.apt.apt.sources_file].
    """
    return (
        a["type"] == b["type"]
        and a["url"] == b["url"]
        and a["distribution"] == b["distribution"]
        and a["components"] == b["components"]
        and a["options"] == b["options"]
    )


@dataclass(frozen=True)
class AptRepoUploadCommand(TransferCommand):
    """Spool the transformed sources content to a ``/tmp`` path on the target.

    The first half of [`apt.repo`][reemote.modules.apt.apt.repo]'s write and a *non-shell* descriptor: it
    copies the content over the connection's scp channel via
    ``Host.upload_file`` rather than running shell text, so it has no
    ``shell()`` and its loggable form is the ``__str__`` rendering
    ``command_shell`` falls back to. Like ``AptSourcesFileUploadCommand`` the
    content is not a caller-supplied stream but the whole sources text the
    operation just derived from the file's current content, so the field is
    a plain ``str`` -- hashable and identical across phases -- wrapped in a
    fresh ``io.BytesIO`` only at transfer time. The copy rides as the login
    user (transfers are unprivileged, so the request's ``sudo`` does not
    apply to it), which is why the spool path is world-writable ``/tmp``
    rather than the root-owned apt directory.
    """

    content: str  # the whole transformed sources text
    dest: str  # spool path on the target host

    def __str__(self) -> str:
        return f"scp <apt sources> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        # scp does not create parent directories, and the spool now lives
        # inside a sha1-derived /tmp directory rather than at the top level,
        # so mkdir -p it first. Unprivileged: /tmp is world-writable, so the
        # login user can create the directory, and a transfer never elevates.
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class AptRepoInstallCommand(Command):
    """Install the spooled sources file ``0644``, then remove the spool file.

    The elevated second half of [`apt.repo`][reemote.modules.apt.apt.repo]'s write (and also yielded by
    [`apt.repo`][reemote.modules.apt.apt.repo] removals that rewrite a file rather than unlink it); yield
    with ``sudo=True``. ``shell()`` wraps an ``&&`` chain in ``sh -c`` to
    create the destination directory (``sources.list.d`` may not exist yet),
    ``cp`` the spool over the target, set mode ``0644`` and ``rm -rf`` the
    spool's parent directory. All paths are shell-quoted.

    Note: Implementation details
        Uses ``cp`` + ``chmod 0644`` rather than moving the spool so the
        root-owned target file keeps a root-owned inode rather than the
        login user's spool inode and mode. ``sh -c`` ensures every step of
        the chain (including ``rm -rf`` of the login-user spool directory)
        runs with the request's elevation. Shares this structure with
        ``AptSourcesFileInstallCommand``.
    """

    spool: str  # where AptRepoUploadCommand wrote the content
    dest: str  # the /etc/apt/sources.list or sources.list.d/<name>.list path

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
            f"chmod 0644 {dest} && rm -rf {spool_dir}"
        )
        return f"sh -c {shlex.quote(inner)}"


async def repo(
    ctx: OpContext,
    src: str,
    present: bool = True,
    filename: str | None = None,
    update_cache: bool = False,
    cache_valid_time: int = 0,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add or remove a legacy one-line apt repository entry.

    Manages line-based source files (``.list``), rewriting whole file content
    via an unprivileged scp upload to ``/tmp`` plus an elevated ``cp`` install.
    Repository identity is compared semantically (type, URL, distribution,
    components, options) across **all** sources files, including deb822
    ``.sources`` files. Pass ``sudo=True`` (or ``su=True``) for the writes.

    Args:
        ctx (OpContext): Execution context for the operation.
        src (str): Legacy apt source line, e.g. ``"deb http://X hardy main"``.
            Removal matches lines containing this text (regex-escaped), so a
            line with extra trailing text also matches and is removed whole.
        present (bool, optional): Whether the repository should exist.
            Defaults to True.
        filename (str | None, optional): Base name under
            ``/etc/apt/sources.list.d/``; ``.list`` is appended unconditionally
            (pass ``"example"``, not ``"example.list"``). When ``None``,
            ``present=True`` manages ``/etc/apt/sources.list`` and
            ``present=False`` removes matching lines from every sources file
            holding the repository. When ``present=False`` leaves a file under
            ``sources.list.d`` empty (whitespace only), that ``.list`` file is
            **deleted**; ``/etc/apt/sources.list`` is only emptied, never
            deleted. Defaults to None.
        update_cache (bool, optional): Yield ``apt-get update`` after the
            sources edit, **only on a real change** (never on a no-op and
            always after the write). Defaults to False.
        cache_valid_time (int, optional): Accepted but inert: a sources change
            always forces the refresh, and ``AptUpdateStamp`` is never
            consulted. Defaults to 0.
        **kwargs: Additional keyword arguments (such as ``name``).

    **Commands yielded:**

    ```bash
    # per edited file (unprivileged scp upload of transformed text to /tmp spool, then elevated):
    sh -c 'mkdir -p ... && cp <spool> <target> && chmod 0644 <target> && rm -rf <spool_dir>'
    # or, for an emptied .list file removed outright:
    rm -f /etc/apt/sources.list.d/<name>.list
    # optionally last when update_cache=True: apt-get update
    ```

    Yields ``AptRepoUploadCommand`` + ``AptRepoInstallCommand`` pairs per
    rewritten file, or ``AptSourcesFileRemoveCommand`` for an emptied ``.list``
    file being unlinked (``present=False``), plus ``AptUpdateCommand`` when
    ``update_cache=True`` on a change. Nothing is yielded on a no-op.

    **Caller caveats:**

    - ``present=True`` is a no-op if the same repository (ignoring
      ``filename``) is already configured in *any* sources file -- even if
      ``filename`` points at a different drop-in file that does not hold it.
    - ``present=False`` edits only line-based files; a repository defined
      only inside a deb822 ``.sources`` stanza is left untouched and named
      in the no-op ``ctx.reason`` (use [`apt.sources_file`][reemote.modules.apt.apt.sources_file] for deb822 files).

    Raises:
        ValueError: When ``src`` has bracketed options containing a token without ``=`` (parsing ``src`` with [`AptSources`][reemote.modules.apt.apt.AptSources]).
        CommandNotFoundError: When a command on the host is not found during apply (exit status 127).
        CommandError: When a host command exits non-zero during apply.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # Add a repository line to /etc/apt/sources.list
        yield op(
            apt.repo,
            name="Add the backports repository",
            src="deb http://deb.debian.org/debian bookworm-backports main",
            sudo=True,
        )

        # Add it to a dedicated drop-in file instead, then refresh the index
        yield op(
            apt.repo,
            name="Add a third-party repository",
            src="deb https://pkg.example.com/apt stable main",
            filename="example",
            update_cache=True,
            sudo=True,
        )

        # Remove the line from every sources file that holds it (present=False)
        yield op(
            apt.repo,
            name="Drop the backports repository",
            src="deb http://deb.debian.org/debian bookworm-backports main",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Parses ``src`` with ``AptSources._parse_list_line`` and compares via
        ``_same_repository`` (ignoring ``filename``). ``present=True`` then
        reads target file text with ``AptSourcesFile(path)`` and applies
        ``_add_repo_line`` (also catching the case where an unparseable ``src``
        already appears verbatim in the file). ``present=False`` collects the
        fact's ``filename`` values for matching entries (in fact order,
        deduplicated), narrows to ``[path]`` when ``filename`` is given, reads
        each candidate with [`AptSourcesFile`][reemote.modules.apt.apt.AptSourcesFile] and applies ``_remove_repo_line``;
        targets whose transformed text is unchanged are skipped, and non-empty
        residue keeps a file as a rewrite while whitespace-only residue for a
        path other than ``/etc/apt/sources.list`` maps to ``None`` content and
        yields ``AptSourcesFileRemoveCommand``. Reads no ``AptUpdateStamp`` for
        ``cache_valid_time``. ``AptUpdateCommand()`` uses default lock settings.
    """

    # Spool-and-install rather than in-place echo/sed: the transforms run over
    # the real file text (preserving other lines, comments and blank lines)
    # and avoid non-deterministic timestamped backups across phases. All
    # facts read here reflect pre-run state because materialize drains the
    # generator before executing commands.
    path = f"/etc/apt/sources.list.d/{filename}.list" if filename else "/etc/apt/sources.list"
    sources = await ctx.facts.get(AptSources)
    parsed = AptSources._parse_list_line(src)
    # Presence ignores source file: the same repository line is present
    # whichever sources file holds it (``_same_repository`` compares the five
    # semantic keys, never ``filename``).
    is_present = parsed is not None and any(_same_repository(entry, parsed) for entry in sources)

    if present:
        if is_present:
            ctx.reason = f'apt repo "{src}" exists'
            return
        current = await ctx.facts.get(AptSourcesFile, path)
        new = _add_repo_line(current, src)
        if new == (current or ""):
            # The fact wanted an edit the file's own text says is unnecessary.
            ctx.reason = f'apt repo "{src}" is already listed in {path}'
            return
        edits = [(path, new)]
        ctx.reason = f'apt repo "{src}" missing, will be added to {path}'
    else:
        if not is_present:
            ctx.reason = f'apt repo "{src}" does not exist'
            return
        # The source files recorded as holding this repository, in fact order.
        configured_in = list(
            dict.fromkeys(
                entry["filename"]
                for entry in sources
                if _same_repository(entry, parsed) and entry.get("filename")
            )
        )
        # A ``filename`` scopes the removal to that one file; ``filename=None``
        # removes the line wherever it is configured (one upload+install pair
        # per changed file). A file the transform *empties* is instead unlinked
        # rather than rewritten to a 0-byte stub.
        targets = [path] if filename is not None else configured_in
        edits: list[tuple[str, str | None]] = []
        for target in targets:
            current = await ctx.facts.get(AptSourcesFile, target)
            new = _remove_repo_line(current, src)
            if new == (current or ""):
                continue
            if not new.strip() and target != "/etc/apt/sources.list":
                # Whitespace-only residue under sources.list.d: the ``None``
                # content marks the target for unlink instead of rewrite.
                # /etc/apt/sources.list is the distro's own file and is
                # never removed, only emptied.
                edits.append((target, None))
            else:
                edits.append((target, new))
        if not edits:
            # Present, but not as a removable source line in any target file:
            # a scoped removal aimed at the wrong file, or a global removal
            # whose only match is a deb822 stanza (line-based edits leave
            # ``.sources`` untouched). Name where it *is* configured.
            where = ", ".join(configured_in) or "another sources file"
            ctx.reason = (
                f'apt repo "{src}" is configured in {where}, not in {path}'
                if filename is not None
                else f'apt repo "{src}" is configured in {where}, not as a removable source line'
            )
            return
        removed_from = ", ".join(target for target, _ in edits)
        unlinked = ", ".join(target for target, new in edits if new is None)
        ctx.reason = f'apt repo "{src}" present, will be removed from {removed_from}'
        if unlinked:
            ctx.reason += f"; unlinking emptied {unlinked}"

    ctx.changed = True
    for target, new in edits:
        if new is None:
            yield AptSourcesFileRemoveCommand(path=target)
            continue
        spool = _repo_spool_path(target)
        yield AptRepoUploadCommand(content=new, dest=spool)
        yield AptRepoInstallCommand(spool=spool, dest=target)
    if update_cache:
        ctx.reason += "; apt update"
        yield AptUpdateCommand()


# --- apt.sources_file ----------------------------------------------------------


def _sources_spool_path(dest: str) -> str:
    """The deterministic ``/tmp`` spool file path [`apt.sources_file`][reemote.modules.apt.apt.sources_file] uploads to.

    Returns ``/tmp/reemote-apt-sources-file-<sha1[:16]>/sources`` for the
    target path ``dest`` (the ``.sources`` file or a URL-managed ``.asc``
    keyring). Hashing ``dest`` keeps spools for different target files in one
    request from colliding while giving the same ``dest`` the same path in
    plan and apply phases. The elevated install removes the whole parent
    directory afterwards. The name avoids collisions, not a hostile local
    user: the path is predictable, so on a multi-tenant host the ``/tmp``
    spool remains a symlink-race exposure.
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-apt-sources-file-{digest}/sources"


def _as_list(val: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """Normalize a multi-value [`apt.sources_file`][reemote.modules.apt.apt.sources_file] field to a list.

    ``None`` reads as ``[]``, a bare string splits on whitespace (so
    ``"deb deb-src"`` becomes two entries) and a list or tuple is copied
    into a new list. Pure and unit-testable.
    """
    if val is None:
        return []
    if isinstance(val, str):
        return val.split()
    return list(val)


#: User-Agent header sent on control-side ``signed_by`` URL downloads.
#: ``urllib``'s default ``Python-urllib/3.x`` agent is rejected with 403 by
#: some vendor CDNs and key endpoints.
_FETCH_USER_AGENT = "reemote (+https://reemote.org)"


def _fetch_url_bytes(url: str) -> bytes:
    """Fetch an ``http(s)`` ``url`` control-side and return its body bytes.

    Opens the URL with ``urllib.request.urlopen`` from the **control**
    machine (not the target host) sending ``User-Agent: _FETCH_USER_AGENT``,
    so downloads work when only the control side has internet egress and
    the host needs no ``curl`` or ``wget``. Blocking: [`apt.sources_file`][reemote.modules.apt.apt.sources_file]
    runs it via ``asyncio.to_thread``. An unreachable URL or non-2xx
    response raises ``urllib.error.URLError`` or ``urllib.error.HTTPError``
    (both ``OSError`` subclasses). Tests monkeypatch this function to stay
    offline.
    """
    request = urllib.request.Request(url, headers={"User-Agent": _FETCH_USER_AGENT})
    with urllib.request.urlopen(request) as response:
        return response.read()


@dataclass(frozen=True)
class AptSourcesFileUploadCommand(TransferCommand):
    """Upload generated sources or key text to a ``/tmp`` spool path.

    Non-shell ``TransferCommand`` yielded by [`apt.sources_file`][reemote.modules.apt.apt.sources_file].
    Copies ``content`` (UTF-8 encoded) over scp
    via ``Host.upload_file`` into ``dest`` after an unprivileged ``mkdir -p``
    of the parent directory. Because ``content`` is a plain ``str`` computed
    by the operation, it is hashable and identical across plan and apply
    phases, wrapped in a fresh ``io.BytesIO`` only at transfer time. The
    upload runs as the unprivileged login user (the request's ``sudo`` does
    not apply to transfers), so ``dest`` lives under world-writable ``/tmp``.

    Note: Implementation details
        ``transfer`` runs ``host.run_shell(f"mkdir -p {parent}")`` (no
        elevation) because scp does not create parent directories, then
        ``host.upload_file(io.BytesIO(self.content.encode()), self.dest)``.
        ``__str__`` logs ``scp <deb822 sources> -> <dest>`` even when
        ``content`` is a signing key rather than deb822 text.
    """

    content: str  # the deb822 sources text, or the fetched ASCII-armored key
    dest: str  # spool path on the target host

    def __str__(self) -> str:
        return f"scp <deb822 sources> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        # scp does not create parent directories, and the spool now lives
        # inside a sha1-derived /tmp directory rather than at the top level,
        # so mkdir -p it first. Unprivileged: /tmp is world-writable, so the
        # login user can create the directory, and a transfer never elevates.
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class AptSourcesFileInstallCommand(Command):
    """Install a spooled sources file or armored key ``0644``, then clean up.

    Elevated second half of [`apt.sources_file`][reemote.modules.apt.apt.sources_file] writes (including URL
    ``signed_by`` key installs). ``shell()`` wraps an ``&&`` chain of
    ``mkdir -p``, ``cp``, ``chmod 0644`` and ``rm -rf`` in ``sh -c`` so a ``sudo``
    request elevates every step. Unlike ``AptKeyInstallCommand``
    it performs no key-content sniffing or dearmoring: a URL-fetched armored
    key is installed verbatim as ``.asc``, which apt >= 1.4 accepts in
    ``Signed-By``. All paths are shell-quoted.

    Note: Implementation details
        Copies rather than moves the spool file so ``dest`` gets mode
        ``0644`` explicitly and the spool's sha1 directory is removed with
        ``rm -rf`` even though it is owned by the login user.
    """

    spool: str  # where AptSourcesFileUploadCommand wrote the content
    dest: str  # the /etc/apt/sources.list.d/<filename>.sources path, or the
    # /etc/apt/keyrings/<filename>.asc keyring of the URL signed_by form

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
            f"chmod 0644 {dest} && rm -rf {spool_dir}"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class AptSourcesFileRemoveCommand(Command):
    """``rm -f <path>``: delete a sources file or a managed keyring.

    Renders ``rm -f <quoted-path>``. Yielded by ``apt.sources_file(present=False)``
    (only when [`AptSourcesFile`][reemote.modules.apt.apt.AptSourcesFile] reports the target present; for URL
    ``signed_by`` also for existing ``/etc/apt/keyrings/<filename>.asc`` and
    ``.gpg`` keyrings) and by [`apt.repo`][reemote.modules.apt.apt.repo] for ``.list`` files left empty.
    ``rm -f`` tolerates an absent path; deleting under ``/etc/apt`` needs
    ``sudo=True`` (or ``su=True``).
    """

    path: str

    def shell(self) -> str:
        return f"rm -f {shlex.quote(self.path)}"


async def sources_file(
    ctx: OpContext,
    filename: str,
    types: str | list[str] | tuple[str, ...] = "deb",
    uris: str | list[str] | tuple[str, ...] | None = None,
    suites: str | list[str] | tuple[str, ...] | None = None,
    components: str | list[str] | tuple[str, ...] | None = None,
    architectures: str | list[str] | tuple[str, ...] | None = None,
    signed_by: str | None = None,
    present: bool = True,
    update_cache: bool = False,
    cache_valid_time: int = 0,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage a deb822 ``.sources`` file and an optional URL signing key.

    Writes ``/etc/apt/sources.list.d/<filename>.sources`` (plus a managed
    ``/etc/apt/keyrings/<filename>.asc`` keyring when ``signed_by`` is an
    ``http(s)`` URL) by uploading rendered text to a ``/tmp`` spool over scp
    and copying it into place with mode ``0644``. Idempotent: a converged
    file and key yield nothing. Pass ``sudo=True`` (or ``su=True``) for the
    root-owned writes and removals.

    Args:
        ctx (OpContext): Execution context for the operation.
        filename (str): Base name for the managed files; ``.sources`` (and
            ``.asc`` for a URL key) is appended unconditionally, so pass
            ``"docker"``, not ``"docker.sources"``.
        types (str | list[str] | tuple[str, ...], optional): Repository
            type(s) such as ``"deb"`` or ``"deb deb-src"``. Defaults to
            ``"deb"`` (an empty list/string also falls back to ``["deb"]``).
        uris (str | list[str] | tuple[str, ...] | None, optional): Repository
            URL(s). Required when ``present=True``; defaults to None.
        suites (str | list[str] | tuple[str, ...] | None, optional): Suite or
            distribution name(s) (e.g. ``"bookworm"``). Required when
            ``present=True``; defaults to None.
        components (str | list[str] | tuple[str, ...] | None, optional):
            Component name(s) (e.g. ``["main", "contrib"]``). Defaults to None.
        architectures (str | list[str] | tuple[str, ...] | None, optional):
            Architecture(s) for ``Architectures:`` (and ``arch=`` on
            presence checks), e.g. ``"amd64"``. Defaults to None.
        signed_by (str | None, optional): Signature verification keyring:
            either an existing keyring path written verbatim into
            ``Signed-By:``, or an ``http(s)`` URL to an ASCII-armored GPG
            public key fetched on the **control** machine. A URL key is
            installed unmodified as text at
            ``/etc/apt/keyrings/<filename>.asc`` (mode ``0644``) and
            ``Signed-By:`` points there; binary ``.gpg`` bodies are rejected
            (use [`apt.key`][reemote.modules.apt.apt.key] and pass its destination path here instead).
            On ``present=False``, URL-managed keyrings
            (``<filename>.asc`` and ``<filename>.gpg``) are removed **only
            when this ``signed_by`` URL is passed again** -- omitting it
            removes only the ``.sources`` file. Defaults to None.
        present (bool, optional): Whether the sources file (and managed URL
            keyring) should exist. Defaults to True.
        update_cache (bool, optional): Yield ``apt-get update`` after writing
            or removing files, **only on a real change** and after all file
            operations. Defaults to False.
        cache_valid_time (int, optional): Accepted but inert: the cache is
            never consulted for freshness here, and a change always forces
            the ``update_cache`` refresh. Defaults to 0.
        **kwargs: Additional keyword arguments (such as ``name``).

    **Commands yielded:**

    ```bash
    # per written file or keyring (unprivileged scp upload to /tmp, then elevated):
    sh -c 'mkdir -p ... && cp <spool> <target> && chmod 0644 <target> && rm -rf <spool_dir>'
    # on present=False, per existing managed file/keyring:
    rm -f /etc/apt/sources.list.d/<filename>.sources
    # optionally last when update_cache=True and a change occurred:
    DEBIAN_FRONTEND=noninteractive apt-get -y ... update
    ```

    On ``present=True`` the ``AptSourcesFileUploadCommand`` +
    ``AptSourcesFileInstallCommand`` pair for the keyring is yielded before
    the pair for the ``.sources`` file (each pair only if that file needs
    writing). On ``present=False`` ``AptSourcesFileRemoveCommand`` is yielded
    for the existing ``.sources`` file first, then for existing keyrings.

    **Caller caveats:**

    - Presence checks repository identity (type, URI, suite, components and
      ``arch``/``signed-by`` options via [`AptSources`][reemote.modules.apt.apt.AptSources]) across **all**
      sources files, not the text of ``dest``: matching repositories already
      configured in another file, or extra stanzas/comments in ``dest``,
      still count as converged for the sources file. A URL key is compared
      by exact text against ``<filename>.asc``.
    - A URL ``signed_by`` is fetched once per phase (plan and apply both
      fetch it on the controller), so changing key bytes at the URL appear
      as drift on the next phase.

    Raises:
        ValueError: When ``present=True`` and ``uris`` or ``suites`` is empty/missing, or a ``signed_by`` URL body is not UTF-8 or lacks the ``-----BEGIN PGP PUBLIC KEY BLOCK-----`` marker.
        OSError: When fetching a ``signed_by`` URL fails on the controller (``urllib.error.URLError`` or ``urllib.error.HTTPError``).
        CommandNotFoundError: When a host command is not found during apply (exit status 127).
        CommandError: When a host command exits non-zero during apply.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apt

        # Write a deb822 .sources file under /etc/apt/sources.list.d/
        yield op(
            apt.sources_file,
            name="Manage the Docker repository",
            filename="docker",
            types="deb",
            uris="https://download.docker.com/linux/debian",
            suites="bookworm",
            components=("stable",),
            architectures="amd64",
            signed_by="/etc/apt/keyrings/docker.gpg",
            update_cache=True,
            sudo=True,
        )

        # Remove the file (and, when signed_by is a URL, its managed keyring)
        yield op(
            apt.sources_file,
            name="Remove the Docker repository",
            filename="docker",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Normalizes multi-value arguments through ``_as_list`` and expands
        ``type`` x ``uri`` x ``suite`` into ``AptSource`` dicts compared with
        ``_same_repository`` over [`AptSources`][reemote.modules.apt.apt.AptSources] (so ``filename`` differences
        and extra ``.sources`` stanzas do not count as drift). ``present=True``
        validates ``uris_list`` and ``suites_list`` before fetching a URL key
        via ``asyncio.to_thread(_fetch_url_bytes, key_url)``; ``key_content``
        comes from ``data.decode("utf-8")`` checked for the PGP marker. Key
        currency is ``ctx.facts.get(AptSourcesFile, keyring) != key_content``
        (armored text read by the raw-file fact parses to zero deb822 entries
        in [`AptSources`][reemote.modules.apt.apt.AptSources], so the shared read-back fact is harmless). The
        deb822 body is ``Types:``/``URIs:``/``Suites:`` plus optional
        ``Components:``, ``Architectures:`` and ``Signed-By:`` joined with
        single spaces and terminated by ``\\n``. ``present=False`` never
        fetches the URL and skips ``ValueError`` validation. Spool paths come
        from ``_sources_spool_path(target)`` and ``AptUpdateCommand()`` uses
        default lock settings; ``**kwargs`` absorbs extra global arguments.
    """

    # Spool-and-install via unprivileged scp upload plus elevated cp: all
    # facts read here see pre-run state (materialize drains the generator
    # before executing commands), and ``cache_valid_time`` is never read.
    dest = f"/etc/apt/sources.list.d/{filename}.sources"
    key_url = (
        signed_by if signed_by and signed_by.startswith(("http://", "https://")) else None
    )
    keyring = f"/etc/apt/keyrings/{filename}.asc" if key_url else None

    # Removal path -- idempotent on the file's existence.
    # A URL signed_by also removes the managed keyrings, each existence-gated;
    # nothing is fetched on this path.
    if not present:
        current = await ctx.facts.get(AptSourcesFile, dest)
        key_paths: list[str] = []
        if key_url:
            for ext in ("asc", "gpg"):
                path = f"/etc/apt/keyrings/{filename}.{ext}"
                if await ctx.facts.get(AptSourcesFile, path) is not None:
                    key_paths.append(path)
        reasons: list[str] = []
        if current is not None:
            reasons.append(f'apt sources file "{dest}" will be removed')
        reasons.extend(f'signing key "{path}" will be removed' for path in key_paths)
        if not reasons:
            ctx.reason = f'apt sources file "{dest}" already absent'
            return
        ctx.changed = True
        ctx.reason = "; ".join(reasons)
        if current is not None:
            yield AptSourcesFileRemoveCommand(path=dest)
        for path in key_paths:
            yield AptSourcesFileRemoveCommand(path=path)
        if update_cache:
            ctx.reason += "; apt update"
            yield AptUpdateCommand()
        return

    types_list = _as_list(types) or ["deb"]
    uris_list = _as_list(uris)
    suites_list = _as_list(suites)
    components_list = _as_list(components)
    architectures_list = _as_list(architectures)

    if not uris_list or not suites_list:
        raise ValueError("apt.sources_file requires at least one URI and one suite")

    # URL signed_by: fetch the key control-side once per phase and
    # validate it is ASCII-armored text before any descriptor is yielded.
    key_content: str | None = None
    if key_url:
        data = await asyncio.to_thread(_fetch_url_bytes, key_url)
        try:
            key_content = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"{key_url} is not valid UTF-8 text; apt.sources_file's URL "
                "signed_by installs an ASCII-armored key only (a binary .gpg "
                "body is not supported -- fetch it control-side, install it "
                "with apt.key and pass signed_by the keyring path)"
            ) from exc
        if "-----BEGIN PGP PUBLIC KEY BLOCK-----" not in key_content:
            raise ValueError(
                f"{key_url} did not serve an ASCII-armored PGP public key "
                "(no '-----BEGIN PGP PUBLIC KEY BLOCK-----' marker); "
                "apt.sources_file's URL signed_by installs armored text only"
            )

    # Expand into the AptSources fact's shape (list-valued options) so the
    # idempotence check compares repository identity via ``_same_repository``
    # across source files, independent of which file holds each entry.
    signed_by_path = keyring if key_url else signed_by
    options: dict[str, list[str]] = {}
    if architectures_list:
        options["arch"] = architectures_list
    if signed_by_path:
        options["signed-by"] = [signed_by_path]
    desired: list[AptSource] = [
        {
            "type": repo_type,
            "url": uri,
            "distribution": suite,
            "components": list(components_list),
            "options": {key: list(value) for key, value in options.items()},
        }
        for repo_type in types_list
        for uri in uris_list
        for suite in suites_list
    ]
    sources = await ctx.facts.get(AptSources)
    repo_configured = all(
        any(_same_repository(entry, repo) for entry in sources) for repo in desired
    )
    key_current = await ctx.facts.get(AptSourcesFile, keyring) if key_url else None
    key_needed = key_url is not None and key_current != key_content
    if repo_configured and not key_needed:
        ctx.reason = f'apt sources file "{dest}" is already configured'
        return

    # Build the deb822 content in canonical field order.
    lines = [
        f"Types: {' '.join(types_list)}",
        f"URIs: {' '.join(uris_list)}",
        f"Suites: {' '.join(suites_list)}",
    ]
    if components_list:
        lines.append(f"Components: {' '.join(components_list)}")
    if architectures_list:
        lines.append(f"Architectures: {' '.join(architectures_list)}")
    if signed_by_path:
        lines.append(f"Signed-By: {signed_by_path}")
    content = "\n".join(lines) + "\n"

    ctx.changed = True
    reasons = []
    if key_needed:
        reasons.append(f'signing key from {key_url} will be installed at "{keyring}"')
        key_spool = _sources_spool_path(keyring)
        yield AptSourcesFileUploadCommand(content=key_content, dest=key_spool)
        yield AptSourcesFileInstallCommand(spool=key_spool, dest=keyring)
    if not repo_configured:
        reasons.append(f'apt sources file "{dest}" missing or outdated, will be written')
        spool = _sources_spool_path(dest)
        yield AptSourcesFileUploadCommand(content=content, dest=spool)
        yield AptSourcesFileInstallCommand(spool=spool, dest=dest)
    ctx.reason = "; ".join(reasons)
    if update_cache:
        ctx.reason += "; apt update"
        yield AptUpdateCommand()


__all__ = [
    "AptAutoRemoveCommand",
    "AptAutocleanPending",
    "AptAutoremovable",
    "AptBrokenDependencies",
    "AptBrokenPackage",
    "AptBrokenPackages",
    "AptBuildDepCommand",
    "AptCleanCommand",
    "AptDistUpgradeCommand",
    "AptHeldPackages",
    "AptInstallCommand",
    "AptInstallFixCommand",
    "AptKey",
    "AptKeyInstallCommand",
    "AptKeyUploadCommand",
    "AptKeys",
    "AptMarkHoldCommand",
    "AptMarkUnholdCommand",
    "AptPackageInfo",
    "AptPackagePolicy",
    "AptPackageUpgrade",
    "AptPackages",
    "AptPolicy",
    "AptPolicyVersion",
    "AptPpaCommand",
    "AptRemoveCommand",
    "AptRepoInstallCommand",
    "AptRepoUploadCommand",
    "AptSimulationDict",
    "AptSource",
    "AptSources",
    "AptSourcesFile",
    "AptSourcesFileInstallCommand",
    "AptSourcesFileRemoveCommand",
    "AptSourcesFileUploadCommand",
    "AptUpdateCommand",
    "AptUpdateStamp",
    "AptUpgradable",
    "AptUpgradeCommand",
    "DebInstallCommand",
    "DebPackage",
    "DebPackageInfo",
    "SimulateOperationWillChange",
    "auto_remove",
    "autoclean",
    "build_dep",
    "clean",
    "deb",
    "dist_upgrade",
    "fix_broken",
    "key",
    "mark",
    "packages",
    "ppa",
    "repo",
    "sources_file",
    "update",
    "upgrade",
]
