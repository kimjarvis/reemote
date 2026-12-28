# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision Ruff and the uv that installs it on supported families.

This is the wave form of ``examples/modules/ruff/provision_ruff.py``. The wave
reads its per-host ``present`` flag from the resolved
:class:`RuffProvisionVars` role variables, brings up the family's uv carrier
(the ``astral-uv`` snap on Ubuntu and RedHat, with EPEL's ``snapd`` and the
snap setup shell ahead of the snap on RedHat, and the community ``uv`` apk on
Alpine), installs Ruff into the connecting user's tool bin through
``ruff.installed`` with ``installer="uv"``, and then makes that user-level
binary resolve on the non-login PATH with one family-spelled, self-escalating
shell action. ``run_waves`` applies each request before pulling the next, so
the package steps land before the follow-up shell steps.

Deprovisioning mirrors the install: Ruff is removed first while uv and the
PATH symlink still resolve, then the symlink is cleaned up. The family carrier
is reversed only when the install-time marker proves this wave installed it,
and the uv user data is reversed only when that marker exists and no
standalone uv (``~/.local/bin/uv`` or ``~/.cargo/bin/uv``) survives, so a uv
installed before provisioning or by a sibling wave is preserved. Every shell
step is guarded so deprovisioning an already clean host is a no-op.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import apk, dnf, files, ruff, server, snap, systemd
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act, fact
from reemote.utilities import epel_repo_configured

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: The pinned Ruff release the examples operate on. ``ruff.installed`` compares
#: the installed-ruff version fact, so a host already carrying this release
#: sends no install command.
RUFF_VERSION = "0.17.2"

#: The one Snap Store publication that puts ``uv`` on the PATH on both
#: snap-equipped families (Astral ships it as ``astral-uv``, classic confinement).
UV_SNAPS = ("astral-uv",)

#: The Alpine community apk that owns ``/usr/bin/uv``.
UV_PACKAGES = ("uv",)

#: The EPEL repository-release package and the ``snapd`` client it supplies,
#: installed on Enterprise Linux before the uv snap.
EPEL_PACKAGES = ("epel-release",)
SNAPD_PACKAGES = ("snapd",)

#: The RedHat snapd bring-up packages reversed by teardown in one request.
REDHAT_SNAPD_REMOVAL_PACKAGES = SNAPD_PACKAGES + EPEL_PACKAGES

#: Host-side record left when provisioning installed the uv carrier itself.
#: Teardown reverses the carrier and its user data only when this marker
#: exists, so a uv installed before provisioning (or by a sibling wave) is
#: preserved.
UV_CARRIER_STATE_PATH = "/var/lib/reemote-ruff-uv-carrier"
UV_CARRIER_STATE_CONTENT = "uv was installed by provision_ruff\n"

#: Where the snapd RPM puts its snaps' application binaries -- outside sudo's
#: ``secure_path`` on Enterprise Linux, which is why the ``uv`` wrapper exists.
SNAP_BIN_DIR = "/var/lib/snapd/snap/bin"

# The system-PATH visibility step, per family escalator (``sudo`` on Ubuntu and
# RedHat, passwordless ``doas -n`` on Alpine, which ships no sudo). Written as
# one *unprivileged* shell line that embeds its own escalation: the ``command
# -v`` guard makes the whole step a no-op where the bare command already
# resolves (the RedHat login PATH carries ``~/.local/bin``; a converged host
# carries the link), and expanding ``$HOME`` in the invoking, unprivileged
# shell before ``sudo``/``doas`` runs ``ln`` keeps the link target the
# connecting user's uv tool bin rather than root's.
PATH_LINK_COMMANDS = {
    family: (
        "command -v ruff >/dev/null 2>&1 || "
        f"{esc} ln -sf \"$HOME/.local/share/uv/tools/ruff/bin/ruff\" /usr/local/bin/ruff"
    )
    for family, esc in (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas -n"))
}

# The reversal of PATH_LINK_COMMANDS, spelled per family the same way (the guard
# runs unprivileged, only the ``rm`` self-elevates). Only a symlink that still
# points into a uv tool bin is removed, so a link the host owned before
# provisioning -- or a distro package owning the path -- survives.
PATH_LINK_CLEANUP_COMMANDS = {
    family: (
        "t=$(readlink /usr/local/bin/ruff 2>/dev/null || true); "
        'case "$t" in */uv/tools/ruff/bin/ruff) ' f"{esc} rm -f /usr/local/bin/ruff ;; esac"
    )
    for family, esc in (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas -n"))
}

# The unprivileged uv user-data teardown after the tool and its PATH link are
# gone: remove any leftover ruff binary link and, only when no standalone uv
# binary survives (the sibling ``uv.provision`` wave installs one under
# ``~/.local/bin`` or ``~/.cargo/bin``), the uv tool/cache/config trees this
# wave's carrier populated. ``rmdir`` leaves a non-empty bin directory alone
# and ``|| true`` keeps an absent one at exit 0.
UV_DATA_CLEANUP_COMMAND = (
    'rm -f "$HOME/.local/bin/ruff"; '
    'if [ ! -x "$HOME/.local/bin/uv" ] && [ ! -x "$HOME/.cargo/bin/uv" ]; then '
    'rm -rf "$HOME/.local/share/uv" "$HOME/.cache/uv" "$HOME/.config/uv"; fi; '
    'rmdir "$HOME/.local/bin" 2>/dev/null || true'
)

# Same guarded side-effect reversal as the uv teardown: the /usr/sbin wrapper
# and the /snap symlink the RedHat bring-up wrote, no-ops where absent.
SNAP_SIDE_EFFECTS_CLEANUP_COMMAND = (
    "sh -c 'if [ -x /usr/sbin/uv ]; then rm -f /usr/sbin/uv; fi; "
    "if [ -L /snap ]; then rm /snap; fi'"
)

# The RedHat snapd bring-up in one elevated shell: enable the units, link
# ``/snap`` and drop a ``/usr/sbin/uv`` exec wrapper into sudo's ``secure_path``.
# Each step is self-guarding so a re-run is a no-op.
SNAP_SETUP_COMMAND = (
    "sh -c 'set -e; "
    "systemctl enable --now snapd snapd.socket; "
    "[ -L /snap ] || ln -s /var/lib/snapd/snap /snap; "
    '[ -x "/usr/sbin/uv" ] || printf "%s\\n" "#!/bin/sh" '
    f'"exec {SNAP_BIN_DIR}/uv \\"\\$@\\"" > /usr/sbin/uv; '
    "chmod 755 /usr/sbin/uv'"
)


class RuffProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["ruff.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether uv and Ruff should be installed (``True``) or removed
    #: (``False``).
    present: bool = True


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[RuffProvisionVars]) -> Deploy:
    """Install or remove uv and Ruff on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`RuffProvisionVars` per
            host (``resolve_vars(RuffProvisionVars, "ruff.provision",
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
            uv_path = yield fact(
                server.Which,
                "uv",
                name="Check whether uv is already installed",
            )
            if not uv_path:
                if family == "RedHat":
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
                        name="Enable snapd and expose the uv snap",
                        sudo=True,
                    )
                    _check(host, SNAP_SETUP_COMMAND, result)
                    yield op(
                        snap.package,
                        name="Install uv",
                        packages=UV_SNAPS,
                        classic=True,
                        sudo=True,
                    )
                elif family == "Ubuntu":
                    yield op(
                        snap.package,
                        name="Install uv",
                        packages=UV_SNAPS,
                        classic=True,
                        sudo=True,
                    )
                else:
                    yield op(
                        apk.packages,
                        name="Install uv",
                        packages=UV_PACKAGES,
                        doas=True,
                    )
                yield op(
                    files.install,
                    name="Record the provisioning-installed uv carrier",
                    content=UV_CARRIER_STATE_CONTENT,
                    dest=UV_CARRIER_STATE_PATH,
                    mode="0644",
                    **({"doas": True} if family == "Alpine" else {"sudo": True}),
                )
            yield op(
                ruff.installed,
                name="Install ruff",
                version=RUFF_VERSION,
                installer="uv",
            )
            link_command = PATH_LINK_COMMANDS[family]
            result = yield act(
                Shell,
                command=link_command,
                name="Link ruff onto the system PATH",
            )
            _check(host, link_command, result)
            return

        carrier = yield fact(
            files.File,
            UV_CARRIER_STATE_PATH,
            name="Read the uv carrier provisioning marker",
        )
        yield op(
            ruff.installed,
            name="Remove ruff",
            present=False,
            installer="uv",
        )
        unlink_command = PATH_LINK_CLEANUP_COMMANDS[family]
        result = yield act(
            Shell,
            command=unlink_command,
            name="Remove the provisioner's ruff PATH symlink",
        )
        _check(host, unlink_command, result)
        if not isinstance(carrier, dict):
            return
        result = yield act(
            Shell,
            command=UV_DATA_CLEANUP_COMMAND,
            name="Clean up uv user data",
        )
        _check(host, UV_DATA_CLEANUP_COMMAND, result)
        if family == "Ubuntu":
            yield op(
                snap.package,
                name="Remove uv",
                packages=UV_SNAPS,
                present=False,
                sudo=True,
            )
        elif family == "RedHat":
            yield op(
                snap.package,
                name="Remove uv",
                packages=UV_SNAPS,
                present=False,
                sudo=True,
            )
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
                packages=REDHAT_SNAPD_REMOVAL_PACKAGES,
                present=False,
                sudo=True,
            )
            result = yield act(
                Shell,
                command=SNAP_SIDE_EFFECTS_CLEANUP_COMMAND,
                name="Clean up the snapd side effects",
                sudo=True,
            )
            _check(host, SNAP_SIDE_EFFECTS_CLEANUP_COMMAND, result)
        else:
            yield op(
                apk.packages,
                name="Remove uv",
                packages=UV_PACKAGES,
                present=False,
                doas=True,
            )
        yield op(
            files.file,
            name="Remove the uv carrier provisioning marker",
            path=UV_CARRIER_STATE_PATH,
            present=False,
            **({"doas": True} if family == "Alpine" else {"sudo": True}),
        )

    return deploy


__all__ = ["RuffProvisionVars", "provision"]
