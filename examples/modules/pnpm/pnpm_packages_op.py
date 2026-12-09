# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and remove global pnpm packages with ``pnpm.packages``.

The example reads ``inventory.json``, provisions Node.js/npm/pnpm on the Ubuntu
and RedHat hosts, prints a dry-run plan, and applies a self-restoring install /
remove cycle. Real ``Host`` objects connect over SSH; the pytest suite never
runs this script.

``pnpm.packages`` reads ``PnpmPackages`` and installs only missing names or
versions that do not satisfy an exact pin. Reemote's ``<pkg>=<version>`` spelling
is translated to pnpm's native ``<pkg>@<version>`` token. ``latest=True`` updates
installed, unpinned packages on every run because the fact has no registry
version to compare. Removal is version-aware but sends bare package names.

Both requests repeat to demonstrate idempotence: prepare plans from the initial
state, while apply recreates its fact cache per lockstep step. The second install
and second removal therefore report no change. Removing the packages again leaves
the shared demo hosts as they were found, unless a package was already installed.

No request is elevated, because pnpm itself refuses an elevated global write
(``ERR_PNPM_SUDO_NOT_SUPPORTED``): its global tree lives in the invoking user's
home directory and needs no root, so ``sudo=True`` would abort the transaction
while the unprivileged ``PnpmPackages`` read addresses exactly the tree the write
touches. Every request does carry an ``env`` ``PATH``, read from the host by
``pnpm_global_path`` before the deploy: pnpm rechecks, on each ``--global add``,
that the directory it links executables into is on ``PATH``, and on the Ubuntu
demo hosts the provisioner's fallback (``~/.local/bin``) is exported only by a
login shell the transport never starts. The value is resolved control-side, so the
deploy itself stays branch-free and the plan and apply sequences match. Alpine is
skipped because the shared npm provisioner has no Alpine implementation; the
provisioner additionally gates out Ubuntu 22.04, whose archive Node cannot run
pnpm's installer, and the example drops that host with a ``== Skipped`` line
before planning anything.

Run it with::

    uv run python examples/modules/pnpm/pnpm_packages_op.py
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    op,
    pnpm,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_pnpm import drop_blocked, pnpm_global_path, provision_pnpm

PACKAGES = ("typescript=5.4.5", "cowsay")


def is_ubuntu_or_redhat(host: Host) -> bool:
    """Limit the deploy to the families the shared provisioner supports."""
    return host.family in ("Ubuntu", "RedHat")


def make_deploy(
    paths: dict[str, str],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Bind the per-host ``PATH`` read to a deploy of the write cycle below.

    ``env`` is a request meta-parameter rather than an operation argument, so the
    four requests differ only in the text of the ``PATH`` the remote ``env`` prefix
    carries. Building the deploy from a map resolved before it runs keeps the
    generator branch-free: every host yields the same four requests in the same
    order, which is what the prepare/apply determinism rule asks for.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        """Install twice, then remove twice, without branching on host state."""
        env = {"PATH": paths[host.name]} if host.name in paths else None
        yield op(
            pnpm.packages,
            name="Install pnpm packages",
            packages=PACKAGES,
            env=env,
            when=is_ubuntu_or_redhat,
        )
        yield op(
            pnpm.packages,
            name="Repeat install (no-op)",
            packages=PACKAGES,
            env=env,
            when=is_ubuntu_or_redhat,
        )
        yield op(
            pnpm.packages,
            name="Remove pnpm packages",
            packages=PACKAGES,
            present=False,
            env=env,
            when=is_ubuntu_or_redhat,
        )
        yield op(
            pnpm.packages,
            name="Repeat removal (no-op)",
            packages=PACKAGES,
            present=False,
            env=env,
            when=is_ubuntu_or_redhat,
        )

    return deploy


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        blocked = await provision_pnpm(inventory)
        inventory = drop_blocked(inventory, blocked)
        paths = await pnpm_global_path(inventory)
        print("== PATH carried by the global write ==")
        for entry in inventory:
            print(f"{entry['host']}: {paths.get(entry['host'], '<session PATH>')}")
        plans, _report, _hosts = await run(inventory, make_deploy(paths), dry=True)
        print("== Plan ==")
        print(format_plan(plans))
        _plans, report, _hosts = await run(inventory, make_deploy(paths))
        assert report is not None
        print("== Run log ==")
        print(format_log(report))
    except (OSError, json.JSONDecodeError, InventoryError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
