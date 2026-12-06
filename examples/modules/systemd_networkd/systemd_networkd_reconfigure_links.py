# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Re-apply configuration to live links with ``systemd_networkd.reconfigure_links``.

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

``systemd_networkd.reconfigure_links`` names the interfaces to act on as a
**tuple** (``op()`` rejects an unhashable argument, so a list fails at the deploy
line) and runs a single ``networkctl reconfigure br0 vnet0`` naming every
interface. With ``renew=True`` it runs ``networkctl renew`` instead, which asks
for a fresh DHCP lease rather than re-applying the unit.

Unlike most operations this one is **deliberately stateless**: no fact records
"these links already have this unit applied", so every request yields a command
and reports a change -- the ``firewalld.reload`` precedent. That is why the script
does *not* repeat a request to demo idempotence (the second copy would run the
same command again), and why the two requests here differ: reconfigure the bridge
members, then renew the DHCP client's lease. Convergence lives in
``network_unit``, which chains ``networkctl reload`` only when a file actually
changed; call this operation as an explicit remediation step, or guard it with a
``when`` predicate, rather than putting it on every run.

Note the upstream distinction between the three actions, which is easy to conflate:
``reload`` re-reads the unit files, ``reconfigure`` re-applies the units it already
has to the named links *without* re-reading them, and a ``.link`` file is applied by
neither -- renaming and device properties belong to systemd-udevd.

**Both actions reconfigure a live interface**, so reconfiguring the one carrying
the session can change its address or routes mid-run. Keep the target list to
interfaces you own out of band, and review the dry-run plan first. Each needs
root, hence ``sudo=True``; ``when=runs_networkd`` keeps the script on hosts whose
links a running networkd owns, instead of failing on the OpenRC host's missing
``networkctl`` or on Enterprise Linux, where NetworkManager does.

Run it with::

    uv run python examples/modules/systemd_networkd/systemd_networkd_reconfigure_links.py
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

# The bridge and its member ports: virtual links whose configuration the deploy
# just changed, and which never carry the SSH session. An immutable tuple, since
# ``op()`` hashes every argument.
BRIDGE_LINKS = ("br0", "vnet0")

# The interface whose DHCP lease should be renewed. Kept separate from the
# reconfigure list because ``renew`` is a different command with a different
# effect (ask the server again) than ``reconfigure`` (re-apply the unit).
DHCP_LINK = "eth0"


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
    stopped and every link reads ``unmanaged`` -- there is no networkd to ask for
    a reapply or a renew, and starting it would hand the interface carrying this
    session to a second network manager.
    """
    return host.family in NETWORKD_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Reapply networkd to the bridge links, then renew the WAN lease.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the ``when=runs_networkd`` guard expresses eligibility, not an ``if``.
    """
    yield op(
        systemd_networkd.reconfigure_links,
        name="Reconfigure the bridge links",
        interfaces=BRIDGE_LINKS,
        sudo=True,
        when=runs_networkd,
    )
    yield op(
        systemd_networkd.reconfigure_links,
        name=f"Renew {DHCP_LINK}'s lease",
        interfaces=(DHCP_LINK,),
        renew=True,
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

        # Real run: prepare, then apply in lockstep across hosts over SSH. Both
        # steps report a change every time -- this operation is stateless.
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
