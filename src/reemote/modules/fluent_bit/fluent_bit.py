# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# Fluent Bit version, configuration, plugin and buffer facts and operations.
#
# Facts are phase-unaware reads over the real SSH transport or their
# ``SimulatedHost`` seams. Operations are async generators: they compare facts,
# set ``ctx.changed``/``ctx.reason`` and yield frozen command descriptors; the
# driver alone sends those descriptors during apply.

import json
import re
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from shlex import quote
from typing import IO, Any, ClassVar, TypedDict

from ...commands import Command
from ...core import OpContext
from ...hosts import Host
from .. import apk, apt, dnf, files, openrc, systemd
from ..files.files import read_source_bytes
from ..server.server import InitSystem, LinuxDistribution
from ..systemd.systemd import SystemctlCommand, unit_name

DEFAULT_CONFIG = "/etc/fluent-bit/fluent-bit.conf"
DEFAULT_BINARY = "fluent-bit"
_FALLBACK_BINARY = "/opt/fluent-bit/bin/fluent-bit"

# Fluent Bit decorates its help output with ANSI escapes even when stdout is
# not a terminal: bold text plus cursor-column moves that align the description
# column. Replacing each sequence with a space keeps the name and its
# description separable, and deleting one merged the two into a bogus token.
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[@Z\\_]")

# A plugin name is a lower-case identifier; descriptions begin with a capital
# and option lines begin with a dash, so neither can be mistaken for one. Help
# pads the name to a fixed column, so a long name runs straight into its
# description and the match stops at the first upper-case letter.
_PLUGIN_NAME = re.compile(r"[a-z][a-z0-9_-]*")


def _binary_shell(binary: str, arguments: str = "", *, optional: bool = False) -> str:
    """Build a binary invocation, falling back to the upstream tarball path.

    Args:
        binary (str): The ``binary`` parameter.
        arguments (str, optional): The ``arguments`` parameter. Defaults to ''.
        optional (bool, optional): The ``optional`` parameter. Defaults to False.
    """
    fallback = f"{quote(binary)} {arguments}".rstrip()
    upstream = f"{quote(_FALLBACK_BINARY)} {arguments}".rstrip()
    command = (
        f"if command -v {quote(binary)} >/dev/null 2>&1; then {fallback}; "
        f"else {upstream}; fi"
    )
    return f"{command} || true" if optional else command


class FluentBitConfigCheckResult(TypedDict):
    """``FluentBitConfigCheckResult`` response fields.

    Returned by [`FluentBitConfigCheck`][reemote.modules.fluent_bit.fluent_bit.FluentBitConfigCheck].

    Attributes:
        valid (bool): Whether Fluent Bit accepted the configuration during its dry
            run.
        errors (list[str]): Diagnostic lines from stderr followed by stdout when
            invalid; empty when valid.

    Note: Implementation details
        A TypedDict keeps the result directly JSON-serializable and comparable with
          literal dictionaries. The simulated seam copies the error list.

        A ``TypedDict`` value, so entries are ordinary dicts that compare by value and
          serialize directly with ``json.dumps`` when their field values do. ``process`` of the
          generating fact builds these keys in ``parse`` (or assembles them after reading
          host output); missing counters and lists default to zero or empty collections
          rather than raising.
    """

    # A TypedDict keeps the result directly JSON-serializable and comparable
    # with literal dictionaries. The simulated seam copies the error list.
    valid: bool
    errors: list[str]


class FluentBitVersion:
    """The installed Fluent Bit version, or None when it is absent.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `binary` | `str` | Executable name or path of the `fluent-bit` binary; the command falls back to `/opt/fluent-bit/bin/fluent-bit` when the given binary is not on `PATH`. | `'fluent-bit'` |

    **Commands:**

    ```bash
    if command -v fluent-bit >/dev/null 2>&1; then fluent-bit --version; else /opt/fluent-bit/bin/fluent-bit --version; fi || true
    ```

    **Returns:**

    ``str`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        The upstream tarball location is tried when ``fluent-bit`` is not on PATH. The
          ``|| true`` guard makes an absent binary read as None.

        Transport uses ``run_shell`` transport. ``parse`` works by returning ``None`` when
          input is empty or unmatched.
    """

    # The upstream tarball location is tried when ``fluent-bit`` is not on PATH.
    # The ``|| true`` guard makes an absent binary read as None.

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        """Extract the version from ``Fluent Bit v4.2.0`` output.

        """
        for line in output:
            match = re.search(r"\bFluent Bit\s+v?(\d+\.\d+\.\d+(?:[-+][\w.-]+)?)", line)
            if match:
                return match.group(1)
        return None

    @classmethod
    async def process(cls, host: Host, binary: str = DEFAULT_BINARY) -> str | None:
        version = getattr(host, "fluent_bit_version", None)
        if version is not None:
            return version or None
        stdout = await host.run_shell(_binary_shell(binary, "--version", optional=True))
        return cls.parse(stdout.splitlines())


class FluentBitConfigCheck:
    """Validate a Fluent Bit configuration with ``--dry-run``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Path of the Fluent Bit configuration file passed as `-c` to `--dry-run`. | `'/etc/fluent-bit/fluent-bit.conf'` |
    | `binary` | `str` | Executable name or path of the `fluent-bit` binary; the command falls back to `/opt/fluent-bit/bin/fluent-bit` when the given binary is not on `PATH`. | `'fluent-bit'` |

    **Commands:**

    ```bash
    if command -v fluent-bit >/dev/null 2>&1; then fluent-bit --dry-run -c <path>; else /opt/fluent-bit/bin/fluent-bit --dry-run -c <path>; fi
    ```

    **Returns:**

    ::: reemote.modules.fluent_bit.fluent_bit.FluentBitConfigCheckResult
        options:
          show_root_heading: false
          show_root_toc_entry: false

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        A missing binary or configuration produces ``valid=False`` with diagnostic lines in
          ``errors``; a missing binary is not a transport error because the result
          transport reports its exit status rather than raising for it.

        Transport uses ``run_shell_result`` transport.
    """

    # A missing binary or configuration produces ``valid=False`` with diagnostic
    # lines in ``errors``; a missing binary is not a transport error because the
    # result transport reports its exit status rather than raising for it.

    @classmethod
    def parse(
        cls, stdout: str, stderr: str = "", exit_status: int = 0
    ) -> FluentBitConfigCheckResult:
        """Return validity and the combined output on a failed dry run.

        """
        valid = exit_status == 0
        errors = []
        if not valid:
            errors = [
                line for line in (stderr + "\n" + stdout).splitlines() if line.strip()
            ]
        return {"valid": valid, "errors": errors}

    @classmethod
    async def process(
        cls,
        host: Host,
        path: str = DEFAULT_CONFIG,
        binary: str = DEFAULT_BINARY,
    ) -> FluentBitConfigCheckResult:
        checks = getattr(host, "fluent_bit_config_checks", None)
        if checks is not None:
            check = checks.get(
                path, {"valid": False, "errors": ["configuration is absent"]}
            )
            return {"valid": check["valid"], "errors": list(check["errors"])}
        result = await host.run_shell_result(
            _binary_shell(binary, f"--dry-run -c {quote(path)}")
        )
        return cls.parse(result.stdout or "", result.stderr or "", result.exit_status)


class FluentBitPlugins:
    """Compiled Fluent Bit plugins listed by ``fluent-bit --help``.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `binary` | `str` | Executable name or path of the `fluent-bit` binary; the command falls back to `/opt/fluent-bit/bin/fluent-bit` when the given binary is not on `PATH`. | `'fluent-bit'` |

    **Commands:**

    ```bash
    if command -v fluent-bit >/dev/null 2>&1; then fluent-bit --help; else /opt/fluent-bit/bin/fluent-bit --help; fi || true
    ```

    **Returns:**

    ``list[str]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Names are qualified as ``input:tail``, ``filter:grep``, ``output:stdout`` or ``processor:modify`` so identically
          named plugins remain distinct. Externally loaded plugins cannot be enumerated
          without their shared objects. Help output may be colourised and
          column-aligned, so escapes become spaces.

        Transport uses ``run_shell`` transport. ``parse`` works by sorting results,
          deduplicating entries.
    """

    # Names are qualified as ``input:tail``, ``filter:grep``, ``output:stdout``
    # or ``processor:modify`` so identically named plugins remain distinct.
    # Externally loaded plugins cannot be enumerated without their shared objects.
    # Help output may be colourised and column-aligned, so escapes become spaces.

    SECTIONS: ClassVar[dict[str, str]] = {
        "Inputs": "input",
        "Filters": "filter",
        "Outputs": "output",
        "Processors": "processor",
    }

    @classmethod
    def parse(cls, output: Iterable[str]) -> list[str]:
        """Parse the plugin sections of the help output.

        """
        plugins: set[str] = set()
        section: str | None = None
        for raw_line in output:
            line = _ANSI_ESCAPE.sub(" ", raw_line)
            stripped = line.strip()
            heading = stripped.rstrip(":").strip()
            if heading in cls.SECTIONS:
                section = cls.SECTIONS[heading]
                continue
            if not stripped or (section and not line[:1].isspace()):
                section = None
            elif section and (
                matched := _PLUGIN_NAME.match(stripped.split(None, 1)[0])
            ):
                plugins.add(f"{section}:{matched.group()}")
        return sorted(plugins)

    @classmethod
    async def process(cls, host: Host, binary: str = DEFAULT_BINARY) -> list[str]:
        plugins = getattr(host, "fluent_bit_plugins", None)
        if plugins is not None:
            return list(plugins)
        stdout = await host.run_shell(_binary_shell(binary, "--help", optional=True))
        return cls.parse(stdout.splitlines())


class FluentBitBufferStats:
    """Storage metrics from Fluent Bit's monitoring HTTP endpoint.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `address` | `str` | Host name or address of the monitoring HTTP endpoint. | `'127.0.0.1'` |
    | `port` | `int` | TCP port of the monitoring HTTP endpoint. | `2020` |

    **Commands:**

    ```bash
    if command -v curl >/dev/null 2>&1; then curl -fsS --max-time 5 http://127.0.0.1:2020/api/v1/storage || true; fi
    ```

    **Returns:**

    ``dict[str, Any]``

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        ValueError: When an argument value or host response fails validation.

    Note: Implementation details
        An unavailable endpoint, missing curl or malformed JSON returns ``{}``. The
          daemon must enable both its HTTP server and ``storage.metrics``. An invalid port is a
          caller error and raises ValueError before transport.

        Transport uses ``run_shell`` transport. ``parse`` works by decoding JSON output with
          ``json.loads``, returning ``{}`` when input is empty or unmatched.
    """

    # An unavailable endpoint, missing curl or malformed JSON returns ``{}``.
    # The daemon must enable both its HTTP server and ``storage.metrics``. An
    # invalid port is a caller error and raises ValueError before transport.

    @classmethod
    def parse(cls, output: str) -> dict[str, Any]:
        """Decode the storage JSON object, tolerating empty or invalid output.

        """
        try:
            value = json.loads(output)
        except (ValueError, TypeError):
            return {}
        return value if isinstance(value, dict) else {}

    @classmethod
    def command(cls, host: str = "127.0.0.1", port: int = 2020) -> str:
        """Build the guarded localhost storage request.

        """
        if (
            not isinstance(port, int)
            or isinstance(port, bool)
            or not 1 <= port <= 65535
        ):
            raise ValueError("port must be an integer between 1 and 65535")
        return (
            "if command -v curl >/dev/null 2>&1; then "
            f"curl -fsS --max-time 5 {quote(f'http://{host}:{port}/api/v1/storage')} || true; fi"
        )

    @classmethod
    async def process(
        cls, host: Host, address: str = "127.0.0.1", port: int = 2020
    ) -> dict[str, Any]:
        stats = getattr(host, "fluent_bit_buffer_stats", None)
        if stats is not None:
            return dict(stats)
        stdout = await host.run_shell(cls.command(address, port))
        return cls.parse(stdout)


@dataclass(frozen=True)
class FluentBitPackageCommand(Command):
    """Install or remove the distribution's ``fluent-bit`` package.

    Yielded by [`install`][reemote.modules.fluent_bit.fluent_bit.install] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``manager``, ``version``, ``present``.
    """

    manager: str
    version: str | None = None
    present: bool = True

    def shell(self) -> str:
        if not self.present:
            if self.manager == "apt":
                return "apt-get remove -y fluent-bit"
            if self.manager == "dnf":
                return "dnf remove -y fluent-bit"
            return "apk del fluent-bit"
        package = "fluent-bit" if self.version is None else f"fluent-bit={self.version}"
        if self.manager == "apt":
            return f"apt-get install -y {quote(package)}"
        if self.manager == "dnf":
            return f"dnf install -y {quote(package)}"
        return f"apk add {quote(package)}"


async def _installed_versions(ctx: OpContext, manager: str) -> list[str]:
    """Read the selected package manager's installed versions.

    Args:
        ctx (OpContext): Execution context for the operation.
        manager (str): The ``manager`` parameter.
    """
    if manager == "apt":
        packages = await ctx.facts.get(apt.AptPackages)
    elif manager == "dnf":
        packages = await ctx.facts.get(dnf.DnfPackages)
    else:
        packages = await ctx.facts.get(apk.ApkInstalledPackages)
    return [
        version
        for package in packages
        if package["name"] == "fluent-bit"
        for version in package.get("versions", [package.get("version", "")])
    ]


async def install(
    ctx: OpContext,
    present: bool = True,
    version: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install or remove the ``fluent-bit`` distribution package.

    Args:
        ctx (OpContext): Execution context for the operation.
        present (bool, optional): Whether the package should be installed. Defaults
            to True.
        version (str | None, optional): Exact package version to install. None
            selects the repository default. Only applies when present=True. Defaults to
            None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    ```bash
    apk del fluent-bit
    apt-get remove -y fluent-bit
    dnf remove -y fluent-bit
    ```

    The package-manager command when state differs.

    Descriptor types yielded on changes: ``FluentBitPackageCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``LinuxDistribution``.
        Early-return gates skip yielding when ``current and (version is None or version in current)`` or ``not current`` holds, leaving
          ``ctx.changed`` unset for that branch.
        ``ctx.reason`` explains no-op or change decisions (for example ``fluent-bit is already absent``), and ``ctx.changed``
          tracks whether descriptors are yielded.
        Descriptors are constructed in code order (``FluentBitPackageCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``fluent_bit.install`` parity, adapted to reemote's package facts:
    # the distribution family selects apt, dnf or apk, and that manager's
    # installed-package fact decides idempotence. The upstream installer-script
    # alternative is deliberately dropped; this operation manages the
    # distribution package named ``fluent-bit``. Flag the request ``sudo=True``.
    distro = await ctx.facts.get(LinuxDistribution)
    family = (distro.get("family") or "").lower()
    manager = {
        "debian": "apt",
        "redhat": "dnf",
        "alpine": "apk",
    }.get(family)
    if manager is None:
        raise ValueError(
            f"unsupported distribution for fluent_bit.install: {distro.get('name')}"
        )
    if present:
        current = await _installed_versions(ctx, manager)
        if current and (version is None or version in current):
            ctx.reason = f"fluent-bit {', '.join(current)} is already installed"
            return
        ctx.reason = f"fluent-bit {version or 'latest'} is not installed, will install"
    else:
        current = await _installed_versions(ctx, manager)
        if not current:
            ctx.reason = "fluent-bit is already absent"
            return
        ctx.reason = f"fluent-bit {', '.join(current)} is installed, will remove"
    ctx.changed = True
    yield FluentBitPackageCommand(manager=manager, version=version, present=present)


async def _write_config(
    ctx: OpContext,
    content: str,
    dest: str,
    *,
    binary: str,
    validate: bool,
    mode: str,
    user: str | None,
    group: str | None,
) -> AsyncGenerator[Command]:
    """Run the ``fluent_bit._write_config`` operation.

    Args:
        ctx (OpContext): Execution context for the operation.
        content (str): The ``content`` parameter.
        dest (str): The ``dest`` parameter.
        binary (str): The ``binary`` parameter.
        validate (bool): The ``validate`` parameter.
        mode (str): The ``mode`` parameter.
        user (str | None): The ``user`` parameter.
        group (str | None): The ``group`` parameter.

    **Commands yielded:**
    """
    validator = None
    if validate:
        # Elevate the whole conditional and keep path substitution outside it.
        script = _binary_shell(binary, '--dry-run -c "$1"')
        validator = f"sh -c {quote(script)} -- {{spool}}"
    async for command in files.install(
        ctx,
        content,
        dest,
        mode=mode,
        user=user,
        group=group,
        validate=validator,
    ):
        yield command


async def _service_commands(
    ctx: OpContext,
    service: str,
    running: bool | None,
    restarted: bool,
    enabled: bool | None,
) -> AsyncGenerator[Command]:
    """Run the ``fluent_bit._service_commands`` operation.

    Args:
        ctx (OpContext): Execution context for the operation.
        service (str): The ``service`` parameter.
        running (bool | None): The ``running`` parameter.
        restarted (bool): The ``restarted`` parameter.
        enabled (bool | None): The ``enabled`` parameter.

    **Commands yielded:**

    Descriptor types yielded on changes: ``SystemctlCommand``, ``RcServiceCommand``, ``RcUpdateCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
    """
    init = await ctx.facts.get(InitSystem)
    reasons: list[str] = []
    if init == "systemd":
        unit = unit_name(service)
        state = await ctx.facts.get(systemd.SystemdServiceState, service)
        if running is True and state != "active":
            ctx.changed = True
            reasons.append(f"{service} is not active, will start")
            yield SystemctlCommand(action="start", unit=unit)
        elif running is False and state == "active":
            ctx.changed = True
            reasons.append(f"{service} is active, will stop")
            yield SystemctlCommand(action="stop", unit=unit)
        if restarted and running is not False and state == "active":
            ctx.changed = True
            reasons.append(f"{service} will restart")
            yield SystemctlCommand(action="restart", unit=unit)
        if enabled is not None:
            current = await ctx.facts.get(systemd.SystemdServiceEnabled, service)
            if current != enabled:
                ctx.changed = True
                reasons.append(f"{service} enable state will be {enabled}")
                yield SystemctlCommand(
                    action="enable" if enabled else "disable", unit=unit
                )
    elif init == "openrc":
        state = (await ctx.facts.get(openrc.OpenrcServices)).get(service)
        if running is True and state != "started":
            ctx.changed = True
            reasons.append(f"{service} is not started, will start")
            yield openrc.RcServiceCommand(
                service=service, action="restart" if state == "crashed" else "start"
            )
        elif running is False and state == "started":
            ctx.changed = True
            reasons.append(f"{service} is started, will stop")
            yield openrc.RcServiceCommand(service=service, action="stop")
        if restarted and running is not False and state == "started":
            ctx.changed = True
            reasons.append(f"{service} will restart")
            yield openrc.RcServiceCommand(service=service, action="restart")
        if enabled is not None:
            current = (await ctx.facts.get(openrc.OpenrcEnabled)).get(service, False)
            if current != enabled:
                ctx.changed = True
                reasons.append(f"{service} enable state will be {enabled}")
                yield openrc.RcUpdateCommand(
                    service=service, runlevel="default", present=enabled
                )
    else:
        raise ValueError(f"unsupported init system for fluent_bit.service: {init}")
    ctx.reason = (
        "; ".join(reasons) or f"service {service} already has the requested state"
    )


async def configure(
    ctx: OpContext,
    src: IO[Any],
    dest: str = DEFAULT_CONFIG,
    parsers: IO[Any] | None = None,
    plugins: IO[Any] | None = None,
    validate: bool = True,
    restart_on_change: bool = True,
    service: str = "fluent-bit",
    binary: str = DEFAULT_BINARY,
    mode: str = "0644",
    user: str | None = None,
    group: str | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install the main Fluent Bit config and optional parsers/plugins files.

    Args:
        ctx (OpContext): Execution context for the operation.
        src (IO[Any]): Seekable main configuration stream, reused across phases.
        dest (str, optional): Main configuration path. Defaults to DEFAULT_CONFIG.
        parsers (IO[Any] | None, optional): Optional parsers configuration stream,
            installed as ``parsers.conf`` beside ``dest``. Defaults to None.
        plugins (IO[Any] | None, optional): Optional external plugins configuration
            stream, installed as ``plugins.conf`` beside ``dest``. Defaults to None.
        validate (bool, optional): Dry-run the staged main configuration before
            installing it. Defaults to True.
        restart_on_change (bool, optional): Start a stopped service or restart a
            running one after any configuration file changes. Defaults to True.
        service (str, optional): Init service name. Defaults to 'fluent-bit'.
        binary (str, optional): Fluent Bit executable used for validation. Defaults
            to DEFAULT_BINARY.
        mode (str, optional): Installed configuration file mode. Defaults to '0644'.
        user (str | None, optional): Optional file owner. Defaults to None.
        group (str | None, optional): Optional file group. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Spool, validation and install commands, then service commands when configuration
      changed and restart_on_change is enabled.

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # pyinfra ``fluent_bit.configure`` parity: content-based file installation
    # through reemote's spool-and-install primitive, with optional dry-run
    # validation and a service restart only after a file delta. ``src`` and the
    # optional streams deliberately remain IO-only; controller-side path strings
    # are not accepted. Parser/plugin snippets are not standalone pipelines, so
    # only the main configuration is validated. Flag the request ``sudo=True``.
    # Staged validation resolves relative includes from the spool directory;
    # use absolute include paths or disable validation for relative includes.
    reasons: list[str] = []
    changed = False
    content = read_source_bytes(src).decode("utf-8")
    async for command in _write_config(
        ctx,
        content,
        dest,
        binary=binary,
        validate=validate,
        mode=mode,
        user=user,
        group=group,
    ):
        changed = True
        yield command
    reasons.append(ctx.reason)
    for stream, default in ((parsers, "parsers.conf"), (plugins, "plugins.conf")):
        if stream is None:
            continue
        extra = read_source_bytes(stream).decode("utf-8")
        path = str(PurePosixPath(dest).parent / default)
        async for command in _write_config(
            ctx,
            extra,
            path,
            binary=binary,
            validate=False,
            mode=mode,
            user=user,
            group=group,
        ):
            changed = True
            yield command
        reasons.append(ctx.reason)
    config_reason = "; ".join(reasons)
    if changed and restart_on_change:
        async for command in _service_commands(
            ctx, service, running=True, restarted=True, enabled=None
        ):
            yield command
        ctx.reason = f"{config_reason}; {ctx.reason}"
    else:
        ctx.reason = config_reason


async def pipeline_include(
    ctx: OpContext,
    src: IO[Any],
    dest: str,
    present: bool = True,
    binary: str = DEFAULT_BINARY,
    validate: bool = False,
    mode: str = "0644",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install or remove one modular classic-format pipeline include.

    Args:
        ctx (OpContext): Execution context for the operation.
        src (IO[Any]): Seekable include-file stream, reused across phases.
        dest (str): Include path, for example ``/etc/fluent-bit/conf.d/inputs.conf``.
        present (bool, optional): Whether the include should exist. Defaults to
            True.
        binary (str, optional): Executable used for dry-run validation. Defaults to
            DEFAULT_BINARY.
        validate (bool, optional): Validate staged content before installation.
            Enable only when the include is a complete standalone configuration;
            ordinary pipeline fragments are not. Defaults to False.
        mode (str, optional): Installed file mode. Defaults to '0644'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Content-based install commands, or a removal command.

    Descriptor types yielded on changes: ``FileCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``FileExists``.
        Descriptors are constructed in code order (``FileCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # pyinfra ``fluent_bit.pipeline_include`` parity: manage one classic-format
    # include by content, or remove it with ``present=False``. Validation is
    # opt-in because a fragment included by a larger pipeline usually cannot dry
    # run alone. Flag installs and removals ``sudo=True``.
    if present:
        content = read_source_bytes(src).decode("utf-8")
        async for command in _write_config(
            ctx,
            content,
            dest,
            binary=binary,
            validate=validate,
            mode=mode,
            user=None,
            group=None,
        ):
            yield command
    else:
        exists = await ctx.facts.get(files.FileExists, dest)
        if exists:
            ctx.changed = True
            ctx.reason = f"pipeline include {dest} exists, will remove"
            yield files.FileCommand(path=dest, present=False)
        else:
            ctx.reason = f"pipeline include {dest} is already absent"


async def service(
    ctx: OpContext,
    service: str = "fluent-bit",
    running: bool | None = True,
    restarted: bool = False,
    enabled: bool | None = None,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage the Fluent Bit systemd or OpenRC service.

    Args:
        ctx (OpContext): Execution context for the operation.
        service (str, optional): Init service name. Defaults to 'fluent-bit'.
        running (bool | None, optional): Start, stop, or leave runtime state
            unchanged. Defaults to True.
        restarted (bool, optional): Restart only an already-running service.
            Defaults to False.
        enabled (bool | None, optional): Manage boot enablement, or leave it
            unchanged. Defaults to None.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Init-system commands only for state deltas.

    Note: Implementation details
        Command descriptors are yielded lazily by the async generator as the plan is
        built; ``shell()`` and ``transfer()`` render command lines and payloads when descriptors
        are materialized, and ``ctx.changed`` records whether work was requested.
    """

    # pyinfra ``fluent_bit.service`` parity: systemd and OpenRC are selected from
    # the host's init-system fact, and only state deltas yield commands. An
    # explicit restart is suppressed when ``running=False``. Flag the request
    # ``sudo=True``.
    async for command in _service_commands(ctx, service, running, restarted, enabled):
        yield command


__all__ = [
    "DEFAULT_BINARY",
    "DEFAULT_CONFIG",
    "FluentBitBufferStats",
    "FluentBitConfigCheck",
    "FluentBitConfigCheckResult",
    "FluentBitPackageCommand",
    "FluentBitPlugins",
    "FluentBitVersion",
    "configure",
    "install",
    "pipeline_include",
    "service",
]
