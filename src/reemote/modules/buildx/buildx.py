# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Docker Buildx builder facts, cache facts, lifecycle operations and build wrapper.
# The facts extend the Docker inventory surface; the operations adapt the user's
# pyinfra Buildx proposal to reemote's async-generator command model.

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
    """Attributes:

        driver (str): Builder driver, such as ``docker-container``.
        status (str): Aggregate builder status.
        platforms (list[str]): Platforms reported by the builder nodes.
        endpoint (str): First node endpoint, or an empty string when unknown.
        is_default (bool): Whether this is the selected builder.
    """

    driver: str
    status: str
    platforms: list[str]
    endpoint: str
    is_default: bool


class BuildxDiskUsageInfo(TypedDict):
    """Attributes:

        total (str): Total cache size reported by Buildx.
        reclaimable (str): Reclaimable cache size reported by Buildx.
        shared (str): Shared cache size reported by Buildx.
        private (str): Private cache size reported by Buildx.
    """

    total: str
    reclaimable: str
    shared: str
    private: str


def _empty_disk_usage() -> BuildxDiskUsageInfo:
    return {"total": "", "reclaimable": "", "shared": "", "private": ""}


def _strip_node_marker(value: str) -> str:
    value = value.strip()
    return value.removeprefix("\\_").strip()


def _status_from(columns: Iterable[str]) -> str:
    statuses = {"running", "inactive", "error", "starting", "stopping", "unknown"}
    for column in columns:
        value = column.strip().lower()
        if value in statuses:
            return value
    return ""


def _platforms_from(columns: Iterable[str]) -> list[str]:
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
    """Parse ``docker buildx ls --no-trunc`` table output."""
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
    for name, builder in _parse_buildx_builders(output).items():
        if builder["is_default"]:
            return name
    return None


def _parse_disk_usage(output: Iterable[str]) -> BuildxDiskUsageInfo:
    usage = _empty_disk_usage()
    for line in output:
        key, separator, value = line.partition(":")
        normalized = key.strip().lower()
        if separator and normalized in usage:
            usage[normalized] = value.strip()
    return usage


class _BuildxFact:
    """Shared seam-first transport for Buildx facts."""

    SEAM: str
    COMMAND: str

    @classmethod
    def parse(cls, output: Iterable[str]) -> Any:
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

    **Commands:**

    ```bash
    docker buildx version
    sudo docker buildx version    # flagged sudo/su/doas
    ```

    **Returns:**

    ```python
    bool
    ```

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError, PrivilegeError
    ```

    Examples:
        Examples can be found in ``examples/modules/buildx/buildx_available.py``.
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
    """All Docker Buildx builder instances and their nodes.

    **Commands:**

    ```bash
    docker buildx ls --no-trunc
    sudo docker buildx ls --no-trunc    # flagged sudo/su/doas
    ```

    **Returns:**

    ```python
    dict[str, BuildxBuilder]
    ```

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError, PrivilegeError
    ```

    Examples:
        Examples can be found in ``examples/modules/buildx/buildx_builders.py``.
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
    """The currently selected Docker Buildx builder.

    **Commands:**

    ```bash
    docker buildx ls --no-trunc
    sudo docker buildx ls --no-trunc    # flagged sudo/su/doas
    ```

    **Returns:**

    ```python
    str | None
    ```

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError, PrivilegeError
    ```

    Examples:
        Examples can be found in ``examples/modules/buildx/buildx_active_builder.py``.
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
    """Disk usage totals for the selected Docker Buildx builder.

    **Commands:**

    ```bash
    docker buildx du
    sudo docker buildx du    # flagged sudo/su/doas
    ```

    **Returns:**

    ```python
    BuildxDiskUsageInfo
    ```

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError, PrivilegeError
    ```

    Examples:
        Examples can be found in ``examples/modules/buildx/buildx_disk_usage.py``.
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
    """Private tag inventory used by ``buildx.build`` idempotence."""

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
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(value)


@dataclass(frozen=True)
class BuildxBuilderCommand(Command):
    """One Buildx builder create, remove, inspect or selection command."""

    action: Literal["create", "remove", "inspect", "use"]
    builder: str
    driver: str = "docker-container"
    platforms: tuple[str, ...] = ()
    driver_opts: tuple[tuple[str, str], ...] = ()
    config: str | None = None
    bootstrap: bool = False

    def shell(self) -> str:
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
    """One non-interactive Buildx cache prune invocation."""

    builder: str | None = None
    all: bool = False
    keep_storage: str | None = None
    filters: tuple[tuple[str, str], ...] = ()

    def shell(self) -> str:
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
    """One ``docker buildx build`` invocation with build and cache options."""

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
    """Create, remove, bootstrap or select a Docker Buildx builder.

    Args:
        ctx (OpContext): Execution context for the operation.
        builder (str): Builder instance name.
        driver (str, optional): Builder driver. Defaults to ``docker-container``.
        platforms (tuple[str, ...], optional): Desired builder platforms.
            Defaults to ().
        driver_opts (tuple[tuple[str, str], ...], optional): Driver options.
            Defaults to ().
        config (str | None, optional): Path to a BuildKit configuration file.
            Defaults to None.
        bootstrap (bool, optional): Bootstrap a newly created or inactive
            builder. Defaults to True.
        use (bool, optional): Select the builder after reconciliation.
            Defaults to True.
        present (bool, optional): Whether the builder should exist.
            Defaults to True.
        force (bool, optional): Recreate an existing builder even when it
            matches. Defaults to False.
        **kwargs: Additional keyword arguments.

    Yields:
        Command: Generated Buildx builder lifecycle commands.

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError, OperationError, PrivilegeError
    ```

    Examples:
        Examples can be found in ``examples/modules/buildx/buildx_builder.py``.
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
    """Select a Docker Buildx builder.

    Args:
        ctx (OpContext): Execution context for the operation.
        builder (str): Builder instance name.
        **kwargs: Additional keyword arguments.

    Yields:
        Command: The generated ``docker buildx use`` command when needed.

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError, OperationError, PrivilegeError
    ```

    Examples:
        Examples can be found in ``examples/modules/buildx/buildx_use.py``.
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
    """Prune Docker Buildx cache without prompting.

    Args:
        ctx (OpContext): Execution context for the operation.
        builder (str | None, optional): Builder whose cache should be pruned.
            Defaults to the selected builder.
        all (bool, optional): Include internal and frontend images.
            Defaults to False.
        keep_storage (str | None, optional): Maximum cache size to retain,
            rendered as ``--max-used-space``. Defaults to None.
        filters (tuple[tuple[str, str], ...], optional): Buildx cache filters.
            Defaults to ().
        **kwargs: Additional keyword arguments.

    Yields:
        Command: The generated Buildx prune command, always.

    **Raises:**

    ```python
    None
    ```

    Examples:
        Examples can be found in ``examples/modules/buildx/buildx_prune.py``.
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
    """Build a container image with Docker Buildx.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str): Build context path or URL on the target.
        tags (str | tuple[str, ...] | None, optional): Tags to apply. With
            ``load=True``, existing local tags make the operation idempotent.
            Defaults to None.
        dockerfile (str | None, optional): Dockerfile path. Defaults to None.
        build_args (tuple[tuple[str, str], ...], optional): Build arguments.
            Defaults to ().
        labels (tuple[tuple[str, str], ...], optional): Image labels.
            Defaults to ().
        target (str | None, optional): Target build stage. Defaults to None.
        platforms (tuple[str, ...], optional): Target platforms.
            Defaults to ().
        network (str | None, optional): Build network mode. Defaults to None.
        cache_from (str | tuple[str, ...] | None, optional): Cache sources.
            Defaults to None.
        cache_to (str | tuple[str, ...] | None, optional): Cache destinations.
            Defaults to None.
        secrets (tuple[str, ...], optional): Build secret specifications.
            Defaults to ().
        pull (bool, optional): Always pull base images. Defaults to False.
        no_cache (bool, optional): Disable the build cache. Defaults to False.
        force (bool, optional): Build even when every tag exists.
            Defaults to False.
        builder (str | None, optional): Named Buildx builder. Defaults to None.
        push (bool, optional): Push the built image. Defaults to False.
        load (bool, optional): Load the result into the Docker image store,
            enabling tag-based idempotence. Defaults to False.
        build_cmd (str | None, optional): Build command prefix. Defaults to
            ``docker buildx build``.
        **kwargs: Additional keyword arguments.

    Yields:
        Command: The generated Buildx build command when a build is needed.

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError, OperationError, PrivilegeError
    ```

    Examples:
        Examples can be found in ``examples/modules/buildx/buildx_build.py``.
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
