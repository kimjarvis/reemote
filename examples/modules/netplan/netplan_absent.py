# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: remove a netplan drop-in with ``netplan.absent``.

The script reads and validates ``inventory.json``, builds a branch-free deploy
that stages ``/etc/netplan/99-reemote-absent-demo.yaml``, deletes it and then
asks for the deletion again, and runs reemote's two-phase model over real SSH.
Every request carries ``when=is_netplan_host`` (the ``Ubuntu`` and ``RedHat``
families) and ``sudo=True`` -- deleting under
``/etc`` needs root.

``netplan.absent`` is gated by the same ``NetplanFile`` fact ``config`` writes
against, and it is that fact's elevated tier which makes the gate honest: a
``0600`` root-owned file the login user cannot open is still *seen* (so it gets
removed), while a genuinely missing file yields nothing at all. The removal is a
plain ``rm -f`` -- the spool pattern is for writing, not deleting -- and because
whole-file removal is the operation's only job, there is no ``present`` flag on
``config``.

The example is *self-restoring*: the file it deletes is the one it just staged,
so the shared demo hosts keep the netplan configuration they had. Staging uses
``validate=False``, so the drop-in is never rendered into ``/run`` and the
deletion leaves nothing stale behind. Note what removal does **not** do: it
withdraws the file, not the file's effect on the running stack, so a deploy that
retires a real interface config follows it with its own ``netplan.apply``
request.

Run it with::

    uv run python examples/modules/netplan/netplan_absent.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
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
    netplan,
    op,
    run,
    validate_inventory,
)

# Staged, then deleted, then deleted again: the pair shows both the change and
# the no-op, and the second deletion is what the apply phase reports as such.
PATH = "/etc/netplan/99-reemote-absent-demo.yaml"
CONTENT = "network:\n  version: 2\n"


# The netplan provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_netplan`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_netplan import provision_netplan


def is_netplan_host(host: Host) -> bool:
    """``when`` guard: the host runs netplan (the ``Ubuntu`` or ``RedHat`` family)."""
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Stage the drop-in, remove it, then remove it again (a no-op).

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the ``NetplanFile`` read decides what changes.
    """
    yield op(
        netplan.config,
        name="Stage the drop-in to retire",
        path=PATH,
        content=CONTENT,
        validate=False,
        sudo=True,
        when=is_netplan_host,
    )
    yield op(
        netplan.absent,
        name="Remove the drop-in",
        path=PATH,
        sudo=True,
        when=is_netplan_host,
    )
    yield op(
        netplan.absent,
        name="Re-remove the drop-in (no-op)",
        path=PATH,
        sudo=True,
        when=is_netplan_host,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Ensure the generator and /etc/netplan exist before the write/remove.
        await provision_netplan(inventory)

        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
