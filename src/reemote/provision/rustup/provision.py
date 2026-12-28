# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the rustup toolchain manager on supported families.

This is the wave form of ``examples/modules/rustup/provision_rustup.py``. The
wave reads its per-host ``present`` flag from the resolved
:class:`RustupProvisionVars` role variables and yields the family's package
request and follow-up shell actions. On Ubuntu it first gathers the
``LinuxDistribution`` fact because the archive only carries the ``rustup`` deb
from release 24.04 onward; older releases take the upstream download route,
like RedHat. ``run_waves`` applies each request before pulling the next, so a
package install lands before its unprivileged self-update step and a package
removal lands before the binary cleanup.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted.

Deprovisioning removes each family's package (if any), deletes the downloaded
or linked :data:`RUSTUP_BIN` binary with the family's escalator, and finally
removes the connecting user's ``~/.rustup`` tree.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import apk, apt, server
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act, fact

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: The Ubuntu deb that provides rustup and its cargo/rustc proxies.
UBUNTU_RUSTUP_PACKAGES = ("rustup",)

#: First Ubuntu release whose archive carries the ``rustup`` deb.
UBUNTU_RUSTUP_DEB_MAJOR = 24

#: The Alpine apk; it ships only ``/usr/bin/rustup-init`` and needs a link.
ALPINE_RUSTUP_PACKAGES = ("rustup",)

#: Upstream's static installer for the demo hosts' x86_64 architecture.
RUSTUP_INIT_URL = (
    "https://static.rust-lang.org/rustup/dist/x86_64-unknown-linux-gnu/rustup-init"
)

#: Where downloads and the Alpine symlink place the rustup binary.
RUSTUP_BIN = "/usr/local/bin/rustup"

#: RedHat and older-Ubuntu route: download upstream's installer as rustup.
RUSTUP_DOWNLOAD_COMMAND = (
    "sh -c 'set -e; "
    f"if [ -x {RUSTUP_BIN} ]; then exit 0; fi; "
    "if command -v curl >/dev/null 2>&1; then "
    f"curl -fsSL {RUSTUP_INIT_URL} -o {RUSTUP_BIN}; "
    "elif command -v wget >/dev/null 2>&1; then "
    f"wget -qO {RUSTUP_BIN} {RUSTUP_INIT_URL}; "
    "else echo curl or wget is required to download rustup >&2; exit 1; fi; "
    f"chmod 755 {RUSTUP_BIN}'"
)

#: Alpine route: link the apk's ``rustup-init`` into ``/usr/local/bin``.
RUSTUP_LINK_COMMAND = (
    "sh -c 'set -e; "
    f"if [ -x {RUSTUP_BIN} ]; then exit 0; fi; "
    "test -x /usr/bin/rustup-init; "
    f"ln -s /usr/bin/rustup-init {RUSTUP_BIN}'"
)

#: Stops rustup's post-install self-update for the connecting user.
SELF_UPDATE_COMMAND = "rustup set auto-self-update disable"

#: Installs and selects a default toolchain when none exists; no-op otherwise.
DEFAULT_TOOLCHAIN_COMMAND = (
    "sh -c 'if rustup default >/dev/null 2>&1; then exit 0; fi; rustup default stable'"
)

#: Deletes the downloaded binary or Alpine symlink when it exists.
BIN_CLEANUP_COMMAND = (
    f"sh -c 'if [ -e {RUSTUP_BIN} ] || [ -L {RUSTUP_BIN} ]; "
    f"then rm -f {RUSTUP_BIN}; fi'"
)

#: Deletes the connecting user's rustup tree (settings and toolchains).
USER_TREE_CLEANUP_COMMAND = (
    "sh -c 'if [ -d \"$HOME/.rustup\" ]; then rm -rf \"$HOME/.rustup\"; fi'"
)


class RustupProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["rustup.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether rustup should be installed (``True``) or removed (``False``).
    present: bool = True


def _ubuntu_major(info: dict[str, Any]) -> int:
    """The Ubuntu release major from a ``LinuxDistribution`` read.

    ``major`` arrives as ``"22.04"``-style text; an unreadable value returns
    ``0`` so the host takes the static download route, which works on every
    release.
    """
    major = str(info.get("major") or "").split(".")[0]
    return int(major) if major.isdigit() else 0


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[RustupProvisionVars]) -> Deploy:
    """Install or remove rustup on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`RustupProvisionVars` per
            host (``resolve_vars(RustupProvisionVars, "rustup.provision",
            inventory)``).

    Returns:
        A deploy for :func:`~reemote.run_waves`.
    """

    def deploy(host: Host) -> Generator[StageItem, Any]:
        family = host.family
        if family not in SUPPORTED_FAMILIES:
            return

        hv = v.for_host(host)
        if hv.present:
            if family == "Ubuntu":
                info = yield fact(
                    server.LinuxDistribution,
                    name="Read Linux distribution",
                )
                if _ubuntu_major(info) >= UBUNTU_RUSTUP_DEB_MAJOR:
                    yield op(
                        apt.packages,
                        name="Install rustup",
                        packages=UBUNTU_RUSTUP_PACKAGES,
                        sudo=True,
                    )
                else:
                    result = yield act(
                        Shell,
                        command=RUSTUP_DOWNLOAD_COMMAND,
                        name="Download rustup installer",
                        sudo=True,
                    )
                    _check(host, RUSTUP_DOWNLOAD_COMMAND, result)
                result = yield act(
                    Shell,
                    command=SELF_UPDATE_COMMAND,
                    name="Disable rustup self-update",
                )
                _check(host, SELF_UPDATE_COMMAND, result)
            elif family == "RedHat":
                result = yield act(
                    Shell,
                    command=RUSTUP_DOWNLOAD_COMMAND,
                    name="Download rustup installer",
                    sudo=True,
                )
                _check(host, RUSTUP_DOWNLOAD_COMMAND, result)
                result = yield act(
                    Shell,
                    command=SELF_UPDATE_COMMAND,
                    name="Disable rustup self-update",
                )
                _check(host, SELF_UPDATE_COMMAND, result)
            else:
                yield op(
                    apk.packages,
                    name="Install rustup",
                    packages=ALPINE_RUSTUP_PACKAGES,
                    doas=True,
                )
                result = yield act(
                    Shell,
                    command=RUSTUP_LINK_COMMAND,
                    name="Link rustup binary",
                    doas=True,
                )
                _check(host, RUSTUP_LINK_COMMAND, result)
            result = yield act(
                Shell,
                command=DEFAULT_TOOLCHAIN_COMMAND,
                name="Select default Rust toolchain",
            )
            _check(host, DEFAULT_TOOLCHAIN_COMMAND, result)
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove rustup",
                packages=UBUNTU_RUSTUP_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
            result = yield act(
                Shell,
                command=BIN_CLEANUP_COMMAND,
                name="Remove rustup binary",
                sudo=True,
            )
            _check(host, BIN_CLEANUP_COMMAND, result)
        elif family == "RedHat":
            result = yield act(
                Shell,
                command=BIN_CLEANUP_COMMAND,
                name="Remove rustup binary",
                sudo=True,
            )
            _check(host, BIN_CLEANUP_COMMAND, result)
        else:
            yield op(
                apk.packages,
                name="Remove rustup",
                packages=ALPINE_RUSTUP_PACKAGES,
                present=False,
                doas=True,
            )
            result = yield act(
                Shell,
                command=BIN_CLEANUP_COMMAND,
                name="Remove rustup binary",
                doas=True,
            )
            _check(host, BIN_CLEANUP_COMMAND, result)
        result = yield act(
            Shell,
            command=USER_TREE_CLEANUP_COMMAND,
            name="Remove rustup user tree",
        )
        _check(host, USER_TREE_CLEANUP_COMMAND, result)

    return deploy


__all__ = ["RustupProvisionVars", "provision"]
