# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The docker connector: run deploys inside local Docker/Podman containers.
#
# ``DockerHost`` overrides the transport seams a plain ``Host`` uses for
# asyncssh -- ``connect``, ``_run_shell``, ``upload_file``, ``download_file``
# and ``aclose`` -- so the drivers, facts, operations and privilege machinery
# work unchanged. Inventory entries select it with
# ``connection.connector = "docker"`` plus ``identifier`` and ``docker_cmd``.
#
# ``identifier`` is either an image reference or an existing container ID:
# image targets start a throwaway container that is committed and removed on
# close; existing containers are started if stopped and left running on close.

import asyncio
import contextlib
import json
import os
import shlex
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import IO, Any

from ..hosts import CommandError, Host, HostConnectionError, InventoryError

# The connection keys the docker connector understands. Unlike the SSH
# option surface (curated forwarding plus a passthrough), this set is closed:
# an unknown or SSH-only key is rejected outright rather than silently
# ignored, so a typo or a misplaced ``port`` fails fast with an
# ``InventoryError`` -- the same policy as ``hosts._FORBIDDEN_OPTIONS``.
_DOCKER_CONNECTION_KEYS: frozenset[str] = frozenset(
    {"connector", "identifier", "user", "platform", "docker_cmd"}
)


def validate_docker_connection(conn: dict[str, Any]) -> None:
    """Validate a docker ``connection`` mapping.

    The docker option set is closed: only ``connector``, ``identifier``,
    ``user``, ``platform`` and ``docker_cmd`` are accepted, and unknown or
    SSH-only keys fail fast rather than being ignored. ``identifier`` (an
    image reference or existing container ID/name) and ``docker_cmd`` (the
    CLI binary, such as ``docker`` or ``podman``) are required. ``user`` (the
    ``docker exec --user`` identity) and ``platform`` (passed as ``--platform``
    to ``docker run``) are optional. Every option value must be a non-empty
    string; ``platform`` must be used instead of ``docker_architecture``,
    since ``--arch`` is not a ``docker run`` flag.

    Args:
        conn (dict[str, Any]): ``connection`` mapping from an inventory entry.

    **Returns:**

    Nothing; returns ``None`` when the mapping is valid.

    Raises:
        InventoryError: If the mapping contains unsupported keys, if any
            option value is not a non-empty string, or if ``identifier`` or
            ``docker_cmd`` is missing.

    Note: Implementation details
        Checks ``set(conn)`` against ``_DOCKER_CONNECTION_KEYS`` first,
        reporting unknown keys in sorted order, then checks the non-empty
        string type of present option values before testing the two required
        keys. ``Host.from_inventory`` separately enforces ``connector`` equal
        to ``"docker"`` and imports this validator lazily so SSH-only runs
        never import this module.
    """
    unknown = sorted(set(conn) - _DOCKER_CONNECTION_KEYS)
    if unknown:
        names = ", ".join(repr(key) for key in unknown)
        raise InventoryError(
            f"docker connection option(s) {names} are not supported: the "
            f"docker connector accepts only {sorted(_DOCKER_CONNECTION_KEYS)}"
        )
    for key in ("identifier", "user", "platform", "docker_cmd"):
        if key in conn and (not isinstance(conn[key], str) or not conn[key]):
            raise InventoryError(
                f"docker connection option {key!r} must be a non-empty string"
            )
    if not conn.get("identifier"):
        raise InventoryError(
            "docker connection requires an 'identifier': an image name or "
            "an existing container ID"
        )
    if not conn.get("docker_cmd"):
        raise InventoryError(
            "docker connection requires 'docker_cmd': the CLI binary to "
            "invoke, e.g. 'docker' or 'podman'"
        )


# An identifier carrying any of these is an image reference and cannot be a
# container name: Docker/Podman restrict container names to
# ``[a-zA-Z0-9][a-zA-Z0-9_.-]*``, so a tag, a registry/repository path or a
# digest unambiguously marks the image-build workflow. A bare name is the
# ambiguous case -- it can name either a container or an image.
_IMAGE_REFERENCE_MARKERS = (":", "/", "@")


def _unresolved_identifier_hint(cli: str, identifier: str) -> str | None:
    """Guidance for an identifier that is neither a container nor an image.

    A failed ``container inspect`` only proves the identifier is not an
    existing container; ``connect`` then tries the image workflow, which is
    right for an image reference but leaves a *missing named container* (the
    website tutorial's ``beta``) dying on the CLI's own short-name lookup
    error. So when that run fails and the identifier is a bare name -- meaning
    it could have named a container -- return the creation command the user
    needs, built from the same CLI binary and identifier the inventory gave.

    An image reference returns None: it cannot be a container name, so the
    CLI's stderr (an unreachable daemon, an unknown tag) is already the right
    diagnosis and container advice would only mislead.
    """
    if any(marker in identifier for marker in _IMAGE_REFERENCE_MARKERS):
        return None
    return (
        f"{identifier!r} is neither an existing container nor an image {cli} "
        f"could start. If it names a container you meant to attach to, create "
        f"it first, for example:\n"
        f"    {cli} run -d --name {identifier} ubuntu:24.04 tail -f /dev/null\n"
        f"To build from an image instead, give an image reference such as "
        f"'ubuntu:24.04'."
    )


@dataclass
class DockerHost(Host):
    """One container target driven through the local Docker or Podman CLI.

    Carries the same fields as [`Host`][reemote.hosts.Host]. Container options
    live in ``connection`` and are checked by
    [`validate_docker_connection`][reemote.connectors.docker.validate_docker_connection].
    The container is resolved lazily on first use. ``identifier`` selects one
    of two lifecycle workflows:

    - **Image reference** -- ``<cli> run -d`` starts a throwaway container.
      When the host closes, an owned container is committed into a new image,
      its 12-character short ID is exposed on ``image_id`` (``None`` until
      close or if the commit failed), and the container is removed.
    - **Existing container ID or name** -- started if stopped and left
      running on close: never committed and never removed. ``image_id``
      stays ``None``.

    Dry runs still connect and read real facts inside the container, so a
    ``dry=True`` run against an image starts a container and commits a new
    image on close even though no mutating operations ran. When an image run
    fails for a bare identifier that is neither an existing container nor a
    startable image, the
    [`HostConnectionError`][reemote.hosts.HostConnectionError] message
    includes connector-authored creation guidance as a ``hint``; identifiers
    with a tag, registry path or digest omit that guidance and keep the CLI's
    own stderr.

    Commands run via ``<cli> exec -i <container> sh -c <shell>`` without a
    TTY, and container exit codes propagate unchanged: exit 127 raises
    [`CommandNotFoundError`][reemote.hosts.CommandNotFoundError], and other
    non-zero exits raise
    [`CommandError`][reemote.hosts.CommandError] on checked runs. CLI
    daemon-level failures (``exec`` exit 125) surface like any non-zero exit
    because the transport does not parse stderr prose to separate them.

    Privilege escalation wraps the shell text **inside** the container, so
    the escalation binary must exist in the image. The ``user`` connection
    option is orthogonal: it is passed as ``docker exec --user`` on every
    command, including fact gathering. Transfers use ``<cli> cp`` through a
    temporary local file and run unprivileged; failed copies raise
    [`CommandError`][reemote.hosts.CommandError] with the CLI's real exit
    status.

    Note: Implementation details
        Every CLI call goes through ``_run_local``, which runs an argv list
        with ``asyncio.create_subprocess_exec`` (no local shell), ``stdin``
        at ``DEVNULL``, piped stdout/stderr decoded as UTF-8, and returns a
        ``SimpleNamespace(exit_status, stdout, stderr)``. ``connect`` decides
        the workflow with ``container inspect`` and caches ``_container_id``
        and ``_owns_container`` as non-field attributes. ``_unresolved_identifier_hint``
        returns ``None`` when ``_IMAGE_REFERENCE_MARKERS`` (``:``, ``/``,
        ``@``) appear in the identifier. ``aclose`` clears ``_container_id``
        first, skips non-owned containers, and runs ``commit`` (stripping a
        ``sha256:`` prefix) and ``rm -f`` under ``contextlib.suppress`` so
        teardown never masks an in-flight run error and removal is attempted
        even if commit fails. ``download_file`` reads the temporary file with
        ``asyncio.to_thread`` and falls back to UTF-8 text when the stream
        rejects ``bytes`` with ``TypeError``.
    """

    @property
    def image_id(self) -> str | None:
        """The short ID of the image ``aclose`` committed, or None.

        Only an owned container (one started from an image identifier) is
        committed; the ID is readable on the hosts ``drivers.run`` returns.
        None until close, for an existing container, or if the commit failed.
        """
        return getattr(self, "_image_id", None)

    @property
    def _docker_cmd(self) -> str:
        """The CLI binary to invoke (the required ``docker_cmd`` key)."""
        return self.connection["docker_cmd"]

    async def _run_local(self, argv: list[str]) -> SimpleNamespace:
        """Run one CLI command on the control machine and capture its result.

        The single local-subprocess seam every other method builds on (the
        analogue of ``Host._run_shell``; test fakes override THIS, returning
        a ``SimpleNamespace`` with ``exit_status``/``stdout``/``stderr`` --
        the same shape ``run_shell`` already consumes). The argv list is
        executed directly, without a local shell, so nothing here needs
        shell-quoting; the container-side command travels as one argv
        element to ``sh -c``. stdin is ``DEVNULL`` -- the mirror of the SSH
        channel closure in ``Host._run_shell`` -- so a CLI (or, through
        ``exec -i``, a container command) that reads stdin sees EOF instead
        of blocking on the control machine's terminal.
        """
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        return SimpleNamespace(
            exit_status=proc.returncode,
            stdout=stdout.decode("utf-8"),
            stderr=stderr.decode("utf-8"),
        )

    async def _checked_local(
        self, argv: list[str], identifier: str, *, hint: str | None = None
    ) -> SimpleNamespace:
        """Run a lifecycle CLI command, wrapping a non-zero exit as a failure.

        Used by ``connect`` for ``container start`` and ``run``: a non-zero
        exit becomes a ``HostConnectionError`` whose cause is the
        ``CommandError`` carrying the command text, exit status and stderr,
        so the aggregate report names the host while the detail stays
        reachable for diagnosis. ``hint`` is optional connector-authored
        guidance appended to that report (see ``_unresolved_identifier_hint``);
        it never carries anything read out of the command's stderr.
        """
        result = await self._run_local(argv)
        if result.exit_status != 0:
            failure = CommandError(
                self.name, shlex.join(argv), result.exit_status, result.stderr
            )
            raise HostConnectionError(
                [(self.name, identifier, failure)], transport="docker", hint=hint
            ) from failure
        return result

    async def connect(self) -> str:
        """Lazily resolve (and cache) this host's container ID.

        ``container inspect`` decides the workflow: an existing container is
        started if stopped and left running on close; a failed inspect means
        the identifier is an image, so a single ``run -d`` command with
        optional ``--platform`` and trailing ``tail -f /dev/null`` starts a
        throwaway container (the last stdout line is its ID) that ``aclose``
        commits and removes. A missing CLI
        binary (``FileNotFoundError``), any other ``OSError`` or a failed
        start/run is wrapped in ``HostConnectionError`` (labelled ``docker``)
        so ``run_prepare`` aggregates unreachable container targets exactly
        like unreachable SSH hosts.

        A failed run for a *bare* identifier additionally carries a ``hint``
        naming the ``run -d --name <identifier> ...`` command that would create
        the container, because a named container that does not exist is
        indistinguishable from an image name until the image attempt fails.
        """
        container_id = getattr(self, "_container_id", None)
        if container_id is not None:
            return container_id
        validate_docker_connection(self.connection)
        identifier = self.connection["identifier"]
        cli = self._docker_cmd
        try:
            inspected = await self._run_local([cli, "container", "inspect", identifier])
            if inspected.exit_status == 0:
                info = json.loads(inspected.stdout)[0]
                if not info["State"]["Running"]:
                    await self._checked_local(
                        [cli, "container", "start", identifier], identifier
                    )
                self._owns_container = False
                self._container_id = identifier
            else:
                argv = [cli, "run", "-d"]
                platform = self.connection.get("platform")
                if platform:
                    argv += ["--platform", platform]
                argv += [identifier, "tail", "-f", "/dev/null"]
                started = await self._checked_local(
                    argv,
                    identifier,
                    hint=_unresolved_identifier_hint(cli, identifier),
                )
                lines = started.stdout.splitlines()
                if not lines or not lines[-1].strip():
                    failure = RuntimeError(
                        f"{cli} run printed no container ID: {started.stdout!r}"
                    )
                    raise HostConnectionError(
                        [(self.name, identifier, failure)], transport="docker"
                    ) from failure
                self._owns_container = True
                self._container_id = lines[-1].strip()
        except OSError as exc:
            raise HostConnectionError(
                [(self.name, identifier, exc)], transport="docker"
            ) from exc
        return self._container_id

    async def _run_shell(self, shell: str) -> Any:
        """Run one shell command inside the container via ``exec ... sh -c``.

        The override of the raw SHELL seam: ``<cli> exec -i`` with optional
        ``--user`` then ``<container> sh -c <shell>``. No ``-t`` -- the transport is
        non-interactive, exactly like asyncssh's channels, which is why the
        inherited askpass-based sudo/su elevation works here unchanged. The
        result carries the container-side ``exit_status``/``stdout``/
        ``stderr``, so exit 127 still means a missing command inside the
        image and ``run_shell``/``run_shell_privileged`` classify failures
        exactly as over SSH.
        """
        container_id = await self.connect()
        argv = [self._docker_cmd, "exec", "-i"]
        user = self.connection.get("user")
        if user:
            argv += ["--user", user]
        argv += [container_id, "sh", "-c", shell]
        return await self._run_local(argv)

    async def upload_file(self, src: IO[Any], remote: str) -> None:
        """Copy an IO-like source to ``remote`` in the container via ``cp``.

        The docker mirror of ``Host.upload_file``: the stream is rewound and
        read once (a text payload is UTF-8-encoded), spilled to a temporary
        local file because ``docker cp`` copies between *paths*, copied with
        ``<cli> cp <tmp> <container>:<remote>``, and the temporary file is
        removed. Unprivileged, like the scp seam it replaces. A failed copy
        raises ``CommandError`` with the CLI's real exit status (unlike scp,
        which reports an exception) and the ``cp <source> -> <remote>``
        rendering.
        """
        container_id = await self.connect()
        src.seek(0)
        data = src.read()
        if isinstance(data, str):
            data = data.encode("utf-8")
        fd, local = tempfile.mkstemp(prefix="reemote-upload-")
        try:
            with os.fdopen(fd, "wb") as tmp:
                tmp.write(data)
            result = await self._run_local(
                [self._docker_cmd, "cp", local, f"{container_id}:{remote}"]
            )
            if result.exit_status != 0:
                raise CommandError(
                    self.name,
                    f"{self._docker_cmd} cp {getattr(src, 'name', '<stream>')} -> {remote}",
                    result.exit_status,
                    result.stderr,
                )
        finally:
            with contextlib.suppress(OSError):
                os.unlink(local)

    async def download_file(self, remote: str, dest: IO[Any]) -> None:
        """Copy ``remote`` from the container into an IO-like destination.

        The mirror of ``upload_file``: ``<cli> cp`` from ``<container>:<remote>``
        to ``<tmp>`` fetches into a temporary local file, whose bytes are read
        off the event loop (ruff ASYNC230 forbids a blocking ``open`` in an
        async function) and written into ``dest`` -- decoded as UTF-8 for a
        text stream -- before the stream is rewound and the temporary file
        removed. Unprivileged. A failed copy raises ``CommandError`` with
        the CLI's real exit status and the ``cp <remote> -> <dest>``
        rendering.
        """
        container_id = await self.connect()
        fd, local = tempfile.mkstemp(prefix="reemote-download-")
        os.close(fd)  # cp writes the destination file itself; only the path matters
        try:
            result = await self._run_local(
                [self._docker_cmd, "cp", f"{container_id}:{remote}", local]
            )
            if result.exit_status != 0:
                raise CommandError(
                    self.name,
                    f"{self._docker_cmd} cp {remote} -> {getattr(dest, 'name', '<stream>')}",
                    result.exit_status,
                    result.stderr,
                )
            data = await asyncio.to_thread(Path(local).read_bytes)
            dest.seek(0)
            dest.truncate()
            try:
                dest.write(data)
            except TypeError:
                # A text stream rejects bytes; decode as UTF-8 (write_dest_bytes).
                dest.write(data.decode("utf-8"))
            dest.seek(0)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(local)

    async def aclose(self) -> None:
        """Tear down the container target: commit and remove an owned one.

        An existing container is left running (never committed or removed).
        An owned one is committed into a new image -- the last stdout line,
        with docker's ``sha256:`` prefix stripped (podman prints the bare
        digest), truncated to the short 12-character ID and exposed as
        ``image_id`` -- then removed with ``rm -f``. Both steps are
        best-effort: this runs in ``run``'s ``finally``, so a teardown
        failure must not mask an in-flight error, and the removal is
        attempted even when the commit failed (which leaves ``image_id``
        None).
        """
        container_id = getattr(self, "_container_id", None)
        if container_id is None:
            return
        self._container_id = None
        if not getattr(self, "_owns_container", False):
            return
        cli = self._docker_cmd
        with contextlib.suppress(Exception):
            committed = await self._run_local([cli, "commit", container_id])
            lines = committed.stdout.splitlines()
            if committed.exit_status == 0 and lines:
                self._image_id = (
                    lines[-1].strip().removeprefix("sha256:")[:12]
                )
        with contextlib.suppress(Exception):
            await self._run_local([cli, "rm", "-f", container_id])


__all__ = ["DockerHost", "validate_docker_connection"]