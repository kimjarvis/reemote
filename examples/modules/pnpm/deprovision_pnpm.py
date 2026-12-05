# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision pnpm (and its Node.js carrier) after the pnpm examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_pnpm.py``, walking its five barriers back in the opposite order::

    pnpm config delete global-bin-dir     # the user's ~/.npmrc entry
    sudo rm -rf /opt/demo-pnpm-app        # the staged project
    sudo npm uninstall -g pnpm            # the global client
    sudo apt-get purge -y nodejs npm      # what provision_npm installed first
    sudo dnf -y remove nodejs npm         # (RedHat spelling of the same)
    sudo rm -f /usr/sbin/pnpm             # the PATH wrapper

``provision_pnpm`` starts by awaiting ``provision_npm`` -- Node.js and the npm
client are part of this directory's provisioning -- so they are part of its
teardown too: no later module directory needs them (npm sorts before pnpm in
the sweep walk). The steps run in dependency order: the ``~/.npmrc`` setting
goes first because deleting it needs the ``pnpm`` binary, and is guarded on
its existing; then one ``files.directory`` request with ``present=False``
takes back the whole ``/opt/demo-pnpm-app`` tree (manifest, lockfile and
``node_modules`` alike, all created under provisioning); then one
``npm.packages`` request with ``present=False, global_=True`` uninstalls the
client while npm still exists; then the family's package removal, over the
union of the runtime and client names -- the same fact-gated no-op logic as
``deprovision_npm``; and last the guarded elevated action deleting the
``/usr/sbin/pnpm`` wrapper the PATH step wrote. Alpine is never contacted: no
``PNPM_FAMILIES`` entry there either.

The module is runnable on its own::

    uv run python examples/modules/pnpm/deprovision_pnpm.py
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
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
    apt,
    dnf,
    files,
    gather_action,
    npm,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_pnpm import PNPM_PACKAGES, PROJECT_DIRECTORY

# The runtime and client provision_npm installs ahead of pnpm itself. Named
# here as the union of its Ubuntu (two steps) and RedHat (one step) install
# sets; removing a name the host never had is a fact-gated no-op.
NODEJS_PACKAGES = ("nodejs", "npm")

# The user's own ``global-bin-dir`` setting, guarded on pnpm being resolvable:
# without the binary there is no config to delete, and a bare ``pnpm config
# delete`` of an unset key exits non-zero.
GLOBAL_BIN_UNSET_COMMAND = (
    "sh -c 'command -v pnpm >/dev/null 2>&1 || exit 0; "
    "value=\"$(pnpm config get global-bin-dir)\"; "
    "if [ -n \"$value\" ] && [ \"$value\" != \"undefined\" ]; then "
    "pnpm config delete global-bin-dir; fi'"
)

# The PATH wrapper PNPM_PATH_COMMAND wrote, guarded on existing; not package
# payload, so only this action takes it back.
WRAPPER_CLEANUP_COMMAND = (
    "sh -c 'if [ -x /usr/sbin/pnpm ]; then rm -f /usr/sbin/pnpm; fi'"
)


def remove_project(host: Host) -> Generator[OperationRequest]:
    """Delete the staged demo project directory tree (fact-gated)."""
    yield op(
        files.directory,
        name="Remove the demo pnpm project",
        path=PROJECT_DIRECTORY,
        present=False,
        sudo=True,
    )


def uninstall_pnpm(host: Host) -> Generator[OperationRequest]:
    """Uninstall the global pnpm client through npm, while npm still exists."""
    yield op(
        npm.packages,
        name="Remove pnpm",
        packages=PNPM_PACKAGES,
        global_=True,
        present=False,
        sudo=True,
    )


def remove_nodejs_apt(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: purge the runtime and client debs provision_npm installed."""
    yield op(
        apt.packages,
        name="Remove nodejs and npm",
        packages=NODEJS_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_nodejs_dnf(host: Host) -> Generator[OperationRequest]:
    """RedHat: remove the runtime and client RPMs in one transaction."""
    yield op(
        dnf.packages,
        name="Remove nodejs and npm",
        packages=NODEJS_PACKAGES,
        present=False,
        sudo=True,
    )


# Family package teardowns covering everything the directory provisions: pnpm
# rode npm, npm rode these packages.
DEPROVISIONERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_nodejs_apt,
    "RedHat": remove_nodejs_dnf,
}


async def _run_shell(
    entries: list[dict[str, Any]], command: str, *, sudo: bool = False
) -> None:
    """Fan one ``Shell`` command out over ``entries`` and check its exit."""
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=sudo)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            prefix = "sudo " if sudo else ""
            raise CommandError(name, f"{prefix}{command}", result["exit_status"], result["stderr"])


async def deprovision_pnpm(inventory: list[dict[str, Any]]) -> None:
    """Tear the pnpm stack back down on the Ubuntu and RedHat hosts.

    The mirror of ``provision_pnpm`` in reverse: un-set the user config, remove
    the staged project, uninstall the client, then each family's Node.js
    package removal, ending with the guarded wrapper cleanup. Other families
    are never contacted. Same error contract as the provisioner.
    """
    eligible = [entry for entry in inventory if entry.get("family") in DEPROVISIONERS]
    if not eligible:
        return

    await _run_shell(eligible, GLOBAL_BIN_UNSET_COMMAND)
    await run(eligible, remove_project)
    await run(eligible, uninstall_pnpm)

    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)

    await _run_shell(eligible, WRAPPER_CLEANUP_COMMAND, sudo=True)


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
        if entry.get("family") in DEPROVISIONERS
    ]
    if not hosts:
        print("\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to deprovision ==")
        return

    print(f"== Deprovisioning pnpm on: {', '.join(hosts)} ==")
    try:
        await deprovision_pnpm(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== pnpm removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
