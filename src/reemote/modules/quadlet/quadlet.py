# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``quadlet`` module: facts and operations for Podman Quadlet units in one
# source.
#
# Podman Quadlet turns systemd-generator unit files (``.container``, ``.volume``,
# ``.network``, ``.pod``, ``.kube``, ``.image``, ``.build``) kept under a generator
# source directory -- ``/etc/containers/systemd`` rootful,
# ``~/.config/containers/systemd`` rootless -- into real systemd units, but only after
# ``systemctl daemon-reload`` runs the Quadlet generator.
#
# Like the ``systemd`` namespace, the facts read unprivileged (a generator binary and
# its source listing are world-readable, and ``systemctl show`` reports state to any
# user), so the ``sudo``/``su``/``doas`` flags select the write identity only, not the
# read -- except that ``QuadletLint`` accepts those flags, and ``validate``'s gate is
# flagged ``sudo=True``, because the dry-runned generator also walks the root-only
# ``/run/containers`` runtime root on the RedHat family ().

import hashlib
import io
import shlex
from collections.abc import AsyncGenerator, Iterable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Literal, TypedDict

from ...commands import Command, TransferCommand
from ...core import OpContext, OperationError
from ...hosts import CommandNotFoundError, Host

#: The Quadlet source-file suffixes the generator recognises. A managed file
#: name must carry exactly one of them.
QUADLET_SUFFIXES = (
    ".container",
    ".volume",
    ".network",
    ".pod",
    ".kube",
    ".image",
    ".build",
)

#: The default rootful generator source directory. Rootless Quadlet lives under
#: ``~/.config/containers/systemd`` instead; pass that ``path`` explicitly.
DEFAULT_SOURCE_PATH = "/etc/containers/systemd"

#: Candidate locations of the Quadlet systemd generator binary, in the order the
#: ``QuadletGeneratorPath`` fact probes them. Distributions ship it either as
#: ``podman-system-generator`` under a systemd generator root or as ``quadlet``
#: under a podman libexec/lib root.
_GENERATOR_CANDIDATES = (
    "/usr/lib/systemd/system-generators/podman-system-generator",
    "/usr/lib/systemd/system-generators/quadlet",
    "/usr/local/lib/systemd/system-generators/podman-system-generator",
    "/usr/libexec/podman/quadlet",
    "/usr/lib/podman/quadlet",
)


def _systemctl_base(user_mode: bool = False) -> str:
    """The ``systemctl`` base command for the requested manager scope.

    Args:
        user_mode (bool, optional): The ``user_mode`` parameter. Defaults to False.
    """
    return "systemctl --user" if user_mode else "systemctl"


class QuadletUnit(TypedDict):
    """One Quadlet source file's metadata -- name, suffix type, mtime epoch.

    Returned by [`QuadletUnits`][reemote.modules.quadlet.quadlet.QuadletUnits].

    Attributes:
        type (str): ``type`` field value.
        mtime (float): ``mtime`` field value.

    Note: Implementation details
        : The Quadlet type: the source suffix without its dot (``container``).

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    #: The Quadlet type: the source suffix without its dot (``container``).
    type: str
    #: The file's last-modified time as a float seconds-since-epoch, or ``0.0``
    #: when the host's ``stat`` cannot report it.
    mtime: float


class QuadletGeneratedUnit(TypedDict):
    """A generated systemd unit's load/active/boot state, as raw strings.

    A wider shape than ``dict[str, str]``: [`quadlet.service`][reemote.modules.quadlet.quadlet.service] reconciles both the
      running and the enabled state, so an ``ActiveState`` alone is not enough. Empty strings
      mean systemd reported nothing for that property (the common answer for a unit that
      has not been generated yet).

    Returned by [`QuadletGeneratedUnits`][reemote.modules.quadlet.quadlet.QuadletGeneratedUnits].

    Attributes:
        load (str): ``load`` field value.
        active (str): ``active`` field value.
        enabled (str): ``enabled`` field value.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    load: str
    active: str
    enabled: str


class QuadletLintEntry(TypedDict):
    """One line the Quadlet generator emitted while dry-running source files.

    Returned by [`QuadletLint`][reemote.modules.quadlet.quadlet.QuadletLint].

    Attributes:
        message (str): ``message`` field value.

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    message: str


def _render_quadlet_ini(sections: Sequence) -> str:
    """Render Quadlet ``[Section]``/``Key=Value`` text from nested tuples.

    ``sections`` is the hashable spelling [`quadlet.unit`][reemote.modules.quadlet.quadlet.unit] stores: a sequence of ``(section, options)``, each
      ``options`` a sequence of ``(key, value)``, each ``value`` a ``str`` or a sequence of ``str`` (a
      repeated key, as systemd and Quadlet allow). Order is preserved verbatim so the
      rendered text -- and the idempotence comparison -- is stable across the two deploy
      phases. A blank line separates sections; the file ends with exactly one trailing
      newline.

    Args:
        sections (Sequence): The ``sections`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    lines: list[str] = []
    for section, options in sections:
        if not isinstance(section, str) or not section:
            raise ValueError("each quadlet section must be a non-empty (name, options) pair")
        lines.append(f"[{section}]")
        for option in options:
            try:
                key, value = option
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"quadlet option {option!r} is not a (key, value) pair"
                ) from exc
            values = (value,) if isinstance(value, str) else tuple(value)
            if not values:
                raise ValueError(f"quadlet option {key!r} has no values")
            for item in values:
                lines.append(f"{key}={item}")
        lines.append("")
    return "\n".join(lines).strip() + "\n" if lines else ""


def _quadlet_target(path: str, name: str) -> str:
    """The full source path for a Quadlet unit file, validating its suffix.

    Args:
        path (str): The ``path`` parameter.
        name (str): The ``name`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if not name.endswith(QUADLET_SUFFIXES):
        raise ValueError(
            f"quadlet unit name {name!r} must end with one of {QUADLET_SUFFIXES}"
        )
    return str(PurePosixPath(path) / name)


def _spool_path(dest: str) -> str:
    """The deterministic ``/tmp`` spool path the ``unit`` operation uploads to.

    The same sha1-derived-per-destination scheme the ``systemd`` file operations use: the
      name is a pure function of the managed path, so it stays identical across the
      prepare and apply phases (a per-materialization temp name would diverge and trip
      the determinism guard) while two different unit files get two different spools,
      and the elevated install ``rm -rf``s the whole spool directory so no leftover lands
      in ``/tmp``.

    Args:
        dest (str): The ``dest`` parameter.
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-quadlet-{digest}/quadlet.conf"


def _ensure_mode_int(mode: str | int | None) -> int | str | None:
    """Normalise an octal-digit mode spelling to the canonical digit int.

    ``750``, ``"750"``, ``"0750"`` and ``"0o750"`` all mean ``rwxr-x---``; an integer is read as its
      octal *digit representation* (``750`` is the digits, not decimal
      seven-hundred-fifty). A symbolic mode (``"u+r"``) and ``None`` pass through
      unchanged, exactly as ``files`` normalises its own modes -- the [`quadlet.directory`][reemote.modules.quadlet.quadlet.directory] operation
      keeps the same vocabulary rather than importing the ``files`` helper (the
      zero-cross-module-import invariant).

    Args:
        mode (str | int | None): The ``mode`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    if mode is None or isinstance(mode, bool):
        return mode
    if isinstance(mode, int):
        digits = str(mode)
    else:
        digits = str(mode).strip().lower().removeprefix("0o")
        if not digits.isdigit():
            return mode  # symbolic; rendered verbatim
    if any(c not in "01234567" for c in digits):
        raise ValueError(
            f"invalid quadlet mode {mode!r}: expected octal digits 0-7 "
            "(eg 755, '0755' or '0o755')"
        )
    return int(digits) if digits else None


def _modes_match(stored: str | int, desired: str | int) -> bool:
    """Whether a directory's on-disk mode already satisfies the request.

    ``stored`` is what ``_QuadletDirectory`` read (``stat -c %a``'s octal string, the SimulatedHost seam's
      octal-digit int, or an empty string when the host could not report it). An unknown
      stored mode is treated as a match so a converged run on a host that cannot ``stat``
      does not churn, while a symbolic requested mode never matches (it cannot be
      compared to an octal read), so it re-runs the ``chmod`` on every materialization --
      the [`files.directory`][reemote.modules.files.files.directory] behaviour kept.

    Args:
        stored (str | int): The ``stored`` parameter.
        desired (str | int): The ``desired`` parameter.
    """
    want = _ensure_mode_int(desired)
    if isinstance(want, str):
        return False
    if not str(stored).strip():
        return True
    return _ensure_mode_int(stored) == want


def _owners_match(stored: str, desired: str | None) -> bool:
    """Whether a directory's owner/group name already satisfies the request.

    An unset (``None``) request always matches; an unreadable stored name (the empty
      string ``_QuadletDirectory`` falls back to) matches too, for the same no-churn reason as
      ``_modes_match``.

    Args:
        stored (str): The ``stored`` parameter.
        desired (str | None): The ``desired`` parameter.
    """
    if desired is None or not stored:
        return True
    return stored == desired


def _generated_service_name(filename: str) -> str:
    """The systemd unit name Quadlet generates for one source file.

    Quadlet names the generated service unit after the source file: a ``.container`` and a
      ``.kube`` file generate ``<base>.service``, a ``.pod`` file generates ``<base>-pod.service``, and an
      ``.image``/``.volume``/``.network``/``.build`` file generates ``<base>-<type>.service`` (``data.volume`` -> ``data-volume.service``).
      This is what lets [`quadlet.service`][reemote.modules.quadlet.quadlet.service] be handed either the source file name or the
      already-generated systemd unit name .

    Args:
        filename (str): The ``filename`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    base, sep, ext = filename.rpartition(".")
    if not sep or not base:
        raise ValueError(f"cannot derive a generated unit name from {filename!r}")
    if ext in ("container", "kube"):
        return f"{base}.service"
    if ext == "pod":
        return f"{base}-pod.service"
    return f"{base}-{ext}.service"


# --- Private idempotence facts -----------------------------------------------


class _QuadletConfFile:
    """The current content of one Quadlet source file, or None when absent.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Target-host path of the Quadlet source file to read. | <em>required</em> |

    A private, in-namespace stand-in for [`files.FileContents`][reemote.modules.files.files.FileContents] (the zero-cross-module-import
      invariant forbids importing it): ``unit``/``prune`` compare the text they would write
      against what is on disk. It reads the same ``remote_files`` seam [`files.FileContents`][reemote.modules.files.files.FileContents] does, so a
      simulated write reads back here, and on the real transport runs the same
      marker-then-``cat`` probe so an existing-but-empty file stays distinct from a
      missing one (None). Not exported -- an idempotence helper, not part of the public
      fact surface.

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
    """

    MARKER = "#reemote-quadlet-conf"

    @classmethod
    def command(cls, path: str) -> str:
        quoted = shlex.quote(path)
        return f"test -e {quoted} && {{ printf '{cls.MARKER}\\n'; cat -- {quoted}; }}"

    @classmethod
    async def process(cls, host: Host, path: str) -> str | None:
        remote_files = getattr(host, "remote_files", None)
        if remote_files is not None:
            data = remote_files.get(path)
            return data.decode("utf-8") if data is not None else None
        stdout = await host.run_shell(cls.command(path))
        prefix = f"{cls.MARKER}\n"
        if not stdout.startswith(prefix):
            return None
        return stdout[len(prefix) :]


class _QuadletDirectory:
    """Whether one directory exists, its mode and owner, or None when absent.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Target-host path of the directory whose existence, mode and owner are probed. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    The private companion ``directory`` reconciles against: a plain ``test -d``/``stat`` probe
      against the shared ``directory_stats`` seam (a simulated ``mkdir`` lands here) or the real
      transport. The seam row is the ``{"mode": int, "user": str, "group": str}`` dict [`files.directory`][reemote.modules.files.files.directory] writes, so the same mode/owner
      comparison the ``Directory`` fact feeds works here.

    Reading under elevation matters when the directory lives beneath a private
    home (a rootless ``/home/<user>/.config/containers/systemd`` under a
    0700/0750 home): an unprivileged login probe cannot traverse the parent,
    sees the directory as absent on every pass, and never converges. The probe
    is a plain compound command when unprivileged, and only the elevated path
    wraps it in ``sh -c`` for the transport's escalators. Not exported.

    **Returns:**

    `dict[str, ```Any```]` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """

    @classmethod
    def command(cls, path: str, *, elevated: bool = False) -> str:
        quoted = shlex.quote(path)
        inner = (
            f"if [ -d {quoted} ]; then "
            f"printf 'exists\\n'; stat -c '%a %U %G' {quoted} 2>/dev/null || true; "
            f"fi"
        )
        if not elevated:
            return inner
        # The transport's ``_build_sudo_command``/``_build_su_command``/
        # ``_build_doas_command`` append the payload as one bare token, so the
        # elevated compound probe self-wraps in ``sh -c`` and arrives intact.
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    async def process(
        cls,
        host: Host,
        path: str,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> dict[str, Any] | None:
        directory_stats = getattr(host, "directory_stats", None)
        if directory_stats is not None:
            row = directory_stats.get(path)
            if row is None or row is False:
                return None
            # A dict row (or ``True``) means the seam considers the path a
            # directory; project its octal mode and owner names when present.
            if not isinstance(row, dict):
                return {"mode": "", "owner": "", "group": ""}
            mode = row.get("mode")
            return {
                "mode": str(mode) if mode is not None else "",
                "owner": str(row.get("user") or ""),
                "group": str(row.get("group") or ""),
            }
        if sudo or su or doas:
            stdout = await host.run_shell_privileged(
                cls.command(path, elevated=True), sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(cls.command(path))
        lines = stdout.splitlines()
        if not lines or lines[0].strip() != "exists":
            return None
        parts = lines[1].split() if len(lines) > 1 else []
        return {
            "mode": parts[0] if parts else "",
            "owner": parts[1] if len(parts) > 1 else "",
            "group": parts[2] if len(parts) > 2 else "",
        }


# --- Facts -------------------------------------------------------------------


class QuadletGeneratorPath:
    """The located Quadlet systemd generator binary, or None when absent.

    Probes the candidate generator paths and reports the first executable one, which
      is what confirms the host supports Quadlet and what ``validate`` runs for a dry-run.

    **Commands:**

    ```bash
    for p in <candidates>; do [ -x "$p" ] && { printf '%s\\n' "$p"; break; }; done
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses ``run_shell`` transport. On ``SimulatedHost`` it reads the ``quadlet_generator_path`` state store,
          deep-copying simulated values before returning. ``parse`` works by returning
          ``None`` when input is empty or unmatched.
    """

    SEAM = "quadlet_generator_path"
    # The candidate probe is built from ``_GENERATOR_CANDIDATES``; each path is
    # shell-quoted so a distribution spelling with a metacharacter stays data.
    COMMAND = (
        "for p in "
        + " ".join(shlex.quote(c) for c in _GENERATOR_CANDIDATES)
        + '; do [ -x "$p" ] && { printf \'%s\\n\' "$p"; break; }; done; true'
    )

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        """The first non-empty probe line, or None when no candidate exists.

        """
        for line in output:
            stripped = line.strip()
            if stripped:
                return stripped
        return None

    @classmethod
    async def process(cls, host: Host) -> str | None:
        seam = getattr(host, cls.SEAM, None)
        if seam is not None:
            # The seam defaults to the canonical Debian/Ubuntu generator path in
            # the simulator (an unseeded host has Quadlet installed), so the
            # seam-first read never falls to the shell; an explicit "" is the
            # "no generator" answer, projected to None as the parser maps empty
            # stdout.
            return seam or None
        stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class QuadletUnits:
    """Quadlet source files in a directory, mapped name -> type and mtime.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Directory whose Quadlet source files are listed; defaults to `/etc/containers/systemd`. | `'/etc/containers/systemd'` |

    **Commands:**

    ```bash
    for f in <path>/*.container ...; do [ -f "$f" ] && printf '%s\\t%s\\t%s\\n' \\
        "${f##*/}" "${f##*.}" "$(stat -c %Y "$f")"; done
    ```

    **Returns:**

    ``dict[str, QuadletUnit]``

    ::: reemote.modules.quadlet.quadlet.QuadletUnit
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses ``run_shell`` transport. On ``SimulatedHost`` it reads the ``quadlet_units`` state store,
          deep-copying simulated values before returning.
    """

    SEAM = "quadlet_units"

    @classmethod
    def command(cls, path: str = DEFAULT_SOURCE_PATH) -> str:
        quoted = shlex.quote(path)
        patterns = " ".join(f"{quoted}/*{suffix}" for suffix in QUADLET_SUFFIXES)
        return (
            f"for f in {patterns}; do [ -f \"$f\" ] || continue; "
            f"printf '%s\\t%s\\t%s\\n' \"${{f##*/}}\" \"${{f##*.}}\" "
            f"\"$(stat -c %Y \"$f\" 2>/dev/null || echo 0)\"; done; true"
        )

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, QuadletUnit]:
        units: dict[str, QuadletUnit] = {}
        for line in output:
            if not line.strip():
                continue
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            name, unit_type = parts[0], parts[1]
            try:
                mtime = float(parts[2])
            except (IndexError, ValueError):
                mtime = 0.0
            units[name] = {"type": unit_type, "mtime": mtime}
        return units

    @classmethod
    async def process(cls, host: Host, path: str = DEFAULT_SOURCE_PATH) -> dict[str, QuadletUnit]:
        seam = getattr(host, cls.SEAM, None)
        if seam is not None:
            return {name: dict(entry) for name, entry in seam.items()}  # type: ignore[attr-defined]
        stdout = await host.run_shell(cls.command(path))
        return cls.parse(stdout.splitlines())


class QuadletGeneratedUnits:
    """The systemd state of units generated from Quadlet source files.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `units` | `Sequence[str]` | Generated unit names to query with `systemctl show`; an empty sequence returns an empty mapping without issuing a command. | `()` |
    | `user_mode` | `bool` | Query the per-user manager (`systemctl --user`) instead of the system manager. | `False` |

    Runs one ``systemctl show`` over the requested generated unit names and parses the
      blank-line-separated per-unit blocks into their ``LoadState``, ``ActiveState`` and ``UnitFileState``. A
      unit the manager has never generated is reported with an empty record (systemd
      answers ``not-found``).

    **Commands:**

    ```bash
    systemctl show -p Id -p LoadState -p ActiveState -p UnitFileState -- <units>
    systemctl --user show -p Id ...                # flagged user_mode
    ```

    **Returns:**

    ``dict[str, QuadletGeneratedUnit]``

    ::: reemote.modules.quadlet.quadlet.QuadletGeneratedUnit
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses ``run_shell`` transport. On ``SimulatedHost`` it reads the ``quadlet_generated_units`` state store,
          deep-copying simulated values before returning.
    """

    SEAM = "quadlet_generated_units"
    _PROPERTIES = ("LoadState", "ActiveState", "UnitFileState")

    @classmethod
    def command(cls, units: Sequence[str], user_mode: bool = False) -> str:
        base = _systemctl_base(user_mode)
        props = " ".join(f"-p {name}" for name in ("Id", *cls._PROPERTIES))
        joined = " ".join(shlex.quote(unit) for unit in units)
        return f"{base} show {props} -- {joined}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, QuadletGeneratedUnit]:
        result: dict[str, QuadletGeneratedUnit] = {}
        block: dict[str, str] = {}

        def flush() -> None:
            if not block:
                return
            unit_id = block.get("Id")
            if unit_id:
                result[unit_id] = {
                    "load": block.get("LoadState", ""),
                    "active": block.get("ActiveState", ""),
                    "enabled": block.get("UnitFileState", ""),
                }
            block.clear()

        for line in output:
            stripped = line.strip()
            if not stripped:
                flush()
                continue
            key, sep, value = stripped.partition("=")
            if sep:
                block[key] = value
        flush()
        return result

    @classmethod
    async def process(
        cls, host: Host, units: Sequence[str] = (), user_mode: bool = False
    ) -> dict[str, QuadletGeneratedUnit]:
        seam = getattr(host, cls.SEAM, None)
        if seam is not None:
            wanted = set(units)
            return {
                name: dict(entry)  # type: ignore[attr-defined]
                for name, entry in seam.items()  # type: ignore[union-attr]
                if not wanted or name in wanted
            }
        if not units:
            return {}
        stdout = await host.run_shell(cls.command(units, user_mode))
        return cls.parse(stdout.splitlines())


class QuadletLint:
    """Errors the Quadlet generator reports when dry-running a source directory.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    Runs the located generator against a throwaway output directory and collects every
      line it writes to stderr -- an unknown option, a bad section, a malformed value.
      An empty list means the source files generated cleanly; an absent generator also
      reads as the empty list (there is nothing to report).

    An elevated read dry-runs as root: the generator scans every standard
    Quadlet source root, which includes the ``/run/containers/systemd`` runtime
    directory, and where its parent ``/run/containers`` is root-only -- the
    normal state on the RedHat family -- a login-user run exits non-zero and
    prints ``open /run/containers/systemd: permission denied`` lines that this
    fact has no way to tell apart from a real diagnostic. The elevated run is
    silent on those hosts, so a lint read meant to answer whether the tree is
    clean is an elevated one.

    **Commands:**

    ```bash
    sh -c 'gen=<probe>; out=$(mktemp -d); "$gen" "$out" "$out" "$out" 2>&1 1>/dev/null; rm -rf "$out"'
    sudo sh -c '<the same pipeline>'    # flagged sudo/su/doas
    ```

    **Returns:**

    ``list[QuadletLintEntry]``

    ::: reemote.modules.quadlet.quadlet.QuadletLintEntry
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Transport uses privileged result transport with explicit exit-127 handling. On
          ``SimulatedHost`` it reads the ``quadlet_lint`` state store (``elevated_quadlet_lint`` when elevated), deep-copying
          simulated values before returning.
    """

    SEAM = "quadlet_lint"

    @classmethod
    def command(cls) -> str:
        probe = (
            "for p in "
            + " ".join(shlex.quote(c) for c in _GENERATOR_CANDIDATES)
            + '; do [ -x "$p" ] && { printf \'%s\' "$p"; break; }; done'
        )
        inner = (
            f"gen=$({probe}); [ -n \"$gen\" ] || exit 0; "
            f"out=$(mktemp -d 2>/dev/null) || out=/tmp/reemote-quadlet-lint.$$; "
            f"\"$gen\" \"$out\" \"$out\" \"$out\" 2>&1 1>/dev/null; rc=$?; "
            f"rm -rf \"$out\"; exit $rc"
        )
        # The dry-run is a compound script, so it self-wraps in ``sh -c``: the
        # transport's ``_build_sudo_command``/``_build_doas_command`` append the
        # payload as one bare token, and an unwrapped chain would be split.
        return f"sh -c {shlex.quote(inner)}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[QuadletLintEntry]:
        return [
            {"message": line.rstrip("\n")} for line in output if line.strip()
        ]

    @classmethod
    async def process(
        cls, host: Host, sudo: bool = False, su: bool = False, doas: bool = False
    ) -> list[QuadletLintEntry]:
        elevated = sudo or su or doas
        seam = f"elevated_{cls.SEAM}" if elevated else cls.SEAM
        entries = getattr(host, seam, None)
        if entries is not None:
            return [dict(entry) for entry in entries]  # type: ignore[attr-defined]
        command = cls.command()
        if elevated:
            # The generator's own exit status is part of the answer, not a
            # failure of the read: a non-zero exit that printed diagnostics is
            # exactly what a lint run looks for, so take the raw result and let
            # only 127 mean "no generator binary here".
            result = await host.run_shell_privileged_result(
                command, sudo=sudo, su=su, doas=doas
            )
            if result.exit_status == 127:
                raise CommandNotFoundError(
                    host.name, command, result.exit_status, result.stderr
                )
            stdout = result.stdout or ""
        else:
            stdout = await host.run_shell(command)
        return cls.parse(stdout.splitlines())


class UserLingerEnabled:
    """Whether a user's systemd linger is enabled (rootless survival across logout).

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `user` | `str` | User name whose systemd linger state is queried. | <em>required</em> |

    A rootless Quadlet service runs in the user's ``systemd --user`` manager, which is torn down
      at logout unless lingering is enabled; ``loginctl show-user -p Linger`` answers that. The check runs for
      the given user name.

    **Commands:**

    ```bash
    loginctl show-user <user> -p Linger --value
    ```

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses ``run_shell`` transport. On ``SimulatedHost`` it reads the ``quadlet_linger`` state store,
          deep-copying simulated values before returning.
    """

    SEAM = "quadlet_linger"
    COMMAND_PREFIX = "loginctl show-user"

    @classmethod
    def command(cls, user: str) -> str:
        return f"{cls.COMMAND_PREFIX} {shlex.quote(user)} -p Linger --value"

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        for line in output:
            if line.strip().lower() == "yes":
                return True
        return False

    @classmethod
    async def process(cls, host: Host, user: str) -> bool:
        linger = getattr(host, cls.SEAM, None)
        if linger is not None:
            return user in linger  # type: ignore[operator]
        stdout = await host.run_shell(cls.command(user))
        return cls.parse(stdout.splitlines())


# --- Command descriptors -----------------------------------------------------


@dataclass(frozen=True)
class QuadletFileUploadCommand(TransferCommand):
    """Spool Quadlet source content to a ``/tmp`` path on the target.

    The write half of ``unit``'s create/update direction and a *non-shell* descriptor:
      it copies the rendered text over the connection's scp channel via ``Host.upload_file`` rather
      than running shell text, so it has no ``shell()`` and its loggable form is the ``__str__``
      rendering ``command_shell`` falls back to. The content is a plain ``str`` (hashable,
      identical across phases), wrapped in a fresh ``io.BytesIO`` only at transfer time. Like
      the ``systemd`` upload it rides as the login user (transfers never elevate), which is
      why the spool lives in world-writable ``/tmp`` rather than the root-owned generator
      directory.

    Yielded by [`unit`][reemote.modules.quadlet.quadlet.unit] when a change is planned.

    Dataclass fields: ``content``, ``dest``.
    """

    content: str  # the rendered Quadlet text the operation writes
    dest: str  # spool path on the target host

    def __str__(self) -> str:
        return f"scp <quadlet unit> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        # scp creates no parent directory, so mkdir -p the sha1-derived spool
        # dir first; the copy itself is unprivileged (/tmp is world-writable).
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class QuadletFileInstallCommand(Command):
    """Install the spooled Quadlet file ``0644``, then remove the spool dir.

    The elevated half of ``unit``'s write: ``mkdir -p`` the (possibly absent) source
      directory, ``cp`` the spool over the target, ``chmod 0644`` and ``rm -rf`` the whole
      sha1-derived ``/tmp`` spool directory. The whole sequence is wrapped in ``sh -c`` so
      the request's ``sudo`` elevates every step, not just the first -- the ``SystemdFileInstallCommand``
      pattern. All paths are shell-quoted.

    Yielded by [`unit`][reemote.modules.quadlet.quadlet.unit] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``dest``.
    """

    spool: str  # where QuadletFileUploadCommand wrote the content
    dest: str  # the generator-directory Quadlet path

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        dest = shlex.quote(self.dest)
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        inner = (
            f"mkdir -p {parent} && cp {spool} {dest} && "
            f"chmod 0644 {dest} && rm -rf {spool_dir}"
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class QuadletFileRemoveCommand(Command):
    """``rm -f <path>``: delete one Quadlet source file.

    The removal ``unit`` (``present=False``) and ``prune`` yield, only when the file is present.
      ``rm -f`` tolerates an absent path; deleting under ``/etc/containers/systemd`` needs root, so flag the
      request ``sudo=True``. The path is shell-quoted.

    Yielded by [`unit`][reemote.modules.quadlet.quadlet.unit] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return f"rm -f {shlex.quote(self.path)}"


@dataclass(frozen=True)
class QuadletDirectoryCommand(Command):
    """``mkdir -p`` a Quadlet source directory, optionally chmod/chown it.

    ``directory``'s create/update mutation, wrapped in ``sh -c`` so one request elevation
      covers the whole chain. Only the mode and ownership the operation found wanting
      are appended (``mode``/``owner``/``group`` are passed as the caller spelled them, or
      ``None`` to skip that step). Paths and the owner spec are shell-quoted; the mode is
      a bare octal token.

    Yielded by [`directory`][reemote.modules.quadlet.quadlet.directory] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``, ``mode``, ``owner``, ``group``.
    """

    path: str
    mode: str | None = None
    owner: str | None = None
    group: str | None = None

    def shell(self) -> str:
        quoted = shlex.quote(self.path)
        steps = [f"mkdir -p {quoted}"]
        if self.mode:
            steps.append(f"chmod {shlex.quote(str(self.mode))} {quoted}")
        if self.owner or self.group:
            if self.owner and self.group:
                spec = f"{self.owner}:{self.group}"
            elif self.owner:
                spec = self.owner
            else:
                spec = f":{self.group}"
            steps.append(f"chown {shlex.quote(spec)} {quoted}")
        return f"sh -c {shlex.quote(' && '.join(steps))}"


@dataclass(frozen=True)
class QuadletRemoveTreeCommand(Command):
    """``rm -rf <path>``: delete a Quadlet source directory and its contents.

    ``directory(present=False)``'s mutation, only when the path is present as a directory. Removing under
      ``/etc`` needs root, so flag the request ``sudo=True``. The path is shell-quoted.

    Yielded by [`directory`][reemote.modules.quadlet.quadlet.directory] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return f"rm -rf {shlex.quote(self.path)}"


@dataclass(frozen=True)
class QuadletSystemctlCommand(Command):
    """One ``systemctl`` invocation scoped to Quadlet's rootful/user manager.

    Quadlet's own systemctl descriptor rather than ``systemd``'s (the zero-cross-
      module-import invariant): it renders only the verbs ``unit``/``service`` actually emit
      -- ``daemon-reload`` (no unit), ``start``, ``stop``, ``restart``, ``reload``, ``enable``, ``disable`` --
      against either ``systemctl`` or ``systemctl --user`` for a rootless Quadlet. ``no_block`` adds
      ``--no-block``. The unit is shell-quoted; a daemon-reload passes no unit.

    Yielded by [`unit`][reemote.modules.quadlet.quadlet.unit] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``unit``, ``user_mode``, ``no_block``.
    """

    action: str
    unit: str | None = None
    user_mode: bool = False
    no_block: bool = False

    def shell(self) -> str:
        parts = [_systemctl_base(self.user_mode)]
        if self.no_block:
            parts.append("--no-block")
        parts.append(self.action)
        if self.unit is not None:
            parts.append(shlex.quote(self.unit))
        return " ".join(parts)


@dataclass(frozen=True)
class QuadletValidateCommand(Command):
    """Dry-run the Quadlet generator and fail on any diagnostic when strict.

    ``validate``'s check: it locates the generator (the same candidate probe the [`QuadletGeneratorPath`][reemote.modules.quadlet.quadlet.QuadletGeneratorPath]
      fact runs), runs it into a throwaway output directory capturing only stderr, and
      -- when ``strict`` -- exits non-zero if the generator reported anything or failed
      itself, so broken Quadlet syntax aborts the deploy before a ``daemon-reload``. With ``strict=False``
      the diagnostics are printed to stderr but the command succeeds. The whole sequence
      is wrapped in ``sh -c``, so one request elevation covers every step -- and one is
      needed: the generator also scans the ``/run/containers/systemd`` runtime root, whose parent ``/run/containers`` is
      root-only on the RedHat family, so a login-user ``strict`` run reports
      permission-denied lines as if they were Quadlet diagnostics and fails a clean tree. Flag the request ``sudo=True``.

    Yielded by [`validate`][reemote.modules.quadlet.quadlet.validate] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``strict``.
    """

    strict: bool = True

    def shell(self) -> str:
        probe = (
            "for p in "
            + " ".join(shlex.quote(c) for c in _GENERATOR_CANDIDATES)
            + '; do [ -x "$p" ] && { printf \'%s\' "$p"; break; }; done'
        )
        head = (
            "gen=$(" + probe + '); [ -n "$gen" ] '
            + "|| { echo 'quadlet: generator not found' >&2; exit 1; }; "
            + "out=$(mktemp -d 2>/dev/null) || out=/tmp/reemote-quadlet-validate.$$; "
            + 'err=$("$gen" "$out" "$out" "$out" 2>&1 1>/dev/null); rc=$?; '
            + 'rm -rf "$out"; '
        )
        if self.strict:
            tail = (
                'if [ "$rc" -ne 0 ] || [ -n "$err" ]; then '
                "printf '%s\\n' \"$err\" >&2; exit 1; fi"
            )
        else:
            tail = '[ -n "$err" ] && printf \'%s\\n\' "$err" >&2; exit 0'
        return f"sh -c {shlex.quote(head + tail)}"


# --- Operations --------------------------------------------------------------


async def unit(
    ctx: OpContext,
    filename: str,
    sections: Sequence | None = None,
    path: str = DEFAULT_SOURCE_PATH,
    present: bool = True,
    daemon_reload: bool = True,
    user_mode: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create, update or remove a Podman Quadlet unit file.

    Args:
        ctx (OpContext): Execution context for the operation.
        filename (str): The Quadlet file's name; it must end with one of ``QUADLET_SUFFIXES``
            (``web.container``, ``data.volume``, ...). It is spelled ``filename`` because ``op()`` reserves ``name`` for the request label.
        sections (Sequence | None, optional): The unit's desired content as the
            hashable nested-tuple spelling ``[(section, [(key, value), ...]), ...]`` -- each ``value`` a ``str`` or a tuple
            of ``str`` for a repeated key. Required when ``present=True``. A ``dict`` is accepted
            by the renderer but rejected by ``op()`` (request arguments must hash), hence
            the tuple form. Defaults to None.
        path (str, optional): The generator source directory. Defaults to ``DEFAULT_SOURCE_PATH``
            (``/etc/containers/systemd``); pass ``~/.config/containers/systemd`` for a rootless Quadlet. Defaults to
            DEFAULT_SOURCE_PATH.
        present (bool, optional): Whether the file should exist. Defaults to True.
        daemon_reload (bool, optional): Reload the systemd daemon after a
            write/removal so the generator re-runs. Defaults to True.
        user_mode (bool, optional): Reload the per-user manager (``systemctl --user daemon-reload``) for a
            rootless Quadlet. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    systemctl --user daemon-reload
    ```

    The spool transfer + elevated install (then daemon-reload) when the rendered
      content differs, or a removal (then daemon-reload) when ``present=False`` and the file
      exists.

    Descriptor types yielded on changes: ``QuadletFileUploadCommand``, ``QuadletFileInstallCommand``, ``QuadletFileRemoveCommand``, ``QuadletSystemctlCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, quadlet

        # Render and install nginx.container under /etc/containers/systemd,
        # spooled to /tmp over scp then installed 0644, and daemon-reload.
        # sections is a nested tuple of (name, options) / (key, value) pairs.
        yield op(
            quadlet.unit,
            name="Install the nginx quadlet",
            filename="nginx.container",
            sections=(
                (
                    "Container",
                    (
                        ("Image", "docker.io/library/nginx:alpine"),
                        ("PublishPort", "8080:80"),
                    ),
                ),
                ("Service", (("Restart", "always"),)),
            ),
            sudo=True,
        )

        # A rootless quadlet under the user's config tree, reloading the
        # user manager (no escalation -- the per-user manager runs as the user)
        yield op(
            quadlet.unit,
            name="Install a rootless syncthing quadlet",
            filename="syncthing.container",
            sections=(("Container", (("Image", "syncthing/syncthing"),)),),
            path="/home/kim/.config/containers/systemd",
            user_mode=True,
        )

        # Remove the unit file again -- rm -f plus a daemon-reload
        yield op(
            quadlet.unit,
            name="Drop the nginx quadlet",
            filename="nginx.container",
            present=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_QuadletConfFile``.
        Early-return gates skip yielding when ``not present`` or ``current == content`` or ``current is None`` holds,
          leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``QuadletFileUploadCommand`` then ``QuadletFileInstallCommand`` then ``QuadletFileRemoveCommand``
          then ``QuadletSystemctlCommand``) and their ``shell()``/``transfer()`` methods render command lines when the
          driver materializes the plan, so value validation inside ``shell()`` fires at
          render time. Requests elevate command execution with ``sudo``/``su``/``doas``
          while transfers stay unprivileged.
    """

    # Idempotent through the private ``_QuadletConfFile`` content fact (the
    # zero-cross-module-import invariant forbids reusing ``files``): write only
    # when the rendered text differs from what is on disk, remove only when the
    # file exists. ``sections`` is the hashable nested-tuple spelling (a ``dict``
    # cannot key an ``OperationRequest``), rendered by ``_render_quadlet_ini``.
    # A write yields the ``QuadletFileUploadCommand`` spool + the elevated
    # ``QuadletFileInstallCommand`` (the ``systemd.dropin`` pattern), then a
    # ``QuadletSystemctlCommand`` daemon-reload so the generator re-runs -- the
    # whole point of a Quadlet change. The content fact reads unprivileged; the
    # request ``sudo=True`` selects the write identity only (``QuadletLint`` and
    # ``_QuadletDirectory`` take the flags on the read side).
    target = _quadlet_target(path, filename)
    reload_scope = {"user_mode": user_mode}
    current = await ctx.facts.get(_QuadletConfFile, target)

    if not present:
        if current is None:
            ctx.reason = f"quadlet unit already absent ({target})"
            return
        ctx.changed = True
        ctx.reason = f"quadlet unit {target} present, will remove"
        yield QuadletFileRemoveCommand(path=target)
        if daemon_reload:
            yield QuadletSystemctlCommand(action="daemon-reload", **reload_scope)
        return

    if not sections:
        raise ValueError("`sections` is required when present=True")

    content = _render_quadlet_ini(sections)
    if current == content:
        ctx.reason = f"quadlet unit already up to date ({target})"
        return

    ctx.changed = True
    ctx.reason = f"quadlet unit {target} missing or differs from the desired sections"
    spool = _spool_path(target)
    yield QuadletFileUploadCommand(content=content, dest=spool)
    yield QuadletFileInstallCommand(spool=spool, dest=target)
    if daemon_reload:
        yield QuadletSystemctlCommand(action="daemon-reload", **reload_scope)


async def directory(
    ctx: OpContext,
    path: str,
    mode: str = "0755",
    owner: str | None = None,
    group: str | None = None,
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure a Quadlet generator source directory exists with the given mode.

    The existence/mode/owner probe rides the request's escalation flags, so a flagged
      request reads the directory as the same identity it will write as; an unprivileged
      probe cannot traverse a private home parent (a rootless ``/home/<user>/.config/containers/systemd``) and would never
      converge.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str): The directory to manage (``/etc/containers/systemd`` rootful, ``~/.config/containers/systemd`` rootless, or
            ``/etc/containers/systemd/users/<uid>``).
        mode (str, optional): The directory's octal mode. Defaults to '0755'.
        owner (str | None, optional): The owning user; ``None`` leaves it. Only
            applied when the directory is (re)created or its owner differs. Defaults to None.
        group (str | None, optional): The owning group; ``None`` leaves it. Defaults
            to None.
        present (bool, optional): Whether the directory should exist. When ``False``
            and it exists, the whole tree is removed. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    A single ``QuadletDirectoryCommand`` (mkdir -p + optional chmod/chown) when the directory is absent or
      differs, or a ``QuadletRemoveTreeCommand`` when ``present=False`` and it exists.

    Descriptor types yielded on changes: ``QuadletRemoveTreeCommand``, ``QuadletDirectoryCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, quadlet

        # Prepare a per-user Quadlet tree owned by the login user
        yield op(
            quadlet.directory,
            name="Prepare the user's quadlet directory",
            path="/home/kim/.config/containers/systemd",
            mode="0755",
            owner="kim",
            group="kim",
        )

        # Ensure the rootful generator directory exists 0755 (writing /etc needs root)
        yield op(
            quadlet.directory,
            name="Ensure the rootful quadlet dir",
            path="/etc/containers/systemd",
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``_QuadletDirectory``.
        Early-return gates skip yielding when ``not present`` or ``info is None`` holds, leaving
          ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``QuadletRemoveTreeCommand`` then ``QuadletDirectoryCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # Idempotent through the private ``_QuadletDirectory`` fact: create only
    # when the path is absent, re-apply only when the mode/owner it reports
    # differs from the request. Ownership is confirmed from ``stat``'s names, so a
    # host that cannot report a name (empty) is left alone rather than churned.
    # The read takes the request's escalation flags so it probes as the same
    # identity the write will use: a rootless tree under a private home is
    # untraversable to the login user, and an unprivileged probe would report
    # it absent on every pass (creating/chowning under /etc needs root too).
    info = await ctx.facts.get(
        _QuadletDirectory, path, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )

    if not present:
        if info is None:
            ctx.reason = f"quadlet directory already absent ({path})"
            return
        ctx.changed = True
        ctx.reason = f"quadlet directory {path} present, will remove"
        yield QuadletRemoveTreeCommand(path=path)
        return

    if info is None:
        ctx.changed = True
        ctx.reason = f"quadlet directory {path} absent, will create"
        yield QuadletDirectoryCommand(path=path, mode=mode, owner=owner, group=group)
        return

    need_mode = not _modes_match(info.get("mode", ""), mode)
    need_owner = not _owners_match(info.get("owner", ""), owner)
    need_group = not _owners_match(info.get("group", ""), group)
    if need_mode or need_owner or need_group:
        ctx.changed = True
        fixes: list[str] = []
        if need_mode:
            fixes.append("mode")
        if need_owner or need_group:
            fixes.append("ownership")
        ctx.reason = f"quadlet directory {path} needs {'/'.join(fixes)}, will update"
        yield QuadletDirectoryCommand(
            path=path,
            mode=mode if need_mode else None,
            owner=owner if need_owner else None,
            group=group if need_group else None,
        )
    else:
        ctx.reason = f"quadlet directory already up to date ({path})"


async def validate(
    ctx: OpContext,
    path: str = DEFAULT_SOURCE_PATH,
    strict: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Dry-run the Quadlet generator so broken syntax fails before a reload.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str, optional): The Quadlet source directory named in the plan line
            and reported when the generator is missing. The generator itself scans the
            host's standard Quadlet roots. Defaults to DEFAULT_SOURCE_PATH.
        strict (bool, optional): When True, any generator diagnostic (or a non-zero
            generator exit) fails the command; when False the diagnostics are printed
            but the command succeeds. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    A single ``QuadletValidateCommand`` (the generator dry-run). Never changes host state, so ``ctx.changed``
      stays False. Flag the request ``sudo=True``: the dry-run also scans the root-only
      ``/run/containers`` runtime root on the RedHat family, where an unprivileged ``strict`` run fails
      a clean tree.

    Descriptor types yielded on changes: ``QuadletValidateCommand``.

    Raises:
        OperationError: When the requested state cannot be applied to the host.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, quadlet

        # Fail the deploy if any Quadlet file the generator reads is malformed
        # (run it as a gate before the daemon-reload the unit operation triggers,
        # elevated so the root-only runtime root is not misread as a diagnostic)
        yield op(
            quadlet.validate,
            name="Lint the quadlet source tree",
            path="/etc/containers/systemd",
            strict=True,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QuadletGeneratorPath`][reemote.modules.quadlet.quadlet.QuadletGeneratorPath].
        Descriptors are constructed in code order (``QuadletValidateCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # A stateless check (like ``systemd``'s non-idempotent verbs): it reads
    # ``QuadletGeneratorPath`` only to refuse cleanly when Quadlet is not
    # installed, then always yields the dry-run command and never reports a
    # change. The command itself is what fails at apply time on broken syntax --
    # this is where an uninstalled generator raises rather than silently no-op.
    # A descriptor cannot elevate itself (``op()`` owns the privilege flags), so
    # the caller passes ``sudo=True`` for the gate to read the root-only
    # ``/run/containers`` runtime root instead of reporting its denials (issue #117).
    generator = await ctx.facts.get(QuadletGeneratorPath)
    if generator is None:
        raise OperationError(
            f"cannot validate quadlet units under {path}: no Quadlet generator found"
        )
    ctx.reason = f"dry-run the Quadlet generator ({generator}) against {path}"
    yield QuadletValidateCommand(strict=strict)


async def service(
    ctx: OpContext,
    unit: str,
    state: Literal["started", "stopped", "restarted", "reloaded"] = "started",
    enabled: bool | None = None,
    user_mode: bool = False,
    no_block: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage the systemd unit Quadlet generates for a source file.

    Args:
        ctx (OpContext): Execution context for the operation.
        unit (str): Either a Quadlet source file name (``web.container``, ``db.pod`` -- the
            generated name is derived via Quadlet's naming rules) or an
            already-generated systemd unit name (``web.service``), used verbatim.
        state (Literal['started', 'stopped', 'restarted', 'reloaded'], optional):
            The desired running state -- ``"started"``, ``"stopped"``, ``"restarted"`` or ``"reloaded"``. ``restarted``/
            ``reloaded`` always run (stateless, like ``systemd``'s restart). Defaults to
            'started'.
        enabled (bool | None, optional): Whether the unit should start at boot;
            ``None`` leaves the boot setting alone. Defaults to None.
        user_mode (bool, optional): Manage the per-user manager (``systemctl --user``) for a
            rootless Quadlet. Defaults to False.
        no_block (bool, optional): Add ``--no-block`` so systemctl returns after enqueuing
            the job. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    systemctl --user
    ```

    ``systemctl`` verbs through ``QuadletSystemctlCommand``, only while the generated unit differs from the
      request.

    Descriptor types yielded on changes: ``QuadletSystemctlCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, quadlet

        # Start (and enable on boot) the unit web.container generates ->
        # systemctl start web.service; systemctl enable web.service
        yield op(
            quadlet.service,
            name="Start the web quadlet",
            unit="web.container",
            state="started",
            enabled=True,
            sudo=True,
        )

        # Restart a rootless quadlet's user unit (no escalation needed)
        yield op(
            quadlet.service,
            name="Restart the syncthing quadlet",
            unit="syncthing.container",
            state="restarted",
            user_mode=True,
        )

        # Take the generated pod unit off boot while ensuring it is running ->
        # systemctl disable db-pod.service (start is a no-op once it is active)
        yield op(
            quadlet.service,
            name="Disable db.pod on boot",
            unit="db.pod",
            state="started",
            enabled=False,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QuadletGeneratedUnits`][reemote.modules.quadlet.quadlet.QuadletGeneratedUnits].
        Descriptors are constructed in code order (``QuadletSystemctlCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # Idempotent through ``QuadletGeneratedUnits`` (the widened {load, active,
    # enabled} record): start/stop only when the ActiveState differs, enable/
    # disable only when the boot state does -- ``enabled=None`` leaves boot alone
    # (mirrors ``systemd.service``). ``restarted``/``reloaded`` always run, like
    # any non-idempotent systemctl verb. A Quadlet source name is mapped to its
    # generated unit name; an explicit systemd name is used verbatim. A --user
    # manager runs as the login user, so a rootless request usually needs no
    # escalation.
    generated = (
        _generated_service_name(unit) if unit.endswith(QUADLET_SUFFIXES) else unit
    )
    scope = {"user_mode": user_mode, "no_block": no_block}
    records = await ctx.facts.get(
        QuadletGeneratedUnits, (generated,), user_mode=user_mode
    )
    record = records.get(generated, {})
    active = record.get("active", "")
    enabled_state = record.get("enabled", "")
    reasons: list[str] = []

    if state == "started":
        if active != "active":
            ctx.changed = True
            reasons.append(f"{generated} not running ({active or 'not-loaded'}), will start")
            yield QuadletSystemctlCommand(action="start", unit=generated, **scope)
        else:
            reasons.append(f"{generated} already running")
    elif state == "stopped":
        if active == "active":
            ctx.changed = True
            reasons.append(f"{generated} running, will stop")
            yield QuadletSystemctlCommand(action="stop", unit=generated, **scope)
        else:
            reasons.append(f"{generated} already stopped")
    elif state == "restarted":
        ctx.changed = True
        reasons.append(f"{generated} will restart")
        yield QuadletSystemctlCommand(action="restart", unit=generated, **scope)
    else:  # "reloaded"
        ctx.changed = True
        reasons.append(f"{generated} will reload")
        yield QuadletSystemctlCommand(action="reload", unit=generated, **scope)

    if enabled is not None:
        is_enabled = enabled_state in ("enabled", "static")
        if enabled and not is_enabled:
            ctx.changed = True
            reasons.append(f"{generated} not enabled, will enable")
            yield QuadletSystemctlCommand(action="enable", unit=generated, **scope)
        elif not enabled and is_enabled:
            ctx.changed = True
            reasons.append(f"{generated} enabled, will disable")
            yield QuadletSystemctlCommand(action="disable", unit=generated, **scope)
        else:
            reasons.append(f"{generated} already {'enabled' if enabled else 'disabled'}")

    ctx.reason = "; ".join(reasons)


async def prune(
    ctx: OpContext,
    path: str = DEFAULT_SOURCE_PATH,
    keep_units: Sequence[str] = (),
    daemon_reload: bool = True,
    user_mode: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Remove Quadlet source files in ``path`` that are not in ``keep_units``.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str, optional): The generator source directory to prune. Defaults to
            DEFAULT_SOURCE_PATH.
        keep_units (Sequence[str], optional): The Quadlet file names to keep
            (``("web.container", "data.volume")``); every other source file in ``path`` is removed. Prefer a tuple for
            ``op()`` (hashability). Defaults to ().
        daemon_reload (bool, optional): Reload the systemd daemon after any removal
            so the generated units go away. Defaults to True.
        user_mode (bool, optional): Reload the per-user manager for a rootless
            Quadlet. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    One ``QuadletFileRemoveCommand`` per stale file (in name order) plus a ``QuadletSystemctlCommand`` daemon-reload, only when
      at least one file is removed.

    Descriptor types yielded on changes: ``QuadletFileRemoveCommand``, ``QuadletSystemctlCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, quadlet

        # Keep only the managed units; every other .container/.volume/... file
        # in the directory is removed and the daemon reloaded (needs root)
        yield op(
            quadlet.prune,
            name="Prune unmanaged quadlets",
            path="/etc/containers/systemd",
            keep_units=("web.container", "data.volume"),
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`QuadletUnits`][reemote.modules.quadlet.quadlet.QuadletUnits].
        Early-return gates skip yielding when ``not stale`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``QuadletFileRemoveCommand`` then ``QuadletSystemctlCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # Idempotent through the ``QuadletUnits`` source listing: the stale set is
    # exactly the files present in ``path`` and absent from ``keep_units``. A
    # converged run (nothing stale) yields nothing and reports not changed. The
    # removals are deterministic (sorted) so the two phases build the same
    # sequence, and one daemon-reload follows the whole batch rather than each
    # file. Deleting under /etc needs root: flag the request ``sudo=True``.
    keep = set(keep_units)
    units = await ctx.facts.get(QuadletUnits, path)
    stale = sorted(name for name in units if name not in keep)
    if not stale:
        ctx.reason = f"no unmanaged quadlet units in {path}"
        return

    ctx.changed = True
    ctx.reason = f"removing {len(stale)} unmanaged quadlet unit(s) from {path}: {', '.join(stale)}"
    for name in stale:
        yield QuadletFileRemoveCommand(path=str(PurePosixPath(path) / name))
    if daemon_reload:
        yield QuadletSystemctlCommand(action="daemon-reload", user_mode=user_mode)


__all__ = [
    "DEFAULT_SOURCE_PATH",
    "QUADLET_SUFFIXES",
    "QuadletDirectoryCommand",
    "QuadletFileInstallCommand",
    "QuadletFileRemoveCommand",
    "QuadletFileUploadCommand",
    "QuadletGeneratedUnit",
    "QuadletGeneratedUnits",
    "QuadletGeneratorPath",
    "QuadletLint",
    "QuadletLintEntry",
    "QuadletRemoveTreeCommand",
    "QuadletSystemctlCommand",
    "QuadletUnit",
    "QuadletUnits",
    "QuadletValidateCommand",
    "UserLingerEnabled",
    "directory",
    "prune",
    "service",
    "unit",
    "validate",
]
