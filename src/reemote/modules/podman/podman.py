# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Podman inventory, system information and container-engine operations.

import json
import shlex
from collections.abc import AsyncGenerator, Iterable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal, cast

from ...commands import Command
from ...core import OpContext, OperationError
from ...hosts import CommandNotFoundError, Host


def _parse_podman_json(
    output: Iterable[str], expected: type[dict] | type[list]
) -> dict[str, Any] | list[Any]:
    """Decode one JSON document, reading empty or invalid output as no data.

    Reemote fact parsers are pure and total, so those failures instead return the
      caller's empty default. No fields are projected, normalized or sorted: Podman owns
      the schema and row order.

    Args:
        output (Iterable[str]): The ``output`` parameter.
        expected (type[dict] | type[list]): The ``expected`` parameter.
    """
    try:
        data = json.loads("".join(output))
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError, RecursionError):
        return expected()
    if not isinstance(data, expected):
        return expected()
    return data


def _parse_podman_inspect(output: Iterable[str]) -> dict[str, Any] | None:
    """Return the first object from a Podman inspect JSON array.

    Args:
        output (Iterable[str]): The ``output`` parameter.
    """
    data = _parse_podman_json(output, list)
    if not data or not isinstance(data[0], dict):
        return None
    return data[0]


class _PodmanJsonFact:
    """Shared seam-first transport for the JSON-backed Podman facts.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Returns:**

    ``Any``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).
    """

    SEAM: str
    EXPECTED: type[dict] | type[list]
    COMMAND: str

    @classmethod
    def command(cls) -> str:
        """Return the shell command for this fact.

        """
        return cls.COMMAND

    @classmethod
    def parse(cls, output: Iterable[str]) -> Any:
        """Parse the command's JSON document. Pure and testable.

        """
        return _parse_podman_json(output, cls.EXPECTED)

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
            # SimulatedHost seam: deep-copy the nested JSON so callers cannot
            # mutate the in-memory Podman inventory through a returned value.
            return deepcopy(state)
        if elevated:
            stdout = await host.run_shell_privileged(
                cls.COMMAND, sudo=sudo, su=su, doas=doas
            )
        else:
            stdout = await host.run_shell(cls.COMMAND)
        return cls.parse(stdout.splitlines())


class _PodmanInspectFact:
    """Shared seam-first transport for reference-specific Podman inspections.

    """

    SEAM: str
    COMMAND_PREFIX: str

    @classmethod
    def command(cls, reference: str) -> str:
        """Render one inspect command with a shell-quoted reference.

        """
        return f"{cls.COMMAND_PREFIX} {shlex.quote(reference)}"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, Any] | None:
        """Parse the inspect array's first object. Pure and testable.

        """
        return _parse_podman_inspect(output)

    @classmethod
    async def _process(
        cls,
        host: Host,
        reference: str,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> dict[str, Any] | None:
        elevated = sudo or su or doas
        seam = f"elevated_{cls.SEAM}" if elevated else cls.SEAM
        state = getattr(host, seam, None)
        if state is not None:
            # SimulatedHost seam: the reference-keyed store models Podman's
            # singular inspect result. An absent key reads as None, and the
            # deep copy protects nested simulated configuration from callers.
            return deepcopy(state.get(reference))
        shell = cls.command(reference)
        if elevated:
            result = await host.run_shell_privileged_result(
                shell, sudo=sudo, su=su, doas=doas
            )
            if result.exit_status == 127:
                raise CommandNotFoundError(
                    host.name, shell, result.exit_status, result.stderr
                )
            # Match ``run_shell``'s fact-read policy: an ordinary Podman
            # failure (including an absent reference) has no JSON object to
            # return. The raw privileged API still raises PrivilegeError for
            # rejected escalation before this point.
            stdout = result.stdout or ""
        else:
            stdout = await host.run_shell(shell)
        # Podman emits one JSON document. Passing it as a single item avoids
        # ``splitlines`` dropping legal Unicode line-separator characters from
        # JSON string values.
        return cls.parse([stdout])


class PodmanSystemInfo(_PodmanJsonFact):
    """The Podman system, host, storage and version information.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    podman system info --format=json
    sudo podman system info --format=json    # flagged sudo/su/doas
    ```

    **Returns:**

    ``dict[str, Any]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Its ``requires_command`` gate is deliberately dropped: a missing binary exits 127 and
          raises ``CommandNotFoundError``. Empty, malformed or non-object JSON reads as {}.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``podman_system_info`` state store, deep-copying simulated values before returning.
    """

    # Mirrors pyinfra's ``podman.PodmanSystemInfo``. Its ``requires_command``
    # gate is deliberately dropped: a missing binary exits 127 and raises
    # ``CommandNotFoundError``. Empty, malformed or non-object JSON reads as {}.

    SEAM = "podman_system_info"
    EXPECTED = dict
    COMMAND = "podman system info --format=json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> dict[str, Any]:
        """Parse ``podman system info`` JSON into its raw information mapping.

        """
        return cast(dict[str, Any], super().parse(output))


class PodmanPs(_PodmanJsonFact):
    """All Podman containers, including stopped containers.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    podman ps --format=json --all
    sudo podman ps --format=json --all    # flagged sudo/su/doas
    ```

    **Returns:**

    ``list[dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Invalid or non-array JSON reads as [], and the ``requires_command`` gate is deliberately
          dropped.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``podman_containers`` state store, deep-copying simulated values before returning.
    """

    # Mirrors pyinfra's ``podman.PodmanPs``: the complete JSON array, including
    # every Podman-reported field, in command order. Invalid or non-array JSON
    # reads as [], and the ``requires_command`` gate is deliberately dropped.

    SEAM = "podman_containers"
    EXPECTED = list
    COMMAND = "podman ps --format=json --all"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[dict[str, Any]]:
        """Parse ``podman ps`` JSON into its raw container entries.

        """
        return cast(list[dict[str, Any]], super().parse(output))


class PodmanContainerInspect(_PodmanInspectFact):
    """Detailed information about one Podman container.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `container` | `str` | Container name or ID passed as the shell-quoted reference to `podman container inspect`. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    podman container inspect <container>
    sudo podman container inspect <container>    # flagged sudo/su/doas
    ```

    **Returns:**

    `dict[str, ```Any```]` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Podman prints a one-element JSON array for a successful container inspect. The
          raw first object is retained, including unknown fields and nested
          configuration. Empty, malformed, non-array or object-less output reads as
          None. The container reference is shell-quoted and elevated reads select the
          separate rootful SimulatedHost store.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``podman_container_inspect`` state store, deep-copying simulated values before returning.
    """

    # Podman prints a one-element JSON array for a successful container inspect.
    # The raw first object is retained, including unknown fields and nested
    # configuration. Empty, malformed, non-array or object-less output reads as
    # None. The container reference is shell-quoted and elevated reads select
    # the separate rootful SimulatedHost store.

    SEAM = "podman_container_inspect"
    COMMAND_PREFIX = "podman container inspect"

    @classmethod
    def command(cls, container: str) -> str:
        """Render the inspect command for one container name or ID.

        """
        return super().command(container)

    @classmethod
    async def process(
        cls,
        host: Host,
        container: str,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> dict[str, Any] | None:
        return await cls._process(host, container, sudo=sudo, su=su, doas=doas)


class PodmanImages(_PodmanJsonFact):
    """All Podman container images.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    podman image ls --format=json --all
    sudo podman image ls --format=json --all    # flagged sudo/su/doas
    ```

    **Returns:**

    ``list[dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        The raw array is retained; invalid or non-array JSON reads as [], and the
          requires-command gate is deliberately dropped.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``podman_images`` state store, deep-copying simulated values before returning.
    """

    # Mirrors pyinfra's ``podman.PodmanImages``. The raw array is retained;
    # invalid or non-array JSON reads as [], and the requires-command gate is
    # deliberately dropped.

    SEAM = "podman_images"
    EXPECTED = list
    COMMAND = "podman image ls --format=json --all"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[dict[str, Any]]:
        """Parse ``podman image ls`` JSON into its raw image entries.

        """
        return cast(list[dict[str, Any]], super().parse(output))


class PodmanImageInspect(_PodmanInspectFact):
    """Detailed information about one Podman image.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `image` | `str` | Image name, ID or digest passed as the shell-quoted reference to `podman image inspect`. | <em>required</em> |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    podman image inspect <image>
    sudo podman image inspect <image>    # flagged sudo/su/doas
    ```

    **Returns:**

    `dict[str, ```Any```]` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Podman prints a one-element JSON array for a successful image inspect. The raw
          first object is retained, including unknown fields, tags, digests and nested
          configuration. Empty, malformed, non-array or object-less output reads as
          None. The image reference is shell-quoted and elevated reads select the
          separate rootful SimulatedHost store.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``podman_image_inspect`` state store, deep-copying simulated values before returning.
    """

    # Podman prints a one-element JSON array for a successful image inspect. The
    # raw first object is retained, including unknown fields, tags, digests and
    # nested configuration. Empty, malformed, non-array or object-less output
    # reads as None. The image reference is shell-quoted and elevated reads
    # select the separate rootful SimulatedHost store.

    SEAM = "podman_image_inspect"
    COMMAND_PREFIX = "podman image inspect"

    @classmethod
    def command(cls, image: str) -> str:
        """Render the inspect command for one image name, ID or digest.

        """
        return super().command(image)

    @classmethod
    async def process(
        cls,
        host: Host,
        image: str,
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> dict[str, Any] | None:
        return await cls._process(host, image, sudo=sudo, su=su, doas=doas)


class PodmanVolumes(_PodmanJsonFact):
    """All Podman named volumes.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    podman volume ls --format=json
    sudo podman volume ls --format=json    # flagged sudo/su/doas
    ```

    **Returns:**

    ``list[dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        The raw array is retained; invalid or non-array JSON reads as [], and the
          requires-command gate is deliberately dropped.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``podman_volumes`` state store, deep-copying simulated values before returning.
    """

    # Mirrors pyinfra's ``podman.PodmanVolumes``. The raw array is retained;
    # invalid or non-array JSON reads as [], and the requires-command gate is
    # deliberately dropped.

    SEAM = "podman_volumes"
    EXPECTED = list
    COMMAND = "podman volume ls --format=json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[dict[str, Any]]:
        """Parse ``podman volume ls`` JSON into its raw volume entries.

        """
        return cast(list[dict[str, Any]], super().parse(output))


class PodmanPods(_PodmanJsonFact):
    """All Podman pods.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    podman pod ps --format=json
    sudo podman pod ps --format=json    # flagged sudo/su/doas
    ```

    **Returns:**

    ``list[dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        The raw array is retained; invalid or non-array JSON reads as [], and the
          requires-command gate is deliberately dropped.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``podman_pods`` state store, deep-copying simulated values before returning.
    """

    # Mirrors pyinfra's ``podman.PodmanPods``. The raw array is retained;
    # invalid or non-array JSON reads as [], and the requires-command gate is
    # deliberately dropped.

    SEAM = "podman_pods"
    EXPECTED = list
    COMMAND = "podman pod ps --format=json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[dict[str, Any]]:
        """Parse ``podman pod ps`` JSON into its raw pod entries.

        """
        return cast(list[dict[str, Any]], super().parse(output))


class PodmanQuadlets(_PodmanJsonFact):
    """All Podman quadlets.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    podman quadlet list --format=json
    sudo podman quadlet list --format=json    # flagged sudo/su/doas
    ```

    **Returns:**

    ``list[dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        Podman 5.6.0 or newer is required upstream. Invalid or non-array JSON reads as
          [], and the requires-command gate is deliberately dropped.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``podman_quadlets`` state store, deep-copying simulated values before returning.
    """

    # Mirrors pyinfra's ``podman.PodmanQuadlets``. Podman 5.6.0 or newer is
    # required upstream; like pyinfra, this fact does not pre-check the version.
    # Invalid or non-array JSON reads as [], and the requires-command gate is
    # deliberately dropped.

    SEAM = "podman_quadlets"
    EXPECTED = list
    COMMAND = "podman quadlet list --format=json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[dict[str, Any]]:
        """Parse ``podman quadlet list`` JSON into its raw quadlet entries.

        """
        return cast(list[dict[str, Any]], super().parse(output))


class PodmanNetworks(_PodmanJsonFact):
    """All Podman networks.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    podman network ls --format=json
    sudo podman network ls --format=json    # flagged sudo/su/doas
    ```

    **Returns:**

    ``list[dict[str, Any]]``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.
        PrivilegeError: When privilege escalation fails (for example passwordless
            sudo/doas is unavailable).

    Note: Implementation details
        The raw array is retained; invalid or non-array JSON reads as [], and the
          requires-command gate is deliberately dropped.

        Transport uses fact composition over sibling reads. On ``SimulatedHost`` it reads the
          ``podman_networks`` state store, deep-copying simulated values before returning.
    """

    # Mirrors pyinfra's ``podman.PodmanNetworks``. The raw array is retained;
    # invalid or non-array JSON reads as [], and the requires-command gate is
    # deliberately dropped.

    SEAM = "podman_networks"
    EXPECTED = list
    COMMAND = "podman network ls --format=json"

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[dict[str, Any]]:
        """Parse ``podman network ls`` JSON into its raw network entries.

        """
        return cast(list[dict[str, Any]], super().parse(output))


# --- Operations --------------------------------------------------------------

# pyinfra PR #2120's ``login``/``logout`` proxies are deliberately omitted:
# reemote logs raw descriptor shells and has no masked-secret descriptor. Run
# ``podman login`` out of band. ``plugin`` is omitted because Podman has no
# plugin command.


def _tuple_option(value: str | tuple[str, ...] | None) -> tuple[str, ...]:
    """Normalize the scalar-or-tuple spelling accepted by several operations.

    Args:
        value (str | tuple[str, ...] | None): The ``value`` parameter.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(value)


def _canonical_image_reference(reference: str) -> str:
    """Normalize the Docker/Podman defaults Podman applies to image names.

    Args:
        reference (str): The ``reference`` parameter.
    """
    name, separator, digest = reference.partition("@")
    first, slash, _rest = name.partition("/")
    if not slash or ("." not in first and ":" not in first and first != "localhost"):
        name = f"docker.io/{name}"
    if name.startswith("docker.io/") and name.count("/") == 1:
        name = f"docker.io/library/{name.removeprefix('docker.io/')}"
    last_component = name.rsplit("/", 1)[-1]
    if ":" not in last_component and not separator:
        name += ":latest"
    if separator:
        name = f"{name}@{digest}"
    return name


def _canonical_image_repository(reference: str) -> str:
    """Normalize an image repository independently of its tag or digest.

    Args:
        reference (str): The ``reference`` parameter.
    """
    canonical = _canonical_image_reference(reference.split("@", 1)[0])
    last_component = canonical.rsplit("/", 1)[-1]
    if ":" in last_component:
        return canonical.rsplit(":", 1)[0]
    return canonical


def _canonical_image_digest_reference(reference: str) -> str | None:
    """Normalize a digest reference without retaining an optional tag.

    Args:
        reference (str): The ``reference`` parameter.
    """
    repository, separator, digest = reference.partition("@")
    if not separator:
        return None
    return f"{_canonical_image_repository(repository)}@{digest}"


def _image_id_exists(image: dict[str, Any], reference: str) -> bool:
    """Match a full image ID or a hexadecimal ID prefix.

    Args:
        image (dict[str, Any]): The ``image`` parameter.
        reference (str): The ``reference`` parameter.
    """
    image_id = str(image.get("Id") or "").removeprefix("sha256:")
    candidate = reference.removeprefix("sha256:")
    return (
        bool(candidate)
        and len(candidate) >= 4
        and all(char in "0123456789abcdefABCDEF" for char in candidate)
        and image_id.startswith(candidate)
    )


def _image_exists(images: list[dict[str, Any]], reference: str) -> bool:
    """Whether a Podman image listing contains the requested reference or ID.

    Args:
        images (list[dict[str, Any]]): The ``images`` parameter.
        reference (str): The ``reference`` parameter.
    """
    normalized = _canonical_image_reference(reference)
    normalized_digest = _canonical_image_digest_reference(reference)
    for image in images:
        if _image_id_exists(image, reference):
            return True
        for field in ("Names", "RepoTags"):
            values = image.get(field) or []
            if any(_canonical_image_reference(str(value)) == normalized for value in values):
                return True
        if normalized_digest is not None and any(
            _canonical_image_digest_reference(str(value)) == normalized_digest
            for value in image.get("RepoDigests") or []
        ):
            return True
    return False


def _image_tag(reference: str) -> tuple[str | None, str | None]:
    """Return ``(tag, digest)`` using Docker reference tag/registry rules.

    Args:
        reference (str): The ``reference`` parameter.
    """
    digest = reference.rsplit("@", 1)[1] if "@" in reference else None
    name = reference.split("@", 1)[0]
    last_component = name.rsplit("/", 1)[-1]
    tag = last_component.rsplit(":", 1)[1] if ":" in last_component else None
    return tag, digest


def _container_exists(containers: list[dict[str, Any]], name: str) -> bool:
    """Match a container by exact name or unambiguous ID prefix.

    Args:
        containers (list[dict[str, Any]]): The ``containers`` parameter.
        name (str): The ``name`` parameter.
    """
    for container in containers:
        names = container.get("Names") or []
        if name in names:
            return True
        container_id = str(container.get("Id") or "")
        if container_id and container_id.startswith(name):
            return True
    return False


@dataclass(frozen=True)
class PodmanContainerCommand(Command):
    """One ``podman container`` create, remove, start or stop invocation.

    Yielded by [`container`][reemote.modules.podman.podman.container] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``container``, ``image``, ``ports``, ``networks``, ``volumes``, ``env_vars``,
      ``env_files``, ``labels``, ``pull_always``, ``restart_policy``, ``auto_remove``, ``mounts``, ``privileged``, ``hostname``,
      ``entrypoint`` and further fields.
    """

    action: Literal["create", "remove", "start", "stop"]
    container: str
    image: str = ""
    ports: tuple[str, ...] = ()
    networks: tuple[str, ...] = ()
    volumes: tuple[str, ...] = ()
    env_vars: tuple[str, ...] = ()
    env_files: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    pull_always: bool = False
    restart_policy: str | None = None
    auto_remove: bool = False
    mounts: tuple[str, ...] = ()
    privileged: bool = False
    hostname: str | None = None
    entrypoint: str | None = None
    user: str | None = None
    cpus: float | None = None
    memory: str | None = None
    extra_args: tuple[str, ...] = ()
    dns: tuple[str, ...] = ()
    command: str | None = None

    def shell(self) -> str:
        if self.action == "remove":
            return f"podman container rm -f {shlex.quote(self.container)}"
        if self.action in ("start", "stop"):
            return f"podman container {self.action} {shlex.quote(self.container)}"

        parts = ["podman", "container", "create", "--name", shlex.quote(self.container)]
        for network in self.networks:
            parts.extend(("--network", shlex.quote(network)))
        for port in self.ports:
            parts.extend(("-p", shlex.quote(port)))
        for volume in self.volumes:
            parts.extend(("-v", shlex.quote(volume)))
        for mount in self.mounts:
            parts.extend(("--mount", shlex.quote(mount)))
        for env_var in self.env_vars:
            parts.extend(("-e", shlex.quote(env_var)))
        for env_file in self.env_files:
            parts.extend(("--env-file", shlex.quote(env_file)))
        for label in self.labels:
            parts.extend(("--label", shlex.quote(label)))
        if self.pull_always:
            parts.append("--pull always")
        if self.restart_policy:
            parts.extend(("--restart", shlex.quote(self.restart_policy)))
        if self.auto_remove:
            parts.append("--rm")
        if self.privileged:
            parts.append("--privileged")
        if self.hostname is not None:
            parts.extend(("--hostname", shlex.quote(self.hostname)))
        if self.entrypoint is not None:
            parts.extend(("--entrypoint", shlex.quote(self.entrypoint)))
        if self.user is not None:
            parts.extend(("--user", shlex.quote(self.user)))
        if self.cpus is not None:
            parts.extend(("--cpus", shlex.quote(str(self.cpus))))
        if self.memory is not None:
            parts.extend(("--memory", shlex.quote(self.memory)))
        parts.extend(shlex.quote(arg) for arg in self.extra_args)
        for server in self.dns:
            parts.extend(("--dns", shlex.quote(server)))
        parts.append(shlex.quote(self.image))
        if self.command:
            # Pyinfra deliberately appends the container command raw so shell
            # syntax (for example ``sh -c '...'``) reaches the container intact.
            parts.append(self.command)
        return " ".join(parts)


@dataclass(frozen=True)
class PodmanImageCommand(Command):
    """One ``podman image pull`` or ``podman image rm`` invocation.

    Yielded by [`image`][reemote.modules.podman.podman.image] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``image``.
    """

    action: Literal["pull", "remove"]
    image: str

    def shell(self) -> str:
        verb = "pull" if self.action == "pull" else "rm"
        return f"podman image {verb} {shlex.quote(self.image)}"


@dataclass(frozen=True)
class PodmanBuildCommand(Command):
    """One ``podman build`` invocation with Podman-compatible build options.

    Yielded by [`build`][reemote.modules.podman.podman.build] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``, ``tags``, ``dockerfile``, ``build_args``, ``labels``, ``target``, ``platform``,
      ``network``, ``cache_from``, ``cache_to``, ``secrets``, ``pull``, ``no_cache``, ``builder``, ``build_cmd``.
    """

    path: str
    tags: tuple[str, ...] = ()
    dockerfile: str | None = None
    build_args: tuple[tuple[str, str], ...] = ()
    labels: tuple[tuple[str, str], ...] = ()
    target: str | None = None
    platform: str | None = None
    network: str | None = None
    cache_from: tuple[str, ...] = ()
    cache_to: tuple[str, ...] = ()
    secrets: tuple[str, ...] = ()
    pull: bool = False
    no_cache: bool = False
    builder: str | None = None
    build_cmd: str = "podman build"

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
        if self.platform:
            parts.extend(("--platform", shlex.quote(self.platform)))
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
        parts.append(shlex.quote(self.path))
        return " ".join(parts)


@dataclass(frozen=True)
class PodmanVolumeCommand(Command):
    """One ``podman volume create`` or ``podman volume rm`` invocation.

    Yielded by [`volume`][reemote.modules.podman.podman.volume] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``volume``, ``driver``, ``labels``, ``options``.
    """

    action: Literal["create", "remove"]
    volume: str
    driver: str = ""
    labels: tuple[str, ...] = ()
    options: tuple[str, ...] = ()

    def shell(self) -> str:
        if self.action == "remove":
            return f"podman volume rm {shlex.quote(self.volume)}"
        parts = ["podman", "volume", "create", shlex.quote(self.volume)]
        if self.driver:
            parts.extend(("-d", shlex.quote(self.driver)))
        for label in self.labels:
            parts.extend(("--label", shlex.quote(label)))
        for option in self.options:
            parts.extend(("--opt", shlex.quote(option)))
        return " ".join(parts)


@dataclass(frozen=True)
class PodmanNetworkCommand(Command):
    """One ``podman network create`` or ``podman network rm`` invocation.

    Yielded by [`network`][reemote.modules.podman.podman.network] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``network``, ``driver``, ``gateway``, ``ip_range``, ``ipam_driver``, ``subnet``,
      ``opts``, ``ipam_opts``, ``labels``.
    """

    action: Literal["create", "remove"]
    network: str
    driver: str = ""
    gateway: str = ""
    ip_range: str = ""
    ipam_driver: str = ""
    subnet: str = ""
    opts: tuple[str, ...] = ()
    ipam_opts: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()

    def shell(self) -> str:
        if self.action == "remove":
            return f"podman network rm {shlex.quote(self.network)}"
        parts = ["podman", "network", "create", shlex.quote(self.network)]
        for flag, value in (
            ("-d", self.driver),
            ("--gateway", self.gateway),
            ("--ip-range", self.ip_range),
            ("--ipam-driver", self.ipam_driver),
            ("--subnet", self.subnet),
        ):
            if value:
                parts.extend((flag, shlex.quote(value)))
        for option in self.opts:
            parts.extend(("--opt", shlex.quote(option)))
        for option in self.ipam_opts:
            parts.extend(("--ipam-opt", shlex.quote(option)))
        for label in self.labels:
            parts.extend(("--label", shlex.quote(label)))
        return " ".join(parts)


@dataclass(frozen=True)
class PodmanPruneCommand(Command):
    """One non-idempotent ``podman system prune`` invocation.

    Yielded by [`prune`][reemote.modules.podman.podman.prune] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``all``, ``volumes``, ``filter``.
    """

    all: bool = False
    volumes: bool = False
    filter: str = ""

    def shell(self) -> str:
        parts = ["podman", "system", "prune"]
        if self.all:
            parts.append("-a")
        if self.filter:
            parts.append(shlex.quote(f"--filter={self.filter}"))
        if self.volumes:
            parts.append("--volumes")
        parts.append("-f")
        return " ".join(parts)


@dataclass(frozen=True)
class PodmanComposeCommand(Command):
    """One non-idempotent ``podman compose up`` or ``down`` invocation.

    Yielded by [`compose`][reemote.modules.podman.podman.compose] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``project_directory``, ``files``, ``project_name``, ``present``, ``pull``, ``build``, ``force_recreate``,
      ``remove_orphans``, ``remove_volumes``.
    """

    project_directory: str
    files: tuple[str, ...] = ()
    project_name: str | None = None
    present: bool = True
    pull: str | None = None
    build: bool = False
    force_recreate: bool = False
    remove_orphans: bool = True
    remove_volumes: bool = False

    def shell(self) -> str:
        parts = [
            "podman", "compose", "--project-directory",
            shlex.quote(self.project_directory),
        ]
        if self.project_name:
            parts.extend(("--project-name", shlex.quote(self.project_name)))
        for compose_file in self.files:
            parts.extend(("-f", shlex.quote(compose_file)))
        if self.present:
            parts.append("up -d")
            if self.pull:
                parts.extend(("--pull", shlex.quote(self.pull)))
            if self.build:
                parts.append("--build")
            if self.force_recreate:
                parts.append("--force-recreate")
            if self.remove_orphans:
                parts.append("--remove-orphans")
        else:
            parts.append("down")
            if self.remove_volumes:
                parts.append("-v")
            if self.remove_orphans:
                parts.append("--remove-orphans")
        return " ".join(parts)


@dataclass(frozen=True)
class PodmanContainerExecCommand(Command):
    """One non-idempotent ``podman exec`` invocation.

    Yielded by [`container_exec`][reemote.modules.podman.podman.container_exec] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``container``, ``command``, ``user``, ``workdir``, ``env``, ``detach``, ``privileged``,
      ``tty``.
    """

    container: str
    command: str | tuple[str, ...]
    user: str | None = None
    workdir: str | None = None
    env: tuple[tuple[str, str], ...] = ()
    detach: bool = False
    privileged: bool = False
    tty: bool = False

    def shell(self) -> str:
        parts = ["podman", "exec"]
        if self.detach:
            parts.append("--detach")
        if self.privileged:
            parts.append("--privileged")
        if self.tty:
            parts.append("--tty")
        if self.user is not None:
            parts.extend(("--user", shlex.quote(self.user)))
        if self.workdir is not None:
            parts.extend(("--workdir", shlex.quote(self.workdir)))
        for key, value in self.env:
            parts.extend(("--env", shlex.quote(f"{key}={value}")))
        parts.append(shlex.quote(self.container))
        if isinstance(self.command, str):
            parts.extend(("sh", "-c", shlex.quote(self.command)))
        else:
            parts.extend(shlex.quote(arg) for arg in self.command)
        return " ".join(parts)


async def container(
    ctx: OpContext,
    container: str,
    image: str = "",
    ports: tuple[str, ...] = (),
    networks: tuple[str, ...] = (),
    volumes: tuple[str, ...] = (),
    env_vars: tuple[str, ...] = (),
    env_files: tuple[str, ...] = (),
    labels: tuple[str, ...] = (),
    pull_always: bool = False,
    present: bool = True,
    force: bool = False,
    start: bool = True,
    restart_policy: str | None = None,
    auto_remove: bool = False,
    mounts: tuple[str, ...] = (),
    privileged: bool = False,
    hostname: str | None = None,
    entrypoint: str | None = None,
    user: str | None = None,
    cpus: float | None = None,
    memory: str | None = None,
    extra_args: tuple[str, ...] = (),
    dns: tuple[str, ...] = (),
    command: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create, remove, start or stop a Podman container.

    Args:
        ctx (OpContext): Execution context for the operation.
        container (str): Container name or ID.
        image (str, optional): Image used when creating the container. Defaults to
            ''.
        ports (tuple[str, ...], optional): Port mappings. Defaults to ().
        networks (tuple[str, ...], optional): Networks to attach. Defaults to ().
        volumes (tuple[str, ...], optional): Volume mounts. Defaults to ().
        env_vars (tuple[str, ...], optional): Environment variables. Defaults to ().
        env_files (tuple[str, ...], optional): Environment files. Defaults to ().
        labels (tuple[str, ...], optional): Container labels. Defaults to ().
        pull_always (bool, optional): Pull the image before creation. Defaults to
            False.
        present (bool, optional): Whether the container should exist. Defaults to
            True.
        force (bool, optional): Remove and recreate an existing container. Defaults
            to False.
        start (bool, optional): Whether the container should be running. Defaults to
            True.
        restart_policy (str | None, optional): Restart policy. Defaults to None.
        auto_remove (bool, optional): Remove the container when it exits. Defaults
            to False.
        mounts (tuple[str, ...], optional): ``--mount`` specifications. Defaults to ().
        privileged (bool, optional): Run in privileged mode. Defaults to False.
        hostname (str | None, optional): Container hostname. Defaults to None.
        entrypoint (str | None, optional): Entrypoint override. Defaults to None.
        user (str | None, optional): Container user. Defaults to None.
        cpus (float | None, optional): CPU limit. Defaults to None.
        memory (str | None, optional): Memory limit. Defaults to None.
        extra_args (tuple[str, ...], optional): Additional create arguments.
            Defaults to ().
        dns (tuple[str, ...], optional): DNS servers. Defaults to ().
        command (str | None, optional): Raw container command line. Defaults to
            None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated Podman container lifecycle commands.

    Descriptor types yielded on changes: ``PodmanContainerCommand``.

    Raises:
        OperationError: When the requested state cannot be applied to the host.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`PodmanPs`][reemote.modules.podman.podman.PodmanPs].
        Descriptors are constructed in code order (``PodmanContainerCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``podman.container`` parity (proposed PR #2120). Pyinfra's
    # list arguments become tuples because OperationRequest kwargs must hash.
    # Existence and running state come from PodmanPs; upstream's inspect-spec
    # diff is still a TODO, so only force/present/start drive reconciliation.
    # Rootful Podman normally needs ``sudo=True`` at the call site; rootless
    # Podman belongs to the inventory user. ``**kwargs`` absorbs globals.
    containers = await ctx.facts.get(
        PodmanPs, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    exists = _container_exists(containers, container)
    current = next(
        (
            row
            for row in containers
            if container in (row.get("Names") or [])
            or str(row.get("Id") or "").startswith(container)
        ),
        None,
    )
    running = bool(current and current.get("State") == "running")
    recreating = exists and present and force
    removing = exists and not present
    if (recreating or (present and not exists)) and not image:
        raise OperationError("podman.container requires an image when creating")
    reasons: list[str] = []
    if removing:
        reasons.append(f"container {container} present, will remove")
    elif recreating:
        reasons.append(f"container {container} present, will recreate")
    elif not exists and not present:
        reasons.append(f"container {container} already absent")
    elif not exists:
        reasons.append(f"container {container} absent, will create")
    elif start and not running:
        reasons.append(f"container {container} stopped, will start")
    elif not start and running:
        reasons.append(f"container {container} running, will stop")
    else:
        reasons.append(f"container {container} already in requested state")

    ctx.changed = removing or recreating or (
        present and (not exists or (start and not running))
    ) or (not start and not removing and running)
    ctx.reason = "; ".join(reasons)
    if removing or recreating:
        yield PodmanContainerCommand(action="remove", container=container)
    if recreating or (present and not exists):
        yield PodmanContainerCommand(
            action="create",
            container=container,
            image=image,
            ports=ports,
            networks=networks,
            volumes=volumes,
            env_vars=env_vars,
            env_files=env_files,
            labels=labels,
            pull_always=pull_always,
            restart_policy=restart_policy,
            auto_remove=auto_remove,
            mounts=mounts,
            privileged=privileged,
            hostname=hostname,
            entrypoint=entrypoint,
            user=user,
            cpus=cpus,
            memory=memory,
            extra_args=extra_args,
            dns=dns,
            command=command,
        )
    if present and start and (recreating or not running):
        yield PodmanContainerCommand(action="start", container=container)
    if present and not start and not recreating and running:
        yield PodmanContainerCommand(action="stop", container=container)


async def image(
    ctx: OpContext,
    image: str,
    present: bool = True,
    force: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Pull or remove a Podman image.

    Args:
        ctx (OpContext): Execution context for the operation.
        image (str): Image reference, including its tag or digest.
        present (bool, optional): Whether the image should exist. Defaults to True.
        force (bool, optional): Always pull when present. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The generated Podman image command when a change is needed.

    Descriptor types yielded on changes: ``PodmanImageCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`PodmanImages`][reemote.modules.podman.podman.PodmanImages].
        Early-return gates skip yielding when ``present and force`` or ``not present`` or ``not force and (digest or (tag and tag != 'latest')) and exists`` holds,
          leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``PodmanImageCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``podman.image`` parity. Digest and non-latest tagged images are
    # pulled only when absent; latest/untagged images always refresh. ``force``
    # always pulls and therefore skips the listing, exactly as upstream does.
    # ``**kwargs`` absorbs pyinfra's global arguments.
    if present and force:
        ctx.changed = True
        ctx.reason = f"image {image} will be pulled (forced)"
        yield PodmanImageCommand(action="pull", image=image)
        return

    images = await ctx.facts.get(
        PodmanImages, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    exists = _image_exists(images, image)
    if not present:
        if exists:
            ctx.changed = True
            ctx.reason = f"image {image} present, will remove"
            yield PodmanImageCommand(action="remove", image=image)
        else:
            ctx.reason = f"image {image} already absent"
        return

    tag, digest = _image_tag(image)
    if not force and (digest or (tag and tag != "latest")) and exists:
        ctx.reason = f"image {image} already present"
        return
    ctx.changed = True
    ctx.reason = f"image {image} will be pulled"
    yield PodmanImageCommand(action="pull", image=image)


async def build(
    ctx: OpContext,
    path: str,
    tags: str | tuple[str, ...] | None = None,
    dockerfile: str | None = None,
    build_args: tuple[tuple[str, str], ...] = (),
    labels: tuple[tuple[str, str], ...] = (),
    target: str | None = None,
    platform: str | None = None,
    network: str | None = None,
    cache_from: str | tuple[str, ...] | None = None,
    cache_to: str | tuple[str, ...] | None = None,
    secrets: tuple[str, ...] = (),
    pull: bool = False,
    no_cache: bool = False,
    force: bool = False,
    builder: str | None = None,
    build_cmd: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Build a Podman image from a context directory or URL.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str): Build context on the target.
        tags (str | tuple[str, ...] | None, optional): Tags to apply. Defaults to
            None.
        dockerfile (str | None, optional): Containerfile path. Defaults to None.
        build_args (tuple[tuple[str, str], ...], optional): Build arguments.
            Defaults to ().
        labels (tuple[tuple[str, str], ...], optional): Image labels. Defaults to
            ().
        target (str | None, optional): Build target stage. Defaults to None.
        platform (str | None, optional): Target platform. Defaults to None.
        network (str | None, optional): Build network mode. Defaults to None.
        cache_from (str | tuple[str, ...] | None, optional): Cache sources. Defaults
            to None.
        cache_to (str | tuple[str, ...] | None, optional): Cache destinations.
            Defaults to None.
        secrets (tuple[str, ...], optional): ``--secret`` specifications. Defaults to ().
        pull (bool, optional): Always pull base images. Defaults to False.
        no_cache (bool, optional): Disable the build cache. Defaults to False.
        force (bool, optional): Build even when every tag exists. Defaults to False.
        builder (str | None, optional): Named builder. Defaults to None.
        build_cmd (str | None, optional): Build command prefix; defaults to ``podman build``.
            Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    podman build
    ```

    The generated Podman build command.

    Descriptor types yielded on changes: ``PodmanBuildCommand``.

    Raises:
        OperationError: When the requested state cannot be applied to the host.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`PodmanImages`][reemote.modules.podman.podman.PodmanImages].
        Early-return gates skip yielding when ``all((_image_exists(images, tag) for tag in tag_list))`` holds, leaving ``ctx.changed`` unset for
          that branch.
        Descriptors are constructed in code order (``PodmanBuildCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``podman.build`` parity. Tag-based idempotence reads PodmanImages;
    # without tags a build always runs. Mapping arguments become tuples of pairs
    # to satisfy request hashing. ``build_cmd`` stays a raw command prefix, as in
    # pyinfra. ``**kwargs`` absorbs global arguments.
    if not path:
        raise OperationError("podman.build requires a context path")
    tag_list = _tuple_option(tags)
    if tag_list and not force:
        images = await ctx.facts.get(
            PodmanImages, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
        )
        if all(_image_exists(images, tag) for tag in tag_list):
            ctx.reason = f"image tags already present: {', '.join(tag_list)}"
            return
    ctx.changed = True
    ctx.reason = f"will build image from {path}"
    yield PodmanBuildCommand(
        path=path,
        tags=tag_list,
        dockerfile=dockerfile,
        build_args=build_args,
        labels=labels,
        target=target,
        platform=platform,
        network=network,
        cache_from=_tuple_option(cache_from),
        cache_to=_tuple_option(cache_to),
        secrets=secrets,
        pull=pull,
        no_cache=no_cache,
        builder=builder,
        build_cmd=build_cmd or "podman build",
    )


async def volume(
    ctx: OpContext,
    volume: str,
    driver: str = "",
    labels: tuple[str, ...] = (),
    options: tuple[str, ...] = (),
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create or remove a Podman named volume.

    Args:
        ctx (OpContext): Execution context for the operation.
        volume (str): Volume name.
        driver (str, optional): Volume driver. Defaults to ''.
        labels (tuple[str, ...], optional): Volume labels. Defaults to ().
        options (tuple[str, ...], optional): Driver options. Defaults to ().
        present (bool, optional): Whether the volume should exist. Defaults to True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The generated Podman volume command when a change is needed.

    Descriptor types yielded on changes: ``PodmanVolumeCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`PodmanVolumes`][reemote.modules.podman.podman.PodmanVolumes].
        Descriptors are constructed in code order (``PodmanVolumeCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``podman.volume`` parity against PodmanVolumes. Existing volumes
    # are not reconfigured, matching upstream. ``**kwargs`` absorbs globals.
    volumes = await ctx.facts.get(
        PodmanVolumes, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    exists = any(row.get("Name") == volume for row in volumes)
    if present and not exists:
        ctx.changed = True
        ctx.reason = f"volume {volume} absent, will create"
        yield PodmanVolumeCommand(
            action="create", volume=volume, driver=driver, labels=labels, options=options
        )
    elif not present and exists:
        ctx.changed = True
        ctx.reason = f"volume {volume} present, will remove"
        yield PodmanVolumeCommand(action="remove", volume=volume)
    else:
        ctx.reason = (
            f"volume {volume} already present"
            if present
            else f"volume {volume} already absent"
        )


async def network(
    ctx: OpContext,
    network: str,
    driver: str = "",
    gateway: str = "",
    ip_range: str = "",
    ipam_driver: str = "",
    subnet: str = "",
    scope: str = "",
    aux_addresses: tuple[tuple[str, str], ...] = (),
    opts: tuple[str, ...] = (),
    ipam_opts: tuple[str, ...] = (),
    labels: tuple[str, ...] = (),
    ingress: bool = False,
    attachable: bool = False,
    present: bool = True,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Create or remove a Podman network.

    Args:
        ctx (OpContext): Execution context for the operation.
        network (str): Network name.
        driver (str, optional): Network driver. Defaults to ''.
        gateway (str, optional): Gateway address. Defaults to ''.
        ip_range (str, optional): IP allocation range. Defaults to ''.
        ipam_driver (str, optional): IPAM driver. Defaults to ''.
        subnet (str, optional): Subnet in CIDR form. Defaults to ''.
        scope (str, optional): Unsupported by Podman; must be empty. Defaults to ''.
        aux_addresses (tuple[tuple[str, str], ...], optional): Unsupported by
            Podman; must be empty. Defaults to ().
        opts (tuple[str, ...], optional): Driver options. Defaults to ().
        ipam_opts (tuple[str, ...], optional): IPAM options. Defaults to ().
        labels (tuple[str, ...], optional): Network labels. Defaults to ().
        ingress (bool, optional): Unsupported by Podman. Defaults to False.
        attachable (bool, optional): Unsupported by Podman. Defaults to False.
        present (bool, optional): Whether the network should exist. Defaults to
            True.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The generated Podman network command when a change is needed.

    Descriptor types yielded on changes: ``PodmanNetworkCommand``.

    Raises:
        OperationError: When the requested state cannot be applied to the host.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`PodmanNetworks`][reemote.modules.podman.podman.PodmanNetworks].
        Descriptors are constructed in code order (``PodmanNetworkCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``podman.network`` parity against PodmanNetworks. Podman has no
    # --scope, --ingress, --attachable or --aux-address support, so those options
    # are retained for call-site parity but rejected before any fact read.
    # Existing networks are not reconfigured. ``**kwargs`` absorbs globals.
    if scope or ingress or attachable or aux_addresses:
        raise OperationError(
            "podman.network does not support --scope, --ingress, "
            "--attachable or --aux-address"
        )
    networks = await ctx.facts.get(
        PodmanNetworks, sudo=ctx.sudo, su=ctx.su, doas=ctx.doas
    )
    exists = any(row.get("name") == network for row in networks)
    if present and not exists:
        ctx.changed = True
        ctx.reason = f"network {network} absent, will create"
        yield PodmanNetworkCommand(
            action="create",
            network=network,
            driver=driver,
            gateway=gateway,
            ip_range=ip_range,
            ipam_driver=ipam_driver,
            subnet=subnet,
            opts=opts,
            ipam_opts=ipam_opts,
            labels=labels,
        )
    elif not present and exists:
        ctx.changed = True
        ctx.reason = f"network {network} present, will remove"
        yield PodmanNetworkCommand(action="remove", network=network)
    else:
        ctx.reason = (
            f"network {network} already present"
            if present
            else f"network {network} already absent"
        )


async def prune(
    ctx: OpContext,
    all: bool = False,
    volumes: bool = False,
    filter: str = "",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Prune unused Podman resources.

    Args:
        ctx (OpContext): Execution context for the operation.
        all (bool, optional): Remove all unused images, not only dangling ones.
            Defaults to False.
        volumes (bool, optional): Prune anonymous volumes. Defaults to False.
        filter (str, optional): Podman prune filter. Defaults to ''.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The Podman prune command, always (the operation is stateless).

    Descriptor types yielded on changes: ``PodmanPruneCommand``.

    Note: Implementation details
        ``ctx.reason`` explains no-op or change decisions (for example ``prune unused Podman resources``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``PodmanPruneCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``podman.prune`` parity: deliberately non-idempotent and always
    # yields. ``**kwargs`` absorbs global arguments.
    ctx.changed = True
    ctx.reason = "prune unused Podman resources"
    yield PodmanPruneCommand(all=all, volumes=volumes, filter=filter)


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
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Deploy or remove a Podman Compose stack.

    Args:
        ctx (OpContext): Execution context for the operation.
        project_directory (str): Project directory on the target.
        files (str | tuple[str, ...] | None, optional): Compose files. Defaults to
            None.
        project_name (str | None, optional): Compose project name. Defaults to None.
        present (bool, optional): True runs ``up -d``; False runs ``down``. Defaults to
            True.
        pull (str | None, optional): Pull policy: ``always``, ``missing`` or ``never``.
            Defaults to None.
        build (bool, optional): Build before starting. Defaults to False.
        force_recreate (bool, optional): Force service recreation. Defaults to
            False.
        remove_orphans (bool, optional): Remove orphan containers. Defaults to True.
        remove_volumes (bool, optional): Remove volumes on ``down``. Defaults to
            False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    up -d
    ```

    The Podman Compose command, always (the operation is stateless).

    Descriptor types yielded on changes: ``PodmanComposeCommand``.

    Raises:
        OperationError: When the requested state cannot be applied to the host.

    Note: Implementation details
        Descriptors are constructed in code order (``PodmanComposeCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``podman.compose`` parity. Compose is deliberately non-idempotent:
    # the CLI decides whether anything inside the stack changed. ``files`` uses
    # tuples for request hashing; ``**kwargs`` absorbs global arguments.
    if not project_directory:
        raise OperationError("podman.compose requires a project_directory")
    if pull is not None and pull not in ("always", "missing", "never"):
        raise OperationError(
            'podman.compose pull must be one of None, "always", "missing", "never"'
        )
    ctx.changed = True
    ctx.reason = (
        f"deploy compose project from {project_directory}"
        if present
        else f"remove compose project from {project_directory}"
    )
    yield PodmanComposeCommand(
        project_directory=project_directory,
        files=_tuple_option(files),
        project_name=project_name,
        present=present,
        pull=pull,
        build=build,
        force_recreate=force_recreate,
        remove_orphans=remove_orphans,
        remove_volumes=remove_volumes,
    )


async def container_exec(
    ctx: OpContext,
    container: str,
    command: str | tuple[str, ...],
    user: str | None = None,
    workdir: str | None = None,
    env: tuple[tuple[str, str], ...] = (),
    detach: bool = False,
    privileged: bool = False,
    tty: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Run a command inside an existing Podman container.

    Args:
        ctx (OpContext): Execution context for the operation.
        container (str): Target container name or ID.
        command (str | tuple[str, ...]): A shell command string or explicit argv.
        user (str | None, optional): Container user. Defaults to None.
        workdir (str | None, optional): Working directory. Defaults to None.
        env (tuple[tuple[str, str], ...], optional): Environment variables. Defaults
            to ().
        detach (bool, optional): Run in the background. Defaults to False.
        privileged (bool, optional): Run with extended privileges. Defaults to
            False.
        tty (bool, optional): Allocate a pseudo-TTY. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The Podman exec command, always (the operation is stateless).

    Descriptor types yielded on changes: ``PodmanContainerExecCommand``.

    Raises:
        OperationError: When the requested state cannot be applied to the host.

    Note: Implementation details
        Descriptors are constructed in code order (``PodmanContainerExecCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``podman.container_exec`` parity. String commands run through
    # ``sh -c``; tuple commands are passed as argv. The target must already be
    # running, but upstream does not read a fact here and neither does reemote.
    # ``**kwargs`` absorbs global arguments.
    if not container:
        raise OperationError("podman.container_exec requires a container")
    if not command:
        raise OperationError("podman.container_exec requires a command")
    ctx.changed = True
    ctx.reason = f"execute command in container {container}"
    yield PodmanContainerExecCommand(
        container=container,
        command=command,
        user=user,
        workdir=workdir,
        env=env,
        detach=detach,
        privileged=privileged,
        tty=tty,
    )


__all__ = [
    "PodmanBuildCommand",
    "PodmanComposeCommand",
    "PodmanContainerCommand",
    "PodmanContainerExecCommand",
    "PodmanContainerInspect",
    "PodmanImageCommand",
    "PodmanImageInspect",
    "PodmanImages",
    "PodmanNetworkCommand",
    "PodmanNetworks",
    "PodmanPods",
    "PodmanPruneCommand",
    "PodmanPs",
    "PodmanQuadlets",
    "PodmanSystemInfo",
    "PodmanVolumeCommand",
    "PodmanVolumes",
    "build",
    "compose",
    "container",
    "container_exec",
    "image",
    "network",
    "prune",
    "volume",
]
