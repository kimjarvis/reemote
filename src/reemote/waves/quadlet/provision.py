# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Podman and the ``admin`` Quadlet user.

This is the wave form of ``examples/modules/quadlet/provision_quadlet.py``.
The wave reads its per-host ``present`` flag from the resolved
:class:`QuadletProvisionVars` role variables, yields the family's package
request and the ``server.user`` request for the rootless ``admin`` principal,
then runs the elevated lingering shell. ``run_waves`` applies each request
before pulling the next, so the package installs before the account is created
and the account exists before ``loginctl enable-linger`` runs.

Target families are ``Ubuntu`` and ``RedHat``. Quadlet is a *systemd*
generator, so an OpenRC host (``Alpine``) has neither the generator invocation
nor ``loginctl``; a host outside those families returns before its first yield
and is never contacted. Teardown mirrors provisioning in reverse dependency
order: disable lingering while the account still exists, remove the account
with its home, remove the family's Podman package (APT purge on Ubuntu), then
clean Podman's runtime storage.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import apt, dnf, server
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

#: The rootless Quadlet principal the rootless examples manage: a dedicated
#: ``admin`` user, whose ``~/.config/containers/systemd`` tree the directory
#: example writes and whose linger state the linger fact example reads.
QUADLET_USER = "admin"

#: The login shell the account is created with -- a real shell, so its
#: ``systemd --user`` manager can start under lingering.
QUADLET_SHELL = "/bin/bash"

#: Enable lingering in one elevated shell so the account's ``systemd --user``
#: manager survives logout and the rootless containers stay up.
LINGER_COMMAND = f"sh -c 'loginctl enable-linger {QUADLET_USER}'"

#: The mirror of LINGER_COMMAND, guarded on ``id`` so a host where the account
#: was never created (or is already gone) answers exit 0 having changed
#: nothing -- loginctl on an unknown user raises.
LINGER_DISABLE_COMMAND = (
    f"sh -c 'if id {QUADLET_USER} >/dev/null 2>&1; then "
    f"loginctl disable-linger {QUADLET_USER}; fi'"
)

#: The runtime whose package carries the Quadlet generator. A module-level
#: tuple so the request kwargs stay hashable.
PODMAN_PACKAGES = ("podman",)

#: Runtime storage Podman creates on first use; package removal leaves it
#: behind. Lazy-unmount every mount rooted under the directory, deepest-first,
#: before removing it so a still-attached container's mounts do not fail the
#: ``rm -rf``.
STORAGE_CLEANUP_COMMAND = (
    "sh -c 'if [ -d /var/lib/containers ]; then"
    " findmnt -rno TARGET | grep \"^/var/lib/containers/\""
    " | sort -r | xargs -r -n1 umount -l 2>/dev/null || true;"
    " rm -rf /var/lib/containers; fi'"
)


class QuadletProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["quadlet.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether Podman and the ``admin`` Quadlet user should be present
    #: (``True``) or removed (``False``).
    present: bool = True


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[QuadletProvisionVars]) -> Deploy:
    """Install or remove Podman and the ``admin`` Quadlet user on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`QuadletProvisionVars` per
            host (``resolve_vars(QuadletProvisionVars, "quadlet.provision",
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
                yield op(
                    apt.packages,
                    name="Install podman",
                    packages=PODMAN_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    dnf.packages,
                    name="Install podman",
                    packages=PODMAN_PACKAGES,
                    sudo=True,
                )
            yield op(
                server.user,
                name="Ensure the quadlet admin user",
                user=QUADLET_USER,
                shell=QUADLET_SHELL,
                create_home=True,
                sudo=True,
            )
            result = yield act(
                Shell,
                command=LINGER_COMMAND,
                name="Enable lingering for the quadlet admin user",
                sudo=True,
            )
            _check(host, LINGER_COMMAND, result)
            return

        result = yield act(
            Shell,
            command=LINGER_DISABLE_COMMAND,
            name="Disable lingering for the quadlet admin user",
            sudo=True,
        )
        _check(host, LINGER_DISABLE_COMMAND, result)
        yield op(
            server.user,
            name="Remove the quadlet admin user",
            user=QUADLET_USER,
            present=False,
            remove_home=True,
            sudo=True,
        )
        if family == "Ubuntu":
            yield op(
                apt.packages,
                name="Remove podman",
                packages=PODMAN_PACKAGES,
                present=False,
                purge=True,
                sudo=True,
            )
        else:
            yield op(
                dnf.packages,
                name="Remove podman",
                packages=PODMAN_PACKAGES,
                present=False,
                sudo=True,
            )
        result = yield act(
            Shell,
            command=STORAGE_CLEANUP_COMMAND,
            name="Clean up Podman runtime storage",
            sudo=True,
        )
        _check(host, STORAGE_CLEANUP_COMMAND, result)

    return deploy


__all__ = ["QuadletProvisionVars", "provision"]
