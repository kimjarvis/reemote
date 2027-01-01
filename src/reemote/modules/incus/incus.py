# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Incus instance, storage pool, network and profile management.
#
# Facts read the target host's Incus state through JSON-producing CLI commands.
# Operations compare those facts with the requested state and yield one typed command
# descriptor per required mutation. Collection arguments are tuples so ``op()``
# requests remain hashable.

import json
import shlex
from collections.abc import AsyncGenerator, Iterable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal, TypedDict, cast

from ...commands import Command
from ...core import OpContext, OperationError
from ...hosts import CommandNotFoundError, Host


def _project_flag(project: str | None) -> str:
    """Render the inherited project flag when a project was requested.

    Args:
        project (str | None): The ``project`` parameter.
    """
    return f" --project {shlex.quote(project)}" if project else ""


def _parse_named_json(output: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Parse an Incus JSON array into a name-keyed mapping.

    Incus list commands return one JSON array. Empty, malformed or non-array output
      reads as an empty mapping, and entries without a string name are ignored so fact
      parsing remains pure and total.

    Args:
        output (Iterable[str]): The ``output`` parameter.
    """
    try:
        data = json.loads("".join(output))
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError, RecursionError):
        return {}
    if not isinstance(data, list):
        return {}
    result: dict[str, dict[str, Any]] = {}
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            result[item["name"]] = item
    return result


def _config_pairs(config: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
    """Validate and normalize config pairs using mapping semantics.

    Args:
        config (tuple[tuple[str, str], ...]): The ``config`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
        TypeError: When an argument has an unsupported type.
    """
    pairs: dict[str, str] = {}
    for entry in config:
        if isinstance(entry, (str, bytes)):
            raise TypeError(f"invalid config entry {entry!r}: expected (key, value)")
        try:
            key, value = entry
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"invalid config entry {entry!r}: expected (key, value)"
            ) from exc
        if not isinstance(key, str) or not key or not isinstance(value, str):
            raise ValueError(
                f"invalid config entry {entry!r}: expected string key/value"
            )
        pairs[key] = value
    return tuple(pairs.items())


def _device_pairs(
    devices: tuple[tuple[str, tuple[tuple[str, str], ...]], ...],
) -> tuple[tuple[str, tuple[tuple[str, str], ...]], ...]:
    """Validate devices and require the positional Incus device type.

    Args:
        devices (tuple[tuple[str, tuple[tuple[str, str], ...]], ...]): The ``devices``
            parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
        TypeError: When an argument has an unsupported type.
    """
    result: dict[str, tuple[tuple[str, str], ...]] = {}
    for entry in devices:
        if isinstance(entry, (str, bytes)):
            raise TypeError(f"invalid device entry {entry!r}")
        try:
            device_name, properties = entry
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"invalid device entry {entry!r}: expected (name, properties)"
            ) from exc
        if not isinstance(device_name, str) or not device_name:
            raise ValueError(f"invalid device name {device_name!r}")
        pairs = _config_pairs(properties)
        spec = dict(pairs)
        if not spec.get("type"):
            raise ValueError(f"device {device_name!r} requires a non-empty 'type'")
        result[device_name] = pairs
    return tuple(result.items())


def _render_pairs(pairs: tuple[tuple[str, str], ...]) -> list[str]:
    """Render config pairs as shell-quoted ``key=value`` arguments.

    Args:
        pairs (tuple[tuple[str, str], ...]): The ``pairs`` parameter.
    """
    return [shlex.quote(f"{key}={value}") for key, value in pairs]


# --- Facts -------------------------------------------------------------------


class IncusInstance(TypedDict, total=False):
    """``IncusInstance`` response fields.

    Attributes:

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """


class IncusStoragePool(TypedDict, total=False):
    """``IncusStoragePool`` response fields.

    Attributes:

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """


class IncusNetwork(TypedDict, total=False):
    """``IncusNetwork`` response fields.

    Attributes:

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """


class IncusProfile(TypedDict, total=False):
    """``IncusProfile`` response fields.

    Attributes:

    Note: Implementation details
        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """


class _IncusJsonFact:
    """Shared seam-first transport for Incus JSON list facts.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `project` | <code>str &#124; None</code> | Incus project to scope the listing to (`--project`); `None` or an empty string uses the daemon's default project. | `None` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Returns:**

    ``dict[str, dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """

    SEAM: str
    COMMAND_PREFIX: str

    @classmethod
    def command(cls, project: str | None = None) -> str:
        """Render the project-scoped JSON listing command.

        """
        return f"{cls.COMMAND_PREFIX}{_project_flag(project)} --format json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Parse one Incus JSON listing. Pure and testable.

        """
        return _parse_named_json(output)

    @classmethod
    async def process(
        cls,
        host: Host,
        project: str | None = None,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> dict[str, dict[str, Any]]:
        elevated = sudo or su or doas
        seam = f"elevated_{cls.SEAM}" if elevated else cls.SEAM
        state = getattr(host, seam, None)
        if state is not None:
            # SimulatedHost seam: nested config/devices must not be mutable
            # through the returned fact value.
            return deepcopy(state)
        shell = cls.command(project)
        if elevated:
            result = await host.run_shell_privileged_result(
                shell, sudo=sudo, su=su, doas=doas
            )
            if result.exit_status == 127:
                raise CommandNotFoundError(
                    host.name, shell, result.exit_status, result.stderr
                )
            stdout = result.stdout or ""
        else:
            stdout = await host.run_shell(shell)
        # Pass the complete document as one item: splitlines() would alter
        # legal Unicode line-separator characters inside JSON strings.
        return cls.parse([stdout])


class IncusInstances(_IncusJsonFact):
    """All Incus instances (containers and virtual machines), keyed by name.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `project` | <code>str &#124; None</code> | Incus project to scope the listing to (`--project`); `None` or an empty string uses the daemon's default project. | `None` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    incus list [--project <project>] --format json
    ```

    **Returns:**

    ``dict[str, IncusInstance]``

    ::: reemote.modules.incus.incus.IncusInstance
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        There is no ``requires_command`` gate: a missing binary raises ``CommandNotFoundError``. The complete JSON records
          survive under their instance names.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``incus_instances`` state store, deep-copying simulated values before returning.
    """

    # The proposal's FactBase-style ``requires_command`` gate is deliberately
    # dropped: reemote reports a missing binary as CommandNotFoundError. The
    # complete JSON records survive under their instance names.
    SEAM = "incus_instances"
    COMMAND_PREFIX = "incus list"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, IncusInstance]:
        """Parse the instance listing into a name-keyed mapping.

        """
        return cast(dict[str, IncusInstance], super().parse(output))


class IncusStoragePools(_IncusJsonFact):
    """All Incus storage pools, keyed by pool name.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `project` | <code>str &#124; None</code> | Incus project to scope the listing to (`--project`); `None` or an empty string uses the daemon's default project. | `None` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    incus storage list [--project <project>] --format json
    ```

    **Returns:**

    ``dict[str, IncusStoragePool]``

    ::: reemote.modules.incus.incus.IncusStoragePool
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        ``--project`` is inherited by ``incus storage list``; each complete pool record survives under its
          name.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``incus_storage_pools`` state store, deep-copying simulated values before returning.
    """

    # ``--project`` is inherited by ``incus storage list``; each complete pool
    # record survives under its name.
    SEAM = "incus_storage_pools"
    COMMAND_PREFIX = "incus storage list"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, IncusStoragePool]:
        """Parse the storage pool listing into a name-keyed mapping.

        """
        return cast(dict[str, IncusStoragePool], super().parse(output))


class IncusNetworks(_IncusJsonFact):
    """All Incus networks, keyed by network name.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `project` | <code>str &#124; None</code> | Incus project to scope the listing to (`--project`); `None` or an empty string uses the daemon's default project. | `None` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    incus network list [--project <project>] --format json
    ```

    **Returns:**

    ``dict[str, IncusNetwork]``

    ::: reemote.modules.incus.incus.IncusNetwork
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Both managed and unmanaged network records survive under their names.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``incus_networks`` state store, deep-copying simulated values before returning.
    """

    # Both managed and unmanaged network records survive under their names.
    SEAM = "incus_networks"
    COMMAND_PREFIX = "incus network list"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, IncusNetwork]:
        """Parse the network listing into a name-keyed mapping.

        """
        return cast(dict[str, IncusNetwork], super().parse(output))


class IncusProfiles(_IncusJsonFact):
    """All Incus profiles with their config and devices, keyed by name.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `project` | <code>str &#124; None</code> | Incus project to scope the listing to (`--project`); `None` or an empty string uses the daemon's default project. | `None` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    incus profile list [--project <project>] --format json
    ```

    **Returns:**

    ``dict[str, IncusProfile]``

    ::: reemote.modules.incus.incus.IncusProfile
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The profile listing already includes each profile's config and devices, so
          ensure_profile needs no second per-profile read.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``incus_profiles`` state store, deep-copying simulated values before returning.
    """

    # The profile listing already includes each profile's config and devices,
    # so ensure_profile needs no second per-profile read.
    SEAM = "incus_profiles"
    COMMAND_PREFIX = "incus profile list"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, IncusProfile]:
        """Parse the profile listing into a name-keyed mapping.

        """
        return cast(dict[str, IncusProfile], super().parse(output))


# --- Operations --------------------------------------------------------------


@dataclass(frozen=True)
class IncusStorageCreateCommand(Command):
    """``incus storage create [--project ...] <pool> <driver> [key=value ...]``.

    Yielded by [`ensure_storage_pool`][reemote.modules.incus.incus.ensure_storage_pool] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``pool_name``, ``driver``, ``config``, ``project``.
    """

    pool_name: str
    driver: str
    config: tuple[tuple[str, str], ...] = ()
    project: str | None = None

    def shell(self) -> str:
        parts = ["incus", "storage", f"create{_project_flag(self.project)}"]
        parts.extend([shlex.quote(self.pool_name), shlex.quote(self.driver)])
        parts.extend(_render_pairs(self.config))
        return " ".join(parts)


@dataclass(frozen=True)
class IncusNetworkCreateCommand(Command):
    """``incus network create [--project ...] <name> --type=<type> [key=value ...]``.

    Yielded by [`ensure_network`][reemote.modules.incus.incus.ensure_network] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``network_name``, ``network_type``, ``config``, ``project``.
    """

    network_name: str
    network_type: str = "bridge"
    config: tuple[tuple[str, str], ...] = ()
    project: str | None = None

    def shell(self) -> str:
        parts = ["incus", "network", f"create{_project_flag(self.project)}"]
        parts.extend(
            [
                shlex.quote(self.network_name),
                f"--type={shlex.quote(self.network_type)}",
            ]
        )
        parts.extend(_render_pairs(self.config))
        return " ".join(parts)


@dataclass(frozen=True)
class IncusProfileCreateCommand(Command):
    """``incus profile create [--project ...] <profile>``.

    Yielded by [`ensure_profile`][reemote.modules.incus.incus.ensure_profile] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``profile_name``, ``project``.
    """

    profile_name: str
    project: str | None = None

    def shell(self) -> str:
        return (
            f"incus profile create{_project_flag(self.project)} "
            f"{shlex.quote(self.profile_name)}"
        )


@dataclass(frozen=True)
class IncusProfileDeviceAddCommand(Command):
    """``incus profile device add ... <profile> <device> <type> [key=value ...]``.

    Yielded by [`ensure_profile`][reemote.modules.incus.incus.ensure_profile] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``profile_name``, ``device_name``, ``device_type``, ``config``, ``project``.
    """

    profile_name: str
    device_name: str
    device_type: str
    config: tuple[tuple[str, str], ...] = ()
    project: str | None = None

    def shell(self) -> str:
        parts = ["incus", "profile", "device", f"add{_project_flag(self.project)}"]
        parts.extend(
            [
                shlex.quote(self.profile_name),
                shlex.quote(self.device_name),
                shlex.quote(self.device_type),
            ]
        )
        parts.extend(_render_pairs(self.config))
        return " ".join(parts)


@dataclass(frozen=True)
class IncusProfileDeviceSetCommand(Command):
    """``incus profile device set ... <profile> <device> <key>=<value>``.

    Yielded by [`ensure_profile`][reemote.modules.incus.incus.ensure_profile] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``profile_name``, ``device_name``, ``key``, ``value``, ``project``.
    """

    profile_name: str
    device_name: str
    key: str
    value: str
    project: str | None = None

    def shell(self) -> str:
        return (
            f"incus profile device set{_project_flag(self.project)} "
            f"{shlex.quote(self.profile_name)} {shlex.quote(self.device_name)} "
            f"{shlex.quote(f'{self.key}={self.value}')}"
        )


@dataclass(frozen=True)
class IncusSetCommand(Command):
    """``incus <resource> set ... <target> <key>=<value>``.

    Yielded by [`ensure_storage_pool`][reemote.modules.incus.incus.ensure_storage_pool] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``resource``, ``target``, ``key``, ``value``, ``project``.
    """

    resource: Literal["storage", "network", "profile", "config"]
    target: str
    key: str
    value: str
    project: str | None = None

    def shell(self) -> str:
        return (
            f"incus {self.resource} set{_project_flag(self.project)} "
            f"{shlex.quote(self.target)} {shlex.quote(f'{self.key}={self.value}')}"
        )


@dataclass(frozen=True)
class IncusLaunchCommand(Command):
    """``incus launch [--project ...] <image> <name> [--vm] [-p ...] [-c ...]``.

    Yielded by [`ensure_instance`][reemote.modules.incus.incus.ensure_instance] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``image``, ``instance_name``, ``profiles``, ``config``, ``vm``, ``project``.
    """

    image: str
    instance_name: str
    profiles: tuple[str, ...] = ()
    config: tuple[tuple[str, str], ...] = ()
    vm: bool = False
    project: str | None = None

    def shell(self) -> str:
        parts = ["incus", f"launch{_project_flag(self.project)}"]
        parts.extend([shlex.quote(self.image), shlex.quote(self.instance_name)])
        if self.vm:
            parts.append("--vm")
        for profile in self.profiles:
            parts.extend(["--profile", shlex.quote(profile)])
        for key, value in self.config:
            parts.extend(["--config", shlex.quote(f"{key}={value}")])
        return " ".join(parts)


@dataclass(frozen=True)
class IncusInitCommand(Command):
    """``incus init [--project ...] <image> <name> [--vm] [-p ...] [-c ...]``.

    Yielded by [`ensure_instance`][reemote.modules.incus.incus.ensure_instance] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``image``, ``instance_name``, ``profiles``, ``config``, ``vm``, ``project``.
    """

    image: str
    instance_name: str
    profiles: tuple[str, ...] = ()
    config: tuple[tuple[str, str], ...] = ()
    vm: bool = False
    project: str | None = None

    def shell(self) -> str:
        parts = ["incus", f"init{_project_flag(self.project)}"]
        parts.extend([shlex.quote(self.image), shlex.quote(self.instance_name)])
        if self.vm:
            parts.append("--vm")
        for profile in self.profiles:
            parts.extend(["--profile", shlex.quote(profile)])
        for key, value in self.config:
            parts.extend(["--config", shlex.quote(f"{key}={value}")])
        return " ".join(parts)


@dataclass(frozen=True)
class IncusStateCommand(Command):
    """``incus start|stop [--project ...] <instance>``.

    Yielded by [`ensure_instance`][reemote.modules.incus.incus.ensure_instance] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``instance_name``, ``action``, ``project``.
    """

    instance_name: str
    action: Literal["start", "stop"]
    project: str | None = None

    def shell(self) -> str:
        return (
            f"incus {self.action}{_project_flag(self.project)} "
            f"{shlex.quote(self.instance_name)}"
        )


async def ensure_storage_pool(
    ctx: OpContext,
    pool_name: str,
    driver: str,
    config: tuple[tuple[str, str], ...] = (),
    project: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure an Incus storage pool exists with the requested config keys.

    Args:
        ctx (OpContext): Execution context for the operation.
        pool_name (str): The storage pool name to manage.
        driver (str): The storage driver used when creating the pool.
        config (tuple[tuple[str, str], ...], optional): Configuration pairs to
            create or reconcile. ``source`` is creation-only and must match on an existing
            pool. Defaults to ().
        project (str | None, optional): Incus project to manage. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated Incus storage pool commands.

    Descriptor types yielded on changes: ``IncusStorageCreateCommand``, ``IncusSetCommand``.

    Raises:
        OperationError: When the requested state cannot be applied to the host.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import incus, op

        yield op(
            incus.ensure_storage_pool,
            name="Ensure fast pool",
            pool_name="fast",
            driver="dir",
            config=(("source", "/var/lib/incus/fast"),),
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`IncusStoragePools`][reemote.modules.incus.incus.IncusStoragePools].
        Early-return gates skip yielding when ``current is None`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``IncusStorageCreateCommand`` then ``IncusSetCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # The proposal's dict/list arguments are represented as hashable tuples.
    # Missing pools are created with their driver and config; existing pools
    # only set drifted mutable keys. Incus rejects changes to a pool's source
    # after creation, so report that mismatch instead of yielding an invalid set.
    # Stale keys and driver changes are not destructive reconciliations.
    # Flag the request sudo=True when daemon access needs it.
    pairs = _config_pairs(config)
    pools = await ctx.facts.get(
        IncusStoragePools,
        project=project,
        sudo=ctx.sudo,
        su=ctx.su,
        doas=ctx.doas,
    )
    current = pools.get(pool_name)
    if current is None:
        ctx.changed = True
        ctx.reason = f"incus storage pool {pool_name} will be created"
        yield IncusStorageCreateCommand(
            pool_name=pool_name,
            driver=driver,
            config=pairs,
            project=project,
        )
        return

    current_config = current.get("config") or {}
    drifted: list[tuple[str, str]] = []
    for key, value in pairs:
        if current_config.get(key) == value:
            continue
        if key == "source":
            raise OperationError(
                f"incus storage pool {pool_name} source is creation-only; "
                f"current value {current_config.get(key)!r} differs from "
                f"requested value {value!r}"
            )
        drifted.append((key, value))
    if drifted:
        ctx.changed = True
        ctx.reason = (
            f"incus storage pool {pool_name} config will be set: "
            f"{', '.join(key for key, _ in drifted)}"
        )
        for key, value in drifted:
            yield IncusSetCommand(
                resource="storage",
                target=pool_name,
                key=key,
                value=value,
                project=project,
            )
    else:
        ctx.reason = f"incus storage pool {pool_name} already exists as configured"


async def ensure_network(
    ctx: OpContext,
    network_name: str,
    network_type: str = "bridge",
    config: tuple[tuple[str, str], ...] = (),
    project: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure an Incus network exists with the requested config keys.

    Args:
        ctx (OpContext): Execution context for the operation.
        network_name (str): The network name to manage.
        network_type (str, optional): The network type used at creation. Defaults to
            'bridge'.
        config (tuple[tuple[str, str], ...], optional): Configuration pairs to
            create or reconcile. Defaults to ().
        project (str | None, optional): Incus project to manage. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated Incus network commands.

    Descriptor types yielded on changes: ``IncusNetworkCreateCommand``, ``IncusSetCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import incus, op

        yield op(
            incus.ensure_network,
            name="Ensure incusbr0",
            network_name="incusbr0",
            config=(("ipv4.address", "10.10.10.1/24"), ("ipv4.nat", "true")),
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`IncusNetworks`][reemote.modules.incus.incus.IncusNetworks].
        Early-return gates skip yielding when ``current is None`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``IncusNetworkCreateCommand`` then ``IncusSetCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # Missing networks are created with their type and config; existing
    # networks only set drifted keys. Stale keys and immutable type changes are
    # deliberately left alone. ``**kwargs`` absorbs further global arguments.
    pairs = _config_pairs(config)
    networks = await ctx.facts.get(
        IncusNetworks,
        project=project,
        sudo=ctx.sudo,
        su=ctx.su,
        doas=ctx.doas,
    )
    current = networks.get(network_name)
    if current is None:
        ctx.changed = True
        ctx.reason = f"incus network {network_name} will be created"
        yield IncusNetworkCreateCommand(
            network_name=network_name,
            network_type=network_type,
            config=pairs,
            project=project,
        )
        return

    current_config = current.get("config") or {}
    drifted = [(key, value) for key, value in pairs if current_config.get(key) != value]
    if drifted:
        ctx.changed = True
        ctx.reason = (
            f"incus network {network_name} config will be set: "
            f"{', '.join(key for key, _ in drifted)}"
        )
        for key, value in drifted:
            yield IncusSetCommand(
                resource="network",
                target=network_name,
                key=key,
                value=value,
                project=project,
            )
    else:
        ctx.reason = f"incus network {network_name} already exists as configured"


async def ensure_profile(
    ctx: OpContext,
    profile_name: str,
    config: tuple[tuple[str, str], ...] = (),
    devices: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (),
    project: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure an Incus profile exists with the requested config and devices.

    Args:
        ctx (OpContext): Execution context for the operation.
        profile_name (str): The profile name to manage.
        config (tuple[tuple[str, str], ...], optional): Configuration pairs to
            create or reconcile. Defaults to ().
        devices (tuple[tuple[str, tuple[tuple[str, str], ...]], ...], optional):
            Devices as ``(name, properties)`` pairs; properties must include ``type``. Defaults to ().
        project (str | None, optional): Incus project to manage. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated Incus profile commands.

    Descriptor types yielded on changes: ``IncusProfileCreateCommand``, ``IncusSetCommand``, ``IncusProfileDeviceAddCommand``, ``IncusProfileDeviceSetCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import incus, op

        yield op(
            incus.ensure_profile,
            name="Ensure web profile",
            profile_name="web-profile",
            config=(("limits.cpu", "2"),),
            devices=(("eth0", (("type", "nic"), ("network", "incusbr0"))),),
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`IncusProfiles`][reemote.modules.incus.incus.IncusProfiles].
        Descriptors are constructed in code order (``IncusProfileCreateCommand`` then ``IncusSetCommand`` then ``IncusProfileDeviceAddCommand``
          then ``IncusProfileDeviceSetCommand``) and their ``shell()``/``transfer()`` methods render command lines when the
          driver materializes the plan, so value validation inside ``shell()`` fires at
          render time. Requests elevate command execution with ``sudo``/``su``/``doas``
          while transfers stay unprivileged.
    """

    # A missing profile is created before its config and devices are applied.
    # Existing devices reconcile non-type properties only; stale keys/devices
    # are never removed. Incus requires the device type as a positional argument.
    pairs = _config_pairs(config)
    device_pairs = _device_pairs(devices)
    profiles = await ctx.facts.get(
        IncusProfiles,
        project=project,
        sudo=ctx.sudo,
        su=ctx.su,
        doas=ctx.doas,
    )
    current = profiles.get(profile_name)
    reasons: list[str] = []
    changed = False

    if current is None:
        changed = True
        reasons.append("profile will be created")
        yield IncusProfileCreateCommand(profile_name=profile_name, project=project)
        current_config: dict[str, str] = {}
        current_devices: dict[str, dict[str, str]] = {}
    else:
        current_config = current.get("config") or {}
        current_devices = current.get("devices") or {}

    drifted_config = [
        (key, value) for key, value in pairs if current_config.get(key) != value
    ]
    for key, value in drifted_config:
        changed = True
        yield IncusSetCommand(
            resource="profile",
            target=profile_name,
            key=key,
            value=value,
            project=project,
        )
    if drifted_config:
        reasons.append(
            f"config keys will be set: {', '.join(key for key, _ in drifted_config)}"
        )

    added_devices: list[str] = []
    updated_devices: list[str] = []
    for device_name, properties in device_pairs:
        spec = dict(properties)
        existing = current_devices.get(device_name)
        if existing is None:
            changed = True
            added_devices.append(device_name)
            yield IncusProfileDeviceAddCommand(
                profile_name=profile_name,
                device_name=device_name,
                device_type=spec["type"],
                config=tuple(
                    (key, value) for key, value in properties if key != "type"
                ),
                project=project,
            )
            continue
        for key, value in properties:
            if key == "type":
                continue
            if existing.get(key) != value:
                changed = True
                if device_name not in updated_devices:
                    updated_devices.append(device_name)
                yield IncusProfileDeviceSetCommand(
                    profile_name=profile_name,
                    device_name=device_name,
                    key=key,
                    value=value,
                    project=project,
                )
    if added_devices:
        reasons.append(f"devices will be added: {', '.join(added_devices)}")
    if updated_devices:
        reasons.append(f"devices will be updated: {', '.join(updated_devices)}")

    ctx.changed = changed
    if changed:
        ctx.reason = (
            f"incus profile {profile_name} will be updated ({'; '.join(reasons)})"
        )
    else:
        ctx.reason = f"incus profile {profile_name} already exists as configured"


async def ensure_instance(
    ctx: OpContext,
    instance_name: str,
    image: str,
    profiles: tuple[str, ...] = (),
    config: tuple[tuple[str, str], ...] = (),
    vm: bool = False,
    running: bool = True,
    project: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Ensure an Incus instance exists with the requested config and power state.

    Args:
        ctx (OpContext): Execution context for the operation.
        instance_name (str): The instance name to manage.
        image (str): The image reference used when creating the instance.
        profiles (tuple[str, ...], optional): Profiles applied at creation. Defaults
            to ().
        config (tuple[tuple[str, str], ...], optional): Configuration pairs to
            create or reconcile. Defaults to ().
        vm (bool, optional): Create a virtual machine instead of a container.
            Defaults to False.
        running (bool, optional): Whether the instance should be running. Defaults
            to True.
        project (str | None, optional): Incus project to manage. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated Incus instance commands.

    Descriptor types yielded on changes: ``IncusSetCommand``, ``IncusStateCommand``, ``IncusLaunchCommand``, ``IncusInitCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import incus, op

        yield op(
            incus.ensure_instance,
            name="Ensure app-01",
            instance_name="app-01",
            image="images:debian/13",
            profiles=("default", "web-profile"),
            config=(("limits.cpu", "2"),),
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`IncusInstances`][reemote.modules.incus.incus.IncusInstances].
        Early-return gates skip yielding when ``current is None`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``IncusSetCommand`` then ``IncusStateCommand`` then ``IncusLaunchCommand``
          then ``IncusInitCommand``) and their ``shell()``/``transfer()`` methods render command lines when the
          driver materializes the plan, so value validation inside ``shell()`` fires at
          render time. Requests elevate command execution with ``sudo``/``su``/``doas``
          while transfers stay unprivileged.
    """

    # Missing instances are created without starting when running=False;
    # existing instances reconcile config and power state only. Image, type and
    # profile drift are deliberately not destructive.
    pairs = _config_pairs(config)
    instances = await ctx.facts.get(
        IncusInstances,
        project=project,
        sudo=ctx.sudo,
        su=ctx.su,
        doas=ctx.doas,
    )
    current = instances.get(instance_name)
    if current is None:
        ctx.changed = True
        if running:
            ctx.reason = f"incus instance {instance_name} will be launched"
            yield IncusLaunchCommand(
                image=image,
                instance_name=instance_name,
                profiles=profiles,
                config=pairs,
                vm=vm,
                project=project,
            )
        else:
            ctx.reason = f"incus instance {instance_name} will be created stopped"
            yield IncusInitCommand(
                image=image,
                instance_name=instance_name,
                profiles=profiles,
                config=pairs,
                vm=vm,
                project=project,
            )
        return

    reasons: list[str] = []
    current_config = current.get("config") or {}
    drifted = [(key, value) for key, value in pairs if current_config.get(key) != value]
    for key, value in drifted:
        ctx.changed = True
        yield IncusSetCommand(
            resource="config",
            target=instance_name,
            key=key,
            value=value,
            project=project,
        )
    if drifted:
        reasons.append(
            f"config keys will be set: {', '.join(key for key, _ in drifted)}"
        )

    status = (current.get("status") or "").lower()
    if running and status != "running":
        ctx.changed = True
        reasons.append("instance will be started")
        yield IncusStateCommand(
            instance_name=instance_name, action="start", project=project
        )
    elif not running and status == "running":
        ctx.changed = True
        reasons.append("instance will be stopped")
        yield IncusStateCommand(
            instance_name=instance_name, action="stop", project=project
        )

    if ctx.changed:
        ctx.reason = (
            f"incus instance {instance_name} will be updated ({'; '.join(reasons)})"
        )
    else:
        ctx.reason = f"incus instance {instance_name} already exists as requested"


__all__ = [
    "IncusInitCommand",
    "IncusInstance",
    "IncusInstances",
    "IncusLaunchCommand",
    "IncusNetwork",
    "IncusNetworkCreateCommand",
    "IncusNetworks",
    "IncusProfile",
    "IncusProfileCreateCommand",
    "IncusProfileDeviceAddCommand",
    "IncusProfileDeviceSetCommand",
    "IncusProfiles",
    "IncusSetCommand",
    "IncusStateCommand",
    "IncusStorageCreateCommand",
    "IncusStoragePool",
    "IncusStoragePools",
    "ensure_instance",
    "ensure_network",
    "ensure_profile",
    "ensure_storage_pool",
]
