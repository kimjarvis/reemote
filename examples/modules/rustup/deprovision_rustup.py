# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision rustup on the demo hosts after the rustup examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_rustup.py``, reversing each family's route back to the same paths
it wrote::

    sudo apt-get purge -y rustup                  # Ubuntu deb (24.04+)
    doas apk delete rustup                        # Alpine apk
    sudo rm -f /usr/local/bin/rustup              # RedHat + older-Ubuntu download,
                                                  #  Alpine link
    sh -c 'rm -rf $HOME/.rustup'                  # the self-update setting, unpriv.

``provision_rustup`` reached the same ``rustup`` command three different ways:
Ubuntu via the deb from 24.04 up and via the RedHat-style static download below
it (issue #121: jammy carries no ``rustup`` deb), Alpine via the apk plus a
``rustup-init`` symlink at
``RUSTUP_BIN``, RedHat via the upstream static installer downloaded to
``RUSTUP_BIN`` itself (EL ships no rustup RPM). Every route also ran the
unprivileged ``rustup set auto-self-update disable``, which creates the login
user's ``~/.rustup/settings.toml``. The teardown therefore undoes the binary
and the per-user setting tree, keeping each route's own privilege level: the
package manager removals elevated (``sudo``/``doas``), the ``RUSTUP_BIN``
file -- wherever it came from -- removed by one guarded elevated ``Shell``
action (``rm -f`` resolves both the symlink and the regular file), and the
``~/.rustup`` tree by one guarded *unprivileged* action, since it belongs to
the connecting user.

The module is runnable on its own::

    uv run python examples/modules/rustup/deprovision_rustup.py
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
    apk,
    apt,
    gather_action,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_rustup import (
    ALPINE_RUSTUP_PACKAGES,
    RUSTUP_BIN,
    UBUNTU_RUSTUP_PACKAGES,
)

# The binary half of the Alpine symlink, the RedHat download and the older-
# Ubuntu download alike; rm -f on a symlink unlinks the link, on a file the
# file. Guarded so a host that never provisioned (no path at all) changes
# nothing -- which is also the state of a 24.04+ Ubuntu host, where the deb
# owns /usr/bin/rustup instead.
BIN_CLEANUP_COMMAND = f"sh -c 'if [ -e {RUSTUP_BIN} ] || [ -L {RUSTUP_BIN} ]; then rm -f {RUSTUP_BIN}; fi'"

# The tree SELF_UPDATE_COMMAND created for the connecting user
# (``~/.rustup/settings.toml``, and any toolchains the examples left under it;
# the same directory provisioning's ``rustup default`` step populates on
# sibling hosts). Unprivileged and guarded, mirroring how it was written.
USER_TREE_CLEANUP_COMMAND = (
    "sh -c 'if [ -d \"$HOME/.rustup\" ]; then rm -rf \"$HOME/.rustup\"; fi'"
)


def remove_rustup_apt(host: Host) -> Generator[OperationRequest]:
    """Purge the rustup deb (one branch-free, fact-gated request)."""
    yield op(
        apt.packages,
        name="Remove rustup",
        packages=UBUNTU_RUSTUP_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


def remove_rustup_apk(host: Host) -> Generator[OperationRequest]:
    """Delete the rustup apk; ``doas`` because Alpine has no ``sudo``."""
    yield op(
        apk.packages,
        name="Remove rustup",
        packages=ALPINE_RUSTUP_PACKAGES,
        present=False,
        doas=True,
    )


# Package-manager families only; RedHat installed no package, its reversal is
# entirely shell-side. The removal sets import the provisioner's own constants,
# so the reversal names exactly the install names.
PACKAGE_REMOVALS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_rustup_apt,
    "Alpine": remove_rustup_apk,
}


async def _run_shell(
    entries: list[dict[str, Any]],
    command: str,
    *,
    sudo: bool = False,
    doas: bool = False,
) -> None:
    """Fan one ``Shell`` command out over ``entries`` and check its exit status.

    Same shape as the provisioner's helper: ``gather_action`` re-connects and
    closes the hosts again; a non-zero exit is raised as a ``CommandError``
    naming the host and the command as sent.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=command, sudo=sudo, doas=doas)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    prefix = "sudo " if sudo else "doas " if doas else ""
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name,
                f"{prefix}{command}",
                result["exit_status"],
                result["stderr"],
            )


async def deprovision_rustup(inventory: list[dict[str, Any]]) -> None:
    """Remove every rustup route's footprint on the supported families.

    Package removals first (Ubuntu deb, Alpine apk), then the guarded
    ``RUSTUP_BIN`` cleanup elevated per family (``doas`` on Alpine, ``sudo`` on
    RedHat and on the Ubuntu hosts whose provisioning downloaded the binary),
    then the unprivileged ``~/.rustup`` tree. Unknown families are never
    contacted. Same error contract as the provisioner.
    """
    for family, deploy in PACKAGE_REMOVALS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await run(entries, deploy)

    alpine = [entry for entry in inventory if entry.get("family") == "Alpine"]
    if alpine:
        await _run_shell(alpine, BIN_CLEANUP_COMMAND, doas=True)

    elevated = [
        entry
        for entry in inventory
        if entry.get("family") in ("RedHat", "Ubuntu")
    ]
    if elevated:
        await _run_shell(elevated, BIN_CLEANUP_COMMAND, sudo=True)

    supported = [
        entry
        for entry in inventory
        if entry.get("family") in {*PACKAGE_REMOVALS, "RedHat"}
    ]
    if supported:
        await _run_shell(supported, USER_TREE_CLEANUP_COMMAND)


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
        if entry.get("family") in {*PACKAGE_REMOVALS, "RedHat"}
    ]
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to deprovision =="
        )
        return

    print(f"== Deprovisioning rustup on: {', '.join(hosts)} ==")
    try:
        await deprovision_rustup(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== rustup removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
