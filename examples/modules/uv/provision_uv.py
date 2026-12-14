# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision or deprovision the uv package manager on the demo hosts.

This is a *usage* example, not part of the library. The supporting software it
installs is the shared prerequisite for every other script in this directory:
the reemote ``uv`` module drives the ``uv`` tool and deliberately does not
install it, and the module drops pyinfra's ``requires_command`` gating, so --
because each fact command is bare (or, for ``Info`` and ``Pythons``, a chain
anchored on a ``uv`` command) -- a host without uv exits 127 and the gather
raises ``CommandNotFoundError``. The module reports a missing tool as an error
on purpose; this script installs (or removes) the tool, so the examples
demonstrate the real ``uv pip list --format json`` reading path.

The other example scripts in this directory assume uv is already present on
their hosts and do not call this script to install it; they only import utility
functions such as :func:`inventory_parser` from here. Run this script separately
to provision the hosts before the examples, or deprovision them afterwards.

``--present True`` (``-p True``, also accepted as ``-p=True``) provisions uv;
``--present False`` (``-p False``, also accepted as ``-p=False``) uninstalls it
and returns the hosts to their previous state. Besides uv's own files, the
teardown removes the ``# uv`` / ``export PATH=".../.local/bin:$PATH"`` pair that
``uv_tools_update_shell.py`` can append to the user's shell profiles. This
script is responsible only for installing and uninstalling supporting software,
not for undoing every change made by the example scripts. Most examples remove
the artifacts they create -- a transferred file, an installed package or tool,
a started service -- while ``uv_tools_upgrade_all.py`` upgrades previously
installed tools and cannot restore their prior versions.

Provisioning is the reemote equivalent of Astral's official standalone
installer, which works across Ubuntu, Enterprise Linux, Alpine and most Linux
distros::

    curl -LsSf https://astral.sh/uv/install.sh | sh

The provisioning half splits that pipeline across the two reemote halves. First
:func:`download_uv_installer` yields a ``files.download`` request that stages
the official script on the target at ``/tmp/reemote-uv-install.sh``: the target
fetches it itself with ``curl`` or ``wget``, idempotently on the ``File`` fact,
with no control-side fetch and no elevation. Then an unprivileged ``Shell``
action runs the staged script only when ``~/.local/bin/uv`` is still missing --
the installer needs neither Python nor sudo, unpacks ``uv`` and ``uvx`` into
``~/.local/bin``, and writes its install receipt to ``~/.config/uv`` plus a path
snippet sourced from the login shell's profile files. A second invocation over
an existing install therefore plans no download and runs no installer.

Because reemote's SSH transport runs a non-login shell, the profile lines the
installer appends do not reach the commands the examples send. Ubuntu and
Alpine do not put ``~/.local/bin`` on that session PATH (the RedHat demo hosts
already do), so -- mirroring the ruff provisioner's PATH-link workaround -- a
second action fans a guarded family-keyed symlink out over the hosts: where
``command -v uv`` fails it links ``~/.local/bin/uv`` and ``~/.local/bin/uvx``
into ``/usr/local/bin``, the one directory already on every family's PATH, with
``sudo`` on Ubuntu/RedHat and passwordless ``doas -n`` on the sudo-less Alpine
image. Where the PATH already resolves uv the guard short-circuits and no
symlink is made.

Note what uv does and does not do once installed: it puts the ``uv`` executable
on the PATH and nothing else. There is no project or virtualenv to create; the
fact honestly reports whatever environment ``uv pip list`` resolves on the
connecting user's account -- a discovered ``.venv`` or the fallback interpreter,
which is ``/usr`` on all three families -- so a bare host's answer is that
fallback environment's own package listing, possibly the empty ``[]`` for an
environment with nothing installed, exactly pyinfra's ``default = dict`` in
reemote's list shape.

Deprovisioning reverses the user-level install made by Astral's official
standalone installer in the order the removal procedure requires::

    uv cache clean                              # while uv can still resolve its dirs
    rm -rf "$(uv python dir)" "$(uv tool dir)"
    rm -f ~/.local/bin/uv ~/.local/bin/uvx      # plus ~/.cargo/bin/* for old releases
    rm -rf ~/.config/uv                         # config and the install receipt

One unprivileged ``Shell`` action runs that teardown on every host of the three
supported families. Step 1 cleans the uv-managed data *before* deleting the
binary, because the directory commands need ``uv`` itself to resolve their
paths: the command locates ``~/.local/bin/uv`` (or ``~/.cargo/bin/uv``, the
pre-0.5.0-0.5.2 location) and, when present, runs ``uv cache clean`` and removes
the directories reported by ``uv python dir`` and ``uv tool dir`` (empty answers
are guarded so nothing unintended is removed). Step 2 deletes both binaries
from ``~/.local/bin`` and ``~/.cargo/bin``, plus the installer's ``env`` and
``env.fish`` snippets and the fish ``conf.d/uv.env.fish`` file. Step 3 removes
``~/.config/uv`` (configuration and receipt), ``~/.cache/uv``, the staged
installer script, and the ``. "$HOME/.local/bin/env"`` / ``source ...`` lines
the installer appended to the standard shell profiles, plus the ``# uv`` /
``export PATH=".../.local/bin:$PATH"`` pairs that ``uv tool update-shell`` can
append. Finally, ``rmdir``
removes ``~/.local/share/uv`` and ``~/.local/bin`` when they are left empty, so
the user-level directories uv created are not left behind. Every command is
guarded or ``-f``/``-rf``/``|| true`` so a host with no uv is a clean no-op.

A second action reverses the provisioner's PATH workaround: the symlink cleanup
is family-keyed like :data:`PATH_LINK_COMMANDS` (``sudo`` on Ubuntu/RedHat,
passwordless ``doas -n`` on the sudo-less Alpine image), runs unprivileged with
the escalator embedded, and only removes ``/usr/local/bin/uv`` and
``/usr/local/bin/uvx`` when ``readlink`` shows they point into the connecting
user's ``$HOME/.local/bin`` or ``$HOME/.cargo/bin`` -- any other link the host
owned before provisioning survives. The unprivileged cleanup runs first and
the symlink reversal second,
mirroring the teardown; ``readlink`` reads the stored target, so the link check
does not depend on the target still existing.

The module is both importable (``from provision_uv import provision_uv``) and a
standalone program. Pass the inventory file with ``--inventory`` (``-i``) and
the desired state with ``--present`` (``-p``), for example::

    uv run python examples/modules/uv/provision_uv.py --inventory inventory.json --present True

Use ``--present False`` to deprovision. The basename is deliberately
``provision_uv.py`` rather than ``install.py`` or ``provision.py``: the
flatpak, gem, lxd, go, cargo, rustup and server example directories already own
those module names, and the offline example harness imports every example in
one process, where a reused basename would resolve ``from ... import`` against
the wrong directory's cached helper.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    files,
    gather_action,
    op,
    run,
    validate_inventory,
)

# Astral's official standalone installer and the unprivileged staging path the
# deploy writes it to. The script is fetched by the target itself and runs via
# ``sh``, so it needs no executable bit.
UV_INSTALL_URL = "https://astral.sh/uv/install.sh"
UV_INSTALL_SCRIPT = "/tmp/reemote-uv-install.sh"

# Families the uv examples cover; an inventory entry of any other family is
# left alone entirely, matching the other examples' self-provisioning scope.
SUPPORTED_FAMILIES = ("Ubuntu", "RedHat", "Alpine")

# Run the staged installer unless it already produced ``~/.local/bin/uv``, so a
# second provisioning run is a no-op.
UV_INSTALL_COMMAND = (
    '[ -x "$HOME/.local/bin/uv" ] || sh "' + UV_INSTALL_SCRIPT + '"'
)

# The official installer's profile edits do not reach reemote's non-login SSH
# commands, and Ubuntu/Alpine's session PATH lacks ``~/.local/bin``. Link both
# binaries into ``/usr/local/bin`` (already on every family's PATH) only when
# bare ``uv`` does not resolve; the escalator is embedded per family because
# the Alpine demo image has no ``sudo``. The guard runs unprivileged, only the
# two ``ln`` calls elevate.
PATH_LINK_COMMANDS = {
    family: (
        "command -v uv >/dev/null 2>&1 || { "
        f'{esc} ln -sf "$HOME/.local/bin/uv" /usr/local/bin/uv && '
        f'{esc} ln -sf "$HOME/.local/bin/uvx" /usr/local/bin/uvx; '
        "}"
    )
    for family, esc in (("Ubuntu", "sudo"), ("RedHat", "sudo"), ("Alpine", "doas -n"))
}


def _existing_file(value: str) -> Path:
    path = Path(value)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"not a file: {value}")
    return path


def _boolean(value: str) -> bool:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise argparse.ArgumentTypeError(f"expected True or False, got: {value}")


def inventory_parser() -> argparse.ArgumentParser:
    """Build the parser shared by the uv examples for their inventory path."""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-i",
        "--inventory",
        type=_existing_file,
        required=True,
        help="inventory file",
    )
    return parser


def download_uv_installer(host: Host) -> Generator[OperationRequest]:
    """Stage Astral's official installer with ``files.download``.

    The host fetches the script itself with ``curl`` or ``wget`` into
    ``/tmp/reemote-uv-install.sh``; no control-side fetch or scp transfer is
    involved, and the request is idempotent on the ``File`` fact (an existing
    script is left in place, reconciled for mode if needed). The request is
    unprivileged -- ``/tmp`` is writable by the connecting user -- so no
    elevation flag is set. A branch-free deploy yielding one request, so the
    sequence is identical in the prepare and apply phases.
    """
    yield op(
        files.download,
        name="Download uv installer",
        src=UV_INSTALL_URL,
        dest=UV_INSTALL_SCRIPT,
        mode="0644",
    )


async def _run_shell(entries: list[dict[str, Any]], command: str) -> None:
    """Fan one unprivileged ``Shell`` command out over ``entries`` and check it.

    ``gather_action`` re-connects and closes each host when it finishes. An
    action's exit status is data, so a non-zero result is raised as a
    ``CommandError`` naming the host and the command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    results = await gather_action(hosts, Shell, command=command)
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


async def _link_uv_on_path(entries: list[dict[str, Any]]) -> None:
    """Expose uv and uvx in ``/usr/local/bin`` where the SSH PATH lacks them.

    One unprivileged ``Shell`` action per family group, because each family's
    embedded escalator (``sudo`` or passwordless ``doas -n``) differs. A host
    whose PATH already resolves ``uv`` is a no-op, as is one with no host of
    that family in the inventory.
    """
    for family, command in PATH_LINK_COMMANDS.items():
        group = [entry for entry in entries if entry.get("family") == family]
        if group:
            await _run_shell(group, command)


async def provision_uv(inventory: list[dict[str, Any]]) -> None:
    """Install uv on every host of the three supported families.

    Entries of an unknown family are left alone entirely. Three barriers run in
    order: a ``run`` of :func:`download_uv_installer` stages the script on
    every host, an unprivileged ``Shell`` action executes it where
    ``~/.local/bin/uv`` is absent (:data:`UV_INSTALL_COMMAND`), and
    :func:`_link_uv_on_path` links the binaries into ``/usr/local/bin`` where
    the non-login PATH cannot see them. Returns nothing and prints nothing --
    it is a pure helper; the caller owns the output.

    Each ``run`` drives its deploy to completion over the real SSH transport
    and closes the hosts it opened. An unreachable host raises
    ``HostConnectionError``; a failed download, installer run or symlink step
    raises ``CommandError`` naming the host and the command. The embedded
    ``sudo``/``doas -n`` escalators run inside the shell command, so a rejected
    escalation also surfaces as a ``CommandError`` rather than
    ``PrivilegeError``. With no supported host in the inventory nothing is
    contacted.
    """
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not entries:
        return
    await run(entries, download_uv_installer)
    await _run_shell(entries, UV_INSTALL_COMMAND)
    await _link_uv_on_path(entries)


# The unprivileged teardown in the order the removal procedure prescribes. It
# cleans uv's own data while the binary can still resolve its directories,
# removes uv/uvx from both installer locations, then clears the installer's
# env/profile entries (including the `# uv` / export PATH pair that `uv tool
# update-shell` appends), config directory (including its install receipt),
# cache directory and staged script, and removes empty uv/local-bin parent
# directories. Profile files are rewritten only when a line is actually
# removed, preserving untouched files and symlinked dotfiles. ``set -e``
# reports a genuine failure; the directory lookups and cache clean tolerate a
# failing or older ``uv``, ``rmdir ... || true`` leaves non-empty directories
# alone, and ``rm -f``/``rm -rf`` keep an already-clean host at exit 0.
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

# The reversal of PATH_LINK_COMMANDS, spelled per family the same way (the
# guard loop runs unprivileged, only the ``rm`` self-elevates). Only a symlink
# whose target is uv/uvx under the connecting user's $HOME/.local/bin or
# $HOME/.cargo/bin is removed, so any other link the host owned before
# provisioning survives.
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


async def _unlink_uv(entries: list[dict[str, Any]]) -> None:
    """Remove the provisioner's ``/usr/local/bin`` symlinks, family by family.

    One unprivileged ``Shell`` action per family group mirrors
    :func:`_link_uv_on_path`; each command embeds that family's escalator and
    self-guards on the symlink target.
    """
    for family, command in PATH_LINK_CLEANUP_COMMANDS.items():
        group = [entry for entry in entries if entry.get("family") == family]
        if group:
            await _run_shell(group, command)


async def deprovision_uv(inventory: list[dict[str, Any]]) -> None:
    """Remove uv and its data on every host of the three supported families.

    The mirror of :func:`provision_uv`: unknown families are left alone
    entirely. The unprivileged cleanup action runs first (data before binaries,
    while ``uv`` can still answer ``python dir``/``tool dir``), then the
    family-keyed symlink cleanup reverses the PATH links the provisioner added.
    Same error contract: ``HostConnectionError`` for an unreachable host and
    ``CommandError`` naming the host for a failing shell -- including a
    rejected embedded ``sudo``/``doas -n`` escalator, since it runs inside the
    command rather than through the ``Shell`` action's privilege flag.
    """
    entries = [
        entry for entry in inventory if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not entries:
        return
    await _run_shell(entries, UV_DATA_CLEANUP_COMMAND)
    await _unlink_uv(entries)


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument(
        "-p",
        "--present",
        type=_boolean,
        required=True,
        help="whether uv should be present (True) or absent (False)",
    )
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== Inventory loaded from {inventory_path} ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    action = "provision" if args.present else "deprovision"
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            f"nothing to {action} =="
        )
        return

    print(
        f"== {'Provisioning' if args.present else 'Deprovisioning'} uv on: "
        f"{', '.join(hosts)} =="
    )
    try:
        if args.present:
            await provision_uv(inventory)
        else:
            await deprovision_uv(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if args.present:
        print("== uv ready (uv pip list runs on the host) ==")
    else:
        print("== uv removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
