# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision uv on the demo hosts after the uv examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_uv.py``, reversing the user-level install made by Astral's official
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
``~/.config/uv`` (configuration and receipt), the staged installer script, and
the ``. "$HOME/.local/bin/env"`` / ``source ...`` lines the installer appended
to the standard shell profiles. Every command is guarded or ``-f``/``-rf`` so a
host with no uv is a clean no-op.

A second action reverses the provisioner's PATH workaround: the symlink
cleanup is family-keyed like ``provision_uv.PATH_LINK_COMMANDS`` (``sudo`` on
Ubuntu/RedHat, passwordless ``doas -n`` on the sudo-less Alpine image), runs
unprivileged with the escalator embedded, and only removes
``/usr/local/bin/uv`` and ``/usr/local/bin/uvx`` when ``readlink`` shows they
point into a user ``.local/bin`` or ``.cargo/bin`` -- a link the host owned
before provisioning survives. The unprivileged cleanup runs first and the
symlink reversal second, mirroring the teardown; ``readlink`` reads the stored
target, so the link check does not depend on the target still existing.

The module is runnable on its own::

    uv run python examples/modules/uv/deprovision_uv.py
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_uv import SUPPORTED_FAMILIES, UV_INSTALL_SCRIPT, _run_shell

# The unprivileged teardown in the order the removal procedure prescribes. It
# cleans uv's own data while the binary can still resolve its directories,
# removes uv/uvx from both installer locations, then clears the installer's
# env/profile entries, config directory (including its install receipt) and
# staged script. ``set -e`` reports a genuine failure; the directory lookups
# tolerate an older ``uv`` without those subcommands, and ``rm -f``/``rm -rf``
# keep an already-clean host at exit 0.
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
        '    "$uv_bin" cache clean',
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
        f'rm -f "{UV_INSTALL_SCRIPT}"',
        (
            'for rc in "$HOME/.profile" "$HOME/.bashrc" "$HOME/.bash_profile" '
            '"$HOME/.bash_login" "$HOME/.zshrc" "$HOME/.zshenv"; do'
        ),
        '    if [ -f "$rc" ]; then',
        '        sed -i \'/\\.local\\/bin\\/env/d\' "$rc"',
        "    fi",
        "done",
    )
)

# The reversal of provision_uv's PATH_LINK_COMMANDS, spelled per family the
# same way (the guard loop runs unprivileged, only the ``rm`` self-elevates).
# Only a symlink whose target is uv/uvx under a user's .local/bin or .cargo/bin
# is removed, so a link the host owned before provisioning survives.
PATH_LINK_CLEANUP_COMMANDS = {
    family: (
        "rc=0; "
        "for b in uv uvx; do "
        't=$(readlink "/usr/local/bin/$b" 2>/dev/null || true); '
        'case "$t" in '
        "*/.local/bin/$b|*/.cargo/bin/$b) "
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
    ``provision_uv._link_uv_on_path``; each command embeds that family's
    escalator and self-guards on the symlink target.
    """
    for family, command in PATH_LINK_CLEANUP_COMMANDS.items():
        group = [entry for entry in entries if entry.get("family") == family]
        if group:
            await _run_shell(group, command)


async def deprovision_uv(inventory: list[dict[str, Any]]) -> None:
    """Remove uv and its data on every host of the three supported families.

    The mirror of ``provision_uv``: unknown families are left alone entirely.
    The unprivileged cleanup action runs first (data before binaries, while
    ``uv`` can still answer ``python dir``/``tool dir``), then the family-keyed
    symlink cleanup reverses the PATH links the provisioner added. Same error
    contract: ``HostConnectionError`` for an unreachable host and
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


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Inventory loaded from inventory.json ==")
    print(", ".join(entry["host"] for entry in inventory))

    hosts = [
        entry["host"]
        for entry in inventory
        if entry.get("family") in SUPPORTED_FAMILIES
    ]
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to deprovision =="
        )
        return

    print(f"== Deprovisioning uv on: {', '.join(hosts)} ==")
    try:
        await deprovision_uv(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== uv removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
