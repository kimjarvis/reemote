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
# pattern, and is emitted in apk's own prefix grammar (``apk add 'curl~8'``,
# issue #81) -- and ``latest`` upgrades, reading ``ApkInstalledPackages``, and
# exposes two apk-native install modifiers -- ``no_cache``
# (``apk add --no-cache``, bypass the package cache) and ``no_scripts``
# (``apk add --no-scripts``, skip post-install triggers) -- which apt and
# dnf have no equivalent for, so they are a deliberate apk-only asymmetry
# on the shared package-manager surface;
# The ``update`` and ``upgrade`` prefix options are deliberately
# dropped from ``apk.packages`` -- whole-system work belongs to the standalone
# ``apk.update`` and ``apk.upgrade`` operations, and both keywords are absorbed
# by ``**kwargs`` with no effect inside ``packages``. There is no
# ``apk.key`` or ``apk.repo`` at all, so ``apk.repository`` -- the
# ``apt.repo`` counterpart managing ``/etc/apk/repositories`` lines, reading
# ``ApkRepositories`` for idempotence and ``ApkRepositoriesFile`` for the
# file's text and rewriting it through its ``ApkRepoUploadCommand``/
# ``ApkRepoInstallCommand`` spool-and-install pair -- is a reemote original.
# ``apk.virtual`` -- a reemote original --
# manages a *virtual package* group (``apk add -t <tag>`` to create it,
# ``apk del <tag>`` to remove it) through its present-flagged
# ``ApkVirtualCommand``, reading ``ApkExplicitPackages``' entry names for
# world idempotence. ``apk.hold`` -- the apk counterpart of ``apt.mark`` -- pins
# packages back from upgrades by writing a version constraint into
# ``/etc/apk/world`` (``apk add <pkg>=<version>`` to hold, ``apk add <pkg>``
# to release the pin) through its present-flagged ``ApkHoldCommand``, reading
# ``ApkHeldPackages`` for version-aware idempotence. ``apk.autoremove`` -- the
# apk counterpart of ``apt.auto_remove``, and a reemote original: there
# is no cleanup verb elsewhere, and apk itself ships no
# ``autoremove`` subcommand -- purges the orphan packages nothing in
# ``/etc/apk/world`` reaches any more through its ``ApkPurgeCommand``
# (``apk add --purge``), reading ``ApkAutoremovablePackages`` for idempotence.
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
    """
    Attributes:
        name: The bare package name, e.g. ``"curl"`` -- the ``@tag`` a world
            line may carry is not part of it.
        version: The version-and-release (``"8.14.0-r0"``) for
            ``ApkInstalledPackages`` and ``ApkAutoremovablePackages``; the
            world constraint verbatim, operator included (``"=8.14.0-r0"``,
            ``">~9.7_p1-r4"``), for the world-derived ``ApkExplicitPackages``
            and ``ApkHeldPackages``, ``""`` when a world line carries no
            version bound.
    """

    # One apk package at one version -- the shared entry of every apk
    # package-list fact: ``ApkInstalledPackages``, ``ApkAutoremovablePackages``,
    # ``ApkExplicitPackages`` and ``ApkHeldPackages`` all return
    # ``list[ApkPackageVersion]``, so one typed shape answers every
    # package-and-version question the namespace asks.
    #
    # A TypedDict rather than a class instance: entries are ordinary dicts, so
    # equality against a literal dict works and ``json.dumps`` serializes them
    # directly. The world-derived facts keep the constraint's operator inside
    # ``version`` so a re-pin to a different bound stays detectable; the
    # ``@tag`` repository selector a world line may carry is deliberately
    # dropped everywhere.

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

    Attributes:
        name: The package name exactly as apk prints it.
        action: The planned operation: ``upgrade``, ``downgrade``, ``install``,
            ``remove``, ``purge``, ``replace``, ``reinstall`` or ``update_pinning``.
        installed: The currently installed version, or ``None`` for a new install.
        candidate: The version apk would install, or ``None`` for a removal.
    """

    # A TypedDict, like ``ApkPackageVersion`` and ``AptPackageUpgrade``: entries
    # are ordinary JSON-printable dicts. ``installed``/``candidate`` match the
    # apt sibling's version fields; ``action`` preserves apk's richer plan,
    # including removals and same-version replacements.

    name: str
    action: ApkUpgradeAction
    installed: str | None
    candidate: str | None


class ApkAutoremovablePackages:
    """Orphaned packages that purge would remove.

    **Commands:**

    ```bash
    apk add --purge --simulate 2>/dev/null
    ```

    **Returns:**

    ```python
    list[ApkPackageVersion]
    ```

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError
    ```
    """

    # The apk counterpart of ``apt.AptAutoremovable`` and a reemote original:
    # there is no cleanup verb elsewhere, and apk itself has no
    # ``autoremove`` subcommand -- but it does have a first-class orphan-purge
    # mechanism, the ``--purge`` flag of ``apk add``/``apk fix``. Running
    # ``apk add --purge`` with no packages asks apk's solver to remove every
    # installed package nothing in ``/etc/apk/world`` reaches any more, and
    # adding ``--simulate`` prints the same plan without touching the system,
    # one ``(N/M) Purging <name>-<version>`` row per orphan, collected into
    # one ``ApkPackageVersion`` dict per row, for example::
    #
    #     [
    #         {"name": "libllvm17", "version": "17.0.6-r0"},
    #         {"name": "py3-pycparser", "version": "2.22-r0"},
    #         {"name": "py3-pycparser-pyc", "version": "2.22-r0"},
    #     ]
    #
    # Only the ``Purging`` rows are read: the leading ``N packages to purge``
    # summary, the trailing ``OK: <size> in <count> packages`` footer, the
    # progress lines and blank lines are never mistaken for package rows, and
    # each row's ``name-version-release`` token splits at the same last
    # ``-<version>-r<release>`` boundary ``ApkInstalledPackages`` splits its
    # listing
    # rows at -- so multi-dash names (``alpine-baselayout-data``) and names
    # carrying punctuation (``libstdc++``) stay intact -- but keeps the
    # version-and-release this time rather than dropping it, since a TypedDict
    # entry has a field to carry it in. Nothing purgable (or no output at all)
    # reads as ``[]``, exactly as ``AptAutoremovable``' empty simulation does.
    # This fact fills a coverage gap of ``ApkInstalledPackages``: the ``apk list
    # --installed`` rows that fact parses cannot tell an orphaned dependency
    # from one still reachable from the world, so a deploy cleaning up after
    # itself reads the purgable packages here -- and only collects the list;
    # removal stays an explicit operator decision, never a fact side effect --
    # the ``apk.autoremove`` operation performs that cleanup. The simulation
    # needs no root, and a missing ``apk`` exits 127, which ``run_shell``
    # reports as ``CommandNotFoundError``.
    #
    # Two deliberate deviations from ``AptAutoremovable``: apk's ``--simulate``
    # output is human-readable rather than machine-readable, so the row format
    # is less stable than ``apt-get --just-print autoremove``'s -- the same
    # pragmatic trade-off reemote already accepts for apt's ``Remv`` rows,
    # the parser is strict about the shape it recognises and simply skips a row
    # whose format changed, so a future apk release reads as ``[]`` rather
    # than reporting garbage -- and, unlike the apt sibling (which drops the
    # version its rows carry and returns a bare name list), this fact keeps
    # the version alongside the name in an ``ApkPackageVersion`` entry,
    # the same ``name``/``version`` pair opening ``ApkPackageInfo``'s detail,
    # since apk's purge row always prints one.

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

    ```python
    list[ApkPackageVersion]
    ```

    **Raises:**

    ```python
    HostConnectionError
    ```
    """

    # A reemote original: nothing else separates the packages an
    # operator asked for from the ones apk pulled in as dependencies. apk
    # records the former -- its *world* -- in ``/etc/apk/world``, one
    # dependency constraint per line in ``[!]name{@tag}{[<>~=]version}``
    # notation, and each line becomes one ``ApkPackageVersion`` entry: the
    # bare package name plus the line's version constraint verbatim as the
    # ``version`` (``""`` for a bare name), for example::
    #
    #     [
    #         {"name": "busybox", "version": ""},
    #         {"name": "curl", "version": "=8.14.0-r0"},
    #         {"name": "openssh", "version": ""},
    #     ]
    #
    # Entries are de-duplicated and sorted by name, then version, each a
    # TypedDict-shaped dict like every sibling package-list fact reports --
    # the same ``ApkPackageVersion`` shape ``apk.ApkAutoremovablePackages``
    # and ``apk.ApkInstalledPackages`` return --
    # so the entries' names compare directly against ``ApkInstalledPackages``'
    # entry names: the
    # installed names missing from this list are the dependency-only ones an
    # audit is after. Which of those apk's solver would actually drop -- the
    # ones nothing in the world reaches any more -- is what the sibling
    # ``ApkAutoremovablePackages`` reports, and cleaning them up is what the
    # ``apk.autoremove`` operation does; this fact only lists the world, so
    # cleanup stays an explicit operator decision, never a side effect of
    # reading the world. The ``@tag`` a package may be selected from is
    # deliberately dropped -- a tagged repository says nothing about *which*
    # packages were asked for -- while the ``=``, ``<``, ``>``, ``>=``, ``~``
    # or ``><`` version bound a line pins to is kept verbatim in ``version``,
    # operator included, so a changed constraint stays visible; the sibling
    # ``ApkHeldPackages`` reports exactly the constrained subset of these
    # lines. A leading
    # ``!`` marks a conflict constraint -- a package that must NOT be
    # installed -- so it never contributes an entry. Blank lines and ``#``
    # comments are skipped and a line carrying no name (a lone operator or
    # tag) is ignored, the way the siblings skip unparseable rows. A missing
    # or unreadable file -- any host without apk -- reads as ``[]`` through
    # the command's ``|| true``, like ``ApkRepositories`` and
    # ``DnfRepositories`` tolerate their missing files. The name follows the
    # sibling facts of the package-list family rather than the file it reads
    # (``ApkWorld`` would name a file, not answer a question) and keeps
    # apk's own vocabulary -- apk documents these as the *explicitly*
    # installed packages, where apt calls them ``manual`` and dnf
    # ``userinstalled``.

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

    ```python
    list[ApkPackageVersion]
    ```

    **Raises:**

    ```python
    HostConnectionError
    ```
    """

    # The apk counterpart of ``apt.AptHeldPackages``: a list of
    # ``ApkPackageVersion`` entries in world-file order.
    #
    # apk has no ``apt-mark hold`` -- it keeps a package out of upgrades by
    # pinning a *version constraint* into its world, ``/etc/apk/world``, so a
    # held package is exactly a world line carrying a version bound. Each such
    # line becomes one ``ApkPackageVersion`` entry: the bare name plus the
    # constraint (the operator and version kept together) as the ``version``,
    # collected into a list that keeps file order, for example::
    #
    #     [
    #         {"name": "curl", "version": "=8.14.0-r0"},
    #         {"name": "openssh", "version": ">~9.7_p1-r4"},
    #     ]
    #
    # The shape deliberately differs from the sibling ``AptHeldPackages``'
    # sorted name list: ``apt-mark hold`` records a bare name with no version,
    # where an apk pin's whole purpose is the constraint, so dropping it would
    # make a re-pin to a different version undetectable -- the operator stays
    # inside ``version`` for exactly that reason. It reads the same
    # ``/etc/apk/world`` file as ``ApkExplicitPackages`` -- which reports
    # every world line, unconstrained ones with an empty ``version`` -- and
    # keeps only the
    # lines ``_VERSION_OP_REGEX`` finds a version operator in, so a bare name
    # (``busybox``) and a repository-tag-only line (``nginx@edge``, a selection
    # not a hold) never contribute. Comments (``#``), blank lines and a leading
    # ``!`` conflict constraint are skipped, and a line whose name is empty is
    # ignored, exactly as ``ApkExplicitPackages`` skips them; entries keep file
    # order (a repeated name's last line wins) in one entry per name. A
    # missing or unreadable file -- any host without apk -- reads as ``[]``
    # through the command's ``|| true``.
    # Like every package-list sibling in this namespace the entries are
    # ``ApkPackageVersion`` TypedDict-shaped dicts rather than bare
    # strings -- the same usability choice ``apt.AptSources`` made over
    # a collapse convention. The ``@tag`` repository selector a line
    # may carry is deliberately dropped: a tagged repository is a selection,
    # not part of the version bound. The ``apk.hold``
    # operation reads this fact for version-aware idempotence and writes it
    # back through ``apk add <pkg><constraint>``.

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
    capability: str
    name: str
    version: str


class _ApkProvides:
    """Virtual capabilities provided by installed Alpine packages.

    **Commands:**

    ```bash
    printf '#reemote-apk-provides\n'; awk -v RS='' -v FS='\n' ... /lib/apk/db/installed
    ```

    Returns ``_ApkProvide`` rows (``capability``, provider ``name`` and the
    ``=``-pinned provide ``version`` or ``""`` for unversioned provides).
    Internal companion to ``ApkInstalledPackages`` for ``apk.packages``:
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

    ```python
    list[ApkPackageVersion]
    ```

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError
    ```
    """

    # The same
    # ``apk list --installed`` command and the same row regex, but reported in
    # reemote's own shape: a list of ``ApkPackageVersion`` entries rather
    # than a name-keyed dict of version lists. The
    # ``name-version arch {origin} (license) [installed]`` rows are matched
    # with a Superuser-derived pattern, which keeps version and release
    # inside one group, so multi-dash names (``alpine-baselayout-data``) split
    # from their ``3.6.5-r0``-style versions at the last ``-r<release>``
    # boundary, names carrying punctuation (``libstdc++``, ``p11-kit``,
    # ``json-c``) stay intact, and the ``WARNING: Ignoring APKINDEX...: No such
    # file or directory`` index-noise lines never match. Each installed
    # name-and-version pair becomes one entry -- apk lists a name once per
    # installed version, so a name installed at two versions contributes two
    # entries -- de-duplicated and sorted by name, then version (de-duped
    # into a set per name), so the read is
    # deterministic and ``json.dumps``-printable, for example::
    #
    #     [
    #         {"name": "apk-tools", "version": "2.10.4-r2"},
    #         {"name": "musl", "version": "1.1.22-r3"},
    #         {"name": "zlib", "version": "1.2.11-r1"},
    #     ]
    #
    # Entry-list ordering follows the rest of this namespace
    # (``ApkAutoremovablePackages``, ``ApkExplicitPackages``,
    # ``ApkHeldPackages``); ``apt.AptPackages`` reports sorted typed entries
    # too, though it groups every version under one name where apk's entries
    # carry one pair each, while ``dnf.DnfPackages`` still reports the
    # name-keyed mapping dnf documents, so apk is deliberately no longer
    # shape-symmetric with dnf. Nothing installed reads as ``[]`` --
    # the empty answer every sibling typed-list fact gives -- in place of
    # an empty-dict default. There is no command-existence gate on
    # ``apk``: a missing ``apk`` exits 127, which
    # ``run_shell`` reports as ``CommandNotFoundError``. Which of these
    # packages the operator asked for, rather than one apk pulled in as a
    # dependency, is not visible in the rows either: ``ApkExplicitPackages``
    # reports the world names, and the orphans apk's solver would drop -- the
    # installed names nothing in the world reaches any more -- are what
    # ``ApkAutoremovablePackages`` reports. The rows give no single package's
    # dependencies, size or description either: ``ApkPackage`` queries one
    # package's detail directly.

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
        per name); non-matching
        lines -- the ``WARNING:`` index noise, blank lines, rows without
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
    """
    Attributes:
        name: The package name, e.g. ``"curl"``.
        version: The version-and-release apk reports, e.g. ``"8.14.0-r0"``
            -- the same shape ``ApkInstalledPackages`` reports in its
            entries' ``version`` field.
        description: The one-line package description (apk's ``description``).
        url: The upstream homepage (apk's ``webpage`` field), ``""`` when the
            package prints none.
        license: The SPDX license identifier (apk's ``license``), ``""`` when
            apk prints none.
        size: The installed size in bytes (apk's ``installed size``), ``0``
            when apk prints none.
        depends: The package's dependency strings (apk's ``depends on`` rows),
            in apk's printed order.
        provides: The virtual names the package provides (apk's ``provides``
            rows), in apk's printed order.
    """

    # One apk package's detailed metadata (``ApkPackage``'s entry).
    #
    # A TypedDict rather than a class instance, like ``AptPackagePolicy``:
    # entries are ordinary dicts, so equality against a literal dict works and
    # ``json.dumps`` serializes them directly.

    name: str
    version: str
    description: str
    url: str
    license: str
    size: int
    depends: list[str]
    provides: list[str]


class ApkPackage:
    """Detailed information about a specific apk package, as an ``ApkPackageInfo``.

    **Commands:**

    ```bash
    apk info -a <package> 2>/dev/null || true
    ```

    **Returns:**

    ```python
    ApkPackageInfo | None
    ```

    **Raises:**

    ```python
    HostConnectionError
    ```
    """

    # A reemote original: nothing else reports a single package's
    # dependencies, size or description -- the detail a version comparison or a
    # dependency check needs. ``apk info -a <package>`` prints every field apk
    # knows about the package, each as a ``<name>-<version> <field>:`` header
    # followed by its value lines and a blank line; the tracked fields become
    # one ``ApkPackageInfo`` dict, for example::
    #
    #     {
    #         "name": "curl",
    #         "version": "8.14.0-r0",
    #         "description": "URL retrieval utility and library",
    #         "url": "https://curl.se/",
    #         "license": "curl",
    #         "size": 1085898,
    #         "depends": ["so:libc.musl-x86_64.so.1", "so:libz.so.1"],
    #         "provides": ["curl-doc"],
    #     }
    #
    # The ``name`` and ``version`` come from the header token, split at the last
    # ``-r<release>`` boundary exactly as ``ApkInstalledPackages`` splits its
    # listing
    # rows, so multi-dash names (``alpine-baselayout-data``) and punctuation
    # (``libstdc++``) stay intact. apk spells two labels differently from the
    # result keys (``webpage`` -> ``url``, ``installed size`` -> ``size``,
    # ``depends on`` -> ``depends``); the remaining ``-a`` fields apk prints
    # (``contains``, ``is required by``, ``triggers``, ``install if``,
    # ``replaces``) are deliberately not tracked -- the file listing and reverse
    # dependencies belong to other questions, not to this package's own
    # metadata. A scalar field whose section is absent reads as its empty
    # default (``""`` or ``0``); ``depends`` and ``provides`` default to ``[]``.
    # An absent package -- or a host without apk -- prints no field header (the
    # command's ``2>/dev/null || true`` swallows the non-zero exit), so
    # ``process`` reports ``None``, mirroring ``apt.DebPackage`` and
    # ``dnf.RpmPackage``'s None-on-absent convention rather than an
    # empty-dict answer. This fact fills a coverage gap of
    # ``ApkInstalledPackages``:
    # the ``apk list --installed`` rows that fact parses report only whether a
    # name is installed and at which version, never its dependencies, size or
    # description, so a deploy verifying a specific package's detail reads it
    # here. Note one deliberate gap against the sibling ``apt.AptPolicy`` (which
    # surfaces each version's repository origins): apk's ``apk info`` prints no
    # repository field at all, so this fact reports the package's own metadata
    # only -- the ``{origin}`` source package of every installed name is what
    # ``ApkInstalledPackages`` parses, and the configured repositories are what
    # ``ApkRepositories`` reports.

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
        """
        # ``apk info -a`` prints every field apk knows about the package. The
        # ``package`` argument is ``shlex``-quoted, and the ``2>/dev/null ||
        # true`` tail swallows the non-zero exit an absent package (or a host
        # without apk) produces, so nothing reaches stdout and ``process``
        # reports ``None`` -- the ``apt.DebPackage`` tolerance rather than
        # a command-existence gate.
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
    """
    Attributes:
        url: The repository URL, e.g.
            ``"https://dl-cdn.alpinelinux.org/alpine/v3.19/main"``.
        tag: The repository tag selecting the repository -- the ``@``-prefixed
            word apk reads before the URL (``"testing"`` for a
            ``@testing <url>`` line, kept without the leading ``@``), used by
            ``apk add --repository`` and ``/etc/apk/world`` tags -- or the empty
            string when the line carries none.
    """

    # One configured apk repository (``ApkRepositories``'s entry).
    #
    # A TypedDict rather than a class instance, like ``ApkPackageVersion``:
    # entries are ordinary dicts, so equality against a
    # literal dict works and ``json.dumps`` serializes them directly -- the same
    # choice ``apt.AptSources`` made with its ``AptSource`` entries over a
    # dataclass/dict hybrid.

    url: str
    tag: str


class ApkRepositories:
    """The configured apk repositories, as a list of ``ApkRepository`` dicts.

    **Commands:**

    ```bash
    cat -- /etc/apk/repositories 2>/dev/null || true
    ```

    **Returns:**

    ```python
    list[ApkRepository]
    ```

    **Raises:**

    ```python
    HostConnectionError
    ```
    """

    #
    # A reemote original: there is no repositories fact elsewhere, so
    # ``/etc/apk/repositories`` cannot otherwise be
    # audited or conditionally modified. Each
    # non-comment line names one repository -- an optional ``@tag``
    # (``@testing``-style, for a repository referenced by ``apk add --repository``
    # or ``/etc/apk/world`` tags) followed by the URL -- and becomes one
    # ``ApkRepository`` entry with the ``url`` and its ``tag`` (``""`` when
    # untagged), for example::
    #
    #     [
    #         {"url": "https://dl-cdn.alpinelinux.org/alpine/v3.19/main", "tag": ""},
    #         {"url": "https://dl-cdn.alpinelinux.org/alpine/edge/testing", "tag": "testing"},
    #     ]
    #
    # Comments (``#``) and blank lines are ignored and entries keep file
    # order -- no dedup, no sorting -- like ``apt.AptSources`` and
    # ``dnf.DnfRepositories``, the two sibling facts this one mirrors in shape
    # and command style. A line that does not carry exactly an optional tag
    # and a URL is skipped, the way the siblings ignore unparseable rows.
    # A missing or unreadable file -- any host without apk -- reads as ``[]``
    # through the command's ``|| true``, like ``DnfRepositories`` tolerates
    # missing repo files (an empty-list default). The return shape
    # deliberately differs in size, not kind,
    # from the siblings: apk's one-line format carries only a URL and an
    # optional tag, where apt entries hold distribution/components/options
    # and dnf entries hold every INI option. Like the shared
    # ``ApkPackageVersion`` entry of this namespace's package-list facts,
    # the entry is an
    # ``ApkRepository`` TypedDict rather than an anonymous dict, so the shape
    # is named and importable.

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

    **Commands:**

    ```bash
    test -e <path> && { printf '#reemote-apkrepositories\\n'; cat -- <path>; }
    ```

    **Returns:**

    ```python
    str | None
    ```

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError
    ```
    """

    # The raw-content fact of this namespace (the ``AptSourcesFile``/
    # ``DnfRepoFile`` pattern): ``apk.repository`` reads the managed file's
    # *text* through it to compute the content it spools back, and the fact
    # never interprets that text. Where ``ApkRepositories`` parses every
    # configured repository into ``ApkRepository`` dicts -- losing the
    # comments, blank lines, file order of the unparseable lines and anything
    # its parser skips -- this reports the file verbatim, so the operation can
    # rewrite it without dropping what it does not manage. Absence is reported
    # as ``None`` -- never the empty string -- so a file that exists but is
    # empty stays distinguishable from one that is missing, which is what lets
    # the removal delete an empty leftover.
    #
    # The path is an argument, not a constant, like ``AptSourcesFile``: the
    # operation passes ``ApkRepositories.PATH``. ``ApkRepositories``' own
    # command tolerates a missing file with ``|| true`` because it reports the
    # parsed list; this one needs no such fallback, because the ``test -e``
    # guard already prints nothing at all for an absent file (and an empty
    # stdout reads as ``None``, not an error -- ``run_shell`` only raises on
    # exit 127).

    #: Marker printed before the ``cat``'d content, only when ``test -e``
    #: passes, so ``process`` can tell an existing (possibly empty) file from
    #: a missing one (no marker on stdout).
    MARKER = "#reemote-apkrepositories"

    @classmethod
    def command(cls, path: str) -> str:
        """Shell printing ``MARKER`` then the file's content, only if it exists.

        The ``test -e`` guard means a missing file produces no output at all
        (not even the marker), while an existing one -- empty or not -- always
        leads with the marker line (``AptSourcesFile.command``'s form).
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

    The read-only ``apk upgrade [flags] --simulate`` plan is parsed into a list
    of ``ApkPackageUpgrade`` entries. An empty list means the system is
    converged; ``None`` means the simulation output had no ``OK:`` footer or
    contained an unrecognized counter-prefixed action and could not be trusted
    as a complete plan. The fact never mutates the host and needs no root. The
    optional ``available``, ``no_cache`` and ``no_scripts`` flags mirror
    ``apk.upgrade``: they permit replacements, downgrades and removals, bypass
    the local package cache, and skip post-install triggers respectively.

    **Commands:**

    ```bash
    apk upgrade --simulate
    ```

    **Returns:**

    ```python
    list[ApkPackageUpgrade] | None
    ```

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError
    ```
    """

    # A reemote original. ``ApkInstalledPackages`` reports what is installed but
    # cannot say what the repositories would change; this fact exposes the
    # solver's complete proposed plan for auditing and for ``apk.upgrade``'s
    # idempotence gate. ``available`` mirrors the operation and permits apk to
    # select replacements, downgrades and removals. ``no_cache`` and
    # ``no_scripts`` are accepted so callers can inspect the exact same plan the
    # operation will execute. Entries are sorted by name and action; a repeated
    # name/action keeps its last row. ``Updating pinning`` means apk changed only
    # the package's repository tag, so its one printed version is both the
    # installed and candidate version. Any unrecognized counter-prefixed action
    # makes the plan untrustworthy (``None``) rather than a false no-op.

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

    The version pair splits on the *last* ``=``
    (``rsplit``), so a version string carrying ``=`` stays intact -- the
    same split ``apt.packages`` and ``dnf.packages`` use.
    """
    name, sep, version = package.rpartition("=")
    return (name, version) if sep else (package, None)


# The glob metacharacters a pinned version may carry (``nodejs=16.*``, the
# wildcard spelling Ansible's ``apt``/``dnf`` modules document and an Alpine
# role inherits). None of them can appear in an apk version-and-release --
# the format allows alphanumerics plus ``.+_~`` and the ``-r<release>`` tail
# (``1.6.20-r0``, ``9.7_p1-r4``) -- so a pin containing one is a pattern,
# never a literal version to compare (the ``apt.packages`` helpers for issue
# #41 and ``dnf.packages``' for #80, mirrored here for issue #81).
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

    A literal pin must appear verbatim (apk's original exact-match rule, the
    ``apt.packages`` one before issue #41); a glob pin is matched with
    :func:`fnmatch.fnmatchcase`, so ``16.*`` is satisfied by ``16.20.2-r0``.
    Case-sensitive on purpose, so the comparison never inherits the
    controller's path-case conventions.
    """
    if _is_version_glob(pin):
        return fnmatchcase(version, pin)
    return version == pin


def _pin_satisfied_by_any(pin: str, versions: Iterable[str]) -> bool:
    """Whether any of a package's installed ``versions`` satisfies a ``pin``.

    The presence test ``apk.packages`` runs against the versions
    ``ApkInstalledPackages`` reports for a name: an installed version
    satisfying a wildcard pin makes the request present, which is what lets
    ``nodejs=16.*`` converge on the second pass instead of reinstalling every
    run (issue #81, mirroring ``apt.packages`` #41 and ``dnf.packages`` #80).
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

    reemote spells a version pin ``pkg=version`` across every package module
    (the ``apt.packages`` convention), and apk spells an *exact* bound the
    same way, so a literal pin and an unpinned name pass through unchanged.
    apk has no glob syntax -- ``apk-world(5)`` documents only ``=``, ``<``,
    ``>``, ``>=``, ``~`` (prefix match), ``>~``, ``<~`` and ``><`` -- so
    ``apk add 'nodejs=16.*'`` would be an equality constraint against the
    literal string ``16.*``: unsatisfiable on a real host, and worse, apk
    persists the constraint in ``/etc/apk/world``, where the bad token
    outlives the run. A wildcard pin is therefore rewritten into apk's own
    prefix operator -- ``nodejs=16*`` renders ``nodejs~16`` and
    ``nodejs=16.20*`` renders ``nodejs~16.20`` -- keeping the ``=`` spelling
    internal (the invariant ``dnf.packages`` established for issue #80). A
    ``*`` alone declares no prefix, so it reduces to the bare name; a pattern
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

    The ``present=True`` direction of ``apk.packages``. apk never prompts,
    so the shell is a bare ``apk add`` (no ``-y``) plus the shell-quoted
    package names, ``<pkg>=<version>`` pins included. A *wildcard* pin is
    rendered through ``_apk_package_spec``, so ``nodejs=16*`` reaches apk as
    the satisfiable constraint ``nodejs~16`` rather than a literal ``=16*``
    equality bound (issue #81).

    ``no_cache`` adds apk's ``--no-cache`` flag (bypass the package cache
    entirely -- neither read from nor write to ``/var/cache/apk``), and
    ``no_scripts`` adds ``--no-scripts`` (skip post-install triggers and
    scriptlets). Both are apk-native modifiers with no apt/dnf equivalent,
    so they are a deliberate asymmetry on the shared package-manager
    surface; they affect only how the install runs, never what the
    ``ApkInstalledPackages`` fact reports, so idempotence is unchanged.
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

    The ``present=False`` direction of ``apk.packages`` (the bare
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

    The ``latest`` upgrade path of ``apk.packages`` (the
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

    Yields:
        Command: Generated apk package commands.

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError, ValueError
    ```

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
    """

    # The ``ApkInstalledPackages`` fact reports each name's installed versions,
    # so the comparison is version-aware (the ``apt.packages`` precedent): a
    # pinned ``<pkg>=<version>`` is present only when an installed version
    # satisfies the pin -- verbatim for a literal pin, or by ``fnmatch`` for a
    # wildcard pin such as ``nodejs=16.*`` (issue #81, mirroring the
    # ``apt.packages`` fix for #41 and the ``dnf.packages`` fix for #80), so
    # "any 16.x" converges instead of reinstalling every run. apk's CLI has no
    # glob syntax, so a wildcard pin is emitted in apk's own ``~`` prefix
    # grammar by ``_apk_package_spec`` -- the internal ``=`` spelling never
    # reaches the shell, and a pattern that is not a plain prefix raises
    # ``ValueError`` when it would have to be. ``latest`` still only
    # upgrades requested installed, unpinned names (those names are upgraded
    # with ``apk upgrade`` without checking whether an upgrade actually exists,
    # the same blind behavior as before; a wildcard pin is still a pin, so it is
    # never an upgrade candidate).
    #
    # Installing, removing and upgrading all need root, so flag the request
    # ``sudo=True``, ``doas=True`` or ``su=True``. Stock Alpine ships no
    # ``sudo``, so on an apk host ``doas`` is usually the escalator to reach
    # for: reemote runs it passwordless as ``doas -n``, which needs a
    # ``permit nopass`` rule for the login user in ``/etc/doas.conf`` and
    # raises ``PrivilegeError`` without one. ``**kwargs`` absorbs any
    # global arguments (``op()`` already strips ``name`` and the
    # ``sudo``/``su``/``doas`` escalation flags).
    #
    # ``no_cache`` and ``no_scripts`` are apk-native modifiers with no
    # apt/dnf equivalent -- apt's ``no_recommends``/``allow_downgrades`` and
    # dnf's ``nobest`` are the closest cousins, but neither tool exposes a
    # cache-bypass or script-skip flag on its package operation -- so they
    # are a deliberate apk-only asymmetry on the shared package-manager
    # surface. They affect only how the install/upgrade runs, never what the
    # ``ApkInstalledPackages`` fact reports, so idempotence is unchanged and the
    # removal direction (``present=False``) ignores both.
    #
    # Deliberate design choices: the ``update`` and ``upgrade``
    # options -- which prefix the operation with a whole-system ``apk update``
    # / ``apk upgrade`` -- are deliberately dropped, so those keywords are
    # absorbed by ``**kwargs`` with no effect; reemote keeps the
    # whole-system refresh/upgrade out of the package operation.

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
            # A literal pin must appear verbatim; a glob pin (``16.*``) is
            # satisfied by any installed version ``fnmatch`` matches (issue #81).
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

    Yields:
        Command: The apk update command, always (a stateless refresh).

    **Raises:**

        ```python
        None
        ```

    Examples:
        ```python
        from reemote import op, apk

        # Refresh repository indexes (always runs; needs root)
        yield op(apk.update, name="Update apk indexes", doas=True)

        # Refresh without reading or writing the local package cache
        yield op(apk.update, name="Update apk indexes without cache", no_cache=True, doas=True)
        ```
    """

    # Like apt.update's default mode, refreshing indexes is stateless: every
    # run yields the command and reports a change. It must precede installs or
    # upgrades that need newly published repository metadata. Updating writes
    # the root-owned apk cache, so flag the request doas=True (or sudo/su).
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
    """Upgrade all installed apk packages, gated by the ``ApkUpgradable`` fact.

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

    Yields:
        Command: The system upgrade command when the simulation proposes work.

    **Raises:**

        ```python
        CommandNotFoundError, HostConnectionError
        ```

    Examples:
        ```python
        from reemote import op, apk

        # Upgrade all packages only when the simulation proposes changes
        yield op(apk.upgrade, name="Upgrade apk packages", doas=True)

        # Permit replacements, downgrades, and removals during the upgrade
        yield op(apk.upgrade, name="Reconcile apk packages with repositories", available=True, doas=True)
        ```
    """

    # The public ``ApkUpgradable`` fact is the governing plan: an empty list is
    # a no-op, while an unparseable simulation (None) runs the real command so
    # its own error is reported. The same flags govern both phases.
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

    The single present-flagged descriptor ``apk.virtual`` yields, following the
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
    """Manage an apk virtual package group..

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

    Yields:
        Command: Generated apk virtual package commands.

    **Raises:**

    ```python
    HostConnectionError
    ```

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
    """

    # A reemote original: nothing else manages virtual groups, so this
    # operation has no counterpart. Alpine's ``apk add -t <tag>
    # <packages>`` (``--virtual``) creates a temporary virtual package ``tag``
    # that depends on ``packages``, records ``tag`` in ``/etc/apk/world``, and
    # lets the whole group be torn down later with a single ``apk del <tag>`` --
    # the build-dependency pattern a compile step wraps itself in so its
    # toolchain does not linger on the finished image.
    #
    # Idempotence reads ``ApkExplicitPackages`` (the world entries): the group
    # is present exactly when ``tag`` matches an entry's ``name``.
    # ``present=True`` creates it with
    # ``apk add -t`` only when ``tag`` is absent (and only when at least one
    # member package is requested); ``present=False`` removes it with ``apk del``
    # only when ``tag`` is present. A deliberate simplification: the fact's
    # entries carry the world names and version constraints only, so a changed
    # member set for an already-existing
    # ``tag`` is NOT detected -- the group reads as present and the operation is a
    # no-op -- because apk records a virtual group's identity in world, not its
    # membership, and comparing members would need the fuzzy version-constrained
    # ``depends`` strings ``ApkPackage`` reports. Creating and removing both write
    # the root-owned apk database and world file, so flag the request
    # ``sudo=True``, ``doas=True`` or ``su=True`` -- stock Alpine ships no
    # ``sudo``, so ``doas`` is usually the escalator on an apk host (see
    # ``packages`` for its passwordless ``doas -n`` prerequisites). ``**kwargs``
    # absorbs any further global arguments (``op()`` already strips ``name`` and the
    # ``sudo``/``su``/``doas`` escalation flags).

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

    The single present-flagged descriptor ``apk.hold`` yields, following the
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
            (``ApkInstalledPackages``' newest); ignored on the ``present=False``
            direction. Defaults to None.
        **kwargs: Additional keyword arguments.

    Yields:
        Command: Generated apk hold commands.

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError
    ```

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
    """

    # The apk counterpart of ``apt.mark``: there is no apk hold elsewhere, and apk
    # has no ``apt-mark`` verb -- it keeps a package out of upgrades by pinning
    # a version constraint into ``/etc/apk/world``. Idempotent on
    # ``ApkHeldPackages`` (the ``ApkPackageVersion`` entries, looked up by
    # ``name`` and compared on
    # the entry's ``version`` -- the world constraint, operator included):
    # ``present=True`` yields one
    # ``ApkHoldCommand`` for only the requested names whose current pin differs
    # from the wanted constraint (a name already pinned to it is a no-op), and
    # ``present=False`` one for only the names currently held. The command keeps
    # the requested order (stable across phases).
    #
    # A deliberate consequence of pinning to the installed version: with
    # ``version`` omitted, a requested name that is *not* installed cannot be
    # pinned (there is no version to pin to) and is reported but not held --
    # pass ``version`` to pin a package that is not yet installed. Holding
    # writes the root-owned apk database and world file, so flag the request
    # ``sudo=True``, ``doas=True`` or ``su=True`` -- stock Alpine ships no
    # ``sudo``, so ``doas`` is usually the escalator on an apk host (see
    # ``packages`` for its passwordless ``doas -n`` prerequisites). ``**kwargs``
    # absorbs any further global arguments (``op()`` already strips ``name`` and the
    # ``sudo``/``su``/``doas`` escalation flags).

    # Normalize like apt.mark: a bare string is one name.
    requested = (packages,) if isinstance(packages, str) else tuple(packages)

    if not requested:
        ctx.reason = "no packages requested"
        return

    current = await ctx.facts.get(ApkHeldPackages)
    # The fact is a list of entries in world order; index it by name so the
    # lookups below read as before (a repeated name's last entry wins). The
    # entry's ``version`` is the world constraint, operator included.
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

    The mutation ``apk.autoremove`` yields when ``ApkAutoremovablePackages`` names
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

    Yields:
        Command: The apk purge command, when orphans are purgable.

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError
    ```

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
    """

    # The apk counterpart of ``apt.auto_remove`` and a reemote original:
    # there is no cleanup verb elsewhere, and apk itself has no
    # ``autoremove`` subcommand -- but it does have the ``--purge`` flag of
    # ``apk add``, which runs the solver and removes every installed package
    # no ``/etc/apk/world`` constraint (directly or transitively) needs any
    # more. The ``ApkAutoremovablePackages`` fact simulates exactly that plan and
    # names the orphans: a non-empty list yields the ``ApkPurgeCommand`` (the
    # names are already sorted, so the reason reads identically in both
    # phases), an empty list is a no-op. Purging needs root, so flag the
    # request ``sudo=True``, ``doas=True`` or ``su=True`` -- stock Alpine ships
    # no ``sudo``, so ``doas`` is usually the escalator on an apk host (see
    # ``packages`` for its passwordless ``doas -n`` prerequisites). ``**kwargs``
    # absorbs any further global arguments (``op()`` already strips ``name`` and the
    # ``sudo``/``su``/``doas`` escalation flags).
    #
    # Deliberate deviation from ``apt.auto_remove``: no ``wait_for_lock``
    # parameter, because apk uses no lock file the way apt's ``DPkg::Lock``
    # does -- concurrent apk invocations simply fail with a database-busy
    # error rather than waiting. A caller needing serialisation sequences the
    # operation behind its own guard.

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

    The same construction ``apt.repo``'s ``_repo_line_pattern`` ports from
    an ``adjust_regex(line, escape_regex_characters=True)`` helper: every
    regex metacharacter in ``line`` is escaped so the repository string
    matches literally, then the pattern is anchored with ``^.*`` / ``.*$``
    so a line carrying extra surrounding text still matches. Kept as a
    self-contained copy -- namespaces never import each other's helpers --
    and shared by the two content transforms below, so the append never
    duplicates a line the file already carries and the removal deletes exactly
    the lines the append would have skipped.
    """
    escaped = re.sub(r"([\.\\\+\*\?\[\^\]\$\(\)\{\}\-])", r"\\\1", line)
    return f"^.*{escaped}.*$"


def _repo_spool_path(dest: str) -> str:
    """The deterministic ``/tmp`` spool *file* path ``apk.repository`` uploads to.

    Derived from the managed file's sha1 (``apt.repo``'s ``_repo_spool_path``,
    itself ``files.install``'s ``_install_spool_path`` pattern): the derived
    name is exactly as deterministic across the two deploy phases, and it keeps
    two requests that ever name different paths from clobbering each other's
    spool. The content is spooled to a fixed ``repositories`` file inside that
    directory rather than at the top level of ``/tmp``, and the elevated install
    ``rm -rf``s the whole directory afterwards, so no leftover lands in
    ``/tmp``. The name avoids *collisions*, not a hostile local user: it is
    predictable, so on a multi-tenant host the ``/tmp`` spool is still a
    symlink-race exposure (the trade-off every spool-and-install operation here
    makes).
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-apk-repo-{digest}/repositories"


def _add_repo_line(content: str | None, line: str) -> str:
    """The pure append transform: ``content`` carrying ``line`` exactly once.

    ``apk.repository(present=True)``'s edit of the managed file's current text:
    an absent file (``None``) becomes the single line, a file whose text already
    holds a matching line is returned verbatim -- the same contains-match
    semantics as ``apt.repo``, through the anchored pattern, so even a line the
    ``ApkRepositories`` parser cannot read is never duplicated -- and otherwise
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

    ``apk.repository(present=False)``'s edit: every line the anchored, escaped
    pattern matches is dropped -- the same contains-match semantics the
    superseded sed script had, so removing a bare URL also drops a tagged line
    carrying it -- while the remaining lines keep their order and the file's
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

    The first half of ``apk.repository``'s write and a *non-shell* descriptor:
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

    The second half of ``apk.repository``'s write and the elevated one: writing
    ``/etc/apk/repositories`` needs root, so the request is flagged
    ``sudo=True``/``doas=True`` and the whole sequence is wrapped in ``sh -c``
    -- a bare escalator prefix would elevate only the first command of the
    ``&&`` chain and leave the cleanup running as the login user, whereas
    ``sudo sh -c '...'`` runs every step as root, which can always remove the
    login-user spool file. The sequence creates the destination directory (a
    container may not have ``/etc/apk`` yet), copies the spooled content over
    the target file, chmods it ``0644`` (the reset the overlay needs, because a
    ``cp`` would otherwise leave the login-user spool's ownership and mode on the
    root-owned file) and removes the spool -- the
    ``AptRepoInstallCommand``/``AptSourcesFileInstallCommand`` pattern. Busybox
    needs nothing special here: the whole edit is a ``cp``, so the
    ``sed -i`` backup dance (whose per-phase timestamp would break the
    determinism guard) is gone with it. All paths are shell-quoted.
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

    Yields:
        Command: Generated apk repository line commands.

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError, ValueError
    ```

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
    """

    # A reemote original modeled on ``apt.repo`` -- and, like it since that
    # operation's conversion, a member of the spool-and-install write family:
    # there is no repository operation elsewhere, so the ``ApkRepositories``
    # fact had no write counterpart.
    #
    # Presence is decided by parsing ``src`` with ``ApkRepositories.parse`` and
    # comparing the resulting ``ApkRepository`` entry (url and tag) against the
    # fact's entries -- so a tagged ``@testing URL`` line and the bare URL are
    # distinct repositories. Either direction then *rewrites the managed file*
    # instead of patching it in place: the file's current text is read with the
    # in-namespace ``ApkRepositoriesFile`` content fact (the ``AptSourcesFile``/
    # ``DnfRepoFile`` pattern), one pure transform of that text computes the
    # desired content -- ``_add_repo_line`` appends the line once,
    # ``_remove_repo_line`` drops every line the anchored pattern matches -- and
    # when the result differs from what is there the request yields *two*
    # descriptors: an ``ApkRepoUploadCommand`` transfer spooling the new text to
    # a ``/tmp`` path over scp, then an ``ApkRepoInstallCommand`` running the
    # elevated install that overlays the protected file and removes the spool.
    # Writing the file needs root, so flag the request ``sudo=True``,
    # ``doas=True`` or ``su=True`` -- stock Alpine ships no ``sudo``, so ``doas``
    # is usually the escalator on an apk host (see ``packages`` for its
    # passwordless ``doas -n`` prerequisites) -- but the escalation applies to
    # the install only: the transfer always rides the connection as the login
    # user, which is exactly why the content detours through ``/tmp``. The spool
    # name is derived from the managed path (``_repo_spool_path``), so it stays
    # identical across the two deploy phases and two requests can never share it.
    #
    # Deliberate deviations from ``apt.repo``: an unparseable ``src`` (a lone
    # ``@tag``, several URLs on one line) raises ``ValueError`` while
    # materializing instead of being appended blindly -- apk's one-line format
    # is simple enough to validate strictly, where ``apt.repo`` inherits
    # a tolerance for lines its parser cannot read. The removal
    # transform, like ``apt.repo``'s line pattern, is a *contains* match, so
    # removing a bare URL also drops a tagged line carrying it -- gate removals
    # on the exact line when both variants are configured. No ``filename``
    # option: apk reads exactly one repositories file, with no
    # ``sources.list.d`` drop-in directory. Refreshing the package index after a
    # change is out of scope -- sequence an ``apk update`` (e.g. ``server.shell``)
    # after this operation when needed.
    #
    # What the conversion added beyond the in-place shape: two further
    # content-level no-ops the ``echo >>``/``sed -i`` pair could never reach --
    # an add whose line the file already carries (an entry the parser cannot read
    # repeats cleanly instead of being duplicated) and a remove of a repository
    # configured in some *other* way the fact flagged but the file does not hold
    # verbatim -- and the file's comments, blank lines and untouched lines now
    # survive byte-for-byte, because the transform is line-based over the real
    # content. The in-place form's sed backup file is gone (its timestamp is
    # non-deterministic across phases). ``**kwargs`` absorbs any further global
    # arguments (``op()`` already strips ``name`` and the
    # ``sudo``/``su``/``doas`` escalation flags).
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
