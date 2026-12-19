# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the standalone pnpm client on supported Linux families.

This is the wave form of ``examples/modules/pnpm/provision_pnpm.py``. The wave
reads its per-host ``present`` flag from the resolved
:class:`PnpmProvisionVars` role variables and yields the family's prerequisite
package request, the host-side download of pnpm's official installer, and the
unprivileged shell actions that run the installer, configure its global bin
directory and link the client into ``/usr/local/bin``. ``run_waves`` applies
each request before pulling the next, so the package and the staged installer
land before the shell steps run.

Provisioning is the reemote equivalent of pnpm's official standalone installer,
which provides a self-contained binary and needs no pre-installed Node.js::

    curl -fsSL https://get.pnpm.io/ | sh -

The installer works on the glibc hosts of Ubuntu and RedHat (which need
``libatomic.so.1``) and on the musl hosts of Alpine. Each family installs its
``libatomic`` prerequisite through its own package manager -- ``libatomic1``
with ``apt.packages`` and ``sudo`` on Ubuntu, ``libatomic`` with
``dnf.packages`` and ``sudo`` on RedHat, and ``libatomic`` with ``apk.packages``
and passwordless ``doas`` on Alpine. The installer itself uses ``curl`` or
``wget``; the demo images already carry one of them, so no downloader package is
added. ``PNPM_NO_MODIFY_PATH=1`` keeps the installer from editing the user's
shell profiles, and the second unprivileged action retargets pnpm's
``global-bin-dir`` to ``~/.local/bin`` because pnpm refuses ``--global add``
unless its configured global bin directory is on ``PATH``. Finally, a guarded
family-keyed symlink links ``$HOME/.local/share/pnpm/bin/pnpm`` into
``/usr/local/bin/pnpm`` with ``sudo`` on Ubuntu and RedHat and passwordless
``doas -n`` on the sudo-less Alpine image.

Deprovisioning reverses that installation. An unprivileged cleanup action
deletes the ``global-bin-dir`` setting while the binary can still answer, then
removes the pnpm trees, caches, the staged installer and empty parent
directories; a second family-keyed action removes ``/usr/local/bin/pnpm`` only
when its ``readlink`` target is this user's standalone pnpm; finally the RedHat
half removes the ``libatomic`` RPM. Ubuntu's base image already ships
``libatomic1`` and Alpine's ships ``libatomic``, so those packages are left in
place rather than risking the removal of unrelated dependencies.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import apk, apt, dnf, files
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: pnpm's official standalone installer and the unprivileged staging path the
#: deploy writes it to.
PNPM_INSTALL_URL = "https://get.pnpm.io/install.sh"
PNPM_INSTALL_SCRIPT = "/tmp/reemote-pnpm-install.sh"

#: The shared-library prerequisite each family needs for the standalone pnpm
#: binary. Ubuntu's and Alpine's demo images already ship their packages, so the
#: install requests are idempotent no-ops there; Enterprise Linux lacks
#: ``libatomic`` and needs it installed.
UBUNTU_PREREQUISITE_PACKAGES = ("libatomic1",)
REDHAT_PREREQUISITE_PACKAGES = ("libatomic",)
ALPINE_PREREQUISITE_PACKAGES = ("libatomic",)

#: Run the staged installer unless it already produced the client shim, so a
#: second provisioning run is a no-op. ``PNPM_NO_MODIFY_PATH=1`` keeps the
#: installer from appending PATH lines to the user's shell profiles.
PNPM_INSTALL_COMMAND = (
    '[ -x "$HOME/.local/share/pnpm/bin/pnpm" ] || '
    f'PNPM_NO_MODIFY_PATH=1 sh "{PNPM_INSTALL_SCRIPT}"'
)

#: Point pnpm's global bin directory at ``~/.local/bin`` for the login user,
#: because pnpm refuses ``--global add`` when that directory is not on PATH.
PNPM_GLOBAL_BIN_DIR_COMMAND = (
    "set -e\n"
    'mkdir -p "$HOME/.local/bin"\n'
    'bin="$HOME/.local/share/pnpm/bin/pnpm"\n'
    'if [ "$("$bin" config get global-bin-dir)" != "$HOME/.local/bin" ]; then\n'
    '    "$bin" config set global-bin-dir "$HOME/.local/bin"\n'
    "fi"
)

#: Link the standalone client into ``/usr/local/bin`` (already on every family's
#: non-login SSH PATH) only when bare ``pnpm`` does not resolve; the escalator is
#: embedded per family because the Alpine demo image has no ``sudo``.
PATH_LINK_COMMANDS = {
    family: (
        "command -v pnpm >/dev/null 2>&1 || { "
        f'{esc} ln -sf "$HOME/.local/share/pnpm/bin/pnpm" /usr/local/bin/pnpm; '
        "}"
    )
    for family, esc in (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas -n"))
}

#: The unprivileged teardown, run before the symlink is unlinked: it removes the
#: user's global-bin-dir setting while the binary can still answer, deletes the
#: installer's tree and caches, removes the staged script, and removes empty
#: parent directories. Every removal is guarded or ``-f``/``-rf``/``|| true`` so
#: an already-clean host exits 0.
PNPM_DATA_CLEANUP_COMMAND = "\n".join(
    (
        "set -e",
        'bin="$HOME/.local/share/pnpm/bin/pnpm"',
        'if [ -x "$bin" ]; then',
        '    "$bin" config delete global-bin-dir >/dev/null 2>&1 || true',
        "fi",
        'rm -rf "$HOME/.local/share/pnpm"',
        'rm -rf "$HOME/.cache/pnpm"',
        'rm -rf "$HOME/.local/state/pnpm"',
        f'rm -f "{PNPM_INSTALL_SCRIPT}"',
        'rmdir "$HOME/.config/pnpm" 2>/dev/null || true',
        'rmdir "$HOME/.local/bin" 2>/dev/null || true',
    )
)

#: The reversal of :data:`PATH_LINK_COMMANDS`, spelled per family the same way
#: (the guard runs unprivileged, only the ``rm`` self-elevates). Only a symlink
#: whose target is this user's standalone pnpm is removed, so any other link the
#: host owned before provisioning survives.
PATH_LINK_CLEANUP_COMMANDS = {
    family: (
        "rc=0; "
        't=$(readlink "/usr/local/bin/pnpm" 2>/dev/null || true); '
        'case "$t" in '
        '"$HOME/.local/share/pnpm/bin/pnpm") '
        f'{esc} rm -f "/usr/local/bin/pnpm" || rc=1 ;; '
        "esac; "
        'exit "$rc"'
    )
    for family, esc in (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas -n"))
}


class PnpmProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["pnpm.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether pnpm should be installed (``True``) or removed (``False``).
    present: bool = True


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[PnpmProvisionVars]) -> Deploy:
    """Install or remove pnpm on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`PnpmProvisionVars` per
            host (``resolve_vars(PnpmProvisionVars, "pnpm.provision",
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
                    name="Install libatomic1",
                    packages=UBUNTU_PREREQUISITE_PACKAGES,
                    sudo=True,
                )
            elif family == "RedHat":
                yield op(
                    dnf.packages,
                    name="Install libatomic",
                    packages=REDHAT_PREREQUISITE_PACKAGES,
                    sudo=True,
                )
            else:
                yield op(
                    apk.packages,
                    name="Install libatomic",
                    packages=ALPINE_PREREQUISITE_PACKAGES,
                    doas=True,
                )
            yield op(
                files.download,
                name="Download pnpm installer",
                src=PNPM_INSTALL_URL,
                dest=PNPM_INSTALL_SCRIPT,
                mode="0644",
            )
            result = yield act(
                Shell,
                command=PNPM_INSTALL_COMMAND,
                name="Install pnpm",
            )
            _check(host, PNPM_INSTALL_COMMAND, result)
            result = yield act(
                Shell,
                command=PNPM_GLOBAL_BIN_DIR_COMMAND,
                name="Configure pnpm global bin directory",
            )
            _check(host, PNPM_GLOBAL_BIN_DIR_COMMAND, result)
            command = PATH_LINK_COMMANDS[family]
            result = yield act(
                Shell,
                command=command,
                name="Link pnpm into /usr/local/bin",
            )
            _check(host, command, result)
            return

        result = yield act(
            Shell,
            command=PNPM_DATA_CLEANUP_COMMAND,
            name="Remove pnpm data and caches",
        )
        _check(host, PNPM_DATA_CLEANUP_COMMAND, result)
        command = PATH_LINK_CLEANUP_COMMANDS[family]
        result = yield act(
            Shell,
            command=command,
            name="Remove the /usr/local/bin/pnpm symlink",
        )
        _check(host, command, result)
        if family == "RedHat":
            yield op(
                dnf.packages,
                name="Remove libatomic",
                packages=REDHAT_PREREQUISITE_PACKAGES,
                present=False,
                sudo=True,
            )

    return deploy


__all__ = ["PnpmProvisionVars", "provision"]
