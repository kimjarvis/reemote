# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Docker Compose inventory and lifecycle operations. The four facts are additions
# to pyinfra's Docker namespace; lifecycle and service-exec parity comes from
# pyinfra 3.x ``docker.compose``/``docker.container_exec``, and pull/build and
# health waiting are the proposal's small Compose-specific wrappers. Unlike
# pyinfra's always-changed ``docker.compose``, ``compose`` reports a real delta
# for ``present=False`` (gating ``down`` on the project facts); ``present=True``
# stays stateless because a faithful recreate-diff needs a config-hash fact.

import asyncio
import json
import posixpath
import re
import shlex
from collections.abc import AsyncGenerator, Iterable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from ...commands import Command, WaitCommand, WaitTimeoutError
from ...core import OpContext, OperationError
from ...hosts import CommandNotFoundError, Host
from ...trace import load_fact


def _compose_command(compose_command: str) -> str:
    """Normalize and quote a CLI prefix such as ``docker compose``."""
    if not compose_command.strip():
        raise OperationError("compose_command must not be empty")
    return shlex.join(shlex.split(compose_command))


def _file_tuple(files: str | tuple[str, ...] | None) -> tuple[str, ...]:
    if files is None:
        return ()
    return (files,) if isinstance(files, str) else tuple(files)


def _compose_file(project_directory: str, compose_file: str) -> str:
    """Rebase one Compose file name onto the project directory.

    Compose resolves ``-f`` against the invoking process's working directory -- on
    a reemote target that is the SSH login directory, never the project -- while
    ``--project-directory`` is the base for every *other* relative path in the
    stack. A relative name therefore addresses a different document than the one
    the caller meant: ``open /home/supervisor/compose.yaml: no such file or
    directory`` when the login directory holds no such file, and silently the
    wrong project when it does. Joining onto ``project_directory`` makes the
    project resolve from one directory; an absolute name already identifies its
    file and passes through untouched, and the join is deliberately unnormalized
    so a ``..`` still resolves through the filesystem rather than lexically.
    """
    if compose_file.startswith("/"):
        return compose_file
    return posixpath.join(project_directory, compose_file)


def _project_args(
    project_directory: str,
    files: str | tuple[str, ...] | None = None,
    project_name: str | None = None,
) -> list[str]:
    """Render the shared global Compose options in a stable order."""
    if not project_directory:
        raise OperationError("project_directory must not be empty")
    args = ["--project-directory", shlex.quote(project_directory)]
    if project_name:
        args.extend(["--project-name", shlex.quote(project_name)])
    for compose_file in _file_tuple(files):
        resolved = _compose_file(project_directory, compose_file)
        args.extend(["-f", shlex.quote(resolved)])
    return args


def _project_key(
    project_directory: str,
    files: str | tuple[str, ...] | None = None,
    project_name: str | None = None,
) -> tuple[str, tuple[str, ...], str | None]:
    return project_directory, _file_tuple(files), project_name


def _effective_project_name(
    project_directory: str, project_name: str | None
) -> str:
    """The name Compose lists this project under in ``compose ls``.

    Mirrors the ``SimulatedHost`` lifecycle mutator's rule: the explicit
    ``project_name`` when given, otherwise the last path segment of the project
    directory (Compose's default naming). Compose also sanitizes a directory-
    derived name (lower-casing, dropping separators), which this helper does
    not, so the match is a best-effort fallback reached only when the service
    fact is empty; a project with any container is caught first by the
    authoritative ``compose ps --all`` read.
    """
    return project_name or project_directory.rstrip("/").rsplit("/", 1)[-1]


def _project_present(
    projects: Iterable[dict[str, Any]],
    services: Iterable[dict[str, Any]],
    project_directory: str,
    project_name: str | None,
) -> bool:
    """Whether a Compose project has anything a ``down`` would remove.

    Service rows from ``compose ps --all`` are authoritative: gathered with the
    exact project selector the ``down`` command uses, so they need no name
    derivation. A ``compose ls --all`` row matching the effective project name is
    the fallback for a project that is registered but reports no service rows (a
    just-created or fully-stopped stack), so it is still torn down rather than
    wrongly skipped. Favouring a spurious ``changed`` over a spurious no-op is
    deliberate -- ``down`` on an empty project is harmless, silently leaving a
    live stack running is not.
    """
    if any(services):
        return True
    name = _effective_project_name(project_directory, project_name)
    return any(row.get("Name") == name for row in projects)


def _json_rows(output: Iterable[str]) -> list[dict[str, Any]]:
    """Decode Compose rows from a JSON array or newline-delimited JSON.

    ``--format json`` has shipped both shapes: a JSON array document (what
    ``compose ls`` emits), and NDJSON rows -- one JSON object per line (what
    ``compose ps`` emits since Compose 2.40), where a single row is a single
    object document. Both shapes decode to the same row list, so the facts and
    the ``up_check`` poll read service state whichever shape the installed CLI
    prints; empty or malformed output still reads as ``[]`` rather than
    raising. A document that parses as anything other than rows is retried as
    newline-delimited JSON, keeping only the lines that decode as objects.

    The NDJSON fallback splits on ``"\\n"`` alone -- never ``str.splitlines``,
    which also splits on the U+2028/U+2029 separators that are legal raw
    inside JSON string values and can appear in a container name.
    """
    text = "\n".join(output)
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError, RecursionError):
        data = None
    if isinstance(data, dict):
        # A single NDJSON row parses as one object document.
        return [data]
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    rows: list[dict[str, Any]] = []
    for line in text.split("\n"):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except (json.JSONDecodeError, TypeError, RecursionError):
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _simulated_state(
    host: Host,
    seam: str,
    *,
    sudo: bool = False,
    su: bool = False,
    doas: bool = False,
) -> Any:
    """Select the invoking Docker identity's simulated fact store."""
    prefix = "elevated_" if sudo or su or doas else ""
    return getattr(host, f"{prefix}{seam}", None)


class _ComposeFact:
    """Shared seam-first, privilege-aware transport for Compose facts."""

    @classmethod
    def parse(cls, output: Iterable[str]) -> Any:
        raise NotImplementedError

    @classmethod
    async def process(cls, host: Host, *args: Any, **kwargs: Any) -> Any:
        state = _simulated_state(
            host,
            cls.SEAM,
            sudo=kwargs.get("sudo", False),
            su=kwargs.get("su", False),
            doas=kwargs.get("doas", False),
        )
        if state is not None:
            return deepcopy(state)
        if any(kwargs.get(flag, False) for flag in ("sudo", "su", "doas")):
            shell = cls.command(*args)
            result = await host.run_shell_privileged_result(
                shell,
                sudo=kwargs.get("sudo", False),
                su=kwargs.get("su", False),
                doas=kwargs.get("doas", False),
            )
            if result.exit_status == 127:
                raise CommandNotFoundError(
                    host.name, shell, result.exit_status, result.stderr
                )
            stdout = result.stdout or ""
        else:
            stdout = await host.run_shell(cls.command(*args))
        # Compose emits one JSON document -- an array or NDJSON rows; joining
        # without splitlines preserves Unicode line separators that are legal
        # inside JSON string values.
        return cls.parse([stdout])


class ComposeProjects(_ComposeFact):
    """Known Docker Compose projects, including stopped projects.

    **Commands:**

    ```bash
    docker compose ls --all --format json
    ```

    **Returns:**

    ```python
    list[dict[str, Any]]
    ```

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError, PrivilegeError
    ```

    Examples:
        Examples can be found in ``examples/modules/docker_compose_v2/docker_compose_v2_projects.py``.
    """

    # A reemote addition to pyinfra's Docker facts. Raw Compose rows are retained
    # so future CLI fields remain visible; empty or malformed output is [].
    SEAM = "docker_compose_projects"
    COMMAND = "docker compose ls --all --format json"

    @classmethod
    def command(cls, compose_command: str = "docker compose") -> str:
        return f"{_compose_command(compose_command)} ls --all --format json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[dict[str, Any]]:
        return _json_rows(output)


class ComposeProjectServices(_ComposeFact):
    """Service containers in one Docker Compose project.

    **Commands:**

    ```bash
    docker compose --project-directory <directory> [--project-name <name>] [-f <file>]... ps --all --format json
    ```

    **Returns:**

    ```python
    list[dict[str, Any]]
    ```

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError, PrivilegeError
    ```

    Examples:
        Examples can be found in ``examples/modules/docker_compose_v2/docker_compose_v2_project_services.py``.
    """

    # The JSON rows include Compose's Service, State, Health and Publishers fields.
    # The project is identified exactly as the operations identify it, including
    # overlay order. Raw rows (rather than a reduced schema) preserve CLI additions.
    SEAM = "docker_compose_services"

    @classmethod
    def command(
        cls,
        project_directory: str,
        files: str | tuple[str, ...] | None = None,
        project_name: str | None = None,
        compose_command: str = "docker compose",
    ) -> str:
        args = _project_args(project_directory, files, project_name)
        return f"{_compose_command(compose_command)} {' '.join(args)} ps --all --format json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[dict[str, Any]]:
        return _json_rows(output)

    @classmethod
    async def process(
        cls,
        host: Host,
        project_directory: str,
        files: str | tuple[str, ...] | None = None,
        project_name: str | None = None,
        compose_command: str = "docker compose",
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> list[dict[str, Any]]:
        key = _project_key(project_directory, files, project_name)
        state = _simulated_state(
            host, cls.SEAM, sudo=sudo, su=su, doas=doas
        )
        if state is not None:
            return deepcopy(state.get(key, []))
        return await super().process(
            host,
            project_directory,
            files,
            project_name,
            compose_command,
            sudo=sudo,
            su=su,
            doas=doas,
        )


class ComposeRenderedConfig(_ComposeFact):
    """Resolved Compose YAML after interpolation and overlay merging.

    **Commands:**

    ```bash
    docker compose --project-directory <directory> [--project-name <name>] [-f <file>]... config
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
        Examples can be found in ``examples/modules/docker_compose_v2/docker_compose_v2_rendered_config.py``.
    """

    # Returns YAML text, not a dict: PyYAML is deliberately not a base-library
    # dependency. Callers can hash/compare the text or opt into parsing it.
    SEAM = "docker_compose_rendered_configs"

    @classmethod
    def command(
        cls,
        project_directory: str,
        files: str | tuple[str, ...] | None = None,
        project_name: str | None = None,
        compose_command: str = "docker compose",
    ) -> str:
        args = _project_args(project_directory, files, project_name)
        return f"{_compose_command(compose_command)} {' '.join(args)} config"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        text = "\n".join(output).strip()
        return text or None

    @classmethod
    async def process(
        cls,
        host: Host,
        project_directory: str,
        files: str | tuple[str, ...] | None = None,
        project_name: str | None = None,
        compose_command: str = "docker compose",
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str | None:
        key = _project_key(project_directory, files, project_name)
        state = _simulated_state(
            host, cls.SEAM, sudo=sudo, su=su, doas=doas
        )
        if state is not None:
            return deepcopy(state.get(key))
        return await super().process(
            host,
            project_directory,
            files,
            project_name,
            compose_command,
            sudo=sudo,
            su=su,
            doas=doas,
        )


class ComposeVersion(_ComposeFact):
    """The installed Docker Compose CLI version, or None when unavailable.

    **Commands:**

    ```bash
    docker compose version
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
        Examples can be found in ``examples/modules/docker_compose_v2/docker_compose_v2_version.py``.
    """

    # Handles both ``Docker Compose version v2.x`` and Compose v1's
    # ``docker-compose version 1.x, build ...`` output.
    SEAM = "docker_compose_version"

    @classmethod
    def command(cls, compose_command: str = "docker compose") -> str:
        return f"{_compose_command(compose_command)} version"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        match = re.search(r"\bversion\s+v?([^\s,]+)", " ".join(output), re.IGNORECASE)
        return match.group(1) if match else None

    @classmethod
    async def process(
        cls,
        host: Host,
        compose_command: str = "docker compose",
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> str | None:
        state = _simulated_state(
            host, cls.SEAM, sudo=sudo, su=su, doas=doas
        )
        if state is not None:
            return state or None
        return await super().process(
            host, compose_command, sudo=sudo, su=su, doas=doas
        )


# --- Operations ---------------------------------------------------------------


@dataclass(frozen=True)
class ComposeCommand(Command):
    """One Compose lifecycle, pull or build invocation."""

    action: str
    project_directory: str
    files: tuple[str, ...] = ()
    project_name: str | None = None
    pull: str | None = None
    build: bool = False
    force_recreate: bool = False
    remove_orphans: bool = True
    remove_volumes: bool = False
    compose_command: str = "docker compose"

    def shell(self) -> str:
        parts = [_compose_command(self.compose_command)]
        parts.extend(_project_args(self.project_directory, self.files, self.project_name))
        if self.action == "up":
            parts.append("up -d")
            if self.pull:
                parts.extend(["--pull", self.pull])
            if self.build:
                parts.append("--build")
            if self.force_recreate:
                parts.append("--force-recreate")
            if self.remove_orphans:
                parts.append("--remove-orphans")
        elif self.action == "down":
            parts.append("down")
            if self.remove_volumes:
                parts.append("-v")
            if self.remove_orphans:
                parts.append("--remove-orphans")
        else:
            parts.append(self.action)
        return " ".join(parts)


@dataclass(frozen=True)
class ComposeServiceExecCommand(Command):
    """Run a one-off command in a Compose service container."""

    project_directory: str
    service: str
    command: str | tuple[str, ...]
    files: tuple[str, ...] = ()
    project_name: str | None = None
    user: str | None = None
    workdir: str | None = None
    env_vars: tuple[tuple[str, str], ...] = ()
    no_deps: bool = True
    compose_command: str = "docker compose"

    def shell(self) -> str:
        parts = [_compose_command(self.compose_command)]
        parts.extend(_project_args(self.project_directory, self.files, self.project_name))
        parts.extend(["run", "--rm"])
        if self.no_deps:
            parts.append("--no-deps")
        if self.user is not None:
            parts.extend(["--user", shlex.quote(self.user)])
        if self.workdir is not None:
            parts.extend(["--workdir", shlex.quote(self.workdir)])
        for key, value in self.env_vars:
            parts.extend(["--env", shlex.quote(f"{key}={value}")])
        parts.append(shlex.quote(self.service))
        if isinstance(self.command, str):
            parts.extend(["sh", "-c", shlex.quote(self.command)])
        else:
            parts.extend(shlex.quote(arg) for arg in self.command)
        return " ".join(parts)


@dataclass(frozen=True)
class ComposeServicesReady:
    """Predicate requiring selected services to run and optionally be healthy."""

    services: tuple[str, ...] = ()
    require_healthy: bool = False

    def __call__(self, rows: list[dict[str, Any]]) -> bool:
        selected = [
            row
            for row in rows
            if not self.services or row.get("Service") in self.services
        ]
        if self.services:
            selected_names = {row.get("Service") for row in selected}
            if any(service not in selected_names for service in self.services):
                return False
        if not selected:
            return False
        for row in selected:
            if str(row.get("State", "")).lower() != "running":
                return False
            if self.require_healthy and str(row.get("Health", "")).lower() != "healthy":
                return False
        return True


@dataclass(frozen=True)
class ComposeUpCheckCommand(WaitCommand):
    """Poll Compose service state until all selected services are ready."""

    project_directory: str
    files: tuple[str, ...] = ()
    project_name: str | None = None
    services: tuple[str, ...] = ()
    require_healthy: bool = False
    timeout: float = 300.0
    interval: float = 5.0
    compose_command: str = "docker compose"
    sudo: bool = False
    su: bool = False
    doas: bool = False

    def __str__(self) -> str:
        return (
            f"wait for Compose project {self.project_name or self.project_directory} "
            f"services {self.services or ('all',)} to be ready every "
            f"{self.interval}s up to {self.timeout}s"
        )

    async def wait(self, host: Host) -> str:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout
        predicate = ComposeServicesReady(self.services, self.require_healthy)
        polls = 0
        while True:
            polls += 1
            rows = await load_fact(
                ComposeProjectServices,
                host,
                self.project_directory,
                self.files,
                self.project_name,
                self.compose_command,
                sudo=self.sudo,
                su=self.su,
                doas=self.doas,
            )
            if predicate(rows):
                return f"Compose services ready after {polls} poll(s)"
            if loop.time() >= deadline:
                raise WaitTimeoutError(
                    f"host {host.name}: {self} -- condition not met within "
                    f"{self.timeout}s (last value: {rows!r})"
                )
            await asyncio.sleep(self.interval)


async def compose(
    ctx: OpContext,
    project_directory: str,
    files: str | tuple[str, ...] | None = None,
    project_name: str | None = None,
    present: bool = True,
    pull: str | None = None,
    build: bool = False,
    force_recreate: bool = False,
    remove_orphans: bool = True,
    remove_volumes: bool = False,
    compose_command: str = "docker compose",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Deploy or remove a Docker Compose stack.

    Args:
        ctx (OpContext): Execution context for the operation.
        project_directory (str): Project directory on the target.
        files (str | tuple[str, ...] | None, optional): Compose files, in overlay
            order; a relative name is read from ``project_directory``, not from
            the SSH login directory. Defaults to None (Compose discovery).
        project_name (str | None, optional): Compose project name. Defaults to
            None (Compose derives it from the directory).
        present (bool, optional): True runs ``up -d`` (always, the operation is
            stateless); False runs ``down`` only while the project is present
            (idempotent removal). Defaults to True.
        pull (str | None, optional): Pull policy: ``always``, ``missing`` or
            ``never``. Defaults to None.
        build (bool, optional): Build before starting. Defaults to False.
        force_recreate (bool, optional): Force service recreation.
            Defaults to False.
        remove_orphans (bool, optional): Remove orphan containers.
            Defaults to True.
        remove_volumes (bool, optional): Remove volumes on ``down``.
            Defaults to False.
        compose_command (str, optional): Compose v2 CLI prefix. Defaults to
            ``"docker compose"``. Legacy Compose v1 is not supported by this
            module's v2 command grammar.
        **kwargs: Additional keyword arguments.

    Yields:
        Command: ``up -d`` always for ``present=True``; ``down`` only when the
            project is present for ``present=False`` (idempotent removal).

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError, OperationError, PrivilegeError
    ```

    Examples:
        Examples can be found in ``examples/modules/docker_compose_v2/docker_compose_v2_compose.py``.
    """

    # ``present=True`` keeps pyinfra ``docker.compose`` parity: deliberately
    # non-idempotent and always yields, because Compose itself reconciles the
    # stack and a faithful recreate-diff needs a config-hash/dry-run fact neither
    # project fact provides (deliberately deferred). ``present=False``
    # instead reports a real delta: ``down`` is emitted only when the project is
    # actually there, so a repeat removal is a no-op. ``files`` uses tuples
    # because op() arguments must be hashable; the request's ``env``
    # meta-parameter is rendered by the driver for interpolation. ``**kwargs``
    # absorbs globals.
    if pull is not None and pull not in ("always", "missing", "never"):
        raise OperationError(
            'compose pull must be one of None, "always", "missing", "never"'
        )
    file_list = _file_tuple(files)
    _project_args(project_directory, file_list, project_name)
    _compose_command(compose_command)

    if not present:
        # Read the authoritative service fact first, as the request's resolved
        # identity so the check inspects the same Docker daemon the ``down``
        # command will act on (the ``up_check`` poll reads the same way).
        services = await ctx.facts.get(
            ComposeProjectServices,
            project_directory,
            file_list,
            project_name,
            compose_command,
            sudo=ctx.sudo,
            su=ctx.su,
            doas=ctx.doas,
        )
        # Only when no service row proves presence do we consult the project
        # list (which includes stopped projects), saving an extra remote read
        # on the common "tear down a running stack" path.
        projects = (
            []
            if any(services)
            else await ctx.facts.get(
                ComposeProjects,
                compose_command,
                sudo=ctx.sudo,
                su=ctx.su,
                doas=ctx.doas,
            )
        )
        if not _project_present(projects, services, project_directory, project_name):
            ctx.reason = f"Compose project already absent in {project_directory}"
            return
        ctx.changed = True
        ctx.reason = f"remove Compose project from {project_directory}"
        yield ComposeCommand(
            action="down",
            project_directory=project_directory,
            files=file_list,
            project_name=project_name,
            remove_orphans=remove_orphans,
            remove_volumes=remove_volumes,
            compose_command=compose_command,
        )
        return

    ctx.changed = True
    ctx.reason = f"deploy Compose project from {project_directory}"
    yield ComposeCommand(
        action="up",
        project_directory=project_directory,
        files=file_list,
        project_name=project_name,
        pull=pull,
        build=build,
        force_recreate=force_recreate,
        remove_orphans=remove_orphans,
        remove_volumes=remove_volumes,
        compose_command=compose_command,
    )


async def pull_or_build(
    ctx: OpContext,
    project_directory: str,
    files: str | tuple[str, ...] | None = None,
    project_name: str | None = None,
    pull: bool = True,
    build: bool = True,
    compose_command: str = "docker compose",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Pull images or build services for a Docker Compose project.

    Args:
        ctx (OpContext): Execution context for the operation.
        project_directory (str): Project directory on the target.
        files (str | tuple[str, ...] | None, optional): Compose files, in overlay
            order; a relative name is read from ``project_directory``, not from
            the SSH login directory. Defaults to None.
        project_name (str | None, optional): Compose project name. Defaults to
            None.
        pull (bool, optional): Run ``compose pull``. Defaults to True.
        build (bool, optional): Run ``compose build``. Defaults to True.
        compose_command (str, optional): Compose CLI prefix. Defaults to
            ``"docker compose"``.
        **kwargs: Additional keyword arguments.

    Yields:
        Command: One command per selected action (the operation is stateless).

    **Raises:**

    ```python
    OperationError
    ```

    Examples:
        Examples can be found in ``examples/modules/docker_compose_v2/docker_compose_v2_pull_or_build.py``.
    """

    # The proposal's Compose-specific wrapper. Both actions are non-idempotent;
    # the two-command order is fixed across hosts and phases.
    file_list = _file_tuple(files)
    _project_args(project_directory, file_list, project_name)
    _compose_command(compose_command)
    actions = []
    if pull:
        actions.append("pull")
    if build:
        actions.append("build")
    if not actions:
        raise OperationError("pull_or_build requires pull or build to be True")
    ctx.changed = True
    ctx.reason = f"{' and '.join(actions)} Compose project in {project_directory}"
    for action in actions:
        yield ComposeCommand(
            action=action,
            project_directory=project_directory,
            files=file_list,
            project_name=project_name,
            compose_command=compose_command,
        )


async def service_exec(
    ctx: OpContext,
    project_directory: str,
    service: str,
    command: str | tuple[str, ...],
    files: str | tuple[str, ...] | None = None,
    project_name: str | None = None,
    user: str | None = None,
    workdir: str | None = None,
    env_vars: tuple[tuple[str, str], ...] = (),
    no_deps: bool = True,
    compose_command: str = "docker compose",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Run a one-off command in a Docker Compose service container.

    Args:
        ctx (OpContext): Execution context for the operation.
        project_directory (str): Project directory on the target.
        service (str): Compose service to run.
        command (str | tuple[str, ...]): Shell command string or explicit argv.
        files (str | tuple[str, ...] | None, optional): Compose files, in overlay
            order; a relative name is read from ``project_directory``, not from
            the SSH login directory. Defaults to None.
        project_name (str | None, optional): Compose project name. Defaults to
            None.
        user (str | None, optional): Container user. Defaults to None.
        workdir (str | None, optional): Container working directory. Defaults to
            None.
        env_vars (tuple[tuple[str, str], ...], optional): Container environment
            pairs (``--env``). Defaults to (). This is distinct from the
            request's ``env`` meta-parameter, which configures the Compose CLI.
        no_deps (bool, optional): Do not start linked services. Defaults to True.
        compose_command (str, optional): Compose CLI prefix. Defaults to
            ``"docker compose"``.
        **kwargs: Additional keyword arguments.

    Yields:
        Command: The one-off service command, always (the operation is stateless).

    **Raises:**

    ```python
    OperationError
    ```

    Examples:
        Examples can be found in ``examples/modules/docker_compose_v2/docker_compose_v2_service_exec.py``.
    """

    # Extends pyinfra's ``docker.container_exec`` with Compose project/file
    # selection. ``compose run --rm`` creates a one-off container; ``--no-deps``
    # is the safe migration-command default. String commands use ``sh -c``;
    # tuples are passed as argv. ``env_vars`` avoids colliding with ``op()``'s
    # request-level ``env`` meta-parameter. ``docker compose run`` has no
    # ``--privileged`` or ``--tty`` flags (it only offers ``--no-tty`` and
    # capability flags), so the operation exposes neither and rejects either
    # option with ``OperationError``. ``**kwargs`` absorbs global arguments.
    if not service:
        raise OperationError("service_exec requires a service")
    if not command:
        raise OperationError("service_exec requires a command")
    if "privileged" in kwargs or "tty" in kwargs:
        raise OperationError(
            "service_exec does not support the privileged or tty options: "
            "docker compose run has no matching flags; configure them in the "
            "Compose service definition instead"
        )
    file_list = _file_tuple(files)
    _project_args(project_directory, file_list, project_name)
    _compose_command(compose_command)
    ctx.changed = True
    ctx.reason = f"run one-off command in Compose service {service}"
    yield ComposeServiceExecCommand(
        project_directory=project_directory,
        service=service,
        command=command,
        files=file_list,
        project_name=project_name,
        user=user,
        workdir=workdir,
        env_vars=tuple(env_vars),
        no_deps=no_deps,
        compose_command=compose_command,
    )


async def up_check(
    ctx: OpContext,
    project_directory: str,
    files: str | tuple[str, ...] | None = None,
    project_name: str | None = None,
    services: tuple[str, ...] = (),
    require_healthy: bool = False,
    timeout: float = 300.0,
    interval: float = 5.0,
    compose_command: str = "docker compose",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Wait for Docker Compose services to run and optionally become healthy.

    Args:
        ctx (OpContext): Execution context for the operation.
        project_directory (str): Project directory on the target.
        files (str | tuple[str, ...] | None, optional): Compose files, in overlay
            order; a relative name is read from ``project_directory``, not from
            the SSH login directory. Defaults to None.
        project_name (str | None, optional): Compose project name. Defaults to
            None.
        services (tuple[str, ...], optional): Services that must be present.
            Defaults to () (all reported services).
        require_healthy (bool, optional): Require Health to equal ``healthy``
            instead of only State ``running``. Defaults to False.
        timeout (float, optional): Seconds before raising ``WaitTimeoutError``.
            Defaults to 300.0.
        interval (float, optional): Seconds between polls. Defaults to 5.0.
        compose_command (str, optional): Compose CLI prefix. Defaults to
            ``"docker compose"``.
        **kwargs: Additional keyword arguments.

    Yields:
        Command: The readiness wait, always (a wait is not idempotent).

    **Raises:**

    ```python
    CommandNotFoundError, HostConnectionError, OperationError, PrivilegeError, WaitTimeoutError
    ```

    Examples:
        Examples can be found in ``examples/modules/docker_compose_v2/docker_compose_v2_up_check.py``.
    """

    # Like every wait, reads no facts and always yields: branching on pre-apply
    # state would break determinism. The poll uses the request's resolved
    # privilege flags so it inspects the same Docker identity as ``compose``.
    file_list = _file_tuple(files)
    _project_args(project_directory, file_list, project_name)
    _compose_command(compose_command)
    if timeout < 0 or interval <= 0:
        raise OperationError("up_check requires timeout >= 0 and interval > 0")
    ctx.changed = True
    ctx.reason = f"wait for Compose services in {project_directory} to be ready"
    yield ComposeUpCheckCommand(
        project_directory=project_directory,
        files=file_list,
        project_name=project_name,
        services=tuple(services),
        require_healthy=require_healthy,
        timeout=timeout,
        interval=interval,
        compose_command=compose_command,
        sudo=ctx.sudo,
        su=ctx.su,
        doas=ctx.doas,
    )


__all__ = [
    "ComposeCommand",
    "ComposeProjectServices",
    "ComposeProjects",
    "ComposeRenderedConfig",
    "ComposeServiceExecCommand",
    "ComposeServicesReady",
    "ComposeUpCheckCommand",
    "ComposeVersion",
    "compose",
    "pull_or_build",
    "service_exec",
    "up_check",
]
