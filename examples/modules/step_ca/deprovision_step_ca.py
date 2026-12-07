# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the Smallstep binaries after the step_ca examples have run.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_step_ca.py``: it reverses exactly the actions that helper performs,
returning a host to the state it had before provisioning. The live sweep calls
it once per host after every script in ``examples/modules/step_ca/`` has
finished; no step_ca example imports or awaits it.

Deprovisioning is the reemote equivalent of::

    sudo sh -c 'unlink /usr/local/bin/step; unlink /usr/local/bin/step-ca; true'

There is no package to remove -- Smallstep ships ``step`` and ``step-ca`` as
release assets that ``step_ca.install_binaries`` links into ``/usr/local/bin``
-- so one elevated ``Shell`` action unlinks exactly those two paths. Each
``unlink`` succeeds only when the entry exists, and the trailing ``true`` keeps
the whole step a no-op on a host where it was never provisioned; nothing else
under ``/usr/local`` is touched.

The command carries its own ``sh -c`` so the compound body lands inside one
escalation, spelled per family: ``sudo`` on Ubuntu and RedHat, passwordless
``doas`` on Alpine, which ships no ``sudo``. What the examples themselves
produced -- the ``step`` service account, the directories and key material
under ``/etc/step-ca``, the systemd unit -- is deliberately *not* removed:
those are the operations' own artifacts with their own removal paths, not
provisioning seeds, so the boundary teardown only reverses what
``provision_step_ca`` did.

The module is runnable on its own::

    uv run python examples/modules/step_ca/deprovision_step_ca.py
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
    gather_action,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_step_ca import BIN_DIR

# The unseed of the two linked binaries, mirroring the install's privilege:
# elevated, because ``step_ca.install_binaries`` wrote into the root-owned
# ``/usr/local/bin``. ``unlink`` touches exactly one named entry and fails
# when it is absent, so the guarded body removes nothing the provisioner did
# not put there and stays a no-op on a never-provisioned host.
BINARIES_CLEANUP_COMMAND = (
    f"sh -c 'unlink {BIN_DIR}/step 2>/dev/null; "
    f"unlink {BIN_DIR}/step-ca 2>/dev/null; true'"
)

# The family each teardown step belongs to also decides the escalator: the two
# sudo families share one shape, Alpine gets ``doas``.
_ESCALATED_FAMILIES = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}


async def _run_shell(
    entries: list[dict[str, Any]], command: str, *, doas: bool
) -> None:
    """Fan one elevated ``Shell`` command out over ``entries`` and check it.

    The cleanup is elevated, mirroring the install: it removes root-owned
    binaries under ``/usr/local/bin``. The command carries its own ``sh -c`` so
    the whole compound body lands inside one escalation; ``doas`` selects the
    Alpine escalator and ``sudo`` the Ubuntu/RedHat one. Fresh ``Host`` objects
    are built and closed here, mirroring the other deprovisioners; a non-zero
    exit is raised as a ``CommandError`` naming the host and the command.
    """
    hosts = [Host.from_inventory(entry) for entry in entries]
    try:
        results = await gather_action(
            hosts, Shell, command=command, sudo=not doas, doas=doas
        )
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(name, command, result["exit_status"], result["stderr"])


async def deprovision_step_ca(inventory: list[dict[str, Any]]) -> None:
    """Unlink the Smallstep binaries per family, the mirror of ``provision_step_ca``.

    Group by ``family``, then one elevated guarded ``Shell`` pass unlinks
    exactly the two paths the provisioner linked; an entry of an unknown family
    is left alone. Same error contract -- unreachable hosts and rejected
    escalations raise ``HostConnectionError`` / ``PrivilegeError``, a failing
    shell raises ``CommandError`` naming the host.
    """
    for family, escalator in _ESCALATED_FAMILIES.items():
        entries = [entry for entry in inventory if entry.get("family") == family]
        if entries:
            await _run_shell(entries, BINARIES_CLEANUP_COMMAND, doas=escalator == "doas")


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
        if entry.get("family") in _ESCALATED_FAMILIES
    ]
    if not hosts:
        print(
            "\n== No host in the 'Ubuntu', 'RedHat' or 'Alpine' family; "
            "nothing to deprovision =="
        )
        return

    print(f"== Deprovisioning the Smallstep binaries on: {', '.join(hosts)} ==")
    try:
        await deprovision_step_ca(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("== Smallstep binaries removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
