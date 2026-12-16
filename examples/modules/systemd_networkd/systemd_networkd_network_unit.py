# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage a systemd-networkd unit file with ``systemd_networkd.network_unit``.

This is a *usage* example, not part of the library. It drives reemote's two-phase
execution model end to end over a **real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so
   a malformed file fails with an ``InventoryError`` before any host is
   connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``), opening real asyncssh connections that
``run`` closes when it finishes.

``systemd_networkd.network_unit`` manages exactly one file under
``/etc/systemd/network``, named by the ``filename`` parameter (``name`` is a
reserved ``op`` meta-parameter, consumed by the driver and never forwarded). The
suffix picks the unit kind: ``.network`` matches links and configures them,
``.netdev`` declares a virtual device, ``.link`` sets device properties. The
whole file text is yours -- the operation compares it against
``NetworkdUnitFile`` **byte for byte**, so the trailing newline matters and no
key is quietly reordered. A unit that must exist with content X converges from
absent, stale or hand-edited; ``present=False`` removes it.

The write follows the ``dnf.repo`` spool pattern: an **unprivileged** scp
transfer spools the text into a dest-derived ``/tmp`` directory, then an
**elevated** ``sh -c`` install creates the directory, copies the file into
place, ``chmod 0644`` it and removes the spool. Only the install is escalated,
so the request is flagged ``sudo=True`` while the transfer rides the connection
as the login user.

When the file actually changes and the kind is ``.network`` or ``.netdev``, the
operation chains ``networkctl reload`` so systemd-networkd re-reads its units and
reconfigures matching links -- an unchanged file never reloads, and a ``.link``
file never does either (systemd-udevd owns those). Pass ``reload=False`` to stage
a file without touching the running configuration; the deploy can then call
``systemd_networkd.reload`` explicitly once every unit is in place. The script
writes both kinds so both behaviours are visible: ``20-eth0-dhcp.network``
chains the reload, while ``90-eth1.link`` -- a device file systemd-udevd applies,
not networkd -- is written and later removed without ever reloading.

The script yields the *same* ``.network`` request twice to show idempotence
across the two phases: prepare plans both as changes (nothing is sent in
prepare, so the file looks absent both times), while apply writes and reloads on
the first and reports the second as a no-op, because the fresh per-step fact
cache now sees the content the first step installed.

The example is self-restoring: after the apply phase -- or a failure partway
through it -- a cleanup deploy in a ``finally`` removes both ``FILENAME`` and
``LINK_FILENAME`` again (``present=False``), so the shared host is left as
found; the ``.link`` removal chains no reload either. A cleanup failure never
replaces the apply error and exits non-zero only when the apply itself
succeeded. ``--check`` never runs that cleanup because nothing was applied.

This example assumes the supporting software is already present: on Ubuntu
``networkctl`` ships in the ``systemd`` package, and the standalone
``provision_systemd_networkd.py --inventory inventory.json --present True`` is
an explicit no-op. The example does not provision it and only imports utility
functions from that script.

**This operation writes root-owned network configuration and can change a live
interface's addressing.** Editing the address or default route of the interface
carrying the SSH session can drop the connection, so run with ``dry=True`` first
(or pass ``reload=False`` and reload out of band), and only target a throwaway
machine. Every request carries ``when=runs_networkd``, reading only static
``host.family`` so the script stays on supported hosts: the module is supported
on ``"Ubuntu"`` only (``SUPPORTED_FAMILIES``). The OpenRC Alpine host has no
``networkctl`` at all, and Enterprise Linux splits networkd into a separate RPM
while rendering its links with NetworkManager, so neither is contacted.

Run it with::

    uv run python examples/modules/systemd_networkd/systemd_networkd_network_unit.py --inventory inventory.json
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

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_systemd_networkd`` resolves whether the example
# is run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_systemd_networkd import SUPPORTED_FAMILIES, inventory_parser

# The bare unit filename; it must land directly under /etc/systemd/network and
# carry one of the three recognised suffixes. The prefix orders the file among
# its peers (networkd reads them lexically), and ``.network`` is the kind that
# configures a matching link.
FILENAME = "20-eth0-dhcp.network"

# The whole file text, as an immutable module-level constant: the same bytes are
# compared and written in both phases (a mutable container would trip the
# determinism guard and the offline example harness), and the trailing newline is
# part of the comparison.
UNIT_CONTENT = (
    "[Match]\n"
    "Name=eth0\n"
    "\n"
    "[Network]\n"
    "DHCP=yes\n"
    "IPv6AcceptRA=no\n"
)

# A ``.link`` device file: it shares the managed directory but is applied by
# systemd-udevd, not systemd-networkd, so writing or removing it never chains
# ``networkctl reload``. Matched against a nonexistent ``eth1`` so it is inert
# on the demo host.
LINK_FILENAME = "90-eth1.link"
LINK_CONTENT = (
    "[Match]\n"
    "Name=eth1\n"
    "\n"
    "[Link]\n"
    "MTUBytes=9000\n"
    "WakeOnLan=off\n"
)


#: The families this deploy can act on: the families the module is supported
#: on, taken from the provisioning helper's ``SUPPORTED_FAMILIES`` (Ubuntu
#: only).
NETWORKD_FAMILIES = SUPPORTED_FAMILIES


def runs_networkd(host: Host) -> bool:
    """``when`` guard: a running networkd manages this host's links.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function so both deploy phases reach the
    same eligibility decision and the determinism guard holds.

    The module is supported on ``"Ubuntu"`` only. ``"Alpine"`` runs OpenRC and
    has no ``networkctl`` at all. ``"RedHat"`` is unsupported: its separate
    ``systemd-networkd`` RPM leaves the daemon stopped because Enterprise Linux
    renders networking with NetworkManager, so the ``networkctl reload`` this
    request chains after a change would fail, and a started daemon would take
    the interface carrying this session away from its current manager.
    """
    return host.family in NETWORKD_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the DHCP unit -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the ``when=runs_networkd`` guard expresses eligibility, not an ``if``.
    """
    yield op(
        systemd_networkd.network_unit,
        name=f"Install {FILENAME}",
        filename=FILENAME,
        content=UNIT_CONTENT,
        sudo=True,
        when=runs_networkd,
    )
    yield op(
        systemd_networkd.network_unit,
        name=f"Re-install {FILENAME} (no-op)",
        filename=FILENAME,
        content=UNIT_CONTENT,
        sudo=True,
        when=runs_networkd,
    )
    # A .link write is a plain spool-and-install: no ``networkctl reload`` is
    # chained because systemd-udevd, not networkd, owns these files.
    yield op(
        systemd_networkd.network_unit,
        name=f"Install {LINK_FILENAME} (.link, no reload chained)",
        filename=LINK_FILENAME,
        content=LINK_CONTENT,
        sudo=True,
        when=runs_networkd,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove both example units again -- the ``present=False`` direction.

    Idempotent on ``NetworkdUnitFile``: an absent file plans no change. The
    ``.network`` removal chains ``networkctl reload``; the ``.link`` removal
    chains nothing because systemd-udevd owns those files, and the host is left
    as found.
    """
    yield op(
        systemd_networkd.network_unit,
        name=f"Remove {FILENAME}",
        filename=FILENAME,
        present=False,
        sudo=True,
        when=runs_networkd,
    )
    yield op(
        systemd_networkd.network_unit,
        name=f"Remove {LINK_FILENAME} (.link, no reload chained)",
        filename=LINK_FILENAME,
        present=False,
        sudo=True,
        when=runs_networkd,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # --dry: prepare phase only. Facts are gathered over SSH (read-only) so
        # the plan reflects each host's real state; no mutating command is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove the example unit whatever happened above -- the shared
            # host must come back as the sweep found it. A cleanup failure
            # must not replace the apply error: print it and exit non-zero
            # only when the apply succeeded.
            print(f"\n== Cleaning up {FILENAME} ==")
            try:
                _, cleanup_report, _hosts = await run(inventory, cleanup)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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
