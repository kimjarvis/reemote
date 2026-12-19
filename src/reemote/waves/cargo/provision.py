# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the cargo toolchain on supported Linux families.

This is the wave form of ``examples/modules/cargo/provision_cargo.py``. The
wave reads its per-host ``present`` flag from the resolved
:class:`CargoProvisionVars` role variables, gathers the Ubuntu release where
the package route depends on it, then yields the family's package request and,
where needed, the unprivileged ``rustup`` or cleanup shell actions.
``run_waves`` applies each request before pulling the next, so the package
step lands before the follow-up shell steps.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import apk, apt, dnf, server
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act, fact

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: Ubuntu's ``rustup`` deb and the compiler linker for crate builds.
UBUNTU_CARGO_PACKAGES = ("rustup", "gcc")

#: First Ubuntu release whose archive carries the ``rustup`` deb.
UBUNTU_RUSTUP_DEB_MAJOR = 24

#: Pre-noble Ubuntu route: the plain ``cargo`` deb plus the linker.
UBUNTU_ARCHIVE_CARGO_PACKAGES = ("cargo", "gcc")

#: RedHat's ``cargo`` RPM plus the linker.
REDHAT_CARGO_PACKAGES = ("cargo", "gcc")

#: Alpine's cargo apk plus the compiler and C headers.
ALPINE_CARGO_PACKAGES = ("cargo", "gcc", "musl-dev")

#: Both Ubuntu release routes' package names in one fact-gated purge.
UBUNTU_PURGE_PACKAGES = tuple(
    dict.fromkeys((*UBUNTU_CARGO_PACKAGES, *UBUNTU_ARCHIVE_CARGO_PACKAGES))
)

#: Stops rustup's post-install self-update for the connecting user.
SELF_UPDATE_COMMAND = "rustup set auto-self-update disable"

#: Installs and selects a default toolchain when none exists; no-op otherwise.
DEFAULT_TOOLCHAIN_COMMAND = (
    "sh -c 'if rustup default >/dev/null 2>&1; then exit 0; fi; rustup default stable'"
)

#: Deletes the per-user toolchain trees created by the rustup steps.
TOOLCHAIN_CLEANUP_COMMAND = (
    "sh -c 'for d in \"$HOME/.rustup\" \"$HOME/.cargo\"; do "
    "if [ -d \"$d\" ]; then rm -rf \"$d\"; fi; done'"
)


class CargoProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["cargo.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether the cargo toolchain should be installed (``True``) or removed
    #: (``False``).
    present: bool = True


def _ubuntu_major(info: dict[str, Any]) -> int:
    """The Ubuntu release major from a ``LinuxDistribution`` read.

    ``major`` arrives as ``"22.04"``-style text; an unreadable value returns
    ``0`` so the host takes the plain ``cargo`` deb route, which every release
    carries.
    """
    major = str(info.get("major") or "").split(".")[0]
    return int(major) if major.isdigit() else 0


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[CargoProvisionVars]) -> Deploy:
    """Install or remove the cargo toolchain on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`CargoProvisionVars` per
            host (``resolve_vars(CargoProvisionVars, "cargo.provision",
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
                        packages=UBUNTU_CARGO_PACKAGES,
                        sudo=True,
                    )
                    result = yield act(
                        Shell,
                        command=SELF_UPDATE_COMMAND,
                        name="Disable rustup self-update",
                    )
                    _check(host, SELF_UPDATE_COMMAND, result)
                    result = yield act(
                        Shell,
                        command=DEFAULT_TOOLCHAIN_COMMAND,
                        name="Select default Rust toolchain",
                    )
                    _check(host, DEFAULT_TOOLCHAIN_COMMAND, result)
                else:
                    yield op(
                        apt.packages,
                        name="Install cargo",
                        packages=UBUNTU_ARCHIVE_CARGO_PACKAGES,
                        sudo=True,
                    )
            elif family == "RedHat":
                yield op(
                    dnf.packages,
                    name="Install cargo",
                    packages=REDHAT_CARGO_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install cargo",
                    packages=ALPINE_CARGO_PACKAGES,
                    doas=True,
                )
            return

        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove rustup, cargo and gcc",
                packages=UBUNTU_PURGE_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
            result = yield act(
                Shell,
                command=TOOLCHAIN_CLEANUP_COMMAND,
                name="Remove rustup and cargo home directories",
            )
            _check(host, TOOLCHAIN_CLEANUP_COMMAND, result)
        elif family == "RedHat":
            yield op(
                dnf.packages,
                name="Remove cargo and gcc",
                packages=REDHAT_CARGO_PACKAGES,
                present=False,
                sudo=True,
            )
        else:
            yield op(
                apk.packages,
                name="Remove cargo, gcc and musl-dev",
                packages=ALPINE_CARGO_PACKAGES,
                present=False,
                doas=True,
            )

    return deploy


__all__ = ["CargoProvisionVars", "provision"]
