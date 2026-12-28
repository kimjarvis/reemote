# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the uv package manager on supported Linux families.

This is the wave form of ``examples/modules/uv/provision_uv.py``. The wave
reads its per-host ``present`` flag from the resolved
:class:`UvProvisionVars` role variables and brings uv in through Astral's
official standalone installer: it stages the script on the target with
``files.download`` (the target fetches it itself, with no elevation), runs it
with an unprivileged ``Shell`` action only when ``~/.local/bin/uv`` is still
missing, and then links ``uv`` and ``uvx`` into ``/usr/local/bin`` with one
family-keyed, self-escalating shell action where the non-login SSH PATH lacks
``~/.local/bin``. ``run_waves`` applies each request before pulling the next,
so the staged script lands before the installer runs.

Provisioning mirrors Astral's standalone installer::

    curl -LsSf https://astral.sh/uv/install.sh | sh

The installer needs neither Python nor sudo, unpacks ``uv`` and ``uvx`` into
``~/.local/bin`` and writes its install receipt and PATH snippet there. Because
reemote's SSH transport runs a non-login shell, the installer's profile edits do
not reach the commands the examples send, so the guarded symlink step links
both binaries into ``/usr/local/bin`` (already on every family's PATH) with
``sudo`` on Ubuntu and RedHat and passwordless ``doas -n`` on the sudo-less
Alpine image. Where the PATH already resolves uv the guard short-circuits.

Deprovisioning reverses the user-level install in the removal order the
procedure requires: an unprivileged cleanup action runs first (data before
binaries, while ``uv`` can still answer ``python dir``/``tool dir``), removing
uv's python/tool trees, cache, binaries, installer snippets and profile lines;
then a family-keyed action removes ``/usr/local/bin/uv`` and
``/usr/local/bin/uvx`` only when their ``readlink`` target is this user's
standalone install. Every command is guarded or ``-f``/``-rf``/``|| true`` so
an already-clean host exits 0.

Target families are ``Ubuntu``, ``RedHat`` and ``Alpine``. A host outside those
families returns before its first yield and is never contacted.
"""

from collections.abc import Generator
from typing import Any

from pydantic import BaseModel, ConfigDict

from reemote.actions import Result, Shell
from reemote.core import op
from reemote.hosts import CommandError, Host
from reemote.modules import files
from reemote.rolevars import VarsSet
from reemote.stages import Deploy, StageItem, act

#: Families the wave covers; any other family is left alone entirely.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

#: Astral's official standalone installer and the unprivileged staging path the
#: deploy writes it to.
UV_INSTALL_URL = "https://astral.sh/uv/install.sh"
UV_INSTALL_SCRIPT = "/tmp/reemote-uv-install.sh"

#: Run the staged installer unless it already produced ``~/.local/bin/uv``, so a
#: second provisioning run is a no-op.
UV_INSTALL_COMMAND = (
    '[ -x "$HOME/.local/bin/uv" ] || sh "' + UV_INSTALL_SCRIPT + '"'
)

#: Link both binaries into ``/usr/local/bin`` only when bare ``uv`` does not
#: resolve; the escalator is embedded per family because the Alpine demo image
#: has no ``sudo``.
PATH_LINK_COMMANDS = {
    family: (
        "command -v uv >/dev/null 2>&1 || { "
        f'{esc} ln -sf "$HOME/.local/bin/uv" /usr/local/bin/uv && '
        f'{esc} ln -sf "$HOME/.local/bin/uvx" /usr/local/bin/uvx; '
        "}"
    )
    for family, esc in (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas -n"))
}

#: The unprivileged teardown, in the order the removal procedure prescribes:
#: clean uv's managed data while the binary can still resolve its directories,
#: remove the binaries, installer snippets, config and cache, drop the staged
#: script and strip the installer's profile lines, then remove empty parent
#: directories. Every step is guarded so an already-clean host exits 0.
UV_DATA_CLEANUP_COMMAND = "\n".join(
    (
        "set -e",
        'uv_bin=""',
        'if [ -x "$HOME/.local/bin/uv" ]; then',
        '    uv_bin="$HOME/.local/bin/uv"',
        'elif [ -x "$HOME/.cargo/bin/uv" ]; then',
        '    uv_bin="$HOME/.cargo/bin/uv"',
        "fi",
        'if [ -n "$uv_bin" ]; then',
        '    "$uv_bin" cache clean >/dev/null 2>&1 || true',
        '    python_dir="$("$uv_bin" python dir 2>/dev/null || true)"',
        '    tool_dir="$("$uv_bin" tool dir 2>/dev/null || true)"',
        '    if [ -n "$python_dir" ]; then',
        '        rm -rf "$python_dir"',
        "    fi",
        '    if [ -n "$tool_dir" ]; then',
        '        rm -rf "$tool_dir"',
        "    fi",
        "fi",
        'rm -f "$HOME/.local/bin/uv" "$HOME/.local/bin/uvx"',
        'rm -f "$HOME/.cargo/bin/uv" "$HOME/.cargo/bin/uvx"',
        'rm -f "$HOME/.local/bin/env" "$HOME/.local/bin/env.fish"',
        'rm -f "$HOME/.config/fish/conf.d/uv.env.fish"',
        'rm -rf "$HOME/.config/uv"',
        'rm -rf "$HOME/.cache/uv"',
        f'rm -f "{UV_INSTALL_SCRIPT}"',
        (
            'for rc in "$HOME/.profile" "$HOME/.bashrc" "$HOME/.bash_profile" '
            '"$HOME/.bash_login" "$HOME/.zshrc" "$HOME/.zshenv"; do'
        ),
        '    if [ -f "$rc" ]; then',
        '        rc_status=0',
        (
            '        awk \'{ lines[NR] = $0 } END { removed = 0; '
            'for (i = 1; i <= NR; i++) { '
            'if (lines[i] ~ /\\.local\\/bin\\/env/) { removed = 1; continue } '
            'if (lines[i] == "# uv" && i < NR && '
            'lines[i + 1] ~ /^export PATH=".*\\/\\.local\\/bin:\\$PATH"$/) '
            '{ removed = 1; i++; continue } print lines[i] } '
            'exit (removed ? 10 : 0) }\' "$rc" > "$rc.uvtmp" || rc_status=$?'
        ),
        '        if [ "$rc_status" -eq 0 ]; then',
        '            rm -f "$rc.uvtmp"',
        '        elif [ "$rc_status" -eq 10 ]; then',
        '            cat "$rc.uvtmp" > "$rc"',
        '            rm -f "$rc.uvtmp"',
        '        else',
        '            rm -f "$rc.uvtmp"',
        '            exit "$rc_status"',
        '        fi',
        "    fi",
        "done",
        'rmdir "$HOME/.local/share/uv" 2>/dev/null || true',
        'rmdir "$HOME/.local/bin" 2>/dev/null || true',
    )
)

#: The reversal of :data:`PATH_LINK_COMMANDS`, spelled per family the same way
#: (the guard runs unprivileged, only the ``rm`` self-elevates). Only a symlink
#: whose target is uv/uvx under this user's standalone install is removed, so
#: any other link the host owned before provisioning survives.
PATH_LINK_CLEANUP_COMMANDS = {
    family: (
        "rc=0; "
        "for b in uv uvx; do "
        't=$(readlink "/usr/local/bin/$b" 2>/dev/null || true); '
        'case "$t" in '
        '"$HOME/.local/bin/$b"|"$HOME/.cargo/bin/$b") '
        f'{esc} rm -f "/usr/local/bin/$b" || rc=1 ;; '
        "esac; "
        "done; "
        'exit "$rc"'
    )
    for family, esc in (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas -n"))
}


class UvProvisionVars(BaseModel):
    """The wave's static inputs, bound under ``roles["uv.provision"]``.

    The model is frozen so the resolved variables stay hashable through the
    deploy body, and unknown keys are rejected by pydantic in addition to
    :func:`~reemote.rolevars.resolve_vars`' spelling gate.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Whether uv should be installed (``True``) or removed (``False``).
    present: bool = True


def _check(host: Host, command: str, result: Result) -> None:
    """Turn a failed action result into the library's typed error."""
    if result["exit_status"] != 0:
        raise CommandError(host.name, command, result["exit_status"], result["stderr"])


def provision(v: VarsSet[UvProvisionVars]) -> Deploy:
    """Install or remove uv on supported hosts.

    Args:
        v: The wave's resolved variables, one :class:`UvProvisionVars` per
            host (``resolve_vars(UvProvisionVars, "uv.provision",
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
            yield op(
                files.download,
                name="Download uv installer",
                src=UV_INSTALL_URL,
                dest=UV_INSTALL_SCRIPT,
                mode="0644",
            )
            result = yield act(
                Shell,
                command=UV_INSTALL_COMMAND,
                name="Install uv",
            )
            _check(host, UV_INSTALL_COMMAND, result)
            command = PATH_LINK_COMMANDS[family]
            result = yield act(
                Shell,
                command=command,
                name="Link uv onto the system PATH",
            )
            _check(host, command, result)
            return

        result = yield act(
            Shell,
            command=UV_DATA_CLEANUP_COMMAND,
            name="Remove uv and its data",
        )
        _check(host, UV_DATA_CLEANUP_COMMAND, result)
        command = PATH_LINK_CLEANUP_COMMANDS[family]
        result = yield act(
            Shell,
            command=command,
            name="Remove the provisioner's uv PATH symlinks",
        )
        _check(host, command, result)

    return deploy


__all__ = ["UvProvisionVars", "provision"]
