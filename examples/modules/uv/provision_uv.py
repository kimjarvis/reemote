# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Provision the uv package manager on the demo hosts before the uv examples run.

This is a *usage* example, not part of the library. It is the shared
prerequisite step for every script in this directory: the reemote ``uv`` module
drives the ``uv`` tool and deliberately does not install it, and the module drops
pyinfra's ``requires_command`` gating, so -- because each fact command is bare
(or, for ``Info`` and ``Pythons``, a chain anchored on a ``uv`` command) -- a
host without uv exits 127 and the gather raises ``CommandNotFoundError``. The
module reports a missing tool as an error on purpose; this helper makes the
error go away by installing the tool, so the examples demonstrate the real
``uv pip list --format json`` reading path.

Provisioning is the reemote equivalent of Astral's official standalone
installer, which works across Ubuntu, Enterprise Linux, Alpine and most Linux
distros::

    curl -LsSf https://astral.sh/uv/install.sh | sh

The helper splits that pipeline across the two reemote halves. First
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

The module is importable (``from provision_uv import provision_uv``) and also
runnable on its own to provision the hosts without running an example::

    uv run python examples/modules/uv/provision_uv.py

The basename is deliberately ``provision_uv.py`` rather than ``install.py``
or ``provision.py``: the flatpak, gem, lxd, go, cargo, rustup and server
example directories already own those module names, and the offline example
harness imports every example in one process, where a reused basename would
resolve ``from ... import`` against the wrong directory's cached helper.
"""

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
# second example run (each script awaits ``provision_uv``) is a no-op.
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

    The shared prerequisite the uv examples await before their own logic.
    Entries of an unknown family are left alone entirely. Three barriers run in
    order: a ``run`` of :func:`download_uv_installer` stages the script on
    every host, an unprivileged ``Shell`` action executes it where
    ``~/.local/bin/uv`` is absent (:data:`UV_INSTALL_COMMAND`), and
    :func:`_link_uv_on_path` links the binaries into ``/usr/local/bin`` where
    the non-login PATH cannot see them. Returns nothing and prints nothing --
    it is a pure helper; the caller (an example's ``main`` or this module's)
    owns the output.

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


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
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
            "nothing to provision =="
        )
        return

    print(f"== Provisioning uv on: {', '.join(hosts)} ==")
    try:
        await provision_uv(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== uv ready (uv pip list runs on the host) ==")


if __name__ == "__main__":
    asyncio.run(main())
