# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Stage unit files, then reload networkd once, with ``systemd_networkd.reload``.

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

This is the shape the design calls for when several unit files change together:
**separate the writes from the reload.** Each ``network_unit`` request here passes
``reload=False``, so nothing reaches the daemon until the last file is in place;
a single ``systemd_networkd.reload`` at the end runs ``networkctl reload``, which
re-reads every ``.network``/``.netdev`` file and reconfigures the matching links in
one step. Without ``reload=False`` the first write would reload on its own and the
second would reload again -- correct, but with a window in which the bridge exists
before the unit that plugs a port into it.

``reload`` is **deliberately stateless** (the ``firewalld.reload`` precedent):
there is no fact that could say "the daemon already has these files", so every
request yields a command and reports a change. That is why it is the *last* step
here rather than one yielded twice, and why the proposal's ``force`` parameter is
unnecessary -- forcing is the only mode.

The proposal also wrapped ``systemd.service`` for the manager and chained
``systemd.daemon_reload``. Neither is baked into this module: ``reload`` never
issues ``systemctl daemon-reload``, because that refreshes systemd's *service*
unit files and a ``.network`` file is not one (composing ``systemd.service`` with
``daemon_reload=True`` is the right call when a ``systemd-networkd.service``
drop-in changed, and ``systemd.dropin`` already chains it). Managing the manager
is a plain ``systemd.service`` request, which is what keeps the daemon
enabled and running before the reload -- ``networkctl reload`` fails on a host
where networkd is masked or stopped.

**Reloading reconfigures every matching link, including the one carrying the
session** -- a changed address or default route can drop the SSH connection.
Review the dry-run plan, and prefer a console session for the first run on a
remote machine. All four requests need root, and ``when=runs_networkd`` keeps
them on hosts whose networking a running networkd manages: the OpenRC host has no
``networkctl``, and on Enterprise Linux the daemon is a separate package that
ships stopped because NetworkManager is the renderer there.

Run it with::

    uv run python examples/modules/systemd_networkd/systemd_networkd_reload.py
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
    systemd,
    systemd_networkd,
    validate_inventory,
)

# Two unit files that only make sense applied together: the bridge device and
# the .network that enslaves eth0 to it. Both are immutable module-level
# constants, so the same bytes are compared and written in both phases.
NETDEV_NAME = "10-br0.netdev"
NETDEV_CONTENT = "[NetDev]\nName=br0\nKind=bridge\n"

NETWORK_NAME = "20-br0-slave.network"
NETWORK_CONTENT = (
    "[Match]\n"
    "Name=eth0\n"
    "\n"
    "[Network]\n"
    "Bridge=br0\n"
)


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
    the client on ``PATH`` (see ``provision_systemd_networkd.py``), but the
    daemon it installs is stopped, because Enterprise Linux renders networking
    with NetworkManager -- so the reload would fail, and the ``systemd.service``
    request above would have to start a second network manager over the links
    NetworkManager already owns. That is precisely the connectivity risk this
    namespace's prose tells a reader to avoid.
    """
    return host.family in NETWORKD_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Stage both units, ensure the daemon runs, then reload it once.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the ``when=runs_networkd`` guard expresses eligibility, not an ``if``.
    """
    yield op(
        systemd_networkd.network_unit,
        name=f"Write {NETDEV_NAME}",
        filename=NETDEV_NAME,
        content=NETDEV_CONTENT,
        reload=False,
        sudo=True,
        when=runs_networkd,
    )
    yield op(
        systemd_networkd.network_unit,
        name=f"Write {NETWORK_NAME}",
        filename=NETWORK_NAME,
        content=NETWORK_CONTENT,
        reload=False,
        sudo=True,
        when=runs_networkd,
    )
    yield op(
        systemd.service,
        name="Ensure systemd-networkd enabled and running",
        service="systemd-networkd",
        running=True,
        enabled=True,
        sudo=True,
        when=runs_networkd,
    )
    yield op(
        systemd_networkd.reload,
        name="Reload networkd units",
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

        # Real run: prepare, then apply in lockstep across hosts over SSH. The
        # writes are no-ops once converged; the reload always reports a change.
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
