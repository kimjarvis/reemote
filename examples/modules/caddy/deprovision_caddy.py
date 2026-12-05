# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision Caddy after the caddy directory's examples.

This is a *usage* example, not part of the library. The directory installs
Caddy through ``caddy.packages`` -- apt on the Debian host, dnf on the
Enterprise Linux one, which is where issue #107's ``caddy`` residue sits --
and ``deploy_caddy.py`` additionally wires up the Cloudsmith APT repository
and writes ``/etc/caddy/Caddyfile``::

    sudo systemctl stop caddy && sudo systemctl disable caddy
    sudo apt-get purge -y caddy      # Ubuntu (the family deploy_caddy runs)
    sudo dnf -y remove caddy         # RedHat (what caddy_packages.py installed)
    sudo rm /etc/apt/sources.list.d/caddy-stable.list        # Ubuntu only
    sudo rm /etc/apt/keyrings/caddy-stable.gpg               # Ubuntu only

Three barriers, each fact-gated so a host of the other family (or a re-run
after teardown) sends nothing. First ``systemd.service`` down-and-disables
``caddy`` while the unit file the package owns still exists -- both families
run systemd and both got a ``caddy.service`` from their package. Then
``caddy.packages`` with ``present=False``, which keys the host's own manager
(the operation raises ``ValueError`` on any other family, so Alpine is excluded
from every barrier; its examples never installed anything). The package removal
also takes the owned ``/etc/caddy/Caddyfile`` the deploy validated and
installed, so no separate file request names it. Last, on Ubuntu only,
``apt.repo`` with ``present=False`` and the deploy's exact ``src`` line drops
the repository from ``/etc/apt/sources.list.d/caddy-stable.list``, and one
``files.file`` with ``present=False`` deletes the ``caddy-stable.gpg`` keyring
the article flow's ``apt.key`` names -- guarded by the ``File`` fact, so a host
that only ever ran ``deploy_caddy.py``'s keyless variant simply plans no-op.

The module is runnable on its own::

    uv run python examples/modules/caddy/deprovision_caddy.py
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
    apt,
    caddy,
    files,
    op,
    run,
    systemd,
    validate_inventory,
)

# The APT artifacts deploy_caddy.py writes, repeated here as teardown inputs
# (the example keeps them inline in its deploy, with no module constants to
# share). The repo line must match the install character for character:
# ``apt.repo`` identifies a repository by its parsed ``src``, not its file.
CADDY_REPO_SRC = (
    "deb https://dl.cloudsmith.io/public/caddy/stable/deb/debian any-version main"
)
CADDY_REPO_FILENAME = "caddy-stable"
CADDY_KEYRING_PATH = "/etc/apt/keyrings/caddy-stable.gpg"


def stop_caddy(host: Host) -> Generator[OperationRequest]:
    """Stop and disable ``caddy.service`` (fact-gated on the unit state)."""
    yield op(
        systemd.service,
        name="Stop and disable caddy",
        service="caddy",
        running=False,
        enabled=False,
        sudo=True,
    )


def uninstall_caddy(host: Host) -> Generator[OperationRequest]:
    """Remove the ``caddy`` package through the host's own manager."""
    yield op(
        caddy.packages,
        name="Remove Caddy",
        present=False,
        sudo=True,
    )


def remove_apt_repo(host: Host) -> Generator[OperationRequest]:
    """Ubuntu: drop the Cloudsmith line and any keyring staged beside it.

    ``apt.repo`` with ``present=False`` removes the line from the one file
    ``filename`` scopes it to; the keyring is not package payload on either
    family, so only this ``files.file`` request takes it back -- absent, it
    plans no change.
    """
    yield op(
        apt.repo,
        name="Remove the Caddy APT repository",
        src=CADDY_REPO_SRC,
        filename=CADDY_REPO_FILENAME,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the Caddy signing keyring",
        path=CADDY_KEYRING_PATH,
        present=False,
        sudo=True,
    )


# Family teardown deploys. The unit and package barriers run on both families
# (the same two deploys each); the APT repository teardown is Ubuntu's alone.
UNIT_STOPPERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": stop_caddy,
    "RedHat": stop_caddy,
}
PACKAGE_REMOVERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": uninstall_caddy,
    "RedHat": uninstall_caddy,
}
REPO_REMOVERS: dict[str, Callable[[Host], Generator[OperationRequest]]] = {
    "Ubuntu": remove_apt_repo,
}


async def deprovision_caddy(inventory: list[dict[str, Any]]) -> None:
    """Tear Caddy back down: unit, package, then the Ubuntu repository.

    Same error contract as the directory's examples:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing systemctl,
    package transaction or sources rewrite.
    """
    for tables in (UNIT_STOPPERS, PACKAGE_REMOVERS, REPO_REMOVERS):
        for family, deploy in tables.items():
            entries = [entry for entry in inventory if entry.get("family") == family]
            if entries:
                await run(entries, deploy)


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

    families = set(UNIT_STOPPERS)
    hosts = [
        entry["host"] for entry in inventory if entry.get("family") in families
    ]
    if not hosts:
        print("\n== No host in the 'Ubuntu' or 'RedHat' family; nothing to deprovision ==")
        return

    print(f"== Deprovisioning caddy on: {', '.join(hosts)} ==")
    try:
        await deprovision_caddy(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== caddy removed (host back to its pre-sweep state) ==")


if __name__ == "__main__":
    asyncio.run(main())
