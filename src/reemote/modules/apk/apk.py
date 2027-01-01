# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``apk`` module: facts in one source.
#
# Fact side: every package-list fact reports ``ApkPackageVersion`` entries
# (name plus version): ``ApkInstalledPackages``, the installed Alpine Linux
# (apk) packages, one entry per installed name-and-version parsed from
# ``apk list --installed`` rows,
# ``ApkExplicitPackages``, the explicitly installed (world) packages parsed
# from ``/etc/apk/world`` with the line's version constraint as the version,
# ``ApkHeldPackages``, the version-pinned (held) packages parsed from the same
# ``/etc/apk/world`` with the constraint (operator included) as the version,
# ``ApkAutoremovablePackages``, the orphan packages ``apk add --purge`` would
# remove, parsed from its ``--simulate`` rows. ``ApkUpgradable`` reports the
# complete package-action plan from ``apk upgrade --simulate`` as
# ``ApkPackageUpgrade`` entries. ``ApkRepositories``, the
# configured apk repositories as ``ApkRepository`` entries parsed from
# ``/etc/apk/repositories``, and ``ApkPackage``, one
# package's detailed metadata (version, description, size, dependencies,
# provides) parsed from the labelled sections of ``apk info -a``. Like every
# fact they are phase-unaware: their ``process`` coroutine just gathers the
# raw value.
#
# Operation side: ``apk.packages`` plus the typed command descriptors it
# yields (``ApkInstallCommand``/``ApkRemoveCommand``/``ApkUpgradeCommand``).
# ``apk.packages`` adds and removes packages with version pins -- a wildcard
# pin such as ``curl=8*`` satisfies any installed version matching the
# pattern, and is emitted in apk's own prefix grammar (``apk add 'curl~8'``)
# -- and ``latest`` upgrades, reading ``ApkInstalledPackages``, and
# exposes two apk-native install modifiers -- ``no_cache``
# (``apk add --no-cache``, bypass the package cache) and ``no_scripts``
# (``apk add --no-scripts``, skip post-install triggers) -- which apt and
# dnf have no equivalent for, so they are a deliberate apk-only asymmetry
# on the shared package-manager surface. Whole-system refresh and upgrade
# work belongs to the standalone ``apk.update`` and ``apk.upgrade``
# operations, not ``apk.packages``.
# ``apk.repository`` manages ``/etc/apk/repositories`` lines, reading
# ``ApkRepositories`` for idempotence and ``ApkRepositoriesFile`` for the
# file's text and rewriting it through its ``ApkRepoUploadCommand``/
# ``ApkRepoInstallCommand`` spool-and-install pair.
# ``apk.virtual`` manages a *virtual package* group (``apk add -t <tag>``
# to create it, ``apk del <tag>`` to remove it) through its present-flagged
# ``ApkVirtualCommand``, reading ``ApkExplicitPackages``' entry names for
# world idempotence. ``apk.hold`` pins packages back from upgrades by writing
# a version constraint into ``/etc/apk/world`` (``apk add <pkg>=<version>``
# to hold, ``apk add <pkg>`` to release the pin) through its present-flagged
# ``ApkHoldCommand``, reading ``ApkHeldPackages`` for version-aware
# idempotence. ``apk.autoremove`` uses ``apk add --purge`` (apk has no
# ``autoremove`` subcommand) to remove the orphan packages nothing in
# ``/etc/apk/world`` reaches any more through its ``ApkPurgeCommand``,
# reading ``ApkAutoremovablePackages`` for idempotence.
# Operations are async generators that receive an ``OpContext``,
# await facts, set ``ctx.changed``/``ctx.reason``, and yield command
# descriptors; they never touch the host directly.


import hashlib
import io
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Any, ClassVar, Literal, TypedDict

from ...commands import Command, TransferCommand
from ...core import OpContext
from ...hosts import Host

# --- Shared helpers ----------------------------------------------------------


def _to_int(value: str) -> int:
    """The ``int`` an ``apk info`` size line prints, or ``0`` when it is absent.

    apk's ``installed size`` section carries a bare byte count; an absent or
    unparseable value reads as ``0`` so the fact stays total and
    ``json.dumps``-printable without a per-field branch in ``parse``.
    """
    try:
        return int(value)
    except ValueError:
        return 0


#: The characters that begin an apk world constraint's version bound --
#: ``=``, ``<``, ``>`` and ``~`` (apk's ``>=``/``>~``/``<~``/``><`` are these
#: doubled). The repository ``@tag`` is deliberately absent: selecting a
#: package from a tagged repository is not a version *hold*, so a ``@tag``
#: line carrying no version bound never counts as held.
_VERSION_OP_REGEX = re.compile(r"[<>~=]")


def _split_constraint(package: str) -> tuple[str, str]:
    """Split ``name{[<>~=]version}`` into ``(name, constraint)``.

    The constraint keeps its leading operator (``=8.14.0-r0``, ``>~9.7``),
    so a bare name reads as ``(name, "")``. The split is at the *first*
    version operator, found with a regex search on a character class --
    never ``str.split`` on a multi-character delimiter, which would silently
    mis-parse -- and the ``@tag`` a name may carry is left inside the name
    half (``_VERSION_OP_REGEX`` does not match ``@``); callers that want the
    bare name and tag split the line with ``_split_world_line``.
    """
    match = _VERSION_OP_REGEX.search(package)
    if match is None:
        return package, ""
    index = match.start()
    return package[:index], package[index:]


def _split_world_line(line: str) -> tuple[str, str, str]:
    """Split an apk world line into ``(name, tag, constraint)``.

    A ``/etc/apk/world`` line is ``[!]name{@tag}{[<>~=]version}``, so the
    first ``@`` or version-operator character -- found with a regex search
    on the same character class ``ApkHeldPackages.BOUNDARY_REGEX`` matches,
    never ``str.split`` on a multi-character delimiter, which would silently
    mis-parse -- ends the bare package name; an ``@`` boundary introduces
    the repository tag -- the tagged repository the line selects, kept
    without the ``@`` -- running to the first version operator, and
    everything from the first version operator on is the constraint, its
    operator included (``=8.14.0-r0``, ``>~9.7``). A tag-only line
    (``nginx@edge``, a selection not a hold) and a bare name both read with
    an empty constraint. Pure and testable through the fact's ``parse``.
    """
    boundary = ApkHeldPackages.BOUNDARY_REGEX.search(line)
    if boundary is None:
        # no tag, no version bound: a bare world name.
        return line.strip(), "", ""
    name = line[: boundary.start()].strip()
    at_or_op = boundary.group()
    tail = line[boundary.end() :]
    if at_or_op == "@":
        # a version operator cannot itself be part of a tag, so the tag runs
        # to the first operator and the constraint keeps its operator.
        match = _VERSION_OP_REGEX.search(tail)
        if match is None:
            return name, tail, ""
        return name, tail[: match.start()], tail[match.start() :]
    return name, "", at_or_op + tail


def _normalize_constraint(version: str) -> str:
    """The world constraint a ``version`` argument pins to.

    apk's ``apk add <pkg><constraint>`` writes ``<pkg><constraint>`` into
    ``/etc/apk/world``, and a constraint with no operator means ``=``: a
    bare ``1.2.3-r0`` pins exactly, while an operator-led ``~1.2`` or
    ``<2.0`` is passed through verbatim. The first character decides, so a
    ``version`` already carrying ``=``, ``<``, ``>`` or ``~`` is unchanged.
    """
    return version if version[:1] in ("<", ">", "=", "~") else f"={version}"


# --- Facts -------------------------------------------------------------------


class ApkPackageVersion(TypedDict):
    """One package name and its version (or world version constraint).

    Returned by [`ApkInstalledPackages`][reemote.modules.apk.apk.ApkInstalledPackages], [`ApkAutoremovablePackages`][reemote.modules.apk.apk.ApkAutoremovablePackages],
    [`ApkExplicitPackages`][reemote.modules.apk.apk.ApkExplicitPackages] and [`ApkHeldPackages`][reemote.modules.apk.apk.ApkHeldPackages].

    Attributes:
        name (str): The bare package name, e.g. ``"curl"`` -- the ``@tag`` a world
            line may carry is not part of it.
        version (str): The version-and-release (``"8.14.0-r0"``) for
            [`ApkInstalledPackages`][reemote.modules.apk.apk.ApkInstalledPackages] and [`ApkAutoremovablePackages`][reemote.modules.apk.apk.ApkAutoremovablePackages]; the
            world constraint verbatim, operator included (``"=8.14.0-r0"``,
            ``">~9.7_p1-r4"``), for the world-derived [`ApkExplicitPackages`][reemote.modules.apk.apk.ApkExplicitPackages]
            and [`ApkHeldPackages`][reemote.modules.apk.apk.ApkHeldPackages], ``""`` when a world line carries no
            version bound.

    Note: Implementation details
        A ``TypedDict``, so entries are ordinary JSON-serializable dicts that
        compare by value against literal dicts. For the two world-derived
        facts ([`ApkExplicitPackages`][reemote.modules.apk.apk.ApkExplicitPackages], [`ApkHeldPackages`][reemote.modules.apk.apk.ApkHeldPackages]), ``version``
        holds the raw constraint text starting at its first version operator
        (``=``, ``<``, ``>``, ``~``) rather than only the version digits: the
        operator is part of the bound, so dropping it would hide a change
        such as ``=1.2`` to ``<2.0``. The ``@tag`` repository selector is
        split off by ``_split_world_line`` and never stored here.
    """

    name: str
    version: str


ApkUpgradeAction = Literal[
    "upgrade",
    "downgrade",
    "install",
    "remove",
    "purge",
    "replace",
    "reinstall",
    "update_pinning",
]


class ApkPackageUpgrade(TypedDict):
    """One package action proposed by a whole-system apk upgrade.

    Returned by [`ApkUpgradable`][reemote.modules.apk.apk.ApkUpgradable].

    Attributes:
        name (str): The package name exactly as apk prints it.
        action (ApkUpgradeAction): The planned operation: ``upgrade``, ``downgrade``, ``install``,
            ``remove``, ``purge``, ``replace``, ``reinstall`` or ``update_pinning``.
        installed (str | None): The currently installed version, or ``None`` for a new install.
        candidate (str | None): The version apk would install, or ``None`` for a removal.

    Note: Implementation details
        A ``TypedDict`` so entries are JSON-serializable dicts. ``action`` is
        mapped from apk's verb by ``ApkUpgradable.ACTIONS`` and keeps removals,
        purges, replacements and repository-tag pin updates distinct from
        plain upgrades. ``installed``/``candidate`` come from the version
        parenthetical: ``"old -> new"`` splits in two, while same-version
        replacements, reinstalls and pin updates print one version used for
        both fields.
    """

    name: str
    action: ApkUpgradeAction
    installed: str | None
    candidate: str | None


class ApkAutoremovablePackages:
    """Packages ``apk`` would purge as orphaned dependencies.

    Read-only simulation via ``apk add --purge --simulate``; the fact never
    removes anything from the host. Compare [`ApkExplicitPackages`][reemote.modules.apk.apk.ApkExplicitPackages] (what the
    operator asked for) and [`ApkInstalledPackages`][reemote.modules.apk.apk.ApkInstalledPackages] (everything installed).

    **Commands:**

    ```bash
    apk add --purge --simulate 2>/dev/null
    ```

    **Returns:**

    ``list[ApkPackageVersion]``

    ::: reemote.modules.apk.apk.ApkPackageVersion
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a command run on the host is not found (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        apk has no ``autoremove`` subcommand; orphan cleanup is the ``--purge``
        flag of ``apk add``/``apk fix``. ``apk add --purge`` with no packages
        asks the solver to remove every installed package nothing in
        ``/etc/apk/world`` reaches (directly or transitively), and
        ``--simulate`` prints that plan without touching the system, one
        ``(N/M) Purging <name>-<version>`` row per orphan. ``2>/dev/null``
        suppresses index warnings printed on an unprivileged run, for
        example:

        ```python
        [
            {"name": "libllvm17", "version": "17.0.6-r0"},
            {"name": "py3-pycparser", "version": "2.22-r0"},
            {"name": "py3-pycparser-pyc", "version": "2.22-r0"},
        ]
        ```

        ``PURGE_REGEX`` requires the ``(N/M) Purging `` prefix and an end
        anchor, and splits ``name-version-release`` with group 2 as
        ``([^-]+-r[^-]+)`` so multi-dash names (``alpine-baselayout-data``)
        and punctuation (``libstdc++``) stay intact. Summary counts, the
        ``OK:`` footer, progress lines and blank lines never match.
        ``parse`` stores matches in a name-keyed dict (last row per name;
        apk's solver emits one version per name in a purge plan) and sorts
        by name. apk's simulation output is human-readable, so matching
        strictly and skipping unrecognized rows trades format fragility
        against false rows: a changed format or nothing purgable reads as
        ``[]`` rather than reporting garbage. The simulation needs no root
        and a missing ``apk`` exits 127, which ``run_shell`` reports as
        ``CommandNotFoundError``. Removal itself is left to [`apk.autoremove`][reemote.modules.apk.apk.autoremove].
    """

    #: Shell simulating the orphan purge over SSH, one ``(N/M) Purging`` row
    #: per package that would go. ``--simulate`` never removes anything (the
    #: fact only collects the list), and ``2>/dev/null`` suppresses the
    #: cache/index warnings an unprivileged simulation writes to stderr --
    #: the same redirect ``AptAutoremovable``'s command builds in.
    COMMAND = "apk add --purge --simulate 2>/dev/null"

    #: A simulation purge row: the ``(N/M)`` progress prefix, the ``Purging``
    #: token, then ``name-version-release`` split at the last
    #: ``-<version>-r<release>`` boundary ``ApkInstalledPackages`` splits its
    #: rows at,
    #: into the name (group 1) and the version-and-release (group 2, held with
    #: the ``([^-]+-r[^-]+)`` group shape ``ApkInstalledPackages.APK_REGEX``
    #: uses) -- so
    #: ``alpine-baselayout-data-3.6.5-r0`` keeps its multi-dash name and
    #: ``libstdc++-13.2.1_git20240309-r0`` its punctuation intact.
    PURGE_REGEX = re.compile(r"^\(\d+/\d+\) Purging (.+)-([^-]+-r[^-]+)$")

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[ApkPackageVersion]:
        """Parse ``apk add --purge --simulate`` rows into sorted, unique entries.

        Only lines matching ``PURGE_REGEX`` contribute one
        ``ApkPackageVersion`` dict naming their package and its
        version-and-release; every other line -- the summary count, the
        ``OK:`` footer, progress output, blank lines -- is skipped. A name
        repeated across rows collapses into the one entry seen last (apk's
        solver never prints two versions of one name in a single purge plan,
        so this only ever re-records an identical entry) and the result is
        sorted by name. Pure and testable.
        """
        by_name: dict[str, str] = {}
        for line in output:
            matches = cls.PURGE_REGEX.match(line.strip())
            if matches:
                by_name[matches.group(1)] = matches.group(2)
        return [{"name": name, "version": by_name[name]} for name in sorted(by_name)]

    @classmethod
    async def process(cls, host: Host) -> list[ApkPackageVersion]:
        apk_autoremovable = getattr(host, "apk_autoremovable", None)
        if apk_autoremovable is not None:
            # SimulatedHost seam: read the in-memory state directly. Copy
            # each dict so callers never mutate simulated state.
            return [dict(entry) for entry in apk_autoremovable]
        # Real transport: simulate the orphan purge over asyncssh.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class ApkExplicitPackages:
    """The explicitly installed apk packages.

    **Commands:**

    ```bash
    cat -- /etc/apk/world 2>/dev/null || true
    ```

    **Returns:**

    ``list[ApkPackageVersion]``

    ::: reemote.modules.apk.apk.ApkPackageVersion
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        apk records explicitly requested dependencies (its *world*) in
        ``/etc/apk/world``, one ``[!]name{@tag}{[<>~=]version}`` constraint per
        line. ``parse`` splits each line with ``_split_world_line`` at the
        first ``@`` or version-operator character and keeps the bare name and
        the constraint verbatim (``""`` when the line has no version bound);
        the ``@tag`` repository selector is discarded, for example:

        ```python
        [
            {"name": "busybox", "version": ""},
            {"name": "curl", "version": "=8.14.0-r0"},
            {"name": "openssh", "version": ""},
        ]
        ```

        ``(name, constraint)`` tuples are collected in a set and sorted by
        name then version, so an exact duplicate line collapses to one entry
        while the same name pinned at two bounds would produce two entries.
        Lines starting with ``#`` (comments) or ``!`` (conflict constraints,
        naming packages that must not be installed), blank lines, and lines
        with an empty name after splitting are skipped.

        Entries share the ``ApkPackageVersion`` shape with
        [`ApkInstalledPackages`][reemote.modules.apk.apk.ApkInstalledPackages] so callers can compare their ``name`` sets
        to separate explicitly requested packages from pulled-in
        dependencies. Which installed names the solver would actually drop
        is [`ApkAutoremovablePackages`][reemote.modules.apk.apk.ApkAutoremovablePackages]'s question; this fact only reads
        ``/etc/apk/world`` and never triggers cleanup. [`ApkHeldPackages`][reemote.modules.apk.apk.ApkHeldPackages]
        reports the subset of these lines whose constraint is non-empty.
        ``|| true`` in ``COMMAND`` makes a missing or unreadable world file
        read as ``[]`` and also masks a missing ``cat`` (exit 127), so this
        fact raises no ``CommandNotFoundError``.
    """

    #: The file ``apk`` keeps its world -- the explicitly installed package
    #: constraints -- in: one ``[!]name{@tag}{[<>~=]version}`` per line.
    PATH = "/etc/apk/world"

    #: Cat the world file, tolerating its absence: the ``|| true`` keeps a
    #: missing file (a non-Alpine host, or ``cat``'s error on stderr) from
    #: failing the gather, so the fact reads as ``[]`` -- the same command
    #: shape ``ApkRepositories`` builds for ``/etc/apk/repositories``.
    COMMAND = f"cat -- {PATH} 2>/dev/null || true"

    #: The characters that start a world constraint's repository tag or
    #: version bound: the first of them ends the package name, so
    #: everything before it is the name and everything from it on is the
    #: tag (dropped) or the constraint the entry keeps as its ``version``.
    BOUNDARY_REGEX = re.compile(r"[@<>~=]")

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[ApkPackageVersion]:
        """Parse ``/etc/apk/world`` lines into sorted, unique entries.

        Comments (``#``) and blank lines are skipped; so is a conflict
        constraint (a line starting with ``!``), which names a package that
        must not be installed. Each remaining line contributes an
        ``ApkPackageVersion`` whose ``name`` is the bare package name (the
        text up to the first tag or version-boundary character, stripped)
        and whose ``version`` is the line's version constraint verbatim,
        operator included -- ``""`` when the line carries none; the ``@tag``
        selector is dropped. A line whose name is empty is not a package
        constraint and is ignored. Duplicate entries collapse into one and
        the result is sorted by name, then version. Pure and testable.
        """
        entries: set[tuple[str, str]] = set()
        for raw in output:
            line = raw.strip()
            if not line or line.startswith(("#", "!")):
                continue
            name, _tag, constraint = _split_world_line(line)
            if name:
                entries.add((name, constraint))
        return [
            {"name": name, "version": version} for name, version in sorted(entries)
        ]

    @classmethod
    async def process(cls, host: Host) -> list[ApkPackageVersion]:
        apk_explicit_packages = getattr(host, "apk_explicit_packages", None)
        if apk_explicit_packages is not None:
            # SimulatedHost seam: read the in-memory state directly. Copy
            # each dict so callers never mutate simulated state.
            return [dict(entry) for entry in apk_explicit_packages]
        # Real transport: cat the world file over asyncssh and parse.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class ApkHeldPackages:
    """The version-pinned apk packages.

    **Commands:**

    ```bash
    cat -- /etc/apk/world 2>/dev/null || true
    ```

    **Returns:**

    ``list[ApkPackageVersion]``

    ::: reemote.modules.apk.apk.ApkPackageVersion
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        apk has no hold verb; it keeps packages out of upgrades by pinning a
        version constraint in ``/etc/apk/world``. A held package is therefore
        a world line with a non-empty constraint, reported as an
        ``ApkPackageVersion`` whose ``version`` is the constraint verbatim,
        operator included:

        ```python
        [
            {"name": "curl", "version": "=8.14.0-r0"},
            {"name": "openssh", "version": ">~9.7_p1-r4"},
        ]
        ```

        Keeping the constraint (not just the package name, and not only the
        version digits) is what makes a re-pin to a different bound or
        operator visible to [`apk.hold`][reemote.modules.apk.apk.hold]'s idempotence check. ``parse`` calls
        ``_split_world_line`` and keeps entries where both ``name`` and
        ``constraint`` are non-empty, so bare names (``busybox``) and
        tag-only selections (``nginx@edge``) are excluded, and the ``@tag``
        itself is dropped. Entries go into a name-keyed ``held`` dict:
        insertion order is file order, and a repeated name keeps its first
        position with its last line's constraint. Comments (``#``), blank
        lines and ``!`` conflict lines are skipped. ``|| true`` in
        ``COMMAND`` makes a missing or unreadable file read as ``[]`` and
        masks exit 127. [`apk.hold`][reemote.modules.apk.apk.hold] reads this fact for idempotence and
        writes pins via ``apk add <pkg><constraint>`` (bare ``apk add <pkg>``
        to release them).
    """

    #: The file ``apk`` keeps its world -- the explicitly installed package
    #: constraints -- in: one ``[!]name{@tag}{[<>~=]version}`` per line. The
    #: same file ``ApkExplicitPackages`` reads for the world entries; a held
    #: package is a line here carrying a version bound.
    PATH = "/etc/apk/world"

    #: Cat the world file, tolerating its absence: the ``|| true`` keeps a
    #: missing file (a non-Alpine host, or ``cat``'s error on stderr) from
    #: failing the gather, so the fact reads as ``[]`` -- the same command
    #: shape ``ApkExplicitPackages`` builds for the same file.
    COMMAND = f"cat -- {PATH} 2>/dev/null || true"

    #: The characters that start a world constraint's repository tag or
    #: version bound: the first of them ends the bare package name, so
    #: everything before it is the name the entry keys on; the ``@tag`` a
    #: pinned line may also carry is dropped
    #: (``_split_world_line`` splits the three parts of the line).
    BOUNDARY_REGEX = re.compile(r"[@<>~=]")

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[ApkPackageVersion]:
        """Parse ``/etc/apk/world`` lines into held-package entries.

        Comments (``#``), blank lines and a ``!`` conflict constraint are
        skipped. Each remaining line contributes an entry only when it
        carries a version bound -- ``_split_world_line`` reads the name, tag
        and constraint and the entry is kept when the constraint is
        non-empty -- so a bare name and a repository-tag-only line
        (``nginx@edge``) are not holds and never appear. The entry's ``name``
        is the bare name (the text up to the first tag or version boundary)
        and its ``version`` the constraint from its operator on
        (``=8.14.0-r0``); the ``@tag`` selector is dropped. Entries keep file
        order; a repeated name keeps the
        last line's constraint at its first position. Pure and testable.
        """
        held: dict[str, ApkPackageVersion] = {}
        for raw in output:
            line = raw.strip()
            if not line or line.startswith(("#", "!")):
                continue
            name, _tag, constraint = _split_world_line(line)
            if name and constraint:
                held[name] = {"name": name, "version": constraint}
        return list(held.values())

    @classmethod
    async def process(cls, host: Host) -> list[ApkPackageVersion]:
        apk_held_packages = getattr(host, "apk_held_packages", None)
        if apk_held_packages is not None:
            # SimulatedHost seam: read the in-memory state directly. Copy
            # each entry so callers never mutate simulated state.
            return [dict(entry) for entry in apk_held_packages]
        # Real transport: cat the world file over asyncssh and parse.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class _ApkProvide(TypedDict):
    """One provided virtual capability row from ``_ApkProvides`` (private).

    Attributes:
        capability (str): Virtual capability name declared by the package.
        name (str): Name of the installed package providing the capability.
        version (str): ``=``-pinned provide version, or ``""`` when unversioned.
    """

    capability: str
    name: str
    version: str


class _ApkProvides:
    """Virtual capabilities provided by installed Alpine packages.

    **Commands:**

    ```bash
    printf '#reemote-apk-provides\n'; awk -v RS='' -v FS='\n' ... /lib/apk/db/installed
    ```

    **Returns:**

    ``list[_ApkProvide]``: Rows of ``capability``, provider ``name`` and the
    ``=``-pinned provide ``version`` or ``""`` for unversioned provides.

    ::: reemote.modules.apk.apk._ApkProvide
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Internal companion to [`ApkInstalledPackages`][reemote.modules.apk.apk.ApkInstalledPackages] for [`apk.packages`][reemote.modules.apk.apk.packages]:
    ``apk list --installed`` lists real package names only, while APK's ``p:``
    installed-DB lines declare virtual provides (such as Alpine 3.25's
    ``procps-ng`` providing ``procps``). A virtual spec stays invisible to the
    names-only read even though ``apk add`` resolves it, so without this
    fallback it re-enters ``to_install`` on every run.
    """

    MARKER = "#reemote-apk-provides"
    COMMAND = (
        f"printf '{MARKER}\\n'; "
        "awk -v RS='' -v FS='\\n' "
        "'{name=\"\"; ver=\"\"; "
        "for (i=1;i<=NF;i++) { if ($i ~ /^P:/) name=substr($i,3); "
        "else if ($i ~ /^V:/) ver=substr($i,3) } "
        "for (i=1;i<=NF;i++) if ($i ~ /^p:/) "
        "print name \"\\t\" ver \"\\t\" substr($i,3) }' "
        "/lib/apk/db/installed"
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[_ApkProvide]:
        """Parse marked ``name\\tversion\\tprovides`` rows into provide entries.

        Output without the leading marker line parses to ``[]`` so a canned
        shell answering a different command never masquerades as provides.
        """
        lines = list(output)
        if not lines or lines[0].strip() != cls.MARKER:
            return []
        versions_by_pair: dict[tuple[str, str], set[str]] = {}
        for line in lines[1:]:
            parts = line.split("\t", 2)
            if len(parts) != 3:
                continue
            provider = parts[0].strip()
            if not provider:
                continue
            for item in parts[2].split():
                cap, sep, ver = item.partition("=")
                if not cap:
                    continue
                versions_by_pair.setdefault((cap, provider), set()).add(
                    ver if sep else ""
                )
        return [
            {"capability": cap, "name": name, "version": version}
            for cap, name in sorted(versions_by_pair)
            for version in sorted(versions_by_pair[(cap, name)])
        ]

    @classmethod
    async def process(cls, host: Host) -> list[_ApkProvide]:
        apk_provides = getattr(host, "apk_provides", None)
        if apk_provides is not None:
            # SimulatedHost read-only seam (the ``apt_provides`` precedent):
            # a test seeds the provide rows installed packages declare;
            # copied and sorted so callers never mutate simulated state.
            return sorted(
                (
                    {
                        "capability": row["capability"],
                        "name": row["name"],
                        "version": row.get("version", ""),
                    }
                    for row in apk_provides
                ),
                key=lambda row: (row["capability"], row["name"], row["version"]),
            )
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class ApkInstalledPackages:
    """The installed apk packages.

    **Commands:**

    ```bash
    apk list --installed
    ```

    **Returns:**

    ``list[ApkPackageVersion]``

    ::: reemote.modules.apk.apk.ApkPackageVersion
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a command run on the host is not found (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``apk list --installed`` prints ``name-version arch {origin} (license)``
        rows. ``APK_REGEX`` is ``r"(.+)-([^-]+-r[^-]+) \\S+ \\{\\S+\\} \\(.+?\\)"``:
        the greedy name group backtracks to the last ``-r<release>`` boundary,
        keeping version and release together in group 2 (e.g. ``2.10.4-r2``)
        while multi-dash names (``alpine-baselayout-data``) and punctuation
        (``libstdc++``, ``json-c``) stay intact. Requiring the ``arch``,
        ``{origin}`` and ``(license)`` tail keeps stderr noise such as
        ``WARNING: Ignoring APKINDEX...`` from matching:

        ```python
        [
            {"name": "apk-tools", "version": "2.10.4-r2"},
            {"name": "musl", "version": "1.1.22-r3"},
            {"name": "zlib", "version": "1.2.11-r1"},
        ]
        ```

        Matches go into a ``set`` of ``(name, version)`` pairs and are sorted
        by name then version, so each installed pair appears once (one name
        installed at two versions yields two entries) and nothing installed
        reads as ``[]``. On ``SimulatedHost`` (``host.apk_packages`` mapping
        names to version lists), ``process`` projects that store into the
        same sorted, pair-deduplicated list without mutating it. There is no
        pre-check for the ``apk`` binary: a missing ``apk`` exits 127 and
        ``run_shell`` raises ``CommandNotFoundError``.

        The rows show neither whether a package was explicitly requested nor
        its dependencies or size: [`ApkExplicitPackages`][reemote.modules.apk.apk.ApkExplicitPackages] reports world
        constraints, [`ApkAutoremovablePackages`][reemote.modules.apk.apk.ApkAutoremovablePackages] simulates orphan removal,
        and [`ApkPackage`][reemote.modules.apk.apk.ApkPackage] queries one package's detailed metadata.
    """

    #: Shell listing installed packages over SSH.
    #: ``apk list --installed`` prints one
    #: ``name-version arch {origin} (license) [installed]`` row per package.
    COMMAND = "apk list --installed"

    #: The apk-row regex: the greedy name group stops at the last
    #: ``-<version>-r<release>`` boundary (version and release stay one
    #: group), followed by the architecture, the ``{origin}`` package
    #: name and the parenthesized licenses -- the tail that keeps noise
    #: lines like the ``WARNING:`` index messages from matching.
    APK_REGEX = r"(.+)-([^-]+-r[^-]+) \S+ \{\S+\} \(.+?\)"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[ApkPackageVersion]:
        """Parse ``apk list --installed`` rows into sorted entries.

        Each matching line contributes its name-and-version pair (de-duplicated
        as ``(name, version)`` pairs); non-matching lines -- the ``WARNING:``
        index noise, blank lines, rows without
        the ``{origin} (license)`` tail -- are skipped. One
        ``ApkPackageVersion`` per installed name-and-version pair is
        returned, sorted by name, then version. Pure and testable.
        """
        pairs: set[tuple[str, str]] = set()
        for line in output:
            matches = re.match(cls.APK_REGEX, line)
            if matches:
                pairs.add((matches.group(1), matches.group(2)))
        return [
            {"name": name, "version": version} for name, version in sorted(pairs)
        ]

    @classmethod
    async def process(cls, host: Host) -> list[ApkPackageVersion]:
        apk_packages = getattr(host, "apk_packages", None)
        if apk_packages is not None:
            # SimulatedHost seam: the state store keeps the name -> version
            # list mapping the install/remove mutators edit, so project it
            # into the sorted one-entry-per-version list this fact reports,
            # de-duplicated exactly as ``parse`` reads the real rows. Entries
            # are rebuilt so callers never mutate simulated state.
            return [
                {"name": name, "version": version}
                for name in sorted(apk_packages)
                for version in sorted(set(apk_packages[name]))
            ]
        # Real transport: list installed packages over asyncssh.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class ApkPackageInfo(TypedDict):
    """Detailed metadata for one apk package.

    Returned by [`ApkPackage`][reemote.modules.apk.apk.ApkPackage].

    Attributes:
        name (str): The package name, e.g. ``"curl"``.
        version (str): The version-and-release apk reports, e.g. ``"8.14.0-r0"``
            -- the same shape [`ApkInstalledPackages`][reemote.modules.apk.apk.ApkInstalledPackages] reports in its
            entries' ``version`` field.
        description (str): The one-line package description (apk's ``description``).
        url (str): The upstream homepage (apk's ``webpage`` field), ``""`` when the
            package prints none.
        license (str): The SPDX license identifier (apk's ``license``), ``""`` when
            apk prints none.
        size (int): The installed size in bytes (apk's ``installed size``), ``0``
            when apk prints none.
        depends (list[str]): The package's dependency strings (apk's ``depends on`` rows),
            in apk's printed order.
        provides (list[str]): The virtual names the package provides (apk's ``provides``
            rows), in apk's printed order.

    Note: Implementation details
        A ``TypedDict``, so results are plain JSON-serializable dicts with
        value equality. ``ApkPackage.parse`` builds every key even when the
        package's output omits a field: missing scalars default to ``""``,
        ``size`` passes through ``_to_int`` (``0`` on an absent or unparsable
        byte count), and ``depends``/``provides`` collect non-blank value
        lines in printed order (``[]`` when absent).
    """

    name: str
    version: str
    description: str
    url: str
    license: str
    size: int
    depends: list[str]
    provides: list[str]


class ApkPackage:
    """Detailed metadata for one apk package.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `package` | `str` | Name of the package to inspect. | <em>required</em> |

    Returns ``None`` when the package is absent or the host does not provide
    ``apk``, and reports package metadata only (``apk info -a`` prints no
    originating repository field).

    **Commands:**

    ```bash
    apk info -a <package> 2>/dev/null || true
    ```

    **Returns:**

    ``ApkPackageInfo`` | None

    ::: reemote.modules.apk.apk.ApkPackageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``apk info -a`` prints ``<name>-<version> <field>:`` headers followed
        by value lines and a blank line. ``HEADER_REGEX`` splits the header
        token at the last ``-r<release>`` boundary (so multi-dash names like
        ``alpine-baselayout-data`` stay intact) and matches labels
        case-insensitively, lower-casing them for the ``FIELD_KEYS`` lookup.
        Six labels are tracked in ``FIELD_KEYS``; three of them map to
        differently named result keys (``webpage`` -> ``url``,
        ``installed size`` -> ``size``, ``depends on`` -> ``depends``). The
        other ``-a`` sections (``contains``, ``is required by``,
        ``triggers``, ``install if``, ``replaces``) are untracked:
        ``apk info`` reports no repository origin field, and file/reverse
        dependency listings are outside this fact's scope:

        ```python
        {
            "name": "curl",
            "version": "8.14.0-r0",
            "description": "URL retrieval utility and library",
            "url": "https://curl.se/",
            "license": "curl",
            "size": 1085898,
            "depends": ["so:libc.musl-x86_64.so.1", "so:libz.so.1"],
            "provides": ["curl-doc"],
        }
        ```

        Any header -- tracked or not -- resets ``current`` to that section's
        mapped key (or ``None``), so untracked value lines can never leak
        into the preceding tracked list. Only tracked headers set ``found``
        and refresh ``name``/``version`` (refreshed on untracked headers too,
        though they are identical for one package). Scalar fields keep the
        last non-blank line seen. ``process`` reads ``SimulatedHost``'s
        ``apk_package_info`` dict first (returning a deep-enough copy of the
        list fields) and otherwise parses ``command(package)`` stdout.
    """

    #: Matches an ``apk info`` field header: the ``name-version`` token, then
    #: the field label up to the trailing colon. The version-and-release group
    #: is ``\S+-r\S+`` (apk versions carry no spaces), so it cannot swallow the
    #: spaces of a multi-word label such as ``Installed size``; the greedy name
    #: group still splits at the last ``-r<release>`` boundary, exactly as
    #: ``ApkInstalledPackages`` splits its rows. apk capitalizes most labels
    #: (``Description``, ``Installed size``) but spells one lower-case (``is
    #: required by``), so the label is matched case-insensitively and
    #: lower-cased before the ``FIELD_KEYS`` lookup.
    HEADER_REGEX = re.compile(r"^(.+)-(\S+-r\S+) ([A-Za-z][A-Za-z ]*):$")

    #: The headers whose value lines are collected, mapped to their result
    #: key. apk spells ``webpage``/``installed size``/``depends on``
    #: differently from the ``url``/``size``/``depends`` keys; a label absent
    #: from this map (``contains``, ``is required by``, ``triggers``, ...) is
    #: not a tracked field and its lines are skipped.
    FIELD_KEYS: ClassVar[dict[str, str]] = {
        "description": "description",
        "webpage": "url",
        "license": "license",
        "installed size": "size",
        "depends on": "depends",
        "provides": "provides",
    }

    #: Tracked fields whose value is a list of lines rather than one scalar.
    LIST_FIELDS = frozenset({"depends", "provides"})

    @classmethod
    def command(cls, package: str) -> str:
        """Shell reporting ``package``'s detailed metadata over SSH.

        Note: Implementation details
            ``package`` is ``shlex.quote``d into ``apk info -a <package>``.
            The ``2>/dev/null || true`` tail discards stderr and forces exit
            status 0, so an absent package (or a host without ``apk``)
            produces empty stdout and exit 0 rather than raising
            ``CommandNotFoundError`` from ``run_shell``'s 127 check; with no
            header lines in stdout, ``process`` returns ``None``.
        """
        return f"apk info -a {shlex.quote(package)} 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> ApkPackageInfo | None:
        """Parse ``apk info -a`` field sections into an ``ApkPackageInfo``.

        Any line matching ``HEADER_REGEX`` closes the field being collected and
        supplies the ``name``/``version`` from its header token (every header of
        one package carries the same ``name-version``). When its label is in
        ``FIELD_KEYS`` the section is tracked: every following non-blank line is
        that field's value -- a scalar keeps the line, a list field (``depends``
        /``provides``) collects it. A header whose label is untracked (``contains``,
        ``is required by``, ...) closes the previous field but collects nothing
        itself; blank lines contribute nothing. Returns ``None`` when no tracked
        header appears -- an absent package printed nothing. Pure and testable.
        """
        name = ""
        version = ""
        scalars: dict[str, str] = {}
        lists: dict[str, list[str]] = {"depends": [], "provides": []}
        current: str | None = None
        found = False
        for raw in output:
            line = raw.strip()
            if match := cls.HEADER_REGEX.match(line):
                # Any header starts a new section, so the current field stops
                # collecting here -- an untracked section (``contains``, ``is
                # required by``, ...) must not leak its lines into the
                # previously tracked field. Every header carries the same
                # ``name-version``, so it always refreshes them; only a tracked
                # one marks the package as present.
                label = match.group(3).lower()
                name, version = match.group(1), match.group(2)
                current = cls.FIELD_KEYS.get(label)
                if current is not None:
                    found = True
                continue
            if not line or current is None:
                continue
            if current in cls.LIST_FIELDS:
                lists[current].append(line)
            else:
                scalars[current] = line
        if not found:
            return None
        return {
            "name": name,
            "version": version,
            "description": scalars.get("description", ""),
            "url": scalars.get("url", ""),
            "license": scalars.get("license", ""),
            "size": _to_int(scalars.get("size", "")),
            "depends": lists["depends"],
            "provides": lists["provides"],
        }

    @classmethod
    async def process(cls, host: Host, package: str) -> ApkPackageInfo | None:
        apk_package_info = getattr(host, "apk_package_info", None)
        if apk_package_info is not None:
            # SimulatedHost seam: the package-keyed store holds the parsed
            # answers; a name absent from it reads as None, like an absent
            # package. Copy the dict and its list fields so callers never
            # mutate simulated state.
            info = apk_package_info.get(package)
            if info is None:
                return None
            return {**info, "depends": list(info["depends"]), "provides": list(info["provides"])}
        # Real transport: query the package's metadata over asyncssh.
        stdout = await host.run_shell(cls.command(package))
        return cls.parse(stdout.splitlines())


class ApkRepository(TypedDict):
    """One configured repository entry: a URL and its optional tag.

    Returned by [`ApkRepositories`][reemote.modules.apk.apk.ApkRepositories].

    Attributes:
        url (str): The repository URL, e.g.
            ``"https://dl-cdn.alpinelinux.org/alpine/v3.19/main"``.
        tag (str): The repository tag selecting the repository -- the ``@``-prefixed
            word apk reads before the URL (``"testing"`` for a
            ``@testing <url>`` line, kept without the leading ``@``), used by
            ``apk add --repository`` and ``/etc/apk/world`` tags -- or the empty
            string when the line carries none.

    Note: Implementation details
        A ``TypedDict``, so entries compare by value and serialize directly
        with ``json.dumps``. ``tag`` never includes the leading ``@``; an
        untagged repository has ``tag == ""`` and is distinct from the same
        URL carrying a tag.
    """

    url: str
    tag: str


class ApkRepositories:
    """The configured apk repositories, as a list of ``ApkRepository`` dicts.

    **Commands:**

    ```bash
    cat -- /etc/apk/repositories 2>/dev/null || true
    ```

    **Returns:**

    ``list[ApkRepository]``

    ::: reemote.modules.apk.apk.ApkRepository
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Each repository line is an optional ``@tag`` token plus a URL; ``tag``
        is stored without ``@`` and an untagged URL gets ``""``:

        ```python
        [
            {"url": "https://dl-cdn.alpinelinux.org/alpine/v3.19/main", "tag": ""},
            {"url": "https://dl-cdn.alpinelinux.org/alpine/edge/testing", "tag": "testing"},
        ]
        ```

        ``ApkRepositories.parse`` strips each line, skips blanks and ``#``
        comments, and splits on whitespace: a first token starting with ``@``
        must leave exactly one more token (``tag``, ``url``), while a
        non-``@`` line must be a single token (``""``, ``url``). Every other
        shape (a lone ``@tag``, multiple URLs on a line, trailing extra
        words) is skipped. Entries are appended to a list in file order with
        no deduplication or sorting, so repeated identical lines are
        preserved. ``|| true`` in ``COMMAND`` makes a missing or unreadable
        file read as ``[]`` and masks exit 127 (hence no
        ``CommandNotFoundError``). On ``SimulatedHost``, ``process`` returns
        shallow copies of ``host.apk_repositories``.
    """

    #: The file ``apk`` reads its repository list from -- one optional
    #: ``@tag URL`` (or bare URL) per line, ``#`` for comments.
    PATH = "/etc/apk/repositories"

    #: Cat the repositories file, tolerating its absence: the ``|| true``
    #: keeps a missing file (a non-Alpine host, or ``cat``'s error on
    #: stderr) from failing the gather, so the fact reads as ``[]`` -- the
    #: same no-root-marker tolerance ``DnfRepositories``' command builds in.
    COMMAND = f"cat -- {PATH} 2>/dev/null || true"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[ApkRepository]:
        """Parse ``/etc/apk/repositories`` lines into ``ApkRepository`` entries.

        ``#`` comments and blank lines are skipped; a bare URL line gets
        ``tag`` ``""`` and a ``@tag URL`` line gets the tag without its
        leading ``@``; any other shape (a lone ``@tag``, several URLs on
        one line) is not a repository line and is ignored. Entries keep
        file order. Pure and testable.
        """
        repositories: list[ApkRepository] = []
        for raw in output:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            tokens = line.split()
            if tokens[0].startswith("@"):
                if len(tokens) != 2:
                    continue
                tag, url = tokens[0][1:], tokens[1]
            elif len(tokens) == 1:
                tag, url = "", tokens[0]
            else:
                continue
            repositories.append({"url": url, "tag": tag})
        return repositories

    @classmethod
    async def process(cls, host: Host) -> list[ApkRepository]:
        apk_repositories = getattr(host, "apk_repositories", None)
        if apk_repositories is not None:
            # SimulatedHost seam: read the in-memory state directly. Copy
            # each dict so callers never mutate simulated state.
            return [dict(repo) for repo in apk_repositories]
        # Real transport: cat the repositories file over asyncssh and parse.
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class ApkRepositoriesFile:
    """The current content of the apk repositories file, or None when it is absent.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Path of the repositories file to read; [`apk.repository`][reemote.modules.apk.apk.repository] passes `ApkRepositories.PATH` (`/etc/apk/repositories`). | <em>required</em> |

    **Commands:**

    ```bash
    test -e <path> && { printf '#reemote-apkrepositories\\n'; cat -- <path>; }
    ```

    **Returns:**

    ``str | None``

    Raises:
        CommandNotFoundError: When a command run on the host is not found (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Reads the raw file text rather than parsed entries so [`apk.repository`][reemote.modules.apk.apk.repository]
        can rewrite ``ApkRepositories.PATH`` while preserving comments, blank
        lines and lines ``ApkRepositories.parse`` skips. ``path`` is passed to
        ``process`` (``shlex.quote``d by ``command``) instead of being a
        class constant so the same fact can read other files.

        ``command`` runs a guarded ``cat``: ``test -e <path> && { printf
        '<MARKER>\\n'; cat -- <path>; }``. ``MARKER`` is printed only when
        the file exists, and ``process`` checks ``stdout.startswith`` of
        ``f"{cls.MARKER}\\n"`` to distinguish a missing file (``None``)
        from an existing empty file (``""``). The fact never deletes files;
        when removal empties ``/etc/apk/repositories``, [`apk.repository`][reemote.modules.apk.apk.repository]
        writes back ``""`` via ``ApkRepoInstallCommand``. ``run_shell`` is
        called with its default ``check=False``, which tolerates the
        exit status 1 returned by ``test -e`` for an absent file. Exit 127
        still raises ``CommandNotFoundError`` -- for example, if ``cat``
        is missing when ``test -e`` succeeds. On ``SimulatedHost``,
        ``process`` reads ``host.remote_files.get(path)`` (UTF-8 decoded),
        the same store ``ApkRepoInstallCommand`` mutates.
    """

    #: Marker printed before the ``cat``'d content, only when ``test -e``
    #: passes, so ``process`` can tell an existing (possibly empty) file from
    #: a missing one (no marker on stdout).
    MARKER = "#reemote-apkrepositories"

    @classmethod
    def command(cls, path: str) -> str:
        """Shell printing ``MARKER`` then the file's content, only if it exists.

        The ``test -e`` guard means a missing file produces no output at all
        (not even the marker), while an existing one -- empty or not -- always
        leads with the marker line.
        """
        quoted = shlex.quote(path)
        return f"test -e {quoted} && {{ printf '{cls.MARKER}\\n'; cat -- {quoted}; }}"

    @classmethod
    async def process(cls, host: Host, path: str) -> str | None:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            # SimulatedHost seam: decode the content the simulated remote
            # filesystem holds at the path (None when absent). The same store
            # backs files.put/files.get and the ``apk.repository`` install
            # mutator, so a simulated write reads back through this fact.
            data = remote_files.get(path)
            return data.decode("utf-8") if data is not None else None
        # Real transport: cat the file over asyncssh behind the marker, so a
        # missing file (no marker) reads as None rather than empty content.
        stdout = await host.run_shell(cls.command(path))
        prefix = f"{cls.MARKER}\n"
        if not stdout.startswith(prefix):
            return None
        return stdout[len(prefix) :]


class ApkUpgradable:
    """Packages a whole-system apk upgrade would change.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `available` | `bool` | Permit apk to replace, downgrade or remove packages whose installed versions are no longer available (`--available`), mirroring [`apk.upgrade`][reemote.modules.apk.apk.upgrade]. | `False` |
    | `no_cache` | `bool` | Bypass the local package cache (`--no-cache`), mirroring [`apk.upgrade`][reemote.modules.apk.apk.upgrade]. | `False` |
    | `no_scripts` | `bool` | Skip post-install triggers and scriptlets (`--no-scripts`), mirroring [`apk.upgrade`][reemote.modules.apk.apk.upgrade]. | `False` |

    The read-only ``apk upgrade [flags] --simulate`` plan is parsed into a list
    of ``ApkPackageUpgrade``
    entries. An empty list means the system is converged; ``None`` means the
    simulation output had no ``OK:`` footer or contained an unrecognized
    counter-prefixed action and could not be trusted as a complete plan. The
    fact never mutates the host and needs no root.

    **Commands:**

    ```bash
    apk upgrade --simulate
    ```

    **Returns:**

    ``list[ApkPackageUpgrade]`` | None

    ::: reemote.modules.apk.apk.ApkPackageUpgrade
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a command run on the host is not found (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``command`` appends flags in fixed order (``--available``, then
        ``--no-cache``, then ``--no-scripts``) before ``--simulate`` so the
        simulated plan matches the invocation ``ApkSystemUpgradeCommand``
        will make. ``parse`` iterates lines and returns immediately on the
        first ``OK:`` footer with the results sorted by ``(name, action)``;
        if no ``OK:`` line ever arrives (truncated or failed simulation),
        it returns ``None``.

        Rows are matched by ``ACTION_REGEX`` and their verb mapped through
        ``ACTIONS``. For the version parenthetical: ``"old -> new"`` splits
        into ``installed``/``candidate``; ``Removing``/``Purging`` with one
        version set only ``installed``; ``Replacing``/``Reinstalling``/
        ``Updating pinning`` set both to that single version; any other
        single-version verb (``Upgrading``/``Installing``/``Downgrading``)
        sets only ``candidate``. Results are stored in a dict keyed by
        ``(name, action)`` (a repeated pair keeps its last row). Any line
        matching ``ACTION_ROW_REGEX`` (a counter prefix like ``(1/3) ``)
        that ``ACTION_REGEX`` does not recognize -- for example a verb a
        newer apk introduced -- returns ``None`` (fail open, so
        [`apk.upgrade`][reemote.modules.apk.apk.upgrade] runs the real command rather than falsely
        reporting a no-op). ``process`` uses ``hasattr(host, "apk_upgradable")``
        rather than ``getattr(..., None)`` because ``None`` is a valid
        simulated unparseable-plan answer.
    """

    COMMAND = "apk upgrade --simulate"

    #: apk action rows, including padded counters, replacement/reinstallation
    #: actions emitted when versions disappear from the selected repositories,
    #: and repository-tag changes reported as pinning updates.
    ACTION_ROW_REGEX = re.compile(r"^\(\s*\d+\s*/\s*\d+\)\s+")
    ACTION_REGEX = re.compile(
        r"^\(\s*\d+\s*/\s*\d+\)\s+"
        r"(Upgrading|Installing|Downgrading|Removing|Purging|Replacing|Reinstalling|Updating pinning)"
        r"\s+(\S+)(?:\s+\(([^)]*)\))?"
    )

    ACTIONS: ClassVar[dict[str, ApkUpgradeAction]] = {
        "Upgrading": "upgrade",
        "Installing": "install",
        "Downgrading": "downgrade",
        "Removing": "remove",
        "Purging": "purge",
        "Replacing": "replace",
        "Reinstalling": "reinstall",
        "Updating pinning": "update_pinning",
    }

    @classmethod
    def command(
        cls,
        available: bool = False,
        no_cache: bool = False,
        no_scripts: bool = False,
    ) -> str:
        """Render the read-only simulation for the requested upgrade flags."""
        flags = " --available" if available else ""
        if no_cache:
            flags += " --no-cache"
        if no_scripts:
            flags += " --no-scripts"
        return f"apk upgrade{flags} --simulate"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[ApkPackageUpgrade] | None:
        """Parse a complete apk simulation, or return None when it is untrustworthy."""
        upgrades: dict[tuple[str, str], ApkPackageUpgrade] = {}
        for line in output:
            stripped = line.strip()
            if stripped.startswith("OK:"):
                return [upgrades[key] for key in sorted(upgrades)]
            match = cls.ACTION_REGEX.match(stripped)
            if match is None:
                # A counter-prefixed row is an action even when a newer apk
                # introduces a verb this parser does not know. Fail open so
                # ``apk.upgrade`` runs the real command instead of skipping it.
                if cls.ACTION_ROW_REGEX.match(stripped):
                    return None
                continue
            verb, name, versions = match.groups()
            installed = candidate = None
            if versions:
                if " -> " in versions:
                    installed, candidate = versions.split(" -> ", 1)
                elif verb in ("Removing", "Purging"):
                    installed = versions
                elif verb in ("Replacing", "Reinstalling", "Updating pinning"):
                    # A same-version replacement/reinstall or repository-tag
                    # update prints one version; it is both the installed and
                    # selected candidate.
                    installed = candidate = versions
                else:
                    candidate = versions
            action = cls.ACTIONS[verb]
            upgrades[(name, action)] = {
                "name": name,
                "action": action,
                "installed": installed,
                "candidate": candidate,
            }
        return None

    @classmethod
    async def process(
        cls,
        host: Host,
        available: bool = False,
        no_cache: bool = False,
        no_scripts: bool = False,
    ) -> list[ApkPackageUpgrade] | None:
        if hasattr(host, "apk_upgradable"):
            # SimulatedHost seam. None is a valid unparseable-plan answer, so
            # hasattr (not getattr(..., None)) distinguishes it from absence.
            pending = host.apk_upgradable
            return None if pending is None else [dict(entry) for entry in pending]
        stdout = await host.run_shell(cls.command(available, no_cache, no_scripts))
        return cls.parse(stdout.splitlines())


# --- Operations --------------------------------------------------------------


def _split_version(package: str) -> tuple[str, str | None]:
    """Split ``pkg=version`` into ``(name, version)``; version is None if absent.

    The version pair splits on the *last* ``=`` (``rpartition``), so a
    version string carrying ``=`` stays intact in ``version``.
    """
    name, sep, version = package.rpartition("=")
    return (name, version) if sep else (package, None)


# The glob metacharacters a pinned version may carry (``16*``, ``16.[0-9]``).
# None of them can appear in an apk version-and-release -- the format allows
# alphanumerics plus ``.+_~`` and the ``-r<release>`` tail (``1.6.20-r0``,
# ``9.7_p1-r4``) -- so a pin containing one is a pattern, never a literal
# version to compare.
_VERSION_GLOB_CHARS = "*?["


def _is_version_glob(pin: str) -> bool:
    """Whether a pinned version is a glob pattern (``16.*``) rather than a
    literal version.

    Bracket classes count as glob too, so ``16.[0-9]`` is read as the pattern
    it spells; a literal apk version carries none of the three characters.
    """
    return any(char in pin for char in _VERSION_GLOB_CHARS)


def _pin_satisfied_by(pin: str, version: str) -> bool:
    """Whether one installed ``version`` satisfies a pinned ``pin``.

    A literal pin must equal ``version`` verbatim; a glob pin is matched
    with ``fnmatch.fnmatchcase``, so ``16*`` is satisfied by
    ``16.20.2-r0``. Matching is case-sensitive on purpose, so the
    comparison never inherits the controller's path-case conventions.
    """
    if _is_version_glob(pin):
        return fnmatchcase(version, pin)
    return version == pin


def _pin_satisfied_by_any(pin: str, versions: Iterable[str]) -> bool:
    """Whether any of a package's installed ``versions`` satisfies a ``pin``.

    The presence test [`apk.packages`][reemote.modules.apk.apk.packages] runs against the versions
    [`ApkInstalledPackages`][reemote.modules.apk.apk.ApkInstalledPackages] reports for a name: an installed version
    satisfying a wildcard pin makes the request present, which lets
    ``nodejs=16*`` converge on the second pass instead of reinstalling
    every run.
    """
    return any(_pin_satisfied_by(pin, version) for version in versions)


# A wildcard tail -- one or more ``*``, ``?`` or bracket classes, anchored to
# the end of the pin. Only this shape says "anything may follow here", which
# is exactly what apk's ``~`` prefix operator means; a pattern with a literal
# segment after a wildcard (``16.*.1``) matches nothing in that position and
# has no apk equivalent.
_GLOB_TAIL_REGEX = re.compile(r"(?:\[[^\]]*\]|[*?])+$")


def _apk_package_spec(package: str) -> str:
    """Render a ``pkg=version`` pin as an apk package constraint.

    Literal pins and unpinned names pass through unchanged. apk has no
    glob syntax -- ``apk-world(5)`` documents only ``=``, ``<``, ``>``,
    ``>=``, ``~`` (prefix match), ``>~``, ``<~`` and ``><`` -- so
    ``apk add 'nodejs=16*'`` with a literal ``=16*`` bound would compare
    against the string ``16*``: unsatisfiable on a real host, and worse,
    apk persists the constraint in ``/etc/apk/world``, where the bad token
    outlives the run. A wildcard pin is therefore rewritten into apk's own
    prefix operator -- ``nodejs=16*`` renders ``nodejs~16`` and
    ``nodejs=16.20*`` renders ``nodejs~16.20`` -- so the ``=`` pin spelling
    stays internal to reemote. A ``*`` alone declares no prefix, so it
    reduces to the bare name; a pattern
    that is not a plain prefix raises ``ValueError`` instead of emitting a
    constraint apk can never satisfy. apk-tools 3 rejects a prefix constraint
    ending in punctuation (``nodejs=16.*`` renders ``nodejs~16.``, an invalid
    world dependency), so use a prefix-shaped pin such as ``nodejs=16*``.

    A ``?``/bracket tail is the one deliberate approximation: it says "exactly
    one character here", which apk's prefix operator cannot, so the emitted
    constraint keeps only the literal prefix and lets apk pick any later
    version in it -- a looser bound than the gate applies, never an
    unsatisfiable one.
    """
    name, version = _split_version(package)
    if version is None or not _is_version_glob(version):
        return package
    prefix = _GLOB_TAIL_REGEX.sub("", version)
    if any(char in prefix for char in _VERSION_GLOB_CHARS):
        raise ValueError(
            f"apk cannot express the version pattern {package!r}: only a "
            f"trailing wildcard maps to apk's '~' prefix operator"
        )
    return f"{name}~{prefix}" if prefix else name


@dataclass(frozen=True)
class ApkInstallCommand(Command):
    """``apk add <packages>``: install (or upgrade) packages.

    The ``present=True`` direction of [`apk.packages`][reemote.modules.apk.apk.packages]. apk never prompts,
    so the shell is a bare ``apk add`` (no ``-y``) plus the shell-quoted
    package names, ``<pkg>=<version>`` pins included. A *wildcard* pin is
    rendered through ``_apk_package_spec``, so ``nodejs=16*`` reaches apk as
    the satisfiable constraint ``nodejs~16`` rather than a literal ``=16*``
    equality bound.

    ``no_cache`` adds apk's ``--no-cache`` flag (bypass the package cache
    entirely -- neither read from nor write to ``/var/cache/apk``), and
    ``no_scripts`` adds ``--no-scripts`` (skip post-install triggers and
    scriptlets). Both are apk-native modifiers with no apt/dnf equivalent,
    so they are a deliberate asymmetry on the shared package-manager
    surface; they affect only how the install runs, never what the
    [`ApkInstalledPackages`][reemote.modules.apk.apk.ApkInstalledPackages] fact reports, so idempotence is unchanged.
    """

    packages: tuple[str, ...]
    no_cache: bool = False
    no_scripts: bool = False

    def shell(self) -> str:
        command = "add"
        if self.no_cache:
            command += " --no-cache"
        if self.no_scripts:
            command += " --no-scripts"
        names = " ".join(
            shlex.quote(_apk_package_spec(package)) for package in self.packages
        )
        return f"apk {command} {names}"


@dataclass(frozen=True)
class ApkRemoveCommand(Command):
    """``apk del <packages>``: remove packages.

    The ``present=False`` direction of [`apk.packages`][reemote.modules.apk.apk.packages] (the bare
    ``apk del`` uninstall command); names are shell-quoted,
    ``<pkg>=<version>`` pins included, a wildcard pin rendered in apk's own
    prefix grammar by ``_apk_package_spec``.
    """

    packages: tuple[str, ...]

    def shell(self) -> str:
        names = " ".join(
            shlex.quote(_apk_package_spec(package)) for package in self.packages
        )
        return f"apk del {names}"


@dataclass(frozen=True)
class ApkUpgradeCommand(Command):
    """``apk upgrade <packages>``: upgrade the named packages.

    The ``latest`` upgrade path of [`apk.packages`][reemote.modules.apk.apk.packages] (the
    ``upgrade_command``); names are shell-quoted, and rendered through
    ``_apk_package_spec`` like the other two descriptors -- the operation
    never pins an upgrade, so no constraint is emitted in practice.
    ``no_cache`` and ``no_scripts`` behave exactly as on
    ``ApkInstallCommand`` -- apk's ``upgrade`` accepts the same flags -- so the
    ``latest`` path honours the same install modifiers the ``present=True`` path
    does.
    """

    packages: tuple[str, ...]
    no_cache: bool = False
    no_scripts: bool = False

    def shell(self) -> str:
        command = "upgrade"
        if self.no_cache:
            command += " --no-cache"
        if self.no_scripts:
            command += " --no-scripts"
        names = " ".join(
            shlex.quote(_apk_package_spec(package)) for package in self.packages
        )
        return f"apk {command} {names}"


async def packages(
        ctx: OpContext,
        packages: str | list[str] | tuple[str, ...] | None = None,
        present: bool = True,
        latest: bool = False,
        no_cache: bool = False,
        no_scripts: bool = False,
        **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add/remove/update apk packages.

    Args:
        ctx (OpContext): Execution context for the operation.
        packages (str | list[str] | tuple[str, ...] | None, optional): Packages
            to ensure. Prefer tuples when building requests via ``op()``, since
            ``OperationRequest`` kwargs must stay hashable. Versions can be
            pinned as ``<pkg>=<version>`` -- and a pinned version may be a glob
            (``nodejs=16*``), present when any installed version matches it by
            ``fnmatch``; apk's own CLI has no glob syntax, so such a pin is
            emitted as apk's ``~`` prefix constraint (a prefix ending in
            punctuation is rejected by apk-tools 3). Defaults to None.
        present (bool, optional): Whether the packages should be installed.
            Defaults to True.
        latest (bool, optional): Whether to upgrade requested installed packages
            without a pinned version. Defaults to False.
        no_cache (bool, optional): Add ``--no-cache`` to the install/upgrade
            command, bypassing the package cache entirely (neither read from
            nor write to ``/var/cache/apk``). Defaults to False.
        no_scripts (bool, optional): Add ``--no-scripts`` to the install/upgrade
            command, skipping post-install triggers and scriptlets.
            Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    apk add [--no-cache] [--no-scripts] <package>...
    apk upgrade [--no-cache] [--no-scripts] <package>...
    apk del <package>...
    ```

    With ``present=True``, runs ``apk add`` for packages that are not installed
    and ``apk upgrade`` for already-installed unpinned packages when
    ``latest=True`` (adding ``--no-cache`` and/or ``--no-scripts`` when those
    flags are set). With ``present=False``, runs ``apk del`` for installed
    packages. Wildcard pins such as ``nodejs=16*`` are passed to apk as prefix
    constraints (``nodejs~16``). A requested name that does not match an
    installed real package name is checked against virtual capabilities
    declared by installed packages (``/lib/apk/db/installed`` ``p:`` lines
    via ``_ApkProvides``): for example, ``procps`` counts as present when
    ``procps-ng`` provides it, and on removal the matching provider package
    names are passed to ``apk del``. ``latest=True`` yields ``apk upgrade``
    for requested unpinned names that are installed under their real name,
    without first checking whether a newer version is available. At most
    one install command and one upgrade command (for ``present=True``) or
    one remove command (for ``present=False``) are yielded per run.
    Requires root (``doas=True`` or ``sudo=True``) on the target when
    commands run.

    Raises:
        CommandNotFoundError: When the ``apk`` binary is missing on the host.
        HostConnectionError: When the SSH connection to the host fails.
        ValueError: When a version pin pattern cannot be expressed as an apk prefix constraint.

    Examples:
        ```python
        from reemote import op, apk

        # Install two packages (Alpine writes the root-owned apk DB, so elevate with doas)
        yield op(
            apk.packages,
            name="Install baseline packages",
            packages=("htop", "tree"),
            doas=True,
            when=is_alpine,          # optional eligibility guard
        )

        # Install with apk-native modifiers  ->  apk add --no-cache --no-scripts curl
        yield op(
            apk.packages,
            name="Install with --no-cache --no-scripts",
            packages=("curl",),
            no_cache=True,
            no_scripts=True,
            doas=True,
        )

        # Pin to a version range -- the gate converges on any installed 16.x,
        # and apk receives a constraint it can satisfy: apk add 'nodejs~16'
        yield op(
            apk.packages,
            name="Stay on Node 16",
            packages=("nodejs=16*",),
            doas=True,
        )

        # Remove packages
        yield op(
            apk.packages,
            name="Remove old packages",
            packages=("htop",),
            present=False,
            doas=True,
        )
        ```

    Note: Implementation details
        [`ApkInstalledPackages`][reemote.modules.apk.apk.ApkInstalledPackages] entries are grouped into ``versions_by_name``
        (name -> list of installed versions). ``real_name_hit`` checks a spec
        against that dict: an unpinned name is present if listed, and a pin
        is present if any installed version satisfies ``_pin_satisfied_by``
        (exact equality for literal pins, ``fnmatchcase`` for pins with
        ``*``, ``?`` or ``[``). Only the residual ``missed`` names trigger the
        ``_ApkProvides`` read: a versionless virtual spec is present if any
        provider row names it, while a versioned virtual pin requires a
        non-empty provider ``version`` satisfying the pin. For
        ``present=False``, ``removal_specs`` returns the real spec for names
        in ``versions_by_name`` and otherwise the real names of matching
        providers, deduplicated with ``dict.fromkeys`` preserving requested
        order.

        ``to_install`` collects specs failing ``is_installed``; ``to_upgrade``
        (only when ``latest=True``) collects specs with no pin whose real
        name is installed (``real_name_hit``), so wildcard pins are never
        upgraded and no newer-version check is performed. Yielding is
        separate for ``to_install`` and ``to_upgrade`` (both can fire on one
        run). ``_apk_package_spec`` is applied inside ``shell()`` of the
        command descriptors, not when building the tuples, so non-prefix
        glob pins raise ``ValueError`` at shell-render time.

        ``no_cache`` and ``no_scripts`` only change the ``ApkInstallCommand``
        and ``ApkUpgradeCommand`` shells; ``ApkRemoveCommand`` ignores both,
        and neither flag changes what [`ApkInstalledPackages`][reemote.modules.apk.apk.ApkInstalledPackages] reports, so
        idempotence is unaffected. Elevation runs ``doas -n`` (passwordless;
        requires ``permit nopass`` in ``/etc/doas.conf``, else
        ``PrivilegeError``), ``sudo`` or ``su``. ``**kwargs`` absorbs
        remaining ``op()`` keyword arguments without effect.
    """

    reasons: list[str] = []

    # Normalize: accept a bare string, a list, or None.
    if packages is None:
        requested: tuple[str, ...] = ()
    elif isinstance(packages, str):
        requested = (packages,)
    else:
        requested = tuple(packages)

    if requested:
        installed = await ctx.facts.get(ApkInstalledPackages)
        # The fact reports one entry per installed name-and-version; group
        # the versions by name so the lookups below read as the version-list
        # comparison ``ensure_packages`` does.
        versions_by_name: dict[str, list[str]] = {}
        for entry in installed:
            versions_by_name.setdefault(entry["name"], []).append(entry["version"])

        def real_name_hit(package: str) -> bool:
            name, version = _split_version(package)
            versions = versions_by_name.get(name)
            if versions is None:
                return False
            # A literal pin must appear verbatim; a glob pin (``16*``) is
            # satisfied by any installed version ``fnmatch`` matches.
            return version is None or _pin_satisfied_by_any(version, versions)

        # Virtual-provides fallback: ``apk list --installed`` reports real
        # package names only, while ``apk add`` also satisfies a spec an
        # installed package declares in ``p:`` provides (Alpine's ``procps``
        # provided by ``procps-ng``). Only residual misses trigger the read;
        # an unprovided capability stays unresolved for apk to report.
        missed = tuple(
            dict.fromkeys(
                _split_version(package)[0]
                for package in requested
                if not real_name_hit(package)
            )
        )
        wanted = set(missed)
        providers_by_capability: dict[str, list[_ApkProvide]] = {}
        if missed:
            for row in await ctx.facts.get(_ApkProvides):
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
            # unversioned clause cannot satisfy a version pin.
            return any(
                bool(entry["version"])
                and _pin_satisfied_by(version, entry["version"])
                for entry in providers
            )

        def removal_specs(package: str) -> tuple[str, ...]:
            """The names to hand ``apk del`` for a settled package."""
            name, version = _split_version(package)
            if name in versions_by_name:
                return (package,)
            return tuple(
                dict.fromkeys(
                    entry["name"]
                    for entry in providers_by_capability.get(name, ())
                    if not version
                    or (
                        entry["version"]
                        and _pin_satisfied_by(version, entry["version"])
                    )
                )
            )

        if present:
            to_install = tuple(pkg for pkg in requested if not is_installed(pkg))
            # ``latest``: installed, unpinned packages are upgrade candidates.
            to_upgrade = (
                tuple(
                    pkg
                    for pkg in requested
                    if _split_version(pkg)[1] is None and real_name_hit(pkg)
                )
                if latest
                else ()
            )
            if to_install:
                ctx.changed = True
                reasons.append(f"{len(to_install)} package(s) to install")
                yield ApkInstallCommand(
                    packages=to_install,
                    no_cache=no_cache,
                    no_scripts=no_scripts,
                )
            if to_upgrade:
                ctx.changed = True
                reasons.append(f"{len(to_upgrade)} package(s) to upgrade")
                yield ApkUpgradeCommand(
                    packages=to_upgrade,
                    no_cache=no_cache,
                    no_scripts=no_scripts,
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
                yield ApkRemoveCommand(packages=to_remove)
            else:
                reasons.append("no packages to remove")
    else:
        reasons.append("no packages requested")

    ctx.reason = "; ".join(reasons)


# --- apk.update / apk.upgrade --------------------------------------------------


@dataclass(frozen=True)
class ApkUpdateCommand(Command):
    """``apk update [--no-cache]``: refresh the repository indexes."""

    no_cache: bool = False

    def shell(self) -> str:
        flag = " --no-cache" if self.no_cache else ""
        return f"apk update{flag}"


async def update(
    ctx: OpContext,
    no_cache: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Refresh the apk repository indexes.

    Args:
        ctx (OpContext): Execution context for the operation.
        no_cache (bool, optional): Bypass the local package cache with
            ``--no-cache``. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    apk update [--no-cache]
    ```

    Always yields one index-refresh command on every run: ``apk update`` by
    default, or ``apk update --no-cache`` when ``no_cache=True``. Refreshing the
    apk cache needs root (``doas=True`` or ``sudo=True``).

    Examples:
        ```python
        from reemote import op, apk

        # Refresh repository indexes (always runs; needs root)
        yield op(apk.update, name="Update apk indexes", doas=True)

        # Refresh without reading or writing the local package cache
        yield op(apk.update, name="Update apk indexes without cache", no_cache=True, doas=True)
        ```

    Note: Implementation details
        Performs no fact read or simulation: every run sets
        ``ctx.changed = True``, sets ``ctx.reason = "apk update"``, and
        yields one ``ApkUpdateCommand(no_cache=no_cache)``. ``shell()``
        renders ``apk update`` or ``apk update --no-cache``.
    """
    ctx.changed = True
    ctx.reason = "apk update"
    yield ApkUpdateCommand(no_cache=no_cache)


@dataclass(frozen=True)
class ApkSystemUpgradeCommand(Command):
    """``apk upgrade``: upgrade the whole system after a read-only simulation."""

    available: bool = False
    no_cache: bool = False
    no_scripts: bool = False

    def shell(self) -> str:
        command = "upgrade"
        if self.available:
            command += " --available"
        if self.no_cache:
            command += " --no-cache"
        if self.no_scripts:
            command += " --no-scripts"
        return f"apk {command}"


async def upgrade(
    ctx: OpContext,
    available: bool = False,
    no_cache: bool = False,
    no_scripts: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Upgrade all installed apk packages, gated by the [`ApkUpgradable`][reemote.modules.apk.apk.ApkUpgradable] fact.

    The fact runs the matching read-only simulation before the real command is
    planned. An empty plan is a no-op; an incomplete plan (``None``) runs the
    real command anyway so apk reports its genuine failure.

    Args:
        ctx (OpContext): Execution context for the operation.
        available (bool, optional): Allow apk to replace, downgrade, or remove
            packages whose installed versions are no longer available, matching
            ``apk upgrade --available``. Defaults to False.
        no_cache (bool, optional): Bypass the local package cache with
            ``--no-cache``. Defaults to False.
        no_scripts (bool, optional): Skip post-install triggers and scriptlets
            with ``--no-scripts``. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    apk upgrade [--available] [--no-cache] [--no-scripts]
    ```

    Yields one whole-system upgrade command when the read-only simulation
    ([`ApkUpgradable`][reemote.modules.apk.apk.ApkUpgradable]) proposes changes — or when the simulation output
    cannot be parsed and the real command is run so apk reports its own result.
    ``--available`` is included only when ``available=True``; ``--no-cache`` and
    ``--no-scripts`` follow the matching arguments. Requires root on the target.

    Raises:
        CommandNotFoundError: When the ``apk`` binary is missing on the host.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apk

        # Upgrade all packages only when the simulation proposes changes
        yield op(apk.upgrade, name="Upgrade apk packages", doas=True)

        # Permit replacements, downgrades, and removals during the upgrade
        yield op(apk.upgrade, name="Reconcile apk packages with repositories", available=True, doas=True)
        ```

    Note: Implementation details
        Calls ``ctx.facts.get(ApkUpgradable, available, no_cache, no_scripts)``
        positionally so the simulation uses the exact flags of the real
        command. ``changes == []`` sets ``ctx.reason`` and returns without
        touching ``ctx.changed`` (no command yielded). ``changes is None``
        (untrusted simulation) and non-empty ``changes`` both set
        ``ctx.changed = True`` with distinct reasons and yield one
        ``ApkSystemUpgradeCommand(available=..., no_cache=..., no_scripts=...)``.
    """
    changes = await ctx.facts.get(ApkUpgradable, available, no_cache, no_scripts)
    if changes == []:
        ctx.reason = "apk upgrade skipped, no changes would be performed"
        return
    ctx.changed = True
    if changes is None:
        ctx.reason = "apk upgrade simulation failed, will run anyway"
    else:
        ctx.reason = "apk upgrade will change packages"
    yield ApkSystemUpgradeCommand(
        available=available, no_cache=no_cache, no_scripts=no_scripts
    )


# --- apk.virtual -------------------------------------------------------------


@dataclass(frozen=True)
class ApkVirtualCommand(Command):
    """``apk add -t <tag> <packages>`` / ``apk del <tag>``: manage a virtual group.

    The single present-flagged descriptor [`apk.virtual`][reemote.modules.apk.apk.virtual] yields, following the
    ``server.ModprobeCommand``/``files.FileCommand`` precedent -- both
    directions are flags of the same base tool (``apk``), so one type covers
    them. ``present=True`` creates the virtual package ``tag`` depending on
    ``packages`` with apk's ``-t``/``--virtual`` option (``apk add -t <tag>
    <packages>``); ``present=False`` removes the whole group with ``apk del
    <tag>``, dropping ``tag`` and the members nothing else needs. The tag and
    the package names are shell-quoted. ``packages`` is unused on the remove
    direction (apk names only the group) but stays a field so both directions
    are one descriptor type.
    """

    tag: str
    packages: tuple[str, ...] = ()
    present: bool = True

    def shell(self) -> str:
        tag = shlex.quote(self.tag)
        if not self.present:
            return f"apk del {tag}"
        names = " ".join(shlex.quote(package) for package in self.packages)
        return f"apk add -t {tag} {names}" if names else f"apk add -t {tag}"


async def virtual(
    ctx: OpContext,
    tag: str,
    packages: str | list[str] | tuple[str, ...] | None = None,
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage an apk virtual package group.

    Args:
        ctx (OpContext): Execution context for the operation.
        tag (str): The virtual package name apk records in ``/etc/apk/world``
            -- the group's identity, created with ``apk add -t <tag>`` and
            removed with ``apk del <tag>``.
        packages (str | list[str] | tuple[str, ...] | None, optional): The
            member packages the virtual group depends on; a single string, a
            list/tuple, or None. Prefer tuples when building requests via
            ``op()``, since ``OperationRequest`` kwargs must stay hashable.
            Versions can be pinned as ``<pkg>=<version>``. Defaults to None.
        present (bool, optional): Whether the virtual group should exist.
            Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    apk add -t <tag> <package>...
    apk del <tag>
    ```

    ``present=True`` yields ``apk add -t <tag> <package>...`` to create the
    virtual group (only when ``tag`` is not already in ``/etc/apk/world`` and
    member packages are given); ``present=False`` yields ``apk del <tag>`` to
    remove it. Only ``tag``'s presence in ``/etc/apk/world`` is checked:
    changing ``packages`` for an already-existing ``tag`` is a no-op.
    Requires root on the target.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apk

        # Create a virtual build-dependency group (apk add -t build-deps ...)
        yield op(
            apk.virtual,
            name="Install build dependencies",
            tag="build-deps",
            packages=("gcc", "musl-dev"),
            doas=True,
        )

        # Tear the whole group down again (apk del build-deps)
        yield op(
            apk.virtual,
            name="Drop build dependencies",
            tag="build-deps",
            present=False,
            doas=True,
        )
        ```

    Note: Implementation details
        ``apk add -t <tag> <packages>`` (``--virtual``) creates a virtual
        package ``tag`` depending on ``packages`` and records ``tag`` in
        ``/etc/apk/world``; ``apk del <tag>`` then removes the group and any
        member packages nothing else depends on.

        Existence is computed from [`ApkExplicitPackages`][reemote.modules.apk.apk.ApkExplicitPackages]:
        ``any(entry["name"] == tag for entry in world)``. Member changes for
        an existing ``tag`` are intentionally not compared because that
        fact's entries carry only world names and version constraints;
        resolving group membership would require parsing the
        version-constrained ``depends`` strings from [`ApkPackage`][reemote.modules.apk.apk.ApkPackage].
        ``present=True`` with no ``packages`` yields nothing even if ``tag``
        is absent. Both directions share one descriptor type,
        ``ApkVirtualCommand``: ``present=True`` shell-quotes ``tag`` and
        each package into ``apk add -t <tag> <packages>`` (omitting the
        trailing space when empty, though the operation never yields it
        with empty ``packages``), while ``present=False`` renders only
        ``apk del <tag>`` and ignores ``packages``. ``**kwargs`` is unused.
    """

    reasons: list[str] = []

    # Normalize: accept a bare string, a list, or None.
    if packages is None:
        requested: tuple[str, ...] = ()
    elif isinstance(packages, str):
        requested = (packages,)
    else:
        requested = tuple(packages)

    world = await ctx.facts.get(ApkExplicitPackages)
    exists = any(entry["name"] == tag for entry in world)

    if present:
        if not requested:
            reasons.append(f"no packages requested for virtual package {tag}")
        elif exists:
            reasons.append(f"virtual package {tag} already present")
        else:
            ctx.changed = True
            reasons.append(
                f"virtual package {tag} will be created with {len(requested)} package(s)"
            )
            yield ApkVirtualCommand(tag=tag, packages=requested, present=True)
    else:
        if exists:
            ctx.changed = True
            reasons.append(f"virtual package {tag} will be removed")
            yield ApkVirtualCommand(tag=tag, packages=requested, present=False)
        else:
            reasons.append(f"virtual package {tag} not present")

    ctx.reason = "; ".join(reasons)


# --- apk.hold ----------------------------------------------------------------


@dataclass(frozen=True)
class ApkHoldCommand(Command):
    """``apk add <packages>``: pin (or release) a package's version hold.

    The single present-flagged descriptor [`apk.hold`][reemote.modules.apk.apk.hold] yields, following the
    ``ApkVirtualCommand``/``server.ModprobeCommand`` precedent -- both
    directions are the same base verb (``apk add``), so one type covers them.
    apk has no ``apt-mark``-style hold verb: it keeps a package out of
    upgrades by writing a version constraint into ``/etc/apk/world``, and
    ``apk add <pkg><constraint>`` is how that constraint is set. So
    ``present=True`` re-adds each ``packages`` entry *with* its constraint
    (``apk add curl=8.14.0-r0``), pinning it, while ``present=False``
    re-adds each bare name (``apk add curl``), which rewrites the world line
    without a bound and releases the pin -- the package stays installed, only
    the hold goes. The names (constraints included) are shell-quoted.
    """

    packages: tuple[str, ...]
    present: bool = True

    def shell(self) -> str:
        names = " ".join(shlex.quote(package) for package in self.packages)
        return f"apk add {names}"


async def hold(
    ctx: OpContext,
    packages: str | list[str] | tuple[str, ...],
    present: bool = True,
    version: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Hold packages back from upgrades, or release held ones (apk pins).

    Args:
        ctx (OpContext): Execution context for the operation.
        packages (str | list[str] | tuple[str, ...]): Package names to hold or
            unhold; a single string or a list/tuple. Prefer tuples when
            building requests via ``op()``, since ``OperationRequest`` kwargs
            must stay hashable.
        present (bool, optional): Whether the hold should be present
            (``True``, pin the package) or removed (``False``, release the
            pin). Defaults to True.
        version (str | None, optional): The optional version constraint to pin
            to -- a bare ``1.2.3-r0`` (normalized to ``=1.2.3-r0``) or an
            operator-led ``~1.2``/``<2.0``. When omitted with ``present=True``,
            each package is pinned to its currently installed version
            ([`ApkInstalledPackages`][reemote.modules.apk.apk.ApkInstalledPackages]' newest); ignored on the ``present=False``
            direction. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    apk add <package>=<version>
    apk add <package>
    ```

    ``present=True`` yields ``apk add <package><constraint>`` to pin each
    package (using the installed version when ``version`` is omitted);
    ``present=False`` yields ``apk add <package>`` with no version constraint,
    which rewrites the world entry to release the hold without removing the
    package. When ``version`` is omitted, requested names that are not
    currently installed cannot be pinned and are skipped (reported in
    ``ctx.reason``); pass ``version`` to pin an uninstalled package.
    Requires root on the target.

    Raises:
        CommandNotFoundError: When the ``apk`` binary is missing on the host.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apk

        # Hold a package at its installed version (no `version` -> pin to current)
        yield op(
            apk.hold,
            name="Hold curl at its current version",
            packages=("curl",),
            doas=True,
        )

        # Pin to an explicit constraint (apk add curl=8.14.0-r0)
        yield op(
            apk.hold,
            name="Pin curl to 8.14.0-r0",
            packages=("curl",),
            version="8.14.0-r0",
            doas=True,
        )

        # Release the hold (rewrites the world line with no bound)
        yield op(
            apk.hold,
            name="Release the curl hold",
            packages=("curl",),
            present=False,
            doas=True,
        )
        ```

    Note: Implementation details
        apk keeps packages out of upgrades via version constraints in
        ``/etc/apk/world``, so holding and unholding are both ``apk add``
        invocations handled by one ``ApkHoldCommand`` descriptor
        (``present`` is carried on the dataclass; ``shell()`` renders
        ``apk add <packages>`` from the ``packages`` field either way).

        [`ApkHeldPackages`][reemote.modules.apk.apk.ApkHeldPackages] entries are indexed into ``held_constraint`` by
        name (constraint verbatim, operator included). With an explicit
        ``version``, ``_normalize_constraint`` prepends ``=`` unless the
        string starts with ``<``, ``>``, ``=`` or ``~``, and no installed
        fact is read. With ``version`` omitted, [`ApkInstalledPackages`][reemote.modules.apk.apk.ApkInstalledPackages] is
        read only on that branch (a fixed kwarg, so both phases gather the
        same facts); its entries are sorted by name then version, and the
        code groups them and uses ``versions[-1]`` for the pin. Only names
        whose current pin differs from ``pin`` enter ``to_hold`` in
        requested order, joined into one command. ``present=False`` yields
        one command with the bare requested names currently in
        ``held_constraint``. ``**kwargs`` is unused.
    """

    # A bare string is one package name, not an iterable of characters.
    requested = (packages,) if isinstance(packages, str) else tuple(packages)

    if not requested:
        ctx.reason = "no packages requested"
        return

    current = await ctx.facts.get(ApkHeldPackages)
    # Index the world-order entries by name for O(1) lookups (a repeated
    # name's last entry wins). ``version`` is the constraint with operator.
    held_constraint = {entry["name"]: entry["version"] for entry in current}
    reasons: list[str] = []

    if present:
        to_hold: list[str] = []
        unpinnable: list[str] = []
        if version is not None:
            # An explicit constraint pins every requested name the same way;
            # no installed-version lookup is needed.
            pin = _normalize_constraint(version)
            for name in requested:
                if held_constraint.get(name) != pin:
                    to_hold.append(f"{name}{pin}")
        else:
            # Pin to each name's currently installed version -- read the fact
            # only on this branch (``version`` is a fixed kwarg, so the gather
            # set is identical in both phases).
            installed = await ctx.facts.get(ApkInstalledPackages)
            # One entry per installed name-and-version, sorted by name then
            # version, so grouping keeps each name's newest version last.
            versions_by_name: dict[str, list[str]] = {}
            for entry in installed:
                versions_by_name.setdefault(entry["name"], []).append(
                    entry["version"]
                )
            for name in requested:
                versions = versions_by_name.get(name)
                if not versions:
                    unpinnable.append(name)
                    continue
                pin = f"={versions[-1]}"
                if held_constraint.get(name) != pin:
                    to_hold.append(f"{name}{pin}")
        if to_hold:
            ctx.changed = True
            reasons.append(f"{len(to_hold)} package(s) to hold")
            yield ApkHoldCommand(packages=tuple(to_hold), present=True)
        elif not unpinnable:
            reasons.append("all packages held")
        if unpinnable:
            reasons.append(
                f"{len(unpinnable)} package(s) not installed and no version given"
            )
    else:
        to_unhold = tuple(name for name in requested if name in held_constraint)
        if to_unhold:
            ctx.changed = True
            reasons.append(f"{len(to_unhold)} package(s) to unhold")
            yield ApkHoldCommand(packages=to_unhold, present=False)
        else:
            reasons.append("no held packages to unhold")

    ctx.reason = "; ".join(reasons)


# --- apk.autoremove ----------------------------------------------------------


@dataclass(frozen=True)
class ApkPurgeCommand(Command):
    """``apk add --purge``: remove packages nothing in the world reaches.

    The mutation [`apk.autoremove`][reemote.modules.apk.apk.autoremove] yields when [`ApkAutoremovablePackages`][reemote.modules.apk.apk.ApkAutoremovablePackages] names
    purgable packages. apk has no ``autoremove`` subcommand: ``apk add
    --purge`` with no package arguments runs the solver and drops every
    installed package no world constraint (directly or transitively) needs
    any more, which is exactly the cleanup this operation performs. The
    shell is deliberately minimal -- no packages, no other flags -- so it
    never installs or upgrades anything on the way, matching the
    single-purpose ``apt-get autoremove`` shape ``AptAutoRemoveCommand``
    renders.
    """

    def shell(self) -> str:
        return "apk add --purge"


async def autoremove(ctx: OpContext, **kwargs: Any) -> AsyncGenerator[Command]:
    """Remove orphan packages nothing reaches any more.

    Args:
        ctx (OpContext): Execution context for the operation.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    apk add --purge
    ```

    Yields ``apk add --purge`` (no package names) only when the
    [`ApkAutoremovablePackages`][reemote.modules.apk.apk.ApkAutoremovablePackages] simulation finds orphaned packages; apk has no
    ``autoremove`` subcommand, so purge is a flag of ``apk add``. Requires root
    on the target (``doas=True`` is usually the escalator on Alpine).

    Raises:
        CommandNotFoundError: When the ``apk`` binary is missing on the host.
        HostConnectionError: When the SSH connection to the host fails.

    Examples:
        ```python
        from reemote import op, apk

        # Purge orphan packages (writes the root-owned apk DB, so elevate with doas)
        yield op(
            apk.autoremove,
            name="Purge orphan packages",
            doas=True,
            when=is_alpine,          # optional eligibility guard
        )
        ```

    Note: Implementation details
        Gates on ``ctx.facts.get(ApkAutoremovablePackages)`` (which runs
        ``apk add --purge --simulate``). A non-empty list sets
        ``ctx.changed = True``, formats ``ctx.reason`` from the already
        sorted entry names, and yields a single ``ApkPurgeCommand()``.
        ``ApkPurgeCommand.shell()`` is fixed to ``"apk add --purge"`` with
        no package arguments or extra flags, so apk's solver only removes
        unreferenced orphans rather than installing or upgrading packages
        on the way. An empty simulation list sets ``ctx.reason`` and
        yields nothing.

        There is no ``wait_for_lock`` parameter because apk takes no lock
        file: concurrent apk processes fail with a database-busy error
        rather than waiting, so callers must serialize apk operations
        themselves. ``**kwargs`` is unused.
    """

    removable = await ctx.facts.get(ApkAutoremovablePackages)
    if removable:
        ctx.changed = True
        names = ", ".join(entry["name"] for entry in removable)
        ctx.reason = f"purgable packages will be removed: {names}"
        yield ApkPurgeCommand()
    else:
        ctx.reason = "no purgable packages"


# --- apk.repository ------------------------------------------------------------


def _repo_line_pattern(line: str) -> str:
    """The anchored, escaped whole-line regex for an apk repository line.

    Every regex metacharacter in ``line`` is escaped with ``re.sub`` so the
    repository string matches literally, then the pattern is anchored with
    ``^.*`` / ``.*$`` so a file line containing the repository string anywhere
    in it still matches (a contains match, not a whole-token equality check).
    Shared by ``_add_repo_line`` and ``_remove_repo_line`` so both transforms
    agree on which lines count as a match.
    """
    escaped = re.sub(r"([\.\\\+\*\?\[\^\]\$\(\)\{\}\-])", r"\\\1", line)
    return f"^.*{escaped}.*$"


def _repo_spool_path(dest: str) -> str:
    """The deterministic ``/tmp`` spool *file* path [`apk.repository`][reemote.modules.apk.apk.repository] uploads to.

    Derived from the first 16 hex characters of the managed path's SHA-1, so
    the spool path is identical across deploy phases while two requests for
    different destination paths never collide. The content is uploaded to a
    fixed ``repositories`` file inside that directory, and the elevated
    install removes the whole directory with ``rm -rf`` afterwards so no
    leftover stays in ``/tmp``. The name avoids collisions, not a hostile
    local user: it is predictable, so on a multi-tenant host the ``/tmp``
    spool is still a symlink-race exposure.
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-apk-repo-{digest}/repositories"


def _add_repo_line(content: str | None, line: str) -> str:
    """The pure append transform: ``content`` carrying ``line`` exactly once.

    ``apk.repository(present=True)``'s edit of the managed file's current text:
    an absent file (``None``) becomes the single line, a file whose text already
    holds a line matching ``_repo_line_pattern`` is returned verbatim --
    contains-match, so even a line the [`ApkRepositories`][reemote.modules.apk.apk.ApkRepositories] parser cannot read
    is never duplicated -- and otherwise
    the line is appended, keeping the file's own newline endings. Idempotent
    (``f(f(x)) == f(x)``) and side-effect free, so both deploy phases compute
    the same content from the same fact value.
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

    ``apk.repository(present=False)``'s edit: every line matching
    ``_repo_line_pattern(line)`` is dropped -- contains-match, so removing a
    bare URL also drops a tagged line carrying it -- while the remaining
    lines keep their order and the file's
    trailing newline. An absent file and a file with no match come back
    unchanged (empty), which is what makes the transform a fixpoint.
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


@dataclass(frozen=True)
class ApkRepoUploadCommand(TransferCommand):
    """Spool the transformed repositories content to a ``/tmp`` path on the target.

    The first half of [`apk.repository`][reemote.modules.apk.apk.repository]'s write and a *non-shell* descriptor:
    it copies the content over the connection's scp channel via
    ``Host.upload_file`` rather than running shell text, so it has no
    ``shell()`` and its loggable form is the ``__str__`` rendering
    ``command_shell`` falls back to. Like ``AptRepoUploadCommand`` the content is
    not a caller-supplied stream but the whole repositories text the operation
    just derived from the file's current content, so the field is a plain
    ``str`` -- hashable and identical across phases -- wrapped in a fresh
    ``io.BytesIO`` only at transfer time. The copy rides as the login user
    (transfers are unprivileged, so the request's ``sudo``/``doas`` does not
    apply to it), which is why the spool path is world-writable ``/tmp`` rather
    than the root-owned ``/etc/apk`` directory.
    """

    content: str  # the whole transformed /etc/apk/repositories text
    dest: str  # spool path on the target host

    def __str__(self) -> str:
        return f"scp <apk repositories> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        # scp does not create parent directories, and the spool now lives
        # inside a sha1-derived /tmp directory rather than at the top level,
        # so mkdir -p it first. Unprivileged: /tmp is world-writable, so the
        # login user can create the directory, and a transfer never elevates.
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class ApkRepoInstallCommand(Command):
    """Install the spooled repositories file ``0644``, then remove the spool file.

    The second half of [`apk.repository`][reemote.modules.apk.apk.repository]'s write and the elevated one: writing
    ``/etc/apk/repositories`` needs root, so the request is flagged
    ``sudo=True``/``doas=True`` and the whole sequence is wrapped in ``sh -c``
    -- a bare escalator prefix would elevate only the first command of the
    ``&&`` chain and leave the cleanup running as the login user, whereas
    ``sudo sh -c '...'`` runs every step as root, which can always remove the
    login-user spool file. The sequence creates the destination directory (a
    container may not have ``/etc/apk`` yet), copies the spooled content over
    the target file, chmods it ``0644`` (normalizing permissions whether
    the destination was just created from the login-user spool's mode or
    already existed with other modes) and removes the spool directory.
    Using ``cp`` rather than an in-place text edit creates no timestamped
    backup files, so the command text is identical across phases. All
    paths are shell-quoted.
    """

    spool: str  # where ApkRepoUploadCommand wrote the content
    dest: str  # the /etc/apk/repositories path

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


async def repository(
    ctx: OpContext,
    src: str,
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Add/remove an apk repository line in /etc/apk/repositories.

    Args:
        ctx (OpContext): Execution context for the operation.
        src (str): Repository line -- a bare URL
            (``https://dl-cdn.alpinelinux.org/alpine/v3.19/community``) or
            an ``@tag URL`` line (``@testing https://.../edge/testing``).
        present (bool, optional): Whether the repository should exist in
            the file. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    # 1. mkdir -p <spool_dir> and scp upload of the new repositories text (unprivileged)
    # 2. Elevated install (wrapped in sh -c so every step runs as root):
    sh -c 'mkdir -p /etc/apk && cp <spool> /etc/apk/repositories && chmod 0644 /etc/apk/repositories && rm -rf <spool_dir>'
    ```

    Rewrites ``/etc/apk/repositories`` through a spool-and-install pair only
    when the desired content differs from the current file: first a transfer
    uploading the new text to ``/tmp/reemote-apk-repo-<digest>/repositories``
    over scp, then the elevated install command that overlays it, sets mode
    ``0644`` and removes the spool directory.

    The managed path is fixed to ``/etc/apk/repositories`` (``ApkRepositories.PATH``).
    Comments, blank lines and non-matching lines in the file are preserved.
    Line matching is a contains match: removing a bare URL also removes
    tagged lines containing that URL, so remove an exact ``@tag URL`` line
    when you only want that tagged entry gone. ``src`` must parse as one
    repository line (``url`` or ``@tag url``) or ``ValueError`` is raised.
    Package indexes are not refreshed; sequence [`apk.update`][reemote.modules.apk.apk.update] after this
    operation when the new repository needs to be used immediately.

    Raises:
        CommandNotFoundError: When a command run on the host is not found (exit status 127).
        HostConnectionError: When the SSH connection to the host fails.
        ValueError: When ``src`` is not a valid apk repository line.

    Examples:
        ```python
        from reemote import op, apk

        # Add a repository line (a bare URL, or a tagged "@testing <URL>" line)
        yield op(
            apk.repository,
            name="Enable edge/testing",
            src="@testing https://dl-cdn.alpinelinux.org/alpine/edge/testing",
            doas=True,
        )

        # Remove a repository line (present=False)
        yield op(
            apk.repository,
            name="Drop the community repository",
            src="https://dl-cdn.alpinelinux.org/alpine/v3.19/community",
            present=False,
            doas=True,
        )
        ```

    Note: Implementation details
        ``src`` is validated first with ``ApkRepositories.parse([src])``: an
        empty result raises ``ValueError``, otherwise ``entry = parsed[0]``.
        ``is_present`` checks ``entry in await ctx.facts.get(ApkRepositories)``,
        comparing ``(url, tag)`` dicts so a tagged ``@testing URL`` entry and
        the same bare URL are distinct. ``present=True`` returns early when
        ``is_present`` and ``present=False`` returns early when not
        ``is_present``, leaving ``ctx.changed`` untouched in both no-op
        cases.

        Otherwise ``current = await ctx.facts.get(ApkRepositoriesFile, path)``
        fetches the raw text of ``path = ApkRepositories.PATH`` and a pure
        transform computes ``new``: ``_add_repo_line`` appends ``src`` once
        (respecting existing newline endings and adding a trailing newline)
        unless a line already matches ``_repo_line_pattern(src)``;
        ``_remove_repo_line`` filters out all matching lines while keeping
        line order and the trailing-newline convention. If
        ``new == (current or "")`` -- for example, on add the file already
        carries the URL inside a ``#`` comment or longer URL line that
        ``_repo_line_pattern(src)`` matches but ``parse`` ignored, or on
        remove a tagged line separates ``@tag`` and URL with extra spaces
        so ``parse`` matched ``entry`` while the literal-space pattern did
        not -- the operation returns as a no-op with a specific
        ``ctx.reason``. That is a second idempotence gate on top of the
        fact-membership check.

        On change, two descriptors are yielded. First
        ``ApkRepoUploadCommand(content=new, dest=spool)`` runs unprivileged
        as the login user (``TransferCommand`` overrides elevation):
        ``transfer`` does ``mkdir -p`` of the spool parent and uploads
        ``io.BytesIO(self.content.encode())`` via ``host.upload_file`` over
        scp to ``spool = _repo_spool_path(path)``. Second
        ``ApkRepoInstallCommand(spool=spool, dest=path)`` yields one
        ``sh -c '<mkdir && cp && chmod && rm>'`` command which runs with the
        request's privilege escalation so *every* step (including cleanup
        of the login user's spool directory) executes as root. The ``/tmp``
        detour exists because scp as the login user cannot write directly
        into root-owned ``/etc/apk``. ``**kwargs`` is unused.
    """
    parsed = ApkRepositories.parse([src])
    if not parsed:
        raise ValueError(f"not an apk repository line: {src!r}")
    entry = parsed[0]
    path = ApkRepositories.PATH
    repositories = await ctx.facts.get(ApkRepositories)
    is_present = entry in repositories

    if present:
        if is_present:
            ctx.reason = f'apk repo "{src}" exists'
            return
    elif not is_present:
        ctx.reason = f'apk repo "{src}" does not exist'
        return

    current = await ctx.facts.get(ApkRepositoriesFile, path)
    new = _add_repo_line(current, src) if present else _remove_repo_line(current, src)
    if new == (current or ""):
        # The fact wanted an edit the file's own text says is unnecessary.
        ctx.reason = (
            f'apk repo "{src}" is already listed in {path}'
            if present
            else f'apk repo "{src}" is not configured in {path}'
        )
        return

    ctx.changed = True
    spool = _repo_spool_path(path)
    ctx.reason = (
        f'apk repo "{src}" missing, will be added to {path}'
        if present
        else f'apk repo "{src}" present, will be removed from {path}'
    )
    yield ApkRepoUploadCommand(content=new, dest=spool)
    yield ApkRepoInstallCommand(spool=spool, dest=path)


__all__ = [
    "ApkAutoremovablePackages",
    "ApkExplicitPackages",
    "ApkHeldPackages",
    "ApkHoldCommand",
    "ApkInstallCommand",
    "ApkInstalledPackages",
    "ApkPackage",
    "ApkPackageInfo",
    "ApkPackageUpgrade",
    "ApkPackageVersion",
    "ApkPurgeCommand",
    "ApkRemoveCommand",
    "ApkRepoInstallCommand",
    "ApkRepoUploadCommand",
    "ApkRepositories",
    "ApkRepositoriesFile",
    "ApkRepository",
    "ApkSystemUpgradeCommand",
    "ApkUpdateCommand",
    "ApkUpgradable",
    "ApkUpgradeCommand",
    "ApkVirtualCommand",
    "autoremove",
    "hold",
    "packages",
    "repository",
    "update",
    "upgrade",
    "virtual",
]
