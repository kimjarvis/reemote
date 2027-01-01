# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

# The ``caddy`` module: Caddy-specific facts and operations in one source.
#
# ``CaddyVersion``, ``CaddyConfig``, ``CaddyConfigValidation``,
# ``CaddyServiceState`` and ``CaddyServiceEnabled`` answer the read-only
# questions needed before changing Caddy. Repository setup remains the
# distribution package manager's job; ``caddy.packages`` is the narrowly-scoped,
# fact-gated operation for the ``caddy`` package itself, dispatching to apt on
# Debian/Ubuntu and dnf on RedHat. ``caddy.config``
# manages the Caddyfile through spool-and-install and validates the exact
# staged bytes before they replace the live file. ``caddy.validate`` is the
# explicit read-only check, and ``caddy.service`` reconciles the systemd unit.

import hashlib
import io
import shlex
from collections.abc import AsyncGenerator, Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, TypedDict

from ...commands import Command, TransferCommand
from ...core import OpContext
from ...hosts import CommandNotFoundError, Host
from ...trace import load_fact
from ..apt.apt import AptPackages, AptUpgradable
from ..dnf.dnf import DnfPackages, DnfUpgradable
from ..files.files import File, FileContents
from ..server.server import LinuxDistribution
from ..systemd.systemd import SystemdServiceEnabled, SystemdServiceState, unit_name


class CaddyConfigValidationInfo(TypedDict):
    """``CaddyConfigValidationInfo`` response fields.

    Attributes:
        valid (bool): Whether ``caddy validate`` exited successfully.
        warnings (list[str]): Diagnostic lines that do not make validation fail.
        errors (list[str]): Diagnostic lines explaining a failed validation.
    """

    valid: bool
    warnings: list[str]
    errors: list[str]


def _validation_result(exit_status: int, stderr: str = "") -> CaddyConfigValidationInfo:
    """Build the public validation record from Caddy's process result.

    Args:
        exit_status (int): The ``exit_status`` parameter.
        stderr (str, optional): The ``stderr`` parameter. Defaults to ''.
    """
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    warnings = [line for line in lines if "warn" in line.lower()]
    errors = [] if exit_status == 0 else [line for line in lines if line not in warnings]
    return {
        "valid": exit_status == 0,
        "warnings": warnings,
        "errors": errors,
    }


def _copy_validation(value: CaddyConfigValidationInfo) -> CaddyConfigValidationInfo:
    """Run the ``caddy._copy_validation`` helper.

    Args:
        value (CaddyConfigValidationInfo): The ``value`` parameter.
    """
    return {
        "valid": value["valid"],
        "warnings": list(value["warnings"]),
        "errors": list(value["errors"]),
    }


# --- Facts -------------------------------------------------------------------


class CaddyVersion:
    """The installed Caddy version, or None when the executable is absent.

    **Commands:**

    ```bash
    caddy version
    ```

    **Returns:**

    ``str`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Caddy prints one line such as ``v2.10.2 h1:...``. The first field is the upstream
          version; custom builds retain whatever version string they were built with. A
          missing executable is a normal absent fact, not an error.

        Transport uses ``run_shell_result`` transport. ``parse`` works by returning ``None`` when
          input is empty or unmatched.
    """

    # Caddy prints one line such as ``v2.10.2 h1:...``. The first field is the
    # upstream version; custom builds retain whatever version string they were
    # built with. A missing executable is a normal absent fact, not an error.
    COMMAND = "caddy version"

    @classmethod
    def parse(cls, output: Iterable[str]) -> str | None:
        for line in output:
            fields = line.strip().split()
            if fields:
                return fields[0]
        return None

    @classmethod
    async def process(cls, host: Host) -> str | None:
        version = getattr(host, "caddy_version", None)
        if version is not None:
            # SimulatedHost seam: the empty string models an absent executable.
            return cls.parse(version.splitlines())
        result = await host.run_shell_result(cls.COMMAND)
        if result.exit_status == 127:
            return None
        if result.exit_status != 0:
            return None
        return cls.parse((result.stdout or "").splitlines())


class CaddyConfig:
    """The text of a Caddyfile, or None when the file is absent.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Path of the Caddyfile to read. Defaults to `/etc/caddy/Caddyfile`, the file [`caddy.config`][reemote.modules.caddy.caddy.config] manages. | `'/etc/caddy/Caddyfile'` |

    **Commands:**

    ```bash
    sh -c 'test -e <path> && { printf "#reemote-filecontents\\n"; cat -- <path> || printf "#reemote-filecontents-unreadable\\n"; } || true'
    ```

    **Returns:**

    ``str`` | None

    Raises:
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Reuses the shared file-content fact so restrictive ownership and hidden parent
          directories receive the same elevated fallback as every other root-owned
          configuration read in reemote.

        Transport uses fact composition over sibling reads.
    """

    # Reuses the shared file-content fact so restrictive ownership and hidden
    # parent directories receive the same elevated fallback as every other
    # root-owned configuration read in reemote.
    @classmethod
    async def process(cls, host: Host, path: str = "/etc/caddy/Caddyfile") -> str | None:
        return await load_fact(FileContents, host, path)


class CaddyConfigValidation:
    """Whether Caddy accepts a configuration file.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `path` | `str` | Path of the Caddyfile to validate with `caddy validate`; the file itself is never modified. | `'/etc/caddy/Caddyfile'` |
    | `sudo` | `bool` | Run the read command with `sudo` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `su` | `bool` | Run the read command with `su` elevation, using the host inventory's `privilege` settings for the run-as user and any password. | `False` |
    | `doas` | `bool` | Run the read command with passwordless `doas` elevation, using the host inventory's `privilege` settings for the run-as user. | `False` |

    **Commands:**

    ```bash
    caddy validate --config <path> --adapter caddyfile
    ```

    **Returns:**

    ::: reemote.modules.caddy.caddy.CaddyConfigValidationInfo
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
        Transport uses privileged result transport with explicit exit-127 handling.
    """

    @classmethod
    def command(cls, path: str) -> str:
        return (
            "caddy validate --config "
            f"{shlex.quote(path)} --adapter caddyfile"
        )

    @classmethod
    def parse(
        cls, output: Iterable[str], exit_status: int = 0, stderr: str = ""
    ) -> CaddyConfigValidationInfo:
        # ``output`` is accepted for the standard fact-parser shape; Caddy
        # writes validation diagnostics to stderr, while stdout is not needed
        # for the verdict.
        del output
        return _validation_result(exit_status, stderr)

    @classmethod
    async def process(
        cls,
        host: Host,
        path: str = "/etc/caddy/Caddyfile",
        sudo: bool = False,
        su: bool = False,
        doas: bool = False,
    ) -> CaddyConfigValidationInfo:
        validations = getattr(host, "caddy_config_validations", None)
        if validations is not None:
            # SimulatedHost seam: an unseeded path models a missing file.
            return _copy_validation(
                validations.get(
                    path,
                    {
                        "valid": False,
                        "warnings": [],
                        "errors": [f"configuration file not found: {path}"],
                    },
                )
            )
        command = cls.command(path)
        if sudo or su or doas:
            result = await host.run_shell_privileged_result(
                command, sudo=sudo, su=su, doas=doas
            )
        else:
            result = await host.run_shell_result(command)
        if result.exit_status == 127:
            raise CommandNotFoundError(host.name, command, 127, result.stderr)
        return cls.parse(
            (result.stdout or "").splitlines(),
            result.exit_status,
            result.stderr or "",
        )


class CaddyServiceState:
    """The systemd active state of Caddy's service, or None.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `service` | `str` | systemd unit name to inspect (for example `caddy.service`). | `'caddy.service'` |

    **Commands:**

    ```bash
    systemctl show -p ActiveState --value caddy.service
    ```

    **Returns:**

    ``str`` | None

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses fact composition over sibling reads.
    """

    @classmethod
    async def process(
        cls, host: Host, service: str = "caddy.service"
    ) -> str | None:
        return await load_fact(SystemdServiceState, host, unit_name(service))


class CaddyServiceEnabled:
    """Whether Caddy's systemd service is enabled on boot.

    **Parameters:**

    | Name | Type | Description | Default |
    | --- | --- | --- | --- |
    | `service` | `str` | systemd unit name to inspect (for example `caddy.service`). | `'caddy.service'` |

    **Commands:**

    ```bash
    systemctl show -p UnitFileState --value caddy.service
    ```

    **Returns:**

    ``bool``

    Raises:
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).
        HostConnectionError: When the SSH connection to the host fails.

    Note: Implementation details
        Transport uses fact composition over sibling reads.
    """

    @classmethod
    async def process(cls, host: Host, service: str = "caddy.service") -> bool:
        return await load_fact(SystemdServiceEnabled, host, unit_name(service))


# --- Operations --------------------------------------------------------------


def _spool_path(dest: str) -> str:
    """Run the ``caddy._spool_path`` helper.

    Args:
        dest (str): The ``dest`` parameter.
    """
    digest = hashlib.sha1(dest.encode()).hexdigest()[:16]
    return f"/tmp/reemote-caddy-{digest}/content"


def _mode_number(mode: str) -> int:
    """Run the ``caddy._mode_number`` helper.

    Args:
        mode (str): The ``mode`` parameter.

    Raises:
        ValueError: When an argument value or host response fails validation.
    """
    digits = mode.strip().lower().removeprefix("0o")
    if not digits or any(char not in "01234567" for char in digits):
        raise ValueError(f"invalid octal mode: {mode!r}")
    return int(digits)


# The distribution family that selects Caddy's package manager. Caddy ships an
# apt package for Debian/Ubuntu and a dnf package for RedHat; any other family
# (e.g. Alpine) has no distribution package this operation manages.
_FAMILY_MANAGERS = {"debian": "apt", "redhat": "dnf"}


@dataclass(frozen=True)
class CaddyUpdateCommand(Command):
    """Refresh the distribution's package indexes before installing Caddy.

    Yielded by [`packages`][reemote.modules.caddy.caddy.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``manager``.
    """

    manager: str = "apt"

    def shell(self) -> str:
        return "apt-get update" if self.manager == "apt" else "dnf -y makecache"


@dataclass(frozen=True)
class CaddyPackageCommand(Command):
    """Install or remove the distribution's ``caddy`` package (apt or dnf).

    Yielded by [`packages`][reemote.modules.caddy.caddy.packages] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``manager``, ``present``.
    """

    manager: str = "apt"
    present: bool = True

    def shell(self) -> str:
        action = "install" if self.present else "remove"
        if self.manager == "dnf":
            return f"dnf -y {action} caddy"
        return f"DEBIAN_FRONTEND=noninteractive apt-get -y {action} caddy"


@dataclass(frozen=True)
class CaddyConfigUploadCommand(TransferCommand):
    """Spool Caddyfile text to a deterministic path under ``/tmp``.

    Yielded by [`config`][reemote.modules.caddy.caddy.config] when a change is planned.

    Dataclass fields: ``content``, ``dest``.
    """

    content: str
    dest: str

    def __str__(self) -> str:
        return f"scp <caddy config> -> {self.dest}"

    async def transfer(self, host: Host) -> None:
        parent = shlex.quote(str(PurePosixPath(self.dest).parent))
        await host.run_shell(f"mkdir -p {parent}")
        await host.upload_file(io.BytesIO(self.content.encode()), self.dest)


@dataclass(frozen=True)
class CaddyConfigValidateCommand(Command):
    """Validate the staged Caddyfile before it is installed.

    Yielded by [`config`][reemote.modules.caddy.caddy.config] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``dest``.
    """

    spool: str
    dest: str

    def shell(self) -> str:
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        # Remove the staged spool ONLY when validation fails: a successful
        # validation must leave ``<spool>/content`` in place for the install
        # command that runs next in the same deploy (its own trap then cleans
        # the spool up). An unconditional ``rm -rf`` here deleted the spool on
        # the success path too, so the follow-up ``cp`` failed with
        # "No such file or directory" on real hosts. The validator's exit
        # status still propagates so a failure aborts before the install runs.
        inner = (
            f"{CaddyConfigValidation.command(self.spool)}; status=$?; "
            f'[ "$status" -eq 0 ] || rm -rf -- {spool_dir}; exit "$status"'
        )
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class CaddyConfigInstallCommand(Command):
    """Install a staged Caddyfile atomically with its requested metadata.

    Yielded by [`config`][reemote.modules.caddy.caddy.config] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``spool``, ``dest``, ``mode``, ``user``, ``group``.
    """

    spool: str
    dest: str
    mode: int
    user: str | None = None
    group: str | None = None

    def shell(self) -> str:
        spool = shlex.quote(self.spool)
        spool_dir = shlex.quote(str(PurePosixPath(self.spool).parent))
        dest = shlex.quote(self.dest)
        raw_parent = str(PurePosixPath(self.dest).parent)
        parent = shlex.quote(raw_parent)
        template = shlex.quote(f"{raw_parent}/.reemote-caddy.XXXXXX")
        # Publish a complete same-filesystem temporary file so a failed or
        # interrupted copy cannot truncate the live Caddyfile. The trap also
        # removes staged configuration material after either success or failure.
        inner = (
            f"mkdir -p {parent} && spool_dir={spool_dir} && "
            f"tmp=$(mktemp {template}) || exit 1; "
            "trap 'rm -f -- \"$tmp\"; rm -rf -- \"$spool_dir\"' EXIT; "
            "trap 'exit 1' HUP INT TERM; "
            f"cp -- {spool} \"$tmp\" && "
        )
        if self.user and self.group:
            inner += f"chown {shlex.quote(self.user + ':' + self.group)} \"$tmp\" && "
        elif self.user:
            inner += f"chown {shlex.quote(self.user)} \"$tmp\" && "
        elif self.group:
            inner += f"chgrp {shlex.quote(self.group)} \"$tmp\" && "
        inner += f"chmod {self.mode} \"$tmp\" && mv -f -- \"$tmp\" {dest}"
        return f"sh -c {shlex.quote(inner)}"


@dataclass(frozen=True)
class CaddyConfigRemoveCommand(Command):
    """Remove a managed Caddyfile.

    Yielded by [`config`][reemote.modules.caddy.caddy.config] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return f"rm -f -- {shlex.quote(self.path)}"


@dataclass(frozen=True)
class CaddyValidateCommand(Command):
    """Run Caddy's validator against a configuration file.

    Yielded by [`validate`][reemote.modules.caddy.caddy.validate] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``path``.
    """

    path: str

    def shell(self) -> str:
        return CaddyConfigValidation.command(self.path)


@dataclass(frozen=True)
class CaddyServiceCommand(Command):
    """One systemd action for Caddy's service unit.

    Yielded by [`config`][reemote.modules.caddy.caddy.config] when a change is planned.

    Behavior: ``shell()`` renders the shell command string passed to the host.

    Dataclass fields: ``action``, ``unit``.
    """

    action: str
    unit: str = "caddy.service"

    def shell(self) -> str:
        return f"systemctl {self.action} {shlex.quote(self.unit)}"


async def packages(
    ctx: OpContext,
    present: bool = True,
    latest: bool = False,
    update: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Install, upgrade or remove the Caddy package (apt or dnf).

    The host's distribution family selects the manager: apt on Debian/Ubuntu, dnf on
      RedHat. Any other family raises ``ValueError``.

    Args:
        ctx (OpContext): Execution context for the operation.
        present (bool, optional): Whether the ``caddy`` package should be installed.
            Defaults to True.
        latest (bool, optional): Upgrade an installed Caddy package when the package
            manager reports a newer candidate. Defaults to False.
        update (bool, optional): Refresh the package indexes before the package
            command. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated update/install/remove commands for the family's package manager.

    Descriptor types yielded on changes: ``CaddyUpdateCommand``, ``CaddyPackageCommand``.

    Raises:
        ValueError: When an argument value or host response fails validation.
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, caddy

        yield op(caddy.packages, name="Install Caddy", sudo=True)
        yield op(caddy.packages, name="Remove Caddy", present=False, sudo=True)
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from ``LinuxDistribution``, ``packages_fact``, ``upgradable_fact``.
        Descriptors are constructed in code order (``CaddyUpdateCommand`` then ``CaddyPackageCommand``) and their
          ``shell()``/``transfer()`` methods render command lines when the driver materializes the
          plan, so value validation inside ``shell()`` fires at render time. Requests
          elevate command execution with ``sudo``/``su``/``doas`` while transfers stay
          unprivileged.
    """

    # A Caddy-specific convenience over the distribution's package model. The
    # LinuxDistribution family picks apt or dnf; presence is keyed on that
    # manager's installed-package fact rather than the executable so removing
    # the package still removes a custom binary left at /usr/local/bin/caddy.
    # ``latest`` is fact-gated by the manager's upgradable fact (AptUpgradable
    # or DnfUpgradable) and therefore converges to a no-op.
    del kwargs
    reasons: list[str] = []
    changed = False
    distro = await ctx.facts.get(LinuxDistribution)
    family = (distro.get("family") or "").lower()
    manager = _FAMILY_MANAGERS.get(family)
    if manager is None:
        raise ValueError(
            "unsupported distribution for caddy.packages: "
            f"{distro.get('name') or distro.get('family')}"
        )

    if update:
        changed = True
        reasons.append(f"{manager} indexes will be refreshed")
        yield CaddyUpdateCommand(manager=manager)

    packages_fact = DnfPackages if manager == "dnf" else AptPackages
    installed = any(
        entry["name"] == "caddy" for entry in await ctx.facts.get(packages_fact)
    )
    if not present:
        if installed:
            changed = True
            reasons.append("caddy package installed, will remove")
            yield CaddyPackageCommand(manager=manager, present=False)
        else:
            reasons.append("caddy package already absent")
    elif not installed:
        changed = True
        reasons.append("caddy package absent, will install")
        yield CaddyPackageCommand(manager=manager)
    elif latest:
        upgradable_fact = DnfUpgradable if manager == "dnf" else AptUpgradable
        upgrade = next(
            (
                entry
                for entry in await ctx.facts.get(upgradable_fact)
                if entry["name"] == "caddy"
            ),
            None,
        )
        if upgrade is not None:
            changed = True
            reasons.append(
                f"caddy {upgrade['installed']} -> {upgrade['candidate']}"
            )
            yield CaddyPackageCommand(manager=manager)
        else:
            reasons.append("caddy package already at the latest candidate")
    else:
        reasons.append("caddy package already installed")

    ctx.changed = changed
    ctx.reason = "; ".join(reasons)


async def config(
    ctx: OpContext,
    content: str = "",
    path: str = "/etc/caddy/Caddyfile",
    mode: str = "0644",
    user: str | None = "root",
    group: str | None = "caddy",
    present: bool = True,
    validate: bool = True,
    reload: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage a Caddyfile through validated spool-and-install.

    Args:
        ctx (OpContext): Execution context for the operation.
        content (str, optional): Desired Caddyfile text. Defaults to ''.
        path (str, optional): Caddyfile path. Defaults to '/etc/caddy/Caddyfile'.
        mode (str, optional): Octal file mode. Defaults to '0644'.
        user (str | None, optional): File owner. Defaults to 'root'.
        group (str | None, optional): File group. Defaults to 'caddy'.
        present (bool, optional): Whether the file should exist. Defaults to True.
        validate (bool, optional): Validate staged content with Caddy before
            installing it. Defaults to True.
        reload (bool, optional): Reload Caddy after a real file change. Defaults to
            False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Spool transfer, optional validation, install/remove command, and an optional
      service reload.

    Descriptor types yielded on changes: ``CaddyConfigUploadCommand``, ``CaddyConfigInstallCommand``, ``CaddyConfigRemoveCommand``, ``CaddyConfigValidateCommand``, ``CaddyServiceCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, caddy

        yield op(
            caddy.config,
            name="Install validated Caddyfile",
            content=":80 {\\n\\trespond "ok"\\n}\\n",
            reload=True,
            sudo=True,
        )
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`CaddyConfig`][reemote.modules.caddy.caddy.CaddyConfig], ``File``.
        Early-return gates skip yielding when ``not present`` or ``not content_changed and (not metadata_changed)`` or ``current is None`` holds,
          leaving ``ctx.changed`` unset for that branch.
        Descriptors are constructed in code order (``CaddyConfigUploadCommand`` then ``CaddyConfigInstallCommand`` then ``CaddyConfigRemoveCommand``
          then ``CaddyConfigValidateCommand`` then ``CaddyServiceCommand``) and their ``shell()``/``transfer()`` methods render command
          lines when the driver materializes the plan, so value validation inside
          ``shell()`` fires at render time. Requests elevate command execution with
          ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # ``reload`` is a Python builtin but remains the natural public spelling
    # for this Caddy operation; it is not an op() meta-parameter.
    del kwargs
    mode_number = _mode_number(mode)
    current = await ctx.facts.get(CaddyConfig, path)
    if not present:
        if current is None:
            ctx.reason = f"{path} already absent"
            return
        ctx.changed = True
        ctx.reason = f"{path} exists, will remove"
        yield CaddyConfigRemoveCommand(path)
        return

    metadata = await ctx.facts.get(File, path)
    content_changed = current != content
    metadata_changed = not isinstance(metadata, dict) or any(
        (
            metadata["mode"] != mode_number,
            user is not None and metadata["user"] != user,
            group is not None and metadata["group"] != group,
        )
    )
    if not content_changed and not metadata_changed:
        ctx.reason = f"{path} already matches the requested content and metadata"
        return

    reasons = []
    if content_changed:
        reasons.append("content differs")
    if metadata_changed:
        reasons.append("owner or mode differs")
    spool = _spool_path(path)
    ctx.changed = True
    ctx.reason = f"will install {path} ({'; '.join(reasons)})"
    yield CaddyConfigUploadCommand(content=content, dest=spool)
    if validate:
        yield CaddyConfigValidateCommand(spool=spool, dest=path)
    yield CaddyConfigInstallCommand(
        spool=spool,
        dest=path,
        mode=mode_number,
        user=user,
        group=group,
    )
    if reload:
        yield CaddyServiceCommand(action="reload-or-restart")


async def validate(
    ctx: OpContext,
    path: str = "/etc/caddy/Caddyfile",
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Validate a Caddyfile without changing it.

    Args:
        ctx (OpContext): Execution context for the operation.
        path (str, optional): Caddyfile path. Defaults to '/etc/caddy/Caddyfile'.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    The Caddy validation command, always.

    Descriptor types yielded on changes: ``CaddyValidateCommand``.

    Examples:

        ```python
        from reemote import op, caddy

        yield op(caddy.validate, name="Check Caddyfile", sudo=True)
        ```

    Note: Implementation details
        Descriptors are constructed in code order (``CaddyValidateCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    # An explicit check is intentionally stateless: unlike a fact, a non-zero
    # validator exit aborts the apply phase and is visible to the caller.
    del kwargs
    ctx.changed = True
    ctx.reason = f"validating {path}"
    yield CaddyValidateCommand(path)


async def service(
    ctx: OpContext,
    service: str = "caddy.service",
    running: bool = True,
    enabled: bool = True,
    restarted: bool = False,
    reloaded: bool = False,
    **kwargs: Any,
) -> AsyncGenerator[Command]:
    """Manage Caddy's systemd service.

    Args:
        ctx (OpContext): Execution context for the operation.
        service (str, optional): systemd unit name. Defaults to 'caddy.service'.
        running (bool, optional): Whether Caddy should be running. Defaults to True.
        enabled (bool, optional): Whether Caddy should start on boot. Defaults to
            True.
        restarted (bool, optional): Restart an already-running Caddy service.
            Ignored when ``running`` is False. Defaults to False.
        reloaded (bool, optional): Reload an already-running Caddy service. Ignored
            when ``running`` is False. Defaults to False.
        **kwargs: Additional keyword arguments.

    **Commands yielded:**

    Generated systemctl commands for real state changes and requested restart/reload
      actions.

    Descriptor types yielded on changes: ``CaddyServiceCommand``.

    Raises:
        HostConnectionError: When the SSH connection to the host fails.
        CommandNotFoundError: When a required command is not found on the host (exit
            status 127).

    Examples:

        ```python
        from reemote import op, caddy

        yield op(caddy.service, name="Ensure Caddy running", sudo=True)
        yield op(caddy.service, name="Restart Caddy", restarted=True, sudo=True)
        ```

    Note: Implementation details
        Reads host state through ``ctx.facts.get`` from [`CaddyServiceState`][reemote.modules.caddy.caddy.CaddyServiceState], [`CaddyServiceEnabled`][reemote.modules.caddy.caddy.CaddyServiceEnabled].
        Descriptors are constructed in code order (``CaddyServiceCommand``) and their ``shell()``/``transfer()``
          methods render command lines when the driver materializes the plan, so value
          validation inside ``shell()`` fires at render time. Requests elevate command
          execution with ``sudo``/``su``/``doas`` while transfers stay unprivileged.
    """

    del kwargs
    unit = unit_name(service)
    reasons: list[str] = []
    changed = False
    state = await ctx.facts.get(CaddyServiceState, unit)
    is_running = state == "active"

    if running and not is_running:
        changed = True
        reasons.append(f"{unit} not running ({state}), will start")
        yield CaddyServiceCommand(action="start", unit=unit)
    elif not running and is_running:
        changed = True
        reasons.append(f"{unit} running, will stop")
        yield CaddyServiceCommand(action="stop", unit=unit)
    else:
        reasons.append(f"{unit} already {'running' if is_running else 'stopped'}")

    if restarted and is_running and running:
        changed = True
        reasons.append(f"{unit} will restart")
        yield CaddyServiceCommand(action="restart", unit=unit)
    elif reloaded and is_running and running:
        changed = True
        reasons.append(f"{unit} will reload")
        yield CaddyServiceCommand(action="reload", unit=unit)

    is_enabled = await ctx.facts.get(CaddyServiceEnabled, unit)
    if enabled and not is_enabled:
        changed = True
        reasons.append(f"{unit} not enabled, will enable")
        yield CaddyServiceCommand(action="enable", unit=unit)
    elif not enabled and is_enabled:
        changed = True
        reasons.append(f"{unit} enabled, will disable")
        yield CaddyServiceCommand(action="disable", unit=unit)
    else:
        reasons.append(f"{unit} already {'enabled' if is_enabled else 'disabled'}")

    ctx.changed = changed
    ctx.reason = "; ".join(reasons)


__all__ = [
    "CaddyConfig",
    "CaddyConfigInstallCommand",
    "CaddyConfigRemoveCommand",
    "CaddyConfigUploadCommand",
    "CaddyConfigValidateCommand",
    "CaddyConfigValidation",
    "CaddyPackageCommand",
    "CaddyServiceCommand",
    "CaddyServiceEnabled",
    "CaddyServiceState",
    "CaddyUpdateCommand",
    "CaddyValidateCommand",
    "CaddyVersion",
    "config",
    "packages",
    "service",
    "validate",
]
