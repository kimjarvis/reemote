# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the LXD snap on supported Linux families.

This is the wave form of ``examples/modules/lxd/provision_lxd.py``. The wave
reads its per-host ``present`` flag from the resolved
:class:`LxdProvisionVars` role variables, then yields the family's package and
snap requests followed by the daemon initialization and group-membership shell
actions. ``run_waves`` applies each request before pulling the next, so the
RedHat ``snapd`` packages land before the bring-up shell, the ``lxd`` snap
lands before ``lxd init --auto``, and the daemon is initialized before the
login user joins the ``lxd`` group.

LXD is snap-only on both supported families: Ubuntu packages no ``lxd`` deb by
default, and Enterprise Linux carries no ``lxd`` RPM at all, so the RedHat half
first enables EPEL and installs ``snapd``, then runs the elevated shell that
enables ``snapd``/``snapd.socket``, links ``/snap`` and drops the
``/usr/sbin/lxc`` and ``/usr/sbin/lxd`` exec wrappers sudo's ``secure_path``
needs on Enterprise Linux. Both families then install the ``lxd`` snap on the
``6/stable`` track, initialize the daemon with ``lxd init --auto`` and add
``$SUDO_USER`` to the ``lxd`` group.

Deprovisioning reverses the same stack in the opposite order: the group grant
is revoked while the group still exists, the ``lxd`` snap is removed (daemon
state included), and on RedHat the ``snapd`` units are stopped and disabled,
``snapd`` and ``epel-release`` are removed, and the guarded cleanup sweeps the
``/snap`` symlink and the PATH wrappers. Ubuntu keeps its base-image ``snapd``
and needs none of that.

Target families are ``Ubuntu`` and ``RedHat``. A host outside the supported
families returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import dnf, snap, systemd
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act, fact
from reemote.utilities import epel_repo_configured

#: Families LXD reaches on the demo inventory. Enterprise Linux carries no
#: lxd RPM, so the RedHat half installs it through the same snap as Ubuntu.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat")

#: The snap that provides LXD itself. A module-level tuple, so the request
#: kwargs stay hashable.
LXD_PACKAGES = ("lxd",)

#: The tracking channel both demo families already track, so provisioning
#: plans no change there. The ``latest/stable`` default would plan a snap
#: refresh ``--channel=`` switch on them.
LXD_CHANNEL = "6/stable"

#: The EPEL repository-release package, enabled on Enterprise Linux before
#: ``snapd`` so the store client resolves there on a bare EL9/EL10 host.
EPEL_PACKAGES = ("epel-release",)

#: The EPEL package that provides the snap store client, and therefore LXD,
#: on Enterprise Linux.
SNAPD_PACKAGES = ("snapd",)

#: Where the snapd RPM puts its snaps' application binaries. Outside sudo's
#: ``secure_path`` on Enterprise Linux, which is why the wrappers below exist.
SNAP_BIN_DIR = "/var/lib/snapd/snap/bin"

#: Non-interactive daemon initialization: creates the default storage pool,
#: the profile's root disk device and the lxdbr0 bridge -- each only when
#: absent, so an initialized daemon is left untouched. Elevated, because
#: configuring the daemon is root-owned.
INIT_COMMAND = "lxd init --auto"

#: Adds the SSH login user to the ``lxd`` group the snap creates, so the
#: examples' unprivileged fact reads may open the daemon socket. Carried by
#: the elevated ``sh -c`` because the command runs under sudo, where
#: ``$SUDO_USER`` is the login user.
GROUP_COMMAND = """sh -c 'usermod -aG lxd "$SUDO_USER"'"""

#: The RedHat-only snapd bring-up, in one elevated shell so a single
#: round-trip does all three jobs and ``set -e`` reports the first failure.
#: Each step is self-guarding, so a re-run sends nothing that changes the
#: host: enable and start the two snapd units, link ``/snap`` to the snapd
#: tree, and write ``/usr/sbin/lxc``/``/usr/sbin/lxd`` exec wrappers so
#: ``sudo lxc`` resolves on Enterprise Linux's ``secure_path``.
SNAP_SETUP_COMMAND = (
    "sh -c 'set -e; "
    "systemctl enable --now snapd snapd.socket; "
    "[ -L /snap ] || ln -s /var/lib/snapd/snap /snap; "
    "for binary in lxc lxd; do "
    f'[ -x "/usr/sbin/$binary" ] || printf "%s\\n" "#!/bin/sh" '
    f'"exec {SNAP_BIN_DIR}/$binary \\"\\$@\\"" > "/usr/sbin/$binary"; '
    "chmod 755 \"/usr/sbin/$binary\"; "
    "done'"
)

#: The reversal of :data:`GROUP_COMMAND`: same elevated ``sh -c`` carrier so
#: ``$SUDO_USER`` resolves to the same login user. ``gpasswd -d`` rather than
#: ``usermod -rG`` because older shadow-utils reject ``-r``, and the
#: membership guard keeps the reversal exit 0 whenever there is nothing to
#: undo.
GROUP_UNSET_COMMAND = (
    "sh -c 'if [ -n \"$SUDO_USER\" ] && id -nG \"$SUDO_USER\" 2>/dev/null"
    " | grep -qw lxd; then gpasswd -d \"$SUDO_USER\" lxd; fi'"
)

#: The RedHat bring-up's hand-made side effects, each guarded on existing: the
#: ``/snap`` symlink and the two PATH wrappers. Not package payload, so the RPM
#: removal leaves them; this action follows it.
SNAP_SIDE_EFFECTS_CLEANUP_COMMAND = (
    "sh -c 'if [ -L /snap ]; then rm /snap; fi; "
    "for binary in lxc lxd; do if [ -x \"/usr/sbin/$binary\" ]; then "
    "rm -f \"/usr/sbin/$binary\"; fi; done'"
)


class LxdProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["lxd.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether the LXD snap should be installed with an initialized daemon
    #: (``True``) or removed (``False``).
    present: bool = True


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[LxdProvisionVars]) -> Deploy:
    """Install or remove the LXD snap on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`LxdProvisionVars` per
            host (``resolve_vars(LxdProvisionVars, "lxd.provision",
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
            if family == "RedHat":
                # EPEL first: it is the only source of ``snapd`` on Enterprise
                # Linux. When missing it installs its own repository RPM, and
                # the next dnf run reads the repository file it wrote.
                repos = yield fact(
                    dnf.DnfRepositories,
                    name="Read configured DNF repositories",
                )
                if not epel_repo_configured(repos):
                    yield op(
                        dnf.packages,
                        name="Install EPEL repository",
                        packages=EPEL_PACKAGES,
                        sudo=True,
                    )
                yield op(
                    dnf.packages,
                    name="Install snapd",
                    packages=SNAPD_PACKAGES,
                    sudo=True,
                )
                result = yield act(
                    Shell,
                    command=SNAP_SETUP_COMMAND,
                    name="Bring snapd up for LXD",
                    sudo=True,
                )
                _check(host, SNAP_SETUP_COMMAND, result)
            yield op(
                snap.package,
                name="Install lxd",
                packages=LXD_PACKAGES,
                channel=LXD_CHANNEL,
                sudo=True,
            )
            result = yield act(
                Shell,
                command=INIT_COMMAND,
                name="Initialize the LXD daemon",
                sudo=True,
            )
            _check(host, INIT_COMMAND, result)
            result = yield act(
                Shell,
                command=GROUP_COMMAND,
                name="Add the login user to the lxd group",
                sudo=True,
            )
            _check(host, GROUP_COMMAND, result)
            return

        # Deprovision: revoke the group grant while the group still exists,
        # remove the snap (daemon state included), then tear down RedHat's
        # snapd units, packages and hand-made side effects.
        result = yield act(
            Shell,
            command=GROUP_UNSET_COMMAND,
            name="Remove the login user from the lxd group",
            sudo=True,
        )
        _check(host, GROUP_UNSET_COMMAND, result)
        yield op(
            snap.package,
            name="Remove lxd",
            packages=LXD_PACKAGES,
            present=False,
            sudo=True,
        )
        if family == "RedHat":
            yield op(
                systemd.service,
                name="Stop and disable snapd.socket",
                service="snapd.socket",
                running=False,
                enabled=False,
                sudo=True,
            )
            yield op(
                systemd.service,
                name="Stop and disable snapd",
                service="snapd",
                running=False,
                enabled=False,
                sudo=True,
            )
            yield op(
                dnf.packages,
                name="Remove snapd and epel-release",
                packages=SNAPD_PACKAGES + EPEL_PACKAGES,
                present=False,
                sudo=True,
            )
            result = yield act(
                Shell,
                command=SNAP_SIDE_EFFECTS_CLEANUP_COMMAND,
                name="Remove the snapd symlink and LXD wrappers",
                sudo=True,
            )
            _check(host, SNAP_SIDE_EFFECTS_CLEANUP_COMMAND, result)

    return deploy


__all__ = ["LxdProvisionVars", "provision"]
