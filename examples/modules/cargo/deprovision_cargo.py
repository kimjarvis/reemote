# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the cargo toolchain on the demo hosts after the cargo examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_cargo.py`` and reverses exactly the actions that helper performs::

    sudo apt-get purge -y rustup cargo gcc          # Ubuntu (whichever deb route ran)
    sh -c 'if [ -d "$HOME/.rustup" ]; ... rm -rf ... # the Ubuntu toolchain trees
    sudo dnf -y remove cargo gcc                      # RedHat
    doas apk delete cargo gcc musl-dev                # Alpine

Each family's package step is one ``*.packages`` request with ``present=False``
(``purge=True`` on apt), fact-gated on the same installed-packages fact the
installer rode, so a name the host never had plans no change. That gating is
what lets the Ubuntu request name both of that family's release routes at once
-- the ``rustup`` deb from 24.04 up and the plain ``cargo`` deb below it (see
``provision_cargo.py``) -- without either host seeing a spurious removal. The Ubuntu
package alone is not the whole provision: the helper also ran two *unprivileged*
``rustup`` commands whose state lives in the login user's home
(``~/.rustup/settings.toml`` and the ``stable`` toolchain, plus the ``~/.cargo``
proxy tree). No deb removal touches those, so the Ubuntu teardown follows the
purge with one guarded, unprivileged ``Shell`` action that deletes exactly
those two directories when present -- the mirror of what the two provisioning
commands created.

The module is runnable on its own::

    uv run python examples/modules/cargo/deprovision_cargo.py
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    Shell,
    apk,
    apt,
    dnf,
    gather_action,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_cargo import (
    ALPINE_CARGO_PACKAGES,
    REDHAT_CARGO_PACKAGES,
    UBUNTU_ARCHIVE_CARGO_PACKAGES,
    UBUNTU_CARGO_PACKAGES,
)

# Both Ubuntu release routes' names in one purge: whichever deb the provisioner
# installed is removed and the other is a fact-gated no-op. dict.fromkeys
# deduplicates the shared ``gcc`` while keeping the tuple hashable.
UBUNTU_PURGE_PACKAGES = tuple(
    dict.fromkeys((*UBUNTU_CARGO_PACKAGES, *UBUNTU_ARCHIVE_CARGO_PACKAGES))
)

# Deletes the trees the two unprivileged provisioning ``rustup`` commands
# wrote: the per-user toolchain state (``SELF_UPDATE_COMMAND``,
# ``DEFAULT_TOOLCHAIN_COMMAND``) and the cargo home the proxies manage.
# Guarded on existence and unprivileged, matching how they were created; a
# host whose user never ran rustup sends a no-op.
TOOLCHAIN_CLEANUP_COMMAND = (
    "sh -c 'for d in \"$HOME/.rustup\" \"$HOME/.cargo\"; do "
    "if [ -d \"$d\" ]; then rm -rf \"$d\"; fi; done'"
)


async def _deprovision_ubuntu(entries: list[dict[str, Any]]) -> None:
    """Ubuntu: purge whichever cargo debs the route installed, then the rustup trees."""

    def purge_cargo(host: Host):
        yield op(
            apt.packages,
            name="Remove rustup, cargo and gcc",
            packages=UBUNTU_PURGE_PACKAGES,
            present=False,
            purge=True,
            sudo=True,
        )

    await run(entries, purge_cargo)
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(hosts, Shell, command=TOOLCHAIN_CLEANUP_COMMAND)
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, TOOLCHAIN_CLEANUP_COMMAND, result["exit_status"], result["stderr"])


async def _deprovision_redhat(entries: list[dict[str, Any]]) -> None:
    """RedHat: remove the ``cargo``/``gcc`` RPMs (one fact-gated request)."""

    def remove_cargo(host: Host):
        yield op(
            dnf.packages,
            name="Remove cargo and gcc",
            packages=REDHAT_CARGO_PACKAGES,
            present=False,
            sudo=True,
        )

    await run(entries, remove_cargo)


async def _deprovision_alpine(entries: list[dict[str, Any]]) -> None:
    """Alpine: delete the ``cargo``/``gcc``/``musl-dev`` apks with ``doas``."""

    def remove_cargo(host: Host):
        yield op(
            apk.packages,
            name="Remove cargo, gcc and musl-dev",
            packages=ALPINE_CARGO_PACKAGES,
            present=False,
            doas=True,
        )

    await run(entries, remove_cargo)


# Each family's teardown step, keyed exactly like provision_cargo's table; the
# Ubuntu entry carries the extra shell cleanup its provisioning needed.
DEPROVISIONERS: dict[str, Any] = {
    "Ubuntu": _deprovision_ubuntu,
    "RedHat": _deprovision_redhat,
    "Alpine": _deprovision_alpine,
}


async def deprovision_cargo(inventory: list[dict[str, Any]]) -> None:
    """Remove the cargo toolchain on every supported inventory host.

    The mirror of ``provision_cargo``: group by ``family``, ``run`` that
    family's removal step, leave unknown families alone. Same error contract:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing transaction or
    cleanup shell.
    """
    for family, step in DEPROVISIONERS.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await step(entries)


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
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to deprovision =="
        )
        return

    print(f"== Deprovisioning cargo on: {', '.join(hosts)} ==")
    try:
        await deprovision_cargo(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== cargo removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
