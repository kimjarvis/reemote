# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``netplan`` module: facts and operations in one source.
#
# Netplan keeps its configuration as YAML files under ``/etc/netplan`` (only
# ``*.yaml`` is read by the generator) and renders/applies them with the
# ``netplan`` CLI: ``netplan get`` dumps the merged configuration, ``netplan
# generate`` validates and renders it without touching the running stack, and
# ``netplan apply`` (or the self-rolling-back ``netplan try``) activates it.
# Because a mistake on the interface carrying the SSH session can sever the
# connection, this namespace deliberately splits *writing/validating* from
# *applying*: ``config`` stages a file and may ``netplan generate`` it, ``absent``
# removes one, and only ``apply`` -- a separate request the deployer yields
# explicitly -- changes the live network.
#
# Three deliberate deviations from the source proposal, each forced by an
# established reemote decision:
#
# * ``netplan get`` has no ``--json`` flag upstream (only ``netplan info`` and
#   ``netplan status`` emit JSON), so ``NetplanConfig`` returns the merged
#   *YAML text* rather than a parsed dict, and the proposal's
#   ``python3 -c 'import yaml...'`` fallback is gone -- the read is a plain
#   ``netplan get`` behind the firewall family's two-tier elevation instead.
# * ``config`` takes ``content: str`` (the rendered YAML), not a ``dict``:
#   ``op()`` rejects unhashable arguments and the base library imports neither
#   PyYAML nor Jinja2 (both live behind ``reemote[templates]``), so dumping is
#   the caller's job.
# * There is no ``template_src`` branch: ``files.template`` was deliberately
#   removed from this project, so a template is rendered control-side and passed
#   in as ``content``.
#
# Every netplan file is ``0600`` and root-owned, so every read here is elevated
# -- the ``cmd || sudo -n cmd`` probe tier plus the inventory-selected fallback of
# the firewall facts, and the marker/``UNREADABLE`` shape of ``files.FileContents``
# for whole-file content. Like every namespace this one imports nothing from its
# siblings: the file facts share the ``remote_files`` SimulatedHost seam that
# ``files.FileContents`` and the sysctl/systemd content facts already read.

import hashlib
import io
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from ...commands import Command, TransferCommand
from ...core import OpContext
from ...hosts import CommandNotFoundError, Host, PrivilegeUnavailableError


class _ReadDenied:
    """Sentinel for a root read neither local nor passwordless sudo could make.

    """


_DENIED = _ReadDenied()
_DENIAL_MARKERS = (
    "permission denied",
    "operation not permitted",
    "must be root",
    "need to be root",
    "need root",
    "a password is required",
    "not authorized",
)

#: ``netplan get`` prints an empty configuration as a bare flow collection (or
#: nothing at all when the generator has no input), all of which this module
#: reports as ``None`` -- "no netplan configuration is readable".
_EMPTY_VIEWS = frozenset({"", "{}", "[]", "null"})


class _UnreadableFile:
    """Sentinel for a netplan file the reading identity cannot open.

    """


_UNREADABLE = _UnreadableFile()


async def _root_read(host: Host, command: str) -> str | _ReadDenied:
    """Run the cheap probe, preserving missing-binary and denial outcomes.

    Args:
        host (Host): The ``host`` parameter.
        command (str): The ``command`` parameter.

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
    """
    shell = f"{command} || sudo -n {command}"
    result = await host.run_shell_result(shell)
    if result.exit_status != 0:
        combined = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
        normalized = "\n".join(combined.splitlines())
        target = "\n".join(
            line
            for line in combined.splitlines()
            if not any(
                marker in line
                for marker in ("sudo: not found", "sudo: command not found")
            )
        )
        target_missing = "command not found" in target or ": not found" in target
        if target_missing or (result.exit_status == 127 and target == normalized):
            raise CommandNotFoundError(
                host.name, shell, result.exit_status, result.stderr
            )
        if target != normalized or any(marker in combined for marker in _DENIAL_MARKERS):
            return _DENIED
    return result.stdout or ""


def _netplan_text(output: Iterable[str]) -> str | None:
    """Join command output into the fact's text answer, or None when empty.

    Args:
        output (Iterable[str]): The ``output`` parameter.
    """
    text = "\n".join(output).strip()
    return None if text in _EMPTY_VIEWS else text


def _dedent(lines: list[str]) -> list[str]:
    """Strip the block's common leading indentation from every line.

    Args:
        lines (list[str]): The ``lines`` parameter.
    """
    indents = [len(line) - len(line.lstrip()) for line in lines if line.strip()]
    base = min(indents) if indents else 0
    return [line[base:] if line.strip() else line for line in lines]


def _yaml_node(text: str, key: str) -> str | None:
    """Project a dotted key path out of block-style YAML text.

    The seam holds the whole-document text ``netplan get`` prints, so a keyed read of the fact
      has to answer from it the way the CLI does: a scalar leaf returns its value
      (quotes stripped), a mapping or sequence returns its block re-indented at zero,
      and a key that is not present returns ``None``. Only the block style the netplan
      generator emits is modelled -- flow collections are returned verbatim. Pure and
      testable.

    Args:
        text (str): The ``text`` parameter.
        key (str): The ``key`` parameter.
    """
    lines = [
        line
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    parts = key.split(".")
    for depth, part in enumerate(parts):
        found: int | None = None
        inline = ""
        for index, line in enumerate(lines):
            if line[:1] in (" ", "\t"):
                # A deeper row belongs to the key above it, never to this level.
                continue
            stripped = line.strip()
            if stripped.startswith("- "):
                # A block-sequence item is content, not a key to match.
                continue
            name, sep, rest = stripped.partition(":")
            if sep and name.strip() == part:
                found = index
                inline = rest.strip()
                break
        if found is None:
            return None
        if inline:
            # A scalar leaf answers only the complete path -- one more part
            # would ask for something below a value, which the CLI prints as
            # nothing at all.
            if depth != len(parts) - 1:
                return None
            return inline.strip("\"'")
        children: list[str] = []
        for line in lines[found + 1 :]:
            if not line.startswith((" ", "\t")) and not line.strip().startswith("- "):
                break
            children.append(line)
        if not children:
            return ""
        lines = _dedent(children)
    return "\n".join(lines)


# --- Facts -------------------------------------------------------------------


class NetplanConfig:
    """The merged netplan configuration as YAML text, or None when empty.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `key` | <code>str &#124; None</code> | Optional dotted YAML key path to project out of the merged configuration (for example `network.renderer`); `None` returns the whole document. | `None` |

    **Commands:**

    ```bash
    netplan get [<key>] || sudo -n netplan get [<key>]
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        ``netplan get --json`` does not exist upstream -- only ``netplan info`` and
        ``netplan status`` speak JSON -- so this fact returns the merged document
        exactly as the CLI prints it instead of a parsed dict (no YAML library enters
        the base library, and a caller who wants a dict can parse the text itself).
        ``key`` is the dotted path the CLI accepts (``network.renderer``,
        ``ethernets.eth0.addresses``); None dumps the whole document.
        The read is two-tier, like the firewall facts: netplan reads root-owned
        ``0600`` files, so the login user typically gets a refusal rather than an empty
        document. The cheap ``netplan get || sudo -n netplan get`` probe runs first; a
        denial re-reads through the inventory-selected escalation tool, and a host that
        can elevate with nothing answers ``None`` (unobservable) rather than leaking a
        sentinel. An empty view -- no files, or a document that renders as ``{}`` --
        also reads as ``None``, so "nothing configured" and "nothing readable" share one
        answer and a caller never compares ``"{}"``.

        Transport uses ``run_shell_result`` for the unprivileged ``_root_read`` probe, then ``run_shell_privileged_auto`` for the elevated re-read.
    """

    # The proposal's ``netplan get --json`` does not exist upstream -- only
    # ``netplan info`` and ``netplan status`` speak JSON -- so this fact returns
    # the merged document exactly as the CLI prints it instead of a parsed dict
    # (the deviation the design review settled on: no YAML library enters the
    # base library, and a caller who wants a dict can parse the text itself).
    # ``key`` is the dotted path the CLI accepts (``network.renderer``,
    # ``ethernets.eth0.addresses``); None dumps the whole document.
    #
    # The read is two-tier, like the firewall facts: netplan reads root-owned
    # ``0600`` files, so the login user typically gets a refusal rather than an
    # empty document. The cheap ``netplan get || sudo -n netplan get`` probe runs
    # first; a denial re-reads through the inventory-selected escalation tool, and
    # a host that can elevate with nothing answers ``None`` (unobservable) rather
    # than leaking a sentinel. An empty view -- no files, or a document that
    # renders as ``{}`` -- also reads as ``None``, so "nothing configured" and
    # "nothing readable" share one answer and a caller never compares ``"{}"``.

    #: Shell used to dump the merged configuration over SSH (whole document).
    COMMAND = "netplan get || sudo -n netplan get"

    @classmethod
    def command(cls, key: str | None = None) -> str:
        """Shell reading one dotted key path, or the whole document when None.

        The key is ``shlex``-quoted, so a path carrying shell metacharacters is a literal
          lookup and never executed.
        """
        if key is None:
            return cls.COMMAND
        quoted = shlex.quote(key)
        return f"netplan get {quoted} || sudo -n netplan get {quoted}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        """Join the rows into the YAML text, mapping an empty view to None.

        Pure and testable.
        """
        return _netplan_text(output)

    @classmethod
    async def process(cls, host: Host, key: str | None = None) -> str | None:
        text = await cls._read(host, key, privileged=False)
        if text is _DENIED:
            text = await cls._read(host, key, privileged=True)
        return None if isinstance(text, _ReadDenied) else text

    @classmethod
    async def _read(
        cls, host: Host, key: str | None, *, privileged: bool
    ) -> str | _ReadDenied:
        seam = getattr(host, "netplan_config", None)
        if seam is not None:
            # SimulatedHost seam: the whole-document text the CLI would print.
            # A keyed read projects out of it with the same dotted-path shape the
            # real command takes, so the offline answer matches the transport's.
            if key is None:
                text = seam.strip()
                return None if text in _EMPTY_VIEWS else text
            return _yaml_node(seam, key)
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto(
                    f"netplan get {shlex.quote(key)}" if key else "netplan get"
                )
            except PrivilegeUnavailableError:
                return _DENIED
        else:
            base = f"netplan get {shlex.quote(key)}" if key else "netplan get"
            stdout = await _root_read(host, base)
            if isinstance(stdout, _ReadDenied):
                return stdout
        return cls.parse(stdout.splitlines())


class NetplanRenderer:
    """The configured netplan renderer (``networkd`` or ``NetworkManager``).

    **Commands:**

    ```bash
    netplan get network.renderer || sudo -n netplan get network.renderer
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        The renderer fact exists because it is the one scalar worth asking for before
        touching a host: a ``NetworkManager`` box (desktop Ubuntu) and a ``networkd`` box
        (server Ubuntu) behave very differently when a config is applied, and the deploy
        examples read this before applying anything. Delegates to
        [`NetplanConfig`][reemote.modules.netplan.netplan.NetplanConfig] for both tiers
        -- one seam store, one elevation path. Netplan's own output for a scalar may
        print it bare, as a one-item sequence (``- networkd``) or quoted, so ``parse``
        takes the first content row and strips a list dash and matching quotes. A host
        with no renderer set (netplan then defaults to ``networkd``) reads as None.

        Transport delegates to [`NetplanConfig`][reemote.modules.netplan.netplan.NetplanConfig], which uses ``run_shell_result`` for the unprivileged ``_root_read`` probe and ``run_shell_privileged_auto`` for the elevated re-read. ``parse`` works by returning
          ``None`` when input is empty or unmatched.
    """

    # The proposal's third fact, kept because it is the one scalar worth asking
    # for before touching a host: a ``NetworkManager`` box (desktop Ubuntu) and a
    # ``networkd`` box (server Ubuntu) behave very differently when a config is
    # applied, and the deploy examples read this before applying anything.
    # Delegates to ``NetplanConfig`` for both tiers, exactly as the proposal's
    # ``NetplanRenderer.command`` did -- one seam store, one elevation path.
    # Netplan's own output for a scalar may print it bare, as a one-item
    # sequence (``- networkd``) or quoted, so ``parse`` takes the first content
    # row and strips a list dash and matching quotes. A host with no renderer set
    # (netplan then defaults to ``networkd``) reads as None.

    #: Shell used to read the renderer over SSH.
    COMMAND = "netplan get network.renderer || sudo -n netplan get network.renderer"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        """Reduce the CLI's rendering of one scalar to its bare value.

        Pure and testable.
        """
        for line in output:
            stripped = line.strip()
            if not stripped or stripped in _EMPTY_VIEWS or stripped.startswith("#"):
                continue
            if stripped.startswith("- "):
                stripped = stripped[2:].strip()
            if len(stripped) > 1 and stripped[0] == stripped[-1] and stripped[0] in "\"'":
                stripped = stripped[1:-1]
            return stripped or None
        return None

    @classmethod
    async def process(cls, host: Host) -> str | None:
        text = await NetplanConfig._read(host, "network.renderer", privileged=False)
        if text is _DENIED:
            text = await NetplanConfig._read(host, "network.renderer", privileged=True)
        return (
            None
            if isinstance(text, _ReadDenied)
            else cls.parse(text.splitlines() if text else [])
        )


class NetplanFiles:
    """The sorted netplan YAML file paths in a configuration directory.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Configuration directory whose direct `.yaml`/`.yml` files are listed. | `'/etc/netplan'` |

    **Commands:**

    ```bash
    find <path> -maxdepth 1 -type f \\( -name '*.yaml' -o -name '*.yml' \\) 2>/dev/null | sort
    ```

    **Returns:**

    ``list[str]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The file listing keeps its shape. Two things are worth
          knowing: the generator only reads ``*.yaml``, so ``.yml`` rows are reported as
          what is *on disk* rather than what is *in effect* (``config`` refuses a ``.yml``
          target for exactly that reason); and the default ``/etc/netplan`` directory is
          world-readable while its files are not, so ``find`` needs no elevation and
          deliberately swallows a missing directory (``2>/dev/null``, and the pipe keeps a
          missing ``find`` from failing the read) -- which is why this fact raises no
          ``CommandNotFoundError``. Files are numbered by convention (``10``, ``50``, ``60``...) and
          merged in lexicographic order, so the sorted list is also the merge order.

        Transport uses ``run_shell`` transport.
    """

    # The proposal's file listing, kept verbatim in shape. Two things are worth
    # knowing: the generator only reads ``*.yaml``, so ``.yml`` rows are reported
    # as what is *on disk* rather than what is *in effect* (``config`` refuses a
    # ``.yml`` target for exactly that reason); and the default ``/etc/netplan``
    # directory is world-readable while its files are not, so ``find`` needs no
    # elevation and deliberately swallows a missing directory
    # (``2>/dev/null``, and the pipe keeps a missing ``find`` from failing the
    # read) -- which is why this fact raises no ``CommandNotFoundError``.
    # Files are numbered by convention (``10``, ``50``, ``60``...) and merged in
    # lexicographic order, so the sorted list is also the merge order.

    @classmethod
    def command(cls, path: str = "/etc/netplan") -> str:
        """Shell listing the YAML files one directory level below ``path``.

        """
        quoted = shlex.quote(path)
        return (
            f"find {quoted} -maxdepth 1 -type f "
            r"\( -name '*.yaml' -o -name '*.yml' \) 2>/dev/null | sort"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        """Collect the non-empty rows, in the shell's sorted order.

        Pure and testable.
        """
        return [line.strip() for line in output if line.strip()]

    @classmethod
    async def process(cls, host: Host, path: str = "/etc/netplan") -> list[str]:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            # SimulatedHost seam: project the shared content store onto the
            # directory's own YAML files -- one level deep, so a nested tree
            # stays invisible just as ``-maxdepth 1`` keeps it invisible to the
            # real read. A simulated install or removal is visible here at once.
            prefix = path.rstrip("/") + "/"
            return sorted(
                file_path
                for file_path in remote_files
                if file_path.startswith(prefix)
                and "/" not in file_path[len(prefix) :]
                and file_path.endswith((".yaml", ".yml"))
            )
        stdout = await host.run_shell(cls.command(path))
        return cls.parse(stdout.splitlines())


class NetplanFile:
    """The raw text of one netplan YAML file, or None when it is absent.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Target-host path of the netplan YAML file to read. | <em>required</em> |

    **Commands:**

    ```bash
    sh -c 'test -e <path> && { printf "#reemote-netplan-file\\n"; cat -- <path> || printf "#reemote-netplan-file-unreadable\\n"; } || true'
    ```

    **Returns:**

    ``str`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        The [`files.FileContents`][reemote.modules.files.files.FileContents] / ``SysctlFile`` marker-then-cat pattern in-namespace (the
          zero-cross-module-import invariant): the marker tells an existing-but-empty
          file (``""``) from a missing one (None), and the ``UNREADABLE`` arm tells a file the
          reading identity cannot open from both -- which is the normal state here,
          since netplan ships ``0600`` root-owned files. So the read is two-tier like
          [`files.FileContents`][reemote.modules.files.files.FileContents]: an unreadable file is re-read through the inventory-selected
          escalation tool, and a host that cannot elevate at all (or a run-as identity
          still refused) reports the file as absent rather than leaking a sentinel. That
          is the honest answer for the content-idempotence read: ``config`` cannot compare
          what it wants to write against bytes it cannot see, so it writes. The compound
          self-wraps in ``sh -c`` because ``sudo``/``doas`` exec their argument directly and
          would elevate only the leading ``test``. : Marker printed before the
          ``cat``'d content, only when ``test -e`` : passes, so ``process`` can tell an
          existing (possibly empty) file from a : missing one (no marker on stdout).

        Transport uses ``run_shell`` transport.
    """

    # The ``files.FileContents`` / ``SysctlFile`` marker-then-cat pattern
    # in-namespace (the zero-cross-module-import invariant): the marker tells an
    # existing-but-empty file (``""``) from a missing one (None), and the
    # ``UNREADABLE`` arm tells a file the reading identity cannot open from both
    # -- which is the normal state here, since netplan ships ``0600`` root-owned
    # files. So the read is two-tier like ``files.FileContents``: an unreadable
    # file is re-read through the inventory-selected escalation tool, and a host
    # that cannot elevate at all (or a run-as identity still refused) reports the
    # file as absent rather than leaking a sentinel. That is the honest answer for
    # the content-idempotence read: ``config`` cannot compare what it wants to
    # write against bytes it cannot see, so it writes.
    # The compound self-wraps in ``sh -c`` because ``sudo``/``doas`` exec their
    # argument directly and would elevate only the leading ``test``.

    #: Marker printed before the ``cat``'d content, only when ``test -e``
    #: passes, so ``process`` can tell an existing (possibly empty) file from a
    #: missing one (no marker on stdout).
    MARKER = "#reemote-netplan-file"

    #: Marker the ``cat``'s failure arm prints when the file exists but the
    #: reading identity cannot open it: stdout is then exactly the two marker
    #: lines, which ``process`` detects to trigger the elevated re-read.
    UNREADABLE = "#reemote-netplan-file-unreadable"

    @classmethod
    def command(cls, path: str) -> str:
        """Shell printing ``MARKER`` then the file's content, only if it exists.

        """
        quoted = shlex.quote(path)
        inner = (
            f'test -e {quoted} && {{ printf "{cls.MARKER}\\n"; '
            f'cat -- {quoted} || printf "{cls.UNREADABLE}\\n"; }} || true'
        )
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    async def process(cls, host: Host, path: str) -> str | None:
        content = await cls._read(host, path, privileged=False)
        if content is _UNREADABLE:
            # Present but unreadable as the login user -- the ordinary state for
            # a 0600 root-owned netplan file: re-read through the escalation tool
            # the inventory selects.
            content = await cls._read(host, path, privileged=True)
        return None if content is _UNREADABLE else content

    @classmethod
    async def _read(
        cls, host: Host, path: str, *, privileged: bool
    ) -> str | None | _UnreadableFile:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            # SimulatedHost seam: decode the content the simulated remote
            # filesystem holds at the path (None when absent), modelling the
            # permission check too so the elevated fallback runs offline exactly
            # as it does over SSH.
            data = remote_files.get(path)
            if data is None:
                return None
            if not privileged:
                can_read = getattr(host, "login_can_read", None)
                if can_read is not None and not can_read(path):
                    return _UNREADABLE
            return data.decode("utf-8")
        command = cls.command(path)
        if privileged:
            try:
                stdout = await host.run_shell_privileged_auto(command)
            except PrivilegeUnavailableError:
                # No escalation tool at all, so the re-read is unobservable
                # rather than refused: ``process`` maps the sentinel to None.
                return _UNREADABLE
        else:
            stdout = await host.run_shell(command)
        prefix = f"{cls.MARKER}\n"
        if not stdout.startswith(prefix):
            return None
        if stdout == prefix + f"{cls.UNREADABLE}\n":
            return _UNREADABLE
        return stdout[len(prefix) :]


# --- Operations --------------------------------------------------------------


def _spool_path(dest: str) -> str:
    """The deterministic ``/tmp`` spool path ``config`` uploads to.

    The ``SysctlFileUploadCommand``/``SystemdFileUploadCommand`` pattern: one spool per managed file, named from ``sha1(dest)[:16]`` rather
      than fixed, so the path stays identical across the two deploy phases (a
      per-materialization temp name would diverge and trip the determinism guard) while
      two managed netplan files never clobber one another's upload. The content lands
      *inside* a sha1-derived ``/tmp`` directory that the elevated install ``rm -rf``s
      afterwards, so no leftover file stays in ``/tmp``. The directory is still
      world-writable ``/tmp`` because the *unprivileged* scp writes it -- transfers never
      elevate -- and on a multi-tenant host that spool remains a symlink-race exposure,
      the trade-off every spool-and-install operation here makes.

    Args:
        dest (str): The ``dest`` parameter.
    """

    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-netplan-{digest}/config.yaml"


@dataclass(frozen=True)
class NetplanFileUploadCommand(TransferCommand):
    """Spool netplan YAML content to a ``/tmp`` path on the target.

    The first half of ``config``'s write direction and a *non-shell* descriptor: it
      copies the content over the connection's scp channel via ``Host.upload_file`` rather than
      running shell text, so it has no ``shell()`` and its loggable form is the ``__str__``
      rendering ``command_shell`` falls back to. The content is the rendered YAML the operation
      writes (a plain ``str`` -- hashable and identical across phases), wrapped in a
      fresh ``io.BytesIO`` only at transfer time. The copy rides as the login user (transfers
      are unprivileged, so the request's ``sudo`` does not apply), which is why the spool
      is world-writable ``/tmp`` and not the root-owned ``/etc/netplan``.

    Yielded by [`config`][reemote.modules.netplan.netplan.config] when a change is planned.

    Dataclass fields: ``content``, ``dest``.
    """

    content: str  # the YAML text the operation writes
    dest: str  # spool path on the target host

    def __str__(self) -> str:
        return f"scp <netplan conf> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        # scp does not create parent directories, and the spool lives inside a
        # sha1-derived /tmp directory, so mkdir -p it first. Unprivileged: the
        # login user can always write /tmp, and a transfer never elevates.
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class NetplanFileInstallCommand(Command):
    """Install the spooled file with ``mode`` (and optional owner), clean up.

    The second half of ``config``'s write direction and the elevated one: writing under
      ``/etc/netplan`` needs root, so the request is flagged ``sudo=True`` and the whole sequence is
      wrapped in ``sh -c`` -- a bare ``sudo`` prefix would elevate only the first command
      of the ``&&`` chain and leave the cleanup running as the login user, whereas
      ``sudo sh -c '...'`` runs every step as root. The sequence creates the parent directory
      (``mkdir -p`` -- a host may have no ``/etc/netplan`` yet), copies the spooled content over the
      target, applies the owner (``user`` and ``group`` render the ``InstallCommand`` shapes: a user
      alone or a ``user:group`` pair ``chown``, a group alone ``chgrp``, neither skipped so the
      file stays root-owned), chmods it and removes the whole spool directory. The
      ``chown`` precedes the ``chmod`` on purpose -- chowing clears setuid/setgid bits, so
      the requested mode must land last. All paths and the owner spec are shell-quoted;
      the mode is the canonical octal-digit int the operation normalised it to.

    Yielded by [`config`][reemote.modules.netplan.netplan.config] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``dest``, ``mode``, ``user``, ``group``.
    """

    spool: str  # where NetplanFileUploadCommand wrote the content
    dest: str  # the /etc/netplan config path
    mode: int  # canonical octal-digit mode (600 for "0600")
    user: str | None = None  # owner to chown to (None leaves root)
    group: str | None = None  # group to chown/chgrp to (None leaves root)

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        dest = shlex.quote(self.dest)
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        steps = [f"mkdir -p {parent}", f"cp {spool} {dest}"]
        if self.user and self.group:
            spec = shlex.quote(f"{self.user}:{self.group}")
            steps.append(f"chown {spec} {dest}")
        elif self.user:
            steps.append(f"chown {shlex.quote(self.user)} {dest}")
        elif self.group:
            steps.append(f"chgrp {shlex.quote(self.group)} {dest}")
        steps.append(f"chmod {self.mode} {dest}")
        steps.append(f"rm -rf {spool_dir}")
        return f"sh -c {shlex.quote(' && '.join(steps))}"


@dataclass(frozen=True)
class NetplanFileRemoveCommand(Command):
    """``rm -f <path>``: delete a netplan config file.

    The removal mutation ``absent`` yields when the [`NetplanFile`][reemote.modules.netplan.netplan.NetplanFile] fact reports the file
      present. ``rm -f`` tolerates an absent path, and deleting under ``/etc`` needs root,
      so flag the request ``sudo=True`` (or ``su=True``). The path is shell-quoted. Removing the
      file does not withdraw its effect from the running stack -- yield ``apply``
      afterwards (or reboot) to do that.

    Yielded by [`absent`][reemote.modules.netplan.netplan.absent] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return f"rm -f {shlex.quote(self.path)}"


@dataclass(frozen=True)
class NetplanGenerateCommand(Command):
    """``netplan generate``: validate and render the configuration on disk.

    The safety step ``config`` yields after a changed write. It parses every ``/etc/netplan/*.yaml``
      file, reports schema and syntax errors, and writes the backend's own configuration
      (a ``.network`` file for ``networkd``, a key file for ``NetworkManager``) into ``/run`` -- it does *not*
      touch addresses, routes or name servers on the live system. So a malformed file
      fails the deploy before anything that can cut the SSH session is applied. Needs
      root: flag the request ``sudo=True``.

    Yielded by [`config`][reemote.modules.netplan.netplan.config] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.
    """

    def shell(self) -> str:
        return "netplan generate"


@dataclass(frozen=True)
class NetplanApplyCommand(Command):
    """``netplan apply``, or ``netplan try --timeout <n>``.

    The live mutation ``apply`` yields, and the only command in this namespace that can
      drop the connection. ``netplan apply`` activates the rendered configuration immediately and
      unconditionally. ``netplan try`` instead stages it and rolls the previous configuration
      back unless the change is confirmed -- by pressing Enter on the host, or by a
      ``SIGUSR1``/``SIGINT``, which an operator can send over a *second*, out-of-band channel
      -- so a mistake on the interface carrying this SSH session heals itself after
      ``timeout`` seconds (netplan's own default is 120). The timeout is a plain positive
      integer rendered unquoted; needs root either way, so flag the request ``sudo=True``.

    Yielded by [`apply`][reemote.modules.netplan.netplan.apply] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``use_try``, ``timeout``.
    """

    use_try: bool = False
    timeout: int = 30

    def shell(self) -> str:
        if self.use_try:
            return f"netplan try --timeout {self.timeout}"
        return "netplan apply"


async def config(
    ctx: OpContext,
    path: str,
    content: str,
    mode: str = "0600",
    user: str | None = None,
    group: str | None = None,
    validate: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Write one netplan YAML file, optionally validating it.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str): The config file to manage. Must end in ``.yaml``: the netplan
            generator only reads that extension, so any other name would sit on disk and
            never take effect.
        content (str): The YAML text to write, verbatim (no trailing-newline
            normalization, no reformatting). Render templates and dump dicts
            control-side -- the base library imports no YAML library, and ``op()``
            rejects unhashable arguments anyway.
        mode (str, optional): Octal-digit permission string for the file. Defaults
            to '0600'.
        user (str | None, optional): Owner to ``chown`` to. Defaults to None.
        group (str | None, optional): Group to ``chown``/``chgrp`` to. Defaults to None.
        validate (bool, optional): Run ``netplan generate`` after a *changed* write, so a
            malformed file fails the deploy without ever reaching the live stack.
            Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    netplan generate
    ```

    The spool transfer + elevated install (+ ``netplan generate``) when the content differs,
      nothing when the file already holds it.

    Descriptor types yielded on changes: ``NetplanFileUploadCommand``, ``NetplanFileInstallCommand``, ``NetplanGenerateCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        TypeError: When an argument has an unsupported type.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, netplan

        NETPLAN = '''network:
          version: 2
          renderer: networkd
          ethernets:
            eth0:
              dhcp4: false
              addresses: [10.20.0.15/24]
              routes: [{to: default, via: 10.20.0.1}]
              nameservers: {addresses: [1.1.1.1, 9.9.9.9]}
        '''

        # Stage a static-IPv4 drop-in 0600 root:root and validate it. Writing
        # under /etc/netplan needs root, so elevate (the scp stays unprivileged).
        yield op(
            netplan.config,
            name="Configure static IPv4 on eth0",
            path="/etc/netplan/60-eth0.yaml",
            content=NETPLAN,
            sudo=True,
        )

        # Write it but defer validation to a separate request (e.g. validate
        # every drop-in at once before applying any of them).
        yield op(
            netplan.config,
            name="Add a second interface",
            path="/etc/netplan/60-eth1.yaml",
            content=NETPLAN,
            validate=False,
            sudo=True,
        )

        # A vendor-owned drop-in can be relabelled to another owner/mode while
        # keeping netplan's readable-by-root-only default.
        yield op(
            netplan.config,
            name="Hand the config to a network account",
            path="/etc/netplan/60-eth0.yaml",
            content=NETPLAN,
            mode="0640",
            user="root",
            group="netdev",
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`NetplanFile`][reemote.modules.netplan.netplan.NetplanFile].
        Early-return gates skip yielding when ``current == content`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``NetplanFileUploadCommand`` then ``NetplanFileInstallCommand`` then ``NetplanGenerateCommand``)
          and their ``shell()``/``transfer()`` methods render command lines when the driver
          materializes the plan, so value validation inside ``shell()`` fires at render
          time. Requests elevate command execution with ``sudo``/``su``/``doas`` while
          transfers stay unprivileged.
    """

    # The proposal's single write operation, in the spool-and-install family
    # (``sysctl.conf`` / ``systemd.dropin`` / ``files.install``): an unprivileged
    # scp spools the text under /tmp, an elevated ``sh -c`` installs it. Idempotence
    # comes from comparing the whole desired text against ``NetplanFile``, whose
    # elevated tier can read the 0600 file the login user cannot see -- so a
    # re-run with unchanged content is a genuine no-op that yields nothing (and
    # skips ``netplan generate``, which is a state change under /run).
    #
    # Deviations from the proposal, all deliberate: ``data: dict`` becomes
    # ``content: str`` (unhashable arguments are rejected by ``op()`` and no YAML
    # library enters the base library), the ``template_src`` branch is dropped
    # (``files.template`` was removed from this project), the ``owner``/``group``
    # defaults become ``None`` so an unchanged file keeps its existing owner
    # rather than being rewritten root:root by a mode-only re-statement, and no
    # ``present`` flag exists because ``absent`` is its own operation.
    #
    # *Metadata* (mode/owner) reconciliation is deliberately not part of the
    # idempotence test -- reading it back needs the ``files.File`` stat fact, and
    # namespaces never import one another. A deploy that must enforce owner and
    # mode on an already-current file should express that with ``files.install``.
    #
    # Netplan warns on stdout when a config file is world-readable, and refuses
    # nothing: mode 0600 is therefore the default rather than a suggestion.
    if not isinstance(content, str):
        raise TypeError(
            "netplan.config takes the rendered YAML text as content: str, not "
            f"{type(content).__name__}; dump a dict control-side"
        )
    if not mode or any(char not in "01234567" for char in mode):
        raise ValueError(f"invalid netplan mode {mode!r}: expected octal digits")
    if PurePosixPath(path).suffix != ".yaml":
        raise ValueError(
            f"netplan only reads *.yaml files, so {path!r} would never take effect"
        )

    current = await ctx.facts.get(NetplanFile, path)
    if current == content:
        ctx.reason = f"netplan config already up to date ({path})"
        return

    ctx.changed = True
    ctx.reason = (
        f"netplan config {path} is absent, will install"
        if current is None
        else f"netplan config {path} differs, will install"
    )
    spool = _spool_path(path)
    yield NetplanFileUploadCommand(content=content, dest=spool)
    yield NetplanFileInstallCommand(
        spool=spool, dest=path, mode=int(mode), user=user, group=group
    )
    if validate:
        ctx.reason += ", will validate with netplan generate"
        yield NetplanGenerateCommand()


async def absent(ctx: OpContext, path: str, **kwargs: Any) -> AsyncGenerator[Command]:
    """Ensure one netplan configuration file is removed.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str): The config file to delete.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    rm -f
    ```

    The ``rm -f`` when the file exists, nothing when it does not.

    Descriptor types yielded on changes: ``NetplanFileRemoveCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, netplan

        # Delete a stale drop-in (deleting under /etc needs root) -- pair it with
        # an apply request, since removing the file does not withdraw its effect
        # from the running stack.
        yield op(
            netplan.absent,
            name="Drop the old static-IP config",
            path="/etc/netplan/50-cloud-init.yaml",
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`NetplanFile`][reemote.modules.netplan.netplan.NetplanFile].
        Early-return gates skip yielding when ``current is None`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``NetplanFileRemoveCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # The proposal's removal half, gated by ``NetplanFile`` like ``sysctl.conf``'s
    # ``present=False`` arm (which is why there is no separate ``present`` flag on
    # ``config``). Whole-file removal stays an in-place ``rm -f`` -- the spool
    # pattern is for writing, not deleting. A file that exists but cannot be read
    # even elevated reports ``None`` from ``NetplanFile``, which reads as absent:
    # the residual case is a host whose escalation identity still cannot open the
    # path, and there the ``rm -f`` would fail too.
    current = await ctx.facts.get(NetplanFile, path)
    if current is None:
        ctx.reason = f"netplan config already absent ({path})"
        return
    ctx.changed = True
    ctx.reason = f"netplan config {path} present, will remove"
    yield NetplanFileRemoveCommand(path=path)


async def apply(
    ctx: OpContext,
    use_try: bool = False,
    timeout: int = 30,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Apply the netplan configuration on disk to the running network stack.

    Args:
        ctx (OpContext): Execution context for the operation.
        use_try (bool, optional): Run ``netplan try --timeout <timeout>`` instead of ``netplan apply``: the change rolls
            back automatically unless confirmed on the host (or via ``SIGUSR1``/``SIGINT`` from
            a second channel), which is the safe form when editing the interface
            carrying this SSH session. Defaults to False.
        timeout (int, optional): Seconds ``netplan try`` waits for confirmation. Defaults to
            30.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    netplan try --timeout <timeout>
    netplan apply
    netplan try
    ```

    The apply (or try) command, always -- the operation is stateless.

    Descriptor types yielded on changes: ``NetplanApplyCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.

    Examples:

        ```python
        from reemote import op, netplan

        # Activate the configuration on disk. Never self-gating: yield it as its
        # own request, after the config/absent requests it should follow.
        yield op(netplan.apply, name="Apply netplan configuration", sudo=True)

        # Risky change on the SSH-carrying interface: netplan try rolls back
        # after 90s unless the operator confirms it over a second channel.
        yield op(
            netplan.apply,
            name="Apply with a rollback window",
            use_try=True,
            timeout=90,
            sudo=True,
        )
        ```

    Note: Implementation details
        Descriptors are constructed in code order (``NetplanApplyCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # **Non-idempotent** by design, like ``dnf.makecache``: it reads no fact,
    # always reports a change and always runs, because "the stack already matches
    # the disk" is not cheap to observe (``netplan status`` is newer than the
    # generator and reports runtime state, not a hash of it). The proposal gated
    # the call on ``write_op.did_change()``, which pyinfra's imperative model can
    # ask for and a branch-free reemote deploy cannot: a same-deploy fact flip
    # between the prepare and apply phases trips the determinism guard. So
    # ``config`` never applies by itself -- yielding ``apply`` as its own request
    # right after the write is how a deploy expresses the same sequencing, and
    # the extra apply on an unchanged run is a harmless re-render.
    #
    # Applying (or trying) rewrites addresses, routes and name servers, so it
    # needs root: flag the request ``sudo=True``. An interface change on the
    # session's own path can still sever the connection -- prefer ``use_try`` and
    # a dry run first, and out-of-band console access for a remote box.
    if timeout <= 0:
        raise ValueError(f"netplan try timeout must be a positive integer, got {timeout}")

    ctx.changed = True
    ctx.reason = (
        f"netplan try (rollback after {timeout}s)"
        if use_try
        else "netplan apply"
    )
    yield NetplanApplyCommand(use_try=use_try, timeout=timeout)


__all__ = [
    "NetplanApplyCommand",
    "NetplanConfig",
    "NetplanFile",
    "NetplanFileInstallCommand",
    "NetplanFileRemoveCommand",
    "NetplanFileUploadCommand",
    "NetplanFiles",
    "NetplanGenerateCommand",
    "NetplanRenderer",
    "absent",
    "apply",
    "config",
]
