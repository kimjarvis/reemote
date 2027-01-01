# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Docker Buildx builder facts, disk-usage facts, lifecycle operations and builds.
# Facts read the Docker CLI (optionally elevated); operations reconcile builders,
# selection and image tags, or run stateless prune/build commands as descriptors.

import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from ...commands import Command
from ...core import OpContext, OperationError
from ...hosts import CommandNotFoundError, Host


class BuildxBuilder(TypedDict):
    """One Buildx builder instance reported by [`BuildxBuilders`][reemote.modules.buildx.buildx.BuildxBuilders].

    The mapping key in the fact's result is the builder name with any trailing
    ``*`` selection marker removed; ``is_default`` records that marker.

    Attributes:
        driver (str): Builder driver column, such as ``docker-container``, ``docker``
            or ``remote``, or ``""`` when the row has no driver column.
        status (str): Aggregate builder status derived from its nodes (``running``,
            ``mixed``, ``error`` or the first non-running node status such as
            ``inactive``), falling back to the header status or ``"unknown"``.
        platforms (list[str]): De-duplicated node and header platforms in first-seen order,
            with Buildx's trailing ``*`` markers stripped.
        endpoint (str): First non-empty node endpoint, or ``""`` when no node row
            supplied one.
        is_default (bool): Whether Buildx marked this builder as currently selected
            (a trailing ``*`` on its name), not whether its name is ``default``.

    Note: Implementation details
        Plain ``TypedDict`` dict semantics: instances are ordinary dicts with
        value equality and ``json.dumps`` support. Aggregate ``status`` gives
        ``error`` precedence if any node reports ``error``, ``running`` when all
        node statuses are ``running``, ``mixed`` when only some do, otherwise the
        first node status, then the header status, then ``unknown``.
    """

    driver: str
    status: str
    platforms: list[str]
    endpoint: str
    is_default: bool


class BuildxDiskUsageInfo(TypedDict):
    """Cache size summary returned by [`BuildxDiskUsage`][reemote.modules.buildx.buildx.BuildxDiskUsage].

    Values are Buildx's own human-readable size strings with units preserved
    verbatim (for example ``"512MB"`` or ``"5.12GB"``), never converted to bytes.
    Every missing summary row leaves its key set to ``""``.

    Attributes:
        total (str): Value of the ``Total`` row, or ``""`` when absent.
        reclaimable (str): Value of the ``Reclaimable`` row, or ``""`` when absent.
        shared (str): Value of the ``Shared`` row, or ``""`` when absent.
        private (str): Value of the ``Private`` row, or ``""`` when absent.

    Note: Implementation details
        Plain ``TypedDict`` dict semantics. ``_parse_disk_usage`` starts from
        ``_empty_disk_usage`` and partitions each line at its first ``:`` so
        colons inside a value do not truncate it.
    """

    total: str
    reclaimable: str
    shared: str
    private: str


def _empty_disk_usage() -> BuildxDiskUsageInfo:
    """Return a fresh disk-usage dict with every summary field empty."""
    return {"total": "", "reclaimable": "", "shared": "", "private": ""}


def _strip_node_marker(value: str) -> str:
    """Strip surrounding whitespace and a leading tree ``\\_`` marker."""
    value = value.strip()
    return value.removeprefix("\\_").strip()


def _status_from(columns: Iterable[str]) -> str:
    """Return the first Buildx status word among ``columns``, or ``""``."""
    statuses = {"running", "inactive", "error", "starting", "stopping", "unknown"}
    for column in columns:
        value = column.strip().lower()
        if value in statuses:
            return value
    return ""


def _platforms_from(columns: Iterable[str]) -> list[str]:
    """Extract de-duplicated platforms from the last detail column.

    Status words and BuildKit version tokens (``v0.20.2``) in the last column
    mean no platform column was printed, so they yield ``[]``.
    """
    values = list(columns)
    if not values:
        return []
    candidate = values[-1].strip()
    if not candidate or candidate.lower() in {
        "running",
        "inactive",
        "error",
        "starting",
        "stopping",
        "unknown",
    }:
        return []
    if re.fullmatch(r"v\d[^\s]*", candidate):
        return []
    platforms: list[str] = []
    for value in candidate.split(","):
        platform = value.strip().removesuffix("*")
        if platform and platform not in platforms:
            platforms.append(platform)
    return platforms


def _parse_buildx_builders(output: Iterable[str]) -> dict[str, BuildxBuilder]:
    """Parse ``docker buildx ls --no-trunc`` table output into builder entries.

    Splits rows on runs of two or more spaces. Header rows (starting with
    ``NAME/NODE``), blank lines, orphaned ``\\_`` node rows before any builder
    and nameless ``*`` rows are skipped. Platform lists merge in first-seen
    order and the first non-empty node endpoint wins. Pure and unit-testable.
    """
    builders: dict[str, BuildxBuilder] = {}
    node_statuses: dict[str, list[str]] = {}
    current: str | None = None
    for raw_line in output:
        line = raw_line.strip()
        if not line or line.startswith("NAME/NODE"):
            continue
        columns = re.split(r"\s{2,}", line)
        if not columns or not columns[0]:
            continue
        if columns[0].startswith("\\_"):
            if current is None or len(columns) < 2:
                continue
            endpoint = _strip_node_marker(columns[1])
            details = columns[2:]
            status = _status_from(details)
            if status:
                node_statuses.setdefault(current, []).append(status)
            entry = builders[current]
            if endpoint and not entry["endpoint"]:
                entry["endpoint"] = endpoint
            for platform in _platforms_from(details):
                if platform not in entry["platforms"]:
                    entry["platforms"].append(platform)
            continue

        displayed_name = columns[0].strip()
        name = displayed_name.removesuffix("*")
        if not name:
            continue
        current = name
        details = columns[1:]
        driver = details[0].strip() if details else ""
        builders[name] = {
            "driver": driver,
            "status": _status_from(details[1:]),
            "platforms": _platforms_from(details[1:]) if len(details) > 1 else [],
            "endpoint": "",
            "is_default": displayed_name.endswith("*"),
        }

    for name, entry in builders.items():
        statuses = node_statuses.get(name, [])
        if "error" in statuses:
            entry["status"] = "error"
        elif statuses and all(status == "running" for status in statuses):
            entry["status"] = "running"
        elif "running" in statuses:
            entry["status"] = "mixed"
        elif statuses:
            entry["status"] = statuses[0]
        elif not entry["status"]:
            entry["status"] = "unknown"
    return builders


def _parse_active_builder(output: Iterable[str]) -> str | None:
    """Return the first builder marked with ``*`` in table order, or ``None``."""
    for name, builder in _parse_buildx_builders(output).items():
        if builder["is_default"]:
            return name
    return None


def _parse_disk_usage(output: Iterable[str]) -> BuildxDiskUsageInfo:
    """Map ``Key: value`` summary lines case-insensitively onto usage fields."""
    usage = _empty_disk_usage()
    for line in output:
        key, separator, value = line.partition(":")
        normalized = key.strip().lower()
        if separator and normalized in usage:
            usage[normalized] = value.strip()
    return usage


class _BuildxFact:
    """Shared seam-first transport base for the Buildx fact classes.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    Subclasses set ``SEAM`` (the ``SimulatedHost`` attribute stem) and
    ``COMMAND`` (the shell command to run) and implement ``parse``. Private
    base class; use the concrete subclasses via ``ctx.facts.get``.
    """

    SEAM: str
    COMMAND: str

    @classmethod
    def command(
        cls,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str:
        """Render ``COMMAND`` with optional escalation wrappers for previews.

        Wrappers nest as ``doas -n`` around ``sudo`` around ``su -c`` (``su``
        innermost). This preview helper is separate from ``process``, which
        passes the flags to ``Host.run_shell_privileged``.
        """
        shell = cls.COMMAND
        if su:
            shell = f"su -c {shlex.quote(shell)}"
        if sudo:
            shell = f"sudo {shell}"
        if doas:
            shell = f"doas -n {shell}"
        return shell

    @classmethod
    def parse(cls, output: Iterable[str]) -> Any:
        """Parse stdout lines into the fact value; subclasses must override."""
        raise NotImplementedError

    @classmethod
    async def process(
        cls,
        host: Host,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> Any:
        elevated = sudo or su or doas
        seam = f"elevated_{cls.SEAM}" if elevated else cls.SEAM
        state = getattr(host, seam, None)
        if state is not None:
            return deepcopy(state)
        if elevated:
            stdout = await host.run_shell_privileged(
                cls.COMMAND, sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class BuildxAvailable(_BuildxFact):
    """Whether the Docker CLI has the Buildx plugin available.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    Returns `True` only when `docker buildx version` exits 0 and prints a
    non-whitespace version line. A Docker CLI installed without the Buildx
    plugin returns `False` rather than raising. Elevated and unelevated probes
    can disagree on a host with separate root and user Docker setups, so probe
    with the same identity the build will use.

    **Commands:**

    ```bash
    docker buildx version
    # Elevated via Host.run_shell_privileged when sudo/su/doas is passed.
    ```

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: The ``docker`` binary itself is missing (exit 127
            unelevated, or exit 127 or a ``docker: command not found`` /
            ``docker: not found`` diagnostic when elevated).
        PrivilegeError: An escalator rejected its credentials or authorization.
        HostConnectionError: The SSH connection failed.

    Note: Implementation details
        ``parse`` checks whether any line is non-blank. Unelevated ``process``
        calls ``host.run_shell``, which raises ``CommandNotFoundError`` on exit
        127 and tolerates other non-zero exits as empty stdout. Elevated
        ``process`` overrides the base transport to call
        ``run_shell_privileged_result`` so it can inspect ``exit_status``:
        ``sudo`` exits 1 (not 127) when its child binary is missing, so the
        combined lowercased stdout/stderr is also checked for Docker-not-found
        markers. Any other non-zero elevated exit (such as a missing Buildx
        plugin, even if it printed a version string) forces stdout to ``""``.
        Simulated reads return ``bool(state)`` from ``buildx_available`` or
        ``elevated_buildx_available`` (``True`` by default on ``SimulatedHost``).
    """

    # The proposal's ``requires_command`` gate is deliberately dropped. A
    # missing docker binary still raises CommandNotFoundError; a present docker
    # without the plugin simply prints no version and reads as False.
    SEAM = "buildx_available"
    COMMAND = "docker buildx version"

    @classmethod
    def parse(cls, output: Iterable[str]) -> bool:
        """Return whether ``docker buildx version`` printed a version."""
        return any(line.strip() for line in output)

    @classmethod
    async def process(
        cls,
        host: Host,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> bool:
        elevated = sudo or su or doas
        seam = f"elevated_{cls.SEAM}" if elevated else cls.SEAM
        state = getattr(host, seam, None)
        if state is not None:
            return bool(state)
        if elevated:
            result = await host.run_shell_privileged_result(
                cls.COMMAND, sudo=sudo, su=su, doas=doas
            )
            combined = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
            missing_docker = result.exit_status == 127 or any(
                marker in combined
                for marker in ("docker: command not found", "docker: not found")
            )
            if missing_docker:
                raise CommandNotFoundError(
                    host.name, cls.COMMAND, result.exit_status, result.stderr
                )
            stdout = (result.stdout or "") if result.exit_status == 0 else ""
        else:
            stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class BuildxBuilders(_BuildxFact):
    """All Docker Buildx builders and their aggregated node details.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    Returns a ``dict`` mapping each builder name (without Buildx's trailing
    ``*``) to a ``BuildxBuilder``
    entry. Both current and legacy ``docker buildx ls`` table headings parse,
    and indented node rows are folded into their parent builder. Elevated reads
    list rootful builders; rootless Docker builders are only visible to the
    unelevated login user. Because the command is not masked with ``|| true``,
    unelevated non-zero exits other than 127 (for example an unreachable Docker
    socket exiting 1 with no stdout) are tolerated by the shell transport and
    parse as ``{}`` rather than raising.

    **Commands:**

    ```bash
    docker buildx ls --no-trunc
    # Elevated via Host.run_shell_privileged when sudo/su/doas is passed.
    ```

    **Returns:**

    ``dict[str, BuildxBuilder]``

    ::: reemote.modules.buildx.buildx.BuildxBuilder
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: Unelevated ``docker`` exited 127 (missing binary).
        CommandError: An elevated run exited non-zero (including exit 127 or a
            Docker daemon failure), which fails fast in privileged transport.
        PrivilegeError: An escalator rejected its credentials or authorization.
        HostConnectionError: The SSH connection failed.

    Note: Implementation details
        ``COMMAND`` uses ``--no-trunc`` so Buildx does not abbreviate the
        platform list. ``process`` inherits ``_BuildxFact.process``: simulated
        state comes from ``buildx_builders`` or ``elevated_buildx_builders`` as
        a ``deepcopy`` (default ``{}`` on ``SimulatedHost``); real reads call
        ``run_shell`` unelevated or ``run_shell_privileged`` when elevated and
        pass ``stdout.splitlines()`` to ``parse``.

        ``_parse_buildx_builders`` splits on ``\\s{2,}`` after stripping the
        line, so both ``DRIVER/ENDPOINT`` and legacy ``DOCKER-CONTEXT`` tables
        align on the same column positions. Node rows begin with an escaped
        underscore tree marker and contribute status and platforms from their
        third column onward plus the first non-empty endpoint. Platforms only
        come from the last detail column and ignore BuildKit version tokens.
    """

    # Unlike the proposal's positional split, the real table separates columns
    # with runs of spaces and prints each node on an indented ``\\_`` row. The
    # parser aggregates node platforms, derives builder status and keeps the
    # first node endpoint. ``--no-trunc`` prevents abbreviated platform lists.
    SEAM = "buildx_builders"
    COMMAND = "docker buildx ls --no-trunc"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, BuildxBuilder]:
        """Parse builder and node rows keyed by builder name."""
        return _parse_buildx_builders(output)


class BuildxActiveBuilder(_BuildxFact):
    """The currently selected Docker Buildx builder name, or `None`.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    Returns the name of the builder marked with ``*`` in `docker buildx ls`, or
    `None` when the table is empty or marks no builder. Selection is per Docker
    identity: rootful (elevated) and rootless (unelevated) identities maintain
    separate Buildx selections, so probe with the same identity the build will
    use. Like [`BuildxBuilders`][reemote.modules.buildx.buildx.BuildxBuilders],
    unelevated non-zero exits other than 127 yield empty stdout and read as
    `None`.

    **Commands:**

    ```bash
    docker buildx ls --no-trunc
    # Elevated via Host.run_shell_privileged when sudo/su/doas is passed.
    ```

    **Returns:**

    ``str | None``

    Raises:
        CommandNotFoundError: Unelevated ``docker`` exited 127 (missing binary).
        CommandError: An elevated run exited non-zero (including exit 127 or a
            Docker daemon failure), which fails fast in privileged transport.
        PrivilegeError: An escalator rejected its credentials or authorization.
        HostConnectionError: The SSH connection failed.

    Note: Implementation details
        ``parse`` delegates to ``_parse_active_builder``, which reuses the full
        ``_parse_buildx_builders`` table parse and returns the first entry whose
        ``is_default`` flag is ``True`` in table insertion order (``None`` when
        none matches). ``process`` overrides ``_BuildxFact.process`` only to
        normalize a simulated seam value with ``str(state) or None`` so
        ``SimulatedHost``'s default empty-string seam reads as ``None``.
    """

    SEAM = "buildx_active_builder"
    COMMAND = "docker buildx ls --no-trunc"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        """Return the builder name marked selected, if any."""
        return _parse_active_builder(output)

    @classmethod
    async def process(
        cls,
        host: Host,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str | None:
        elevated = sudo or su or doas
        seam = f"elevated_{cls.SEAM}" if elevated else cls.SEAM
        state = getattr(host, seam, None)
        if state is not None:
            return str(state) or None
        if elevated:
            stdout = await host.run_shell_privileged(
                cls.COMMAND, sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class BuildxDiskUsage(_BuildxFact):
    """Cache disk-usage summary for the selected Docker Buildx builder.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    Runs `docker buildx du` for the identity's currently selected builder
    (there is no builder-name parameter). Returns a
    ``BuildxDiskUsageInfo``
    dict of human-readable size strings with units preserved; missing summary
    rows read as ``""`` in every field. An elevated read returns a rootful
    builder's cache. Unelevated non-zero exits other than 127 are tolerated as
    empty output and return the all- ``""`` dict. This fact is read-only; use
    [`buildx.prune`][reemote.modules.buildx.buildx.prune] to reclaim cache
    space.

    **Commands:**

    ```bash
    docker buildx du
    # Elevated via Host.run_shell_privileged when sudo/su/doas is passed.
    ```

    **Returns:**

    ::: reemote.modules.buildx.buildx.BuildxDiskUsageInfo
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: Unelevated ``docker`` exited 127 (missing binary).
        CommandError: An elevated run exited non-zero (including exit 127 or a
            Docker daemon failure), which fails fast in privileged transport.
        PrivilegeError: An escalator rejected its credentials or authorization.
        HostConnectionError: The SSH connection failed.

    Note: Implementation details
        The human-readable summary is parsed instead of JSON output because
        Buildx's JSON format emits per-cache-record lists without the
        ``Shared`` / ``Private`` / ``Reclaimable`` / ``Total`` summary lines
        this fact reports. ``_parse_disk_usage`` partitions on the first ``:``
        and lowercases the stripped key, ignoring unrelated rows and headers.
        ``process`` inherits ``_BuildxFact.process`` and deep-copies simulated
        ``buildx_disk_usage`` / ``elevated_buildx_disk_usage`` state.
    """

    # The JSON format emits cache records but not the Shared/Private/
    # Reclaimable/Total summary, so this fact parses the human-readable table's
    # summary rows and preserves Buildx's original unit strings.
    SEAM = "buildx_disk_usage"
    COMMAND = "docker buildx du"

    @classmethod
    def parse(cls, output: Iterable[str]) -> BuildxDiskUsageInfo:
        """Parse the four summary rows, defaulting missing values to ``\"\"``."""
        return _parse_disk_usage(output)


class _DockerImageTags(_BuildxFact):
    """Local Docker image ``repository:tag`` strings for ``build`` idempotence.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    Private fact backing `build`; returns a ``set`` of non-blank lines from
    ``docker image ls --format '{{.Repository}}:{{.Tag}}'`` with exact
    ``<none>:<none>`` dangling-image rows dropped. Simulated reads use
    ``docker_image_tags`` or ``elevated_docker_image_tags`` and return a copy.
    """

    SEAM = "docker_image_tags"
    COMMAND = "docker image ls --format '{{.Repository}}:{{.Tag}}'"

    @classmethod
    def parse(cls, output: Iterable[str]) -> set[str]:
        """Return concrete image tags, ignoring Docker's ``<none>`` rows."""
        return {
            line.strip()
            for line in output
            if line.strip() and line.strip() != "<none>:<none>"
        }


# --- Operations --------------------------------------------------------------


def _tuple_option(value: str | tuple[str, ...] | None) -> tuple[str, ...]:
    """Normalize ``None`` or one string into a tuple, else ``tuple(value)``."""
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(value)


@dataclass(frozen=True)
class BuildxBuilderCommand(Command):
    """A frozen shell descriptor for one ``docker buildx`` builder lifecycle command.

    Yielded by [`buildx.builder`][reemote.modules.buildx.buildx.builder] for all four ``action`` values and by [`buildx.use`][reemote.modules.buildx.buildx.use]
    for ``action="use"``. The driver runs the ``shell()`` string via
    ``Host.run_shell`` (or ``Host.run_shell_privileged`` when the request
    carries ``sudo``/``su``/``doas``), failing fast with ``CommandError`` on a
    non-zero exit. ``SimulatedHost`` applies the matching builder-store update.

    Note: Implementation details
        ``shell()`` quotes every interpolated field with ``shlex.quote``.
        ``remove``, ``inspect`` and ``use`` return immediately on their
        ``action`` match; any other ``action`` value falls through to the
        ``create`` branch. ``driver_opts`` entries render before ``--config``,
        ``platforms`` are comma-joined into one ``--platform`` value, and
        ``bootstrap=True`` appends ``--bootstrap`` to ``create`` only (the
        ``inspect`` action always passes ``--bootstrap`` itself).
    """

    action: Literal["create", "remove", "inspect", "use"]
    builder: str
    driver: str = "docker-container"
    platforms: tuple[str, ...] = ()
    driver_opts: tuple[tuple[str, str], ...] = ()
    config: str | None = None
    bootstrap: bool = False

    def shell(self) -> str:
        """Render the lifecycle shell string for this descriptor's ``action``."""
        name = shlex.quote(self.builder)
        if self.action == "remove":
            return f"docker buildx rm {name}"
        if self.action == "inspect":
            return f"docker buildx inspect --bootstrap {name}"
        if self.action == "use":
            return f"docker buildx use {name}"

        parts = [
            "docker",
            "buildx",
            "create",
            "--name",
            name,
            "--driver",
            shlex.quote(self.driver),
        ]
        for key, value in self.driver_opts:
            parts.extend(("--driver-opt", shlex.quote(f"{key}={value}")))
        if self.config:
            parts.extend(("--config", shlex.quote(self.config)))
        if self.platforms:
            parts.extend(("--platform", shlex.quote(",".join(self.platforms))))
        if self.bootstrap:
            parts.append("--bootstrap")
        return " ".join(parts)


@dataclass(frozen=True)
class BuildxPruneCommand(Command):
    """A frozen shell descriptor for one non-interactive ``docker buildx prune``.

    Yielded by [`buildx.prune`][reemote.modules.buildx.buildx.prune] and run by the driver like other shell commands.
    ``--force`` is always appended so Buildx never prompts on stdin; a failed
    prune exits non-zero and raises ``CommandError`` during apply.

    Note: Implementation details
        ``shell()`` emits flags in fixed order: ``--builder`` (when truthy),
        ``--all``, each ``--filter key=value`` pair in order, then
        ``--max-used-space`` (from ``keep_storage``, when set) and finally
        ``--force``. ``--max-used-space`` is Buildx's real retention flag, so
        the parameter name ``keep_storage`` is an API-level spelling only.
    """

    builder: str | None = None
    all: bool = False
    keep_storage: str | None = None
    filters: tuple[tuple[str, str], ...] = ()

    def shell(self) -> str:
        """Render ``docker buildx prune`` with filters and ``--force``."""
        parts = ["docker", "buildx", "prune"]
        if self.builder:
            parts.extend(("--builder", shlex.quote(self.builder)))
        if self.all:
            parts.append("--all")
        for key, value in self.filters:
            parts.extend(("--filter", shlex.quote(f"{key}={value}")))
        if self.keep_storage:
            # The proposal called this keep_storage; Buildx's real flag is
            # --max-used-space, the maximum cache size to retain.
            parts.extend(("--max-used-space", shlex.quote(self.keep_storage)))
        parts.append("--force")
        return " ".join(parts)


@dataclass(frozen=True)
class BuildxBuildCommand(Command):
    """A frozen shell descriptor for one ``docker buildx build`` invocation.

    Yielded by [`buildx.build`][reemote.modules.buildx.buildx.build] with fields already normalized to tuples. The
    descriptor itself performs no idempotence check — skipping or running is
    decided by [`buildx.build`][reemote.modules.buildx.buildx.build] before this object is yielded.

    Note: Implementation details
        ``shell()`` renders ``build_cmd`` verbatim as the command prefix (so a
        multi-word prefix works) and appends flags in a fixed order: ``--builder``,
        repeated ``-t``, ``-f``, ``--build-arg`` pairs, ``--label`` pairs,
        ``--target``, comma-joined ``--platform``, ``--network``, repeated
        ``--cache-from`` and ``--cache-to``, repeated ``--secret``, the boolean
        flags ``--pull``, ``--no-cache``, ``--push`` and ``--load``, and finally
        the quoted positional ``path``. Each ``key=value`` pair and each scalar
        value are ``shlex.quote``d as whole arguments, except ``build_cmd``.
        The operation rejects
        ``push=True`` with ``load=True``, although a directly constructed
        descriptor would render both flags.
    """

    path: str
    tags: tuple[str, ...] = ()
    dockerfile: str | None = None
    build_args: tuple[tuple[str, str], ...] = ()
    labels: tuple[tuple[str, str], ...] = ()
    target: str | None = None
    platforms: tuple[str, ...] = ()
    network: str | None = None
    cache_from: tuple[str, ...] = ()
    cache_to: tuple[str, ...] = ()
    secrets: tuple[str, ...] = ()
    pull: bool = False
    no_cache: bool = False
    builder: str | None = None
    push: bool = False
    load: bool = False
    build_cmd: str = "docker buildx build"

    def shell(self) -> str:
        """Render the complete ``docker buildx build`` command line."""
        parts = [self.build_cmd]
        if self.builder:
            parts.extend(("--builder", shlex.quote(self.builder)))
        for tag in self.tags:
            parts.extend(("-t", shlex.quote(tag)))
        if self.dockerfile:
            parts.extend(("-f", shlex.quote(self.dockerfile)))
        for key, value in self.build_args:
            parts.extend(("--build-arg", shlex.quote(f"{key}={value}")))
        for key, value in self.labels:
            parts.extend(("--label", shlex.quote(f"{key}={value}")))
        if self.target:
            parts.extend(("--target", shlex.quote(self.target)))
        if self.platforms:
            parts.extend(("--platform", shlex.quote(",".join(self.platforms))))
        if self.network:
            parts.extend(("--network", shlex.quote(self.network)))
        for cache in self.cache_from:
            parts.extend(("--cache-from", shlex.quote(cache)))
        for cache in self.cache_to:
            parts.extend(("--cache-to", shlex.quote(cache)))
        for secret in self.secrets:
            parts.extend(("--secret", shlex.quote(secret)))
        if self.pull:
            parts.append("--pull")
        if self.no_cache:
            parts.append("--no-cache")
        if self.push:
            parts.append("--push")
        if self.load:
            parts.append("--load")
        parts.append(shlex.quote(self.path))
        return " ".join(parts)


async def builder(
    ctx: OpContext,
    builder: str,
    driver: str = "docker-container",
    platforms: tuple[str, ...] = (),
    driver_opts: tuple[tuple[str, str], ...] = (),
    config: str | None = None,
    bootstrap: bool = True,
    use: bool = True,
    present: bool = True,
    force: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Reconcile a Docker Buildx builder: create, recreate, remove, bootstrap or select.

    Idempotent against [`BuildxBuilders`][reemote.modules.buildx.buildx.BuildxBuilders] read under the request's identity.
    With ``present=True`` it creates a missing builder, removes and recreates an
    existing one on ``driver`` or non-empty ``platforms`` drift (or when
    ``force=True``), bootstraps an existing non-running builder when
    ``bootstrap=True``, and selects the builder when ``use=True`` and it is not
    already selected. With ``present=False`` it removes the builder only if it
    exists and never selects a replacement. Sequence it with `use` when you only
    want to change selection without touching builder configuration.

    Pass ``sudo=True``, ``su=True`` or ``doas=True`` as ``op()`` meta-parameters
    for rootful Docker (typically ``sudo=True``), or omit them for rootless
    Docker as the inventory user. The same flags drive both the builder fact
    read and the yielded commands, so rootless and rootful builder stores never
    get mixed within one request.

    Args:
        ctx (OpContext): Execution context for the operation.
        builder (str): Builder instance name. Must be non-empty.
        driver (str, optional): Builder driver for create and driver-drift
            comparison. Defaults to ``docker-container``.
        platforms (tuple[str, ...], optional): Desired builder platforms,
            compared as a set (order-insensitive). An empty tuple disables
            platform-drift detection. Defaults to ``()``.
        driver_opts (tuple[tuple[str, str], ...], optional): Driver options as
            ``(key, value)`` pairs, rendered as ``--driver-opt key=value``.
            Create-time only: a change here alone never triggers recreation.
            Pass a tuple (not a list) so ``op()`` kwargs stay hashable. Defaults
            to ``()``.
        config (str | None, optional): Path to a BuildKit config file on the
            target. Create-time only like ``driver_opts``. Defaults to None.
        bootstrap (bool, optional): Append ``--bootstrap`` when creating and
            run ``docker buildx inspect --bootstrap`` when an existing matching
            builder's aggregate status is not ``running``. Defaults to True.
        use (bool, optional): Select the builder after create/recreate or when
            it is not the currently selected builder. Ignored when
            ``present=False``. Defaults to True.
        present (bool, optional): Whether the builder should exist. Defaults
            to True.
        force (bool, optional): Recreate an existing builder even when driver
            and platforms match (only with ``present=True``). Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    docker buildx rm <builder>
    docker buildx create --name <builder> --driver <driver> [--driver-opt k=v ...] [--config path] [--platform p1,p2] [--bootstrap]
    docker buildx inspect --bootstrap <builder>
    docker buildx use <builder>
    ```

    Yields nothing when the builder is already converged. On removal it yields
    one ``rm`` command. On recreation it yields ``rm`` (only if the builder
    already existed) then ``create``; on bootstrap-only or selection-only
    reconciliation of an existing builder it yields ``inspect --bootstrap``
    and/or ``use`` in that order. Every argument value is shell-quoted. A
    failing command at apply time raises ``CommandError`` (or ``PrivilegeError``
    on rejected escalation) through ``send_command``.

    Raises:
        OperationError: When ``builder`` is an empty string, raised while
            materializing the operation before any fact read.
        CommandNotFoundError: From the [`BuildxBuilders`][reemote.modules.buildx.buildx.BuildxBuilders] fact read when an
            unelevated ``docker`` binary is missing (exit 127).
        CommandError: From an elevated [`BuildxBuilders`][reemote.modules.buildx.buildx.BuildxBuilders] fact read that exits
            non-zero (fails fast under privileged transport).
        PrivilegeError: When escalation credentials or permissions are rejected.
        HostConnectionError: When the SSH connection fails during a fact read.

    Note: Implementation details
        Validation, the [`BuildxBuilders`][reemote.modules.buildx.buildx.BuildxBuilders] read and all ``ctx.changed`` /
        ``ctx.reason`` assignments run inside the generator body on first
        iteration. ``active`` is derived from the same [`BuildxBuilders`][reemote.modules.buildx.buildx.BuildxBuilders]
        mapping's ``is_default`` flag rather than a second [`BuildxActiveBuilder`][reemote.modules.buildx.buildx.BuildxActiveBuilder]
        read, so the selection check costs no extra shell call and uses the
        same snapshot as drift detection. ``inspect_existing`` requires
        ``current is not None``, no ``recreate``, ``bootstrap=True`` and
        ``current["status"] != "running"``; it can combine with
        ``select_builder`` (yielding ``inspect`` then ``use``), while
        ``ctx.reason`` names only the first matching branch of the
        ``if``/``elif`` chain. ``ctx.changed`` is assigned the OR of
        ``removing``, ``recreate``, ``inspect_existing`` and ``select_builder``.
        All descriptors are ``BuildxBuilderCommand`` instances; on
        ``SimulatedHost`` ``send_command`` updates ``buildx_builders`` or
        ``elevated_buildx_builders`` and ``buildx_active_builder`` (or
        ``elevated_buildx_active_builder``) according to the request's
        escalation flags.
    """

    # This is a new proposal rather than a pyinfra port. List/dict arguments
    # become tuples so OperationRequest kwargs remain hashable. Existing
    # builders are recreated on driver/platform drift; driver_opts and config
    # are create-time options, matching the proposal's comparison rule.
    if not builder:
        raise OperationError("buildx.builder requires a builder name")
    builders = await ctx.facts.get(
        BuildxBuilders, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    current = builders.get(builder)
    desired_platforms = set(platforms)
    drift = bool(
        current
        and (
            current["driver"] != driver
            or (desired_platforms and set(current["platforms"]) != desired_platforms)
        )
    )
    recreate = present and (current is None or force or drift)
    removing = not present and current is not None
    active = next(
        (name for name, row in builders.items() if row["is_default"]), None
    )
    inspect_existing = bool(
        present
        and current is not None
        and not recreate
        and bootstrap
        and current["status"] != "running"
    )
    select_builder = bool(present and use and (recreate or active != builder))

    reasons: list[str] = []
    if removing:
        reasons.append(f"builder {builder} present, will remove")
    elif recreate and current is not None:
        reasons.append(f"builder {builder} present, will recreate")
    elif recreate:
        reasons.append(f"builder {builder} absent, will create")
    elif inspect_existing:
        reasons.append(f"builder {builder} not running, will bootstrap")
    elif select_builder:
        reasons.append(f"builder {builder} not selected, will use")
    elif not present:
        reasons.append(f"builder {builder} already absent")
    else:
        reasons.append(f"builder {builder} already in requested state")

    ctx.changed = removing or recreate or inspect_existing or select_builder
    ctx.reason = "; ".join(reasons)
    if removing:
        yield BuildxBuilderCommand(action="remove", builder=builder)
    if recreate and current is not None:
        yield BuildxBuilderCommand(action="remove", builder=builder)
    if recreate:
        yield BuildxBuilderCommand(
            action="create",
            builder=builder,
            driver=driver,
            platforms=platforms,
            driver_opts=driver_opts,
            config=config,
            bootstrap=bootstrap,
        )
    if inspect_existing:
        yield BuildxBuilderCommand(action="inspect", builder=builder)
    if select_builder:
        yield BuildxBuilderCommand(action="use", builder=builder)


async def use(
    ctx: OpContext,
    builder: str,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Select a Docker Buildx builder only when it is not already active.

    Idempotent against [`BuildxActiveBuilder`][reemote.modules.buildx.buildx.BuildxActiveBuilder]. Reads only the active builder
    name, not the full builder table, and does not check that ``builder``
    exists — a nonexistent builder name still yields ``docker buildx use`` and
    fails at apply time with ``CommandError``. To create and select in one
    idempotent step, use [`buildx.builder`][reemote.modules.buildx.buildx.builder] instead. Selection is per Docker
    identity: pass ``sudo=True``, ``su=True`` or ``doas=True`` to ``op()`` for
    rootful Docker or omit them for rootless Docker.

    Args:
        ctx (OpContext): Execution context for the operation.
        builder (str): Name of the builder to select. Must be non-empty.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    docker buildx use <builder>
    ```

    Yields one ``BuildxBuilderCommand`` with ``action="use"`` (shell-quoted
    ``<builder>``) when the current active builder differs from ``builder``;
    yields nothing and sets ``ctx.changed`` to its default ``False`` when it
    already matches.

    Raises:
        OperationError: When ``builder`` is an empty string, raised while
            materializing the operation before the fact read.
        CommandNotFoundError: From the [`BuildxActiveBuilder`][reemote.modules.buildx.buildx.BuildxActiveBuilder] read on an
            unelevated exit 127 (missing ``docker`` binary).
        CommandError: From an elevated [`BuildxActiveBuilder`][reemote.modules.buildx.buildx.BuildxActiveBuilder] read exiting
            non-zero, or from the ``docker buildx use`` command itself at apply
            time (for example an unknown builder name).
        PrivilegeError: When escalation credentials or permissions are rejected.
        HostConnectionError: When the SSH connection fails during a fact read.

    Note: Implementation details
        ``use`` compares ``active == builder`` from [`BuildxActiveBuilder`][reemote.modules.buildx.buildx.BuildxActiveBuilder]
        fetched via ``ctx.facts.get(..., sudo=ctx.sudo, su=ctx.su, doas=ctx.doas)``.
        On a match it sets ``ctx.reason`` and returns early without assigning
        ``ctx.changed`` (``OpContext.changed`` defaults to ``False``); otherwise
        it sets ``ctx.changed = True`` and yields one ``BuildxBuilderCommand``.
    """

    if not builder:
        raise OperationError("buildx.use requires a builder name")
    active = await ctx.facts.get(
        BuildxActiveBuilder, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    if active == builder:
        ctx.reason = f"builder {builder} already selected"
        return
    ctx.changed = True
    ctx.reason = f"builder {builder} not selected, will use"
    yield BuildxBuilderCommand(action="use", builder=builder)


async def prune(
    ctx: OpContext,
    builder: str | None = None,
    all: bool = False,
    keep_storage: str | None = None,
    filters: tuple[tuple[str, str], ...] = (),
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Prune the Docker Buildx build cache non-interactively (always runs).

    Deliberately **stateless**: reads no facts, sets ``ctx.changed = True`` and
    yields one prune command on every run. To prune only above a cache-size
    threshold, read [`BuildxDiskUsage`][reemote.modules.buildx.buildx.BuildxDiskUsage] first and guard this request with a
    ``when`` condition or Python branch. Because pruning removes build cache
    records it changes the next [`BuildxDiskUsage`][reemote.modules.buildx.buildx.BuildxDiskUsage] read without being idempotent
    itself.

    Pass ``sudo=True``, ``su=True`` or ``doas=True`` to ``op()`` when pruning a
    rootful builder's cache; omit them for rootless Docker.

    Args:
        ctx (OpContext): Execution context for the operation.
        builder (str | None, optional): Named builder whose cache to prune.
            Defaults to None, which lets Buildx use the selected builder.
        all (bool, optional): Pass ``--all`` to include internal and frontend
            images in the prune. Defaults to False.
        keep_storage (str | None, optional): Maximum cache size to retain,
            rendered as ``--max-used-space <value>`` (for example ``"10GB"``).
            Defaults to None.
        filters (tuple[tuple[str, str], ...], optional): Buildx cache filters as
            ``(key, value)`` pairs (such as ``("until", "24h")``), each rendered
            as ``--filter key=value``. Pass a tuple, not a list, to keep
            ``op()`` arguments hashable. Defaults to ``()``.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    docker buildx prune [--builder <builder>] [--all] [--filter k=v ...] [--max-used-space <size>] --force
    ```

    Always yields one ``BuildxPruneCommand`` with ``--force`` appended so the
    CLI never prompts. Every interpolated value is shell-quoted. The generator
    itself raises no validation errors; a non-zero prune exit during apply
    raises ``CommandError`` via ``send_command``.

    Note: Implementation details
        The operation sets ``ctx.reason = "will prune Buildx cache"``
        unconditionally and yields a single ``BuildxPruneCommand`` carrying
        the raw parameters. ``**kwargs`` absorbs unrelated keywords passed
        through ``op()`` without affecting the command. On ``SimulatedHost``,
        ``send_command`` resets the matching (rootless or elevated)
        ``buildx_disk_usage`` store to its all-empty summary.
    """

    # Pruning is deliberately stateless: BuildxDiskUsage lets callers implement
    # threshold policies outside the operation, while an explicit prune always
    # asks Buildx to reconcile its cache. ``**kwargs`` absorbs global arguments.
    ctx.changed = True
    ctx.reason = "will prune Buildx cache"
    yield BuildxPruneCommand(
        builder=builder,
        all=all,
        keep_storage=keep_storage,
        filters=filters,
    )


async def build(
    ctx: OpContext,
    path: str,
    tags: str | tuple[str, ...] | None = None,
    dockerfile: str | None = None,
    build_args: tuple[tuple[str, str], ...] = (),
    labels: tuple[tuple[str, str], ...] = (),
    target: str | None = None,
    platforms: tuple[str, ...] = (),
    network: str | None = None,
    cache_from: str | tuple[str, ...] | None = None,
    cache_to: str | tuple[str, ...] | None = None,
    secrets: tuple[str, ...] = (),
    pull: bool = False,
    no_cache: bool = False,
    force: bool = False,
    builder: str | None = None,
    push: bool = False,
    load: bool = False,
    build_cmd: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Build a container image with ``docker buildx build``.

    Tag-based idempotence applies **only** when ``load=True``, at least one tag
    is given in ``tags`` and ``force=False``: the operation then checks local
    ``docker image ls`` tags and skips only when every requested tag already
    exists in the local Docker image store for the request's identity. Partial
    matches still build. Push-only builds, builds without ``load=True``,
    untagged builds and ``force=True`` builds never skip on existing local
    tags. Note that ``pull=True`` and ``no_cache=True`` do not bypass a
    tag-presence skip: pass ``force=True`` when they must rebuild over existing
    local tags. Because tag presence alone proves nothing about source changes,
    ``tags`` are a coarse convergence key rather than content addressing.

    Pass ``sudo=True``, ``su=True`` or ``doas=True`` to ``op()`` for rootful
    Docker so both the ``docker image ls`` tag check and ``docker buildx build``
    run under the same privileged identity; omit them for rootless Docker.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str): Build context path, directory or URL on the target host.
            Must be non-empty.
        tags (str | tuple[str, ...] | None, optional): One tag or tuple of tags
            (each rendered as ``-t <tag>``). A bare string is one tag, not a
            comma-separated list. Defaults to None.
        dockerfile (str | None, optional): Dockerfile path rendered as ``-f``.
            Defaults to None.
        build_args (tuple[tuple[str, str], ...], optional): ``(key, value)``
            pairs rendered as ``--build-arg key=value``. Defaults to ``()``.
        labels (tuple[tuple[str, str], ...], optional): ``(key, value)`` pairs
            rendered as ``--label key=value``. Defaults to ``()``.
        target (str | None, optional): Target build stage for ``--target``.
            Defaults to None.
        platforms (tuple[str, ...], optional): Target platforms, comma-joined
            into one ``--platform`` flag. Defaults to ``()``.
        network (str | None, optional): Build network mode for ``--network``.
            Defaults to None.
        cache_from (str | tuple[str, ...] | None, optional): One cache source
            spec or tuple of specs (for example ``"type=registry,ref=..."``),
            each rendered as one ``--cache-from`` flag. Defaults to None.
        cache_to (str | tuple[str, ...] | None, optional): One cache destination
            spec or tuple of specs, each rendered as one ``--cache-to`` flag.
            Defaults to None.
        secrets (tuple[str, ...], optional): BuildKit secret specifications,
            each rendered as one ``--secret`` argument (shell-quoted). Pass
            file/env references rather than secret values inline, since
            command strings appear in apply logs and traces. Defaults to ``()``.
        pull (bool, optional): Add ``--pull`` to always try to pull newer base
            images. Defaults to False.
        no_cache (bool, optional): Add ``--no-cache`` to disable layer cache
            use during the build. Defaults to False.
        force (bool, optional): Build even when every requested tag already
            exists locally with ``load=True``; also skips the tag inventory
            read. Defaults to False.
        builder (str | None, optional): Named Buildx builder for ``--builder``.
            Defaults to None (uses the selected builder).
        push (bool, optional): Add ``--push`` to push results to a registry.
            Mutually exclusive with ``load=True``. Defaults to False.
        load (bool, optional): Add ``--load`` to load the build result into
            the local Docker image store, enabling tag-based idempotence.
            Defaults to False.
        build_cmd (str | None, optional): Command prefix inserted verbatim in
            place of ``docker buildx build`` (for example to wrap the build
            in another command). An empty string falls back to the default.
            Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    docker buildx build [--builder <name>] [-t <tag> ...] [-f <dockerfile>] [--build-arg k=v ...] \
        [--label k=v ...] [--target <stage>] [--platform p1,p2] [--network <net>] \
        [--cache-from <spec> ...] [--cache-to <spec> ...] [--secret <spec> ...] \
        [--pull] [--no-cache] [--push] [--load] <path>
    # Preceded by this read-only check when tag+load idempotence is active:
    docker image ls --format '{{.Repository}}:{{.Tag}}'
    ```

    Yields at most one ``BuildxBuildCommand`` (a single shell command) when a
    build is needed, or nothing when the local tag check satisfies the
    request. Pair options use ``key=value`` form and every value is
    shell-quoted, so pass tuples of pairs and tuples of strings rather than
    lists or dicts to keep ``op()`` kwargs hashable. A failing build at apply
    time raises ``CommandError`` (or ``PrivilegeError`` on rejected
    escalation) through ``send_command``.

    Raises:
        OperationError: When ``path`` is empty or when both ``push`` and
            ``load`` are True; both checks run before any fact read.
        CommandNotFoundError: From the local image-tag check when unelevated
            ``docker`` is missing (exit 127). Note the check only runs for
            ``load=True`` with non-empty ``tags`` and ``force=False``.
        CommandError: From an elevated ``docker image ls`` check exiting
            non-zero (privileged transport fails fast on non-zero exits).
        PrivilegeError: When escalation credentials or permissions are rejected.
        HostConnectionError: When the SSH connection fails during a fact read.

    Note: Implementation details
        ``_tuple_option`` normalizes ``tags``, ``cache_from`` and ``cache_to``:
        ``None`` becomes ``()`` and a single ``str`` becomes a one-element
        tuple (no comma splitting). The private ``_DockerImageTags`` fact is
        awaited only inside ``if tag_list and load and not force:``; it returns
        a ``set`` of ``repository:tag`` lines excluding ``<none>:<none>`` and
        reads ``docker_image_tags`` / ``elevated_docker_image_tags`` on
        ``SimulatedHost`` (or ``docker image ls`` on real transport). Skipping
        returns early with ``ctx.reason`` listing the present tags and
        ``ctx.changed`` left at its default ``False``. The descriptor's
        ``build_cmd`` field receives ``build_cmd or "docker buildx build"``
        so an empty-string override also falls back to the default.
        ``SimulatedHost`` only adds built tags to its image-tag store when
        ``cmd.load`` is True, mirroring Docker's behavior that push-only or
        un-loaded multi-platform builds do not populate local tags.
    """

    # The proposal's tag-based idempotence needs Docker's image inventory;
    # reemote has no docker module, so a private fact supplies that one read.
    # Only --load creates local tags: push-only and cache-only builds must never
    # skip because an unrelated local image already uses the requested tag.
    # Mapping arguments use tuples of pairs to satisfy request hashing.
    if not path:
        raise OperationError("buildx.build requires a context path")
    if push and load:
        raise OperationError("buildx.build cannot use push and load together")
    tag_list = _tuple_option(tags)
    if tag_list and load and not force:
        existing = await ctx.facts.get(
            _DockerImageTags, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
        )
        if all(tag in existing for tag in tag_list):
            ctx.reason = f"image tags already present: {', '.join(tag_list)}"
            return
    ctx.changed = True
    ctx.reason = f"will build image from {path}"
    yield BuildxBuildCommand(
        path=path,
        tags=tag_list,
        dockerfile=dockerfile,
        build_args=build_args,
        labels=labels,
        target=target,
        platforms=platforms,
        network=network,
        cache_from=_tuple_option(cache_from),
        cache_to=_tuple_option(cache_to),
        secrets=secrets,
        pull=pull,
        no_cache=no_cache,
        builder=builder,
        push=push,
        load=load,
        build_cmd=build_cmd or "docker buildx build",
    )


__all__ = [
    "BuildxActiveBuilder",
    "BuildxAvailable",
    "BuildxBuildCommand",
    "BuildxBuilder",
    "BuildxBuilderCommand",
    "BuildxBuilders",
    "BuildxDiskUsage",
    "BuildxDiskUsageInfo",
    "BuildxPruneCommand",
    "build",
    "builder",
    "prune",
    "use",
]
