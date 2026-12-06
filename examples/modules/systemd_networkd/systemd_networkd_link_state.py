# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Converge a link's administrative state with ``systemd_networkd.link_state``.

This is a *usage* example, not part of the library. It drives reemote's two-phase
execution model end to end over a **real SSH transport** (asyncssh):

1. Read the target hosts from ``inventory.json`` in the current working directory and
   validate it up front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` before any host is connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``), opening real asyncssh connections that
``run`` closes when it finishes. The inventory is read from ``inventory.json`` in the
current working directory.

``systemd_networkd.link_state`` reconciles one interface's kernel ``IFF_UP`` flag,
by running ``networkctl up`` or ``networkctl down``. ``up=True`` (the default)
enables the link, ``up=False`` disables it. The interface is named exactly as
``networkctl list`` reports it -- a name missing from that table is a hard
``OperationError`` rather than a silent no-op, because assuming a typo'd
interface is "already down" would leave a NIC enabled.

Idempotence reads the **kernel flag** rather than networkd's
``AdministrativeState``: the daemon's ``configured``/``unmanaged`` column says
what networkd *thinks it owns*, and an unmanaged link can still be up (every
bridge does). ``networkctl up``/``down`` is upstream just an ``RTM_SETLINK`` of
``IFF_UP``, so the flag is both the state the command changes and the state worth
comparing -- and it is the same field ``NetworkdLinks`` exposes as ``up``, which
is the read to inspect before touching a link.

The script yields the *same* request twice to show idempotence: prepare plans
both as changes (no command is sent in prepare, so neither step sees the other),
while apply runs ``networkctl up`` on the first and reports the second as a
no-op, because the fresh per-step fact cache now reads the flag the first step
set.

**Taking down the interface carrying the SSH session drops the connection.**
Never point ``up=False`` at the host's default-route interface over SSH -- use an
out-of-band console, or gate the request with a ``when`` predicate on
``host.tags`` so only the intended spare NICs are targeted. Both actions need
root (``networkctl`` asks the bus for a privileged write), hence ``sudo=True``,
and ``when=runs_networkd`` keeps the script on hosts whose links a running
networkd manages, instead of failing on the OpenRC host's missing ``networkctl``
or on Enterprise Linux, where NetworkManager owns the interfaces.

Run it with::

    uv run python examples/modules/systemd_networkd/systemd_networkd_link_state.py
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
    op,
    run,
    systemd_networkd,
    validate_inventory,
)

# The interface to enable -- a spare NIC or bridge port, never the one carrying
# the connection. Must match the name in `networkctl list`.
INTERFACE = "eth1"


#: The families this deploy can act on: those whose links a running
#: ``systemd-networkd`` actually manages. Widen it if your fleet renders its
#: networking with networkd on another family.
NETWORKD_FAMILIES = ("Ubuntu",)


def runs_networkd(host: Host) -> bool:
    """``when`` guard: a running networkd manages this host's links.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function so both deploy phases reach the
    same eligibility decision and the determinism guard holds.

    ``"Alpine"`` runs OpenRC and has no ``networkctl`` at all. ``"RedHat"`` is
    skipped for a subtler reason: its separate ``systemd-networkd`` RPM does put
    the client on ``PATH`` (see ``provision_systemd_networkd.py``), but
    Enterprise Linux renders networking with NetworkManager, so the daemon sits
    stopped and every link reads ``unmanaged`` -- ``networkctl up`` fails there,
    and starting the daemon would hand the interface carrying this session to a
    second network manager.
    """
    return host.family in NETWORKD_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Enable the spare interface -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the ``when=runs_networkd`` guard expresses eligibility, not an ``if``.
    """
    yield op(
        systemd_networkd.link_state,
        name=f"Bring {INTERFACE} up",
        interface=INTERFACE,
        up=True,
        sudo=True,
        when=runs_networkd,
    )
    yield op(
        systemd_networkd.link_state,
        name=f"Re-assert {INTERFACE} is up (no-op)",
        interface=INTERFACE,
        up=True,
        sudo=True,
        when=runs_networkd,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # --dry: prepare phase only. Facts are gathered over SSH (read-only) so
        # the plan reflects each host's real state; no mutating command is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts over SSH.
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
