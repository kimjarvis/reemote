# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the download artifacts the files directory's examples leave.

This is a *usage* example, not part of the library. Most scripts here are
self-reversing -- ``files_move`` moves its file back, ``dnf_rpm``-style
examples end on a ``present=False`` request -- but ``files_download_url.py`` ends
on its downloads, and those two Docker CE artifacts are the ``docker-ce``
repo-file residue of issue #107::

    sudo rm -f /etc/reemote-download-demo/docker-ce.repo
    sudo rm -f /etc/reemote-download-demo/RPM-GPG-KEY-DOCKER
    sudo rmdir /etc/reemote-download-demo        # (rm -rf; only ours exists)

The reversal is one branch-free deploy: two ``files.file`` requests with
``present=False`` for the downloaded repo file and key, then a
``files.directory`` request with ``present=False`` for the demo directory the
``files.download_url`` parent-creation brought with them -- nothing else lives
under it. Every request is fact-gated (``File``, ``Directory``), so a host where the example never ran -- or a teardown re-run
-- sends no command. All three families run it, because ``files_download_url.py``
does: the deploy's escalator is the example's own ``BECOME_METHODS`` choice
(``doas`` on the sudo-less Alpine host, ``sudo`` elsewhere), a static
``host.family`` read, so both phases of one run plan the identical request.

The module is runnable on its own::

    uv run python examples/modules/files/deprovision_files.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path, PurePosixPath
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    files,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from files_download_url import KEY_DEST, REPO_DEST

# The demo directory both downloads were staged into -- the parent of the
# example's own destination paths, and the directory its setup installed.
DEMO_DIRECTORY = str(PurePosixPath(REPO_DEST).parent)

# The example's family-to-escalator table, re-read here rather than imported:
# it is a one-line static decision, and this file must not depend on anything
# beyond the two paths the teardown actually needs.
DOAS_FAMILY = "Alpine"


def remove_download_artifacts(host: Host) -> Generator[OperationRequest]:
    """Delete the two Docker CE downloads, then the demo directory.

    Files before directory: ``files.directory`` with ``present=False`` would
    take the tree recursively anyway, but naming the files keeps the report in
    the operations that match the downloads one for one. Elevation follows the
    host's family -- ``/etc`` is root-owned everywhere, and the Alpine demo
    host has no ``sudo``.
    """
    doas = host.family == DOAS_FAMILY
    for path in (REPO_DEST, KEY_DEST):
        yield op(
            files.file,
            name=f"Remove {path}",
            path=path,
            present=False,
            sudo=not doas,
            doas=doas,
        )
    yield op(
        files.directory,
        name=f"Remove {DEMO_DIRECTORY}",
        path=DEMO_DIRECTORY,
        present=False,
        sudo=not doas,
        doas=doas,
    )


async def deprovision_files(inventory: list[dict[str, Any]]) -> None:
    """Run the artifact removal over every inventory family.

    Same error contract as the directory's examples: typed
    ``HostConnectionError`` / ``PrivilegeError`` / ``CommandError``; no family
    table because every family runs the examples this reverses.
    """
    if not inventory:
        return
    await run(inventory, remove_download_artifacts)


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

    if not inventory:
        print("\n== No host in the inventory; nothing to deprovision ==")
        return

    print("== Deprovisioning the files directory's residue (deprovision_files.py) ==")
    try:
        await deprovision_files(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== files residue removed (host back to its pre-sweep state) ==")


if __name__ == "__main__":
    asyncio.run(main())
