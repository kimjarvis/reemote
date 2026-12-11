# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision pnpm (and its Node.js carrier) after the pnpm examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_pnpm.py``, walking its five barriers back in the opposite order::

    pnpm config delete global-bin-dir     # the user's ~/.npmrc entry
    sudo rm -rf /opt/demo-pnpm-app        # the staged project
    command -v npm || true                # is there a client to ride
    sudo npm uninstall -g pnpm            # the global client
    sudo apt-get purge -y nodejs npm      # what provision_npm installed first
    sudo dnf -y remove nodejs npm         # (RedHat spelling of the same)
    sudo rm -f /usr/sbin/pnpm             # the PATH wrapper

``provision_pnpm`` starts by awaiting ``provision_npm`` -- Node.js and the npm
client are part of this directory's provisioning -- so they are part of its
teardown too. That is a claim about *this* directory's footprint, not about the
sweep walk: every directory is torn down at its own boundary, so
``deprovision_npm.py`` has already run by the time this one does, and whether
these packages are still installed is a question the host answers rather than
one the walk order settles. Hence the ``command -v npm`` read ahead of the
uninstall step: ``npm.packages`` shells out to ``npm ls -g --depth=0 --json``, so
on a host that never received the client -- an earlier provisioning that failed
there -- the request exits 127 and aborts the teardown halfway, stranding the
``/opt/demo-pnpm-app`` tree and the ``/usr/sbin/pnpm`` wrapper on every host that
*did* get the stack. The two steps that need npm, the global uninstall and the
family package removal it rode, therefore run only where the read found it; a
host without the client converges as a no-op. The other three steps run on every
eligible host, because none of them needs npm and each is guarded on its own
subject existing. The steps run in dependency order: the ``~/.npmrc`` setting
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
    Which,
    apt,
    dnf,
    files,
    gather_action,
    gather_fact,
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


async def _hosts_with_npm(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only the entries whose host can still run ``npm``.

    ``Which("npm")`` is the same presence read the provisioners use: it shells
    ``command -v npm || true`` unprivileged and reads ``None`` for an unavailable
    name. A host that never got the client has nothing to uninstall *through*, so
    it is dropped from the two steps that need it and printed, which is what makes
    a re-run of this script report "already clean" instead of exiting 127.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        found = await gather_fact(hosts, Which, "npm")
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    present = [entry for entry in entries if found.get(entry["host"])]
    missing = sorted(entry["host"] for entry in entries if not found.get(entry["host"]))
    if missing:
        print("== Skipped (no npm to uninstall through): " + ", ".join(missing) + " ==")
    return present


async def deprovision_pnpm(inventory: list[dict[str, Any]]) -> None:
    """Tear the pnpm stack back down on the Ubuntu and RedHat hosts.

    The mirror of ``provision_pnpm`` in reverse: un-set the user config, remove
    the staged project, uninstall the client, then each family's Node.js
    package removal, ending with the guarded wrapper cleanup. Other families
    are never contacted. Only the npm-dependent middle two steps are narrowed to
    the hosts where ``Which("npm")`` found a client; the config, project and
    wrapper steps need no npm and run everywhere. Same error contract as the
    provisioner.
    """
    eligible = [entry for entry in inventory if entry.get("family") in DEPROVISIONERS]
    if not eligible:
        return

    await _run_shell(eligible, GLOBAL_BIN_UNSET_COMMAND)
    await run(eligible, remove_project)

    # The presence read belongs to the uninstall step alone: the tree and the
    # wrapper still need taking back on a host that has no npm.
    npm_entries = await _hosts_with_npm(eligible)
    if npm_entries:
        await run(npm_entries, uninstall_pnpm)

    for family, deploy in DEPROVISIONERS.items():
        entries = [entry for entry in npm_entries if entry.get("family") == family]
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
