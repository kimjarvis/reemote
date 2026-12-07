# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Deprovision the rootless Quadlet user after the quadlet examples.

This is a *usage* example, not part of the library. It is the teardown twin of
``provision_quadlet.py``, reversing its two actions on every host::

    loginctl disable-linger admin   # the linger enable
    userdel -r admin                # the account and its /home/admin

Each step is elevated, so the driver prefixes it with the family's escalator --
``sudo`` on Ubuntu and RedHat, ``doas -n`` on Alpine.

``provision_quadlet`` creates the ``admin`` principal with ``server.user``
(``create_home=True``, so ``/home/admin`` came with it) and turns lingering on
with one elevated ``loginctl`` action; nothing else -- no package, no unit
file, no repository. The teardown is the same pair flipped: the linger flag
first (``loginctl disable-linger`` is idempotent on an already-lingering-less
user, and it must run while the account still exists for systemd to find its
row), then one ``server.user`` request with ``present=False`` and
``remove_home=True``, which is fact-gated on the same ``Users`` fact the
creator read -- a host without the account sends nothing. Removing the user
also retires its ``systemd --user`` manager's runtime tree (``/run/user/<uid>``
dies with the last session) and, with it, anything the rootless examples left
under ``~/.config/containers/systemd``: the home flag takes the whole
``/home/admin`` directory, Quadlet units included.

Unlike the sibling helpers there is no package table to key, but the same family
scope applies: provisioning only ran on the families that boot systemd -- an
OpenRC host has no ``loginctl`` to flip and the quadlet examples never created
the account there -- so the teardown reverses the two steps over exactly those
entries and contacts nothing else. What the family decides within them is only
*how* each step is elevated, taken from the escalator table the provisioner
exports rather than a second copy of it.

The module is runnable on its own::

    uv run python examples/modules/quadlet/deprovision_quadlet.py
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
    gather_action,
    op,
    run,
    server,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_quadlet import QUADLET_USER, elevated, is_systemd_entry, privilege_kwargs

# The mirror of the provisioner's LINGER_COMMAND with loginctl's verb flipped,
# wrapped in an ``id`` guard so a host where the account was never created (or
# is already gone) answers exit 0 having changed nothing -- loginctl on a
# unknown user would raise. Disabling a lingering-less user is a no-op.
LINGER_DISABLE_COMMAND = (
    f"sh -c 'if id {QUADLET_USER} >/dev/null 2>&1; then "
    f"loginctl disable-linger {QUADLET_USER}; fi'"
)


def remove_admin_user(host: Host) -> Generator[OperationRequest]:
    """Delete the ``admin`` account with its home (fact-gated on ``Users``)."""
    yield op(
        server.user,
        name="Remove the quadlet admin user",
        user=QUADLET_USER,
        present=False,
        remove_home=True,
        **privilege_kwargs(host.family),
    )


async def deprovision_quadlet(inventory: list[dict[str, Any]]) -> None:
    """Disable the admin linger, then remove the account and home.

    The mirror of ``provision_quadlet`` in reverse order: the action that
    names the user runs while the user still exists, over the systemd entries
    only (see :func:`is_systemd_entry` -- ``loginctl`` is absent on an OpenRC
    host). Within those, the action fans out one batch per OS family, because the
    escalator comes from the static family and a sudo-less Alpine cannot honor
    the ``sudo`` the other families use. Same error contract:
    ``HostConnectionError`` / ``PrivilegeError`` for transport and escalation
    failures, ``CommandError`` naming the host for a failing loginctl or userdel,
    with the command spelled as that family's tool renders it.
    """
    entries = [entry for entry in inventory if is_systemd_entry(entry)]
    if not entries:
        return

    by_family: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_family.setdefault(entry["family"], []).append(entry)
    for family, group in by_family.items():
        hosts = [Host.from_inventory(entry) for entry in group]
        try:
            results = await gather_action(
                hosts,
                Shell,
                command=LINGER_DISABLE_COMMAND,
                **privilege_kwargs(family),
            )
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for name, result in results.items():
            if result["exit_status"] != 0:
                raise CommandError(
                    name,
                    elevated(LINGER_DISABLE_COMMAND, family),
                    result["exit_status"],
                    result["stderr"],
                )

    await run(entries, remove_admin_user)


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

    skipped = [entry["host"] for entry in inventory if not is_systemd_entry(entry)]
    if skipped:
        print("== Skipped (not a systemd family): " + ", ".join(skipped) + " ==")
    if all(not is_systemd_entry(entry) for entry in inventory):
        print("\n== No systemd host in the inventory; nothing to deprovision ==")
        return

    print(f"== Deprovisioning the '{QUADLET_USER}' quadlet user (deprovision_quadlet.py) ==")
    try:
        await deprovision_quadlet(inventory)
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print(f"== '{QUADLET_USER}' removed (host back to its pre-provision state) ==")


if __name__ == "__main__":
    asyncio.run(main())
