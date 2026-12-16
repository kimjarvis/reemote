# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Stage unit files, then reload networkd once, with ``systemd_networkd.reload``.

This is a *usage* example, not part of the library. It drives reemote's two-phase
execution model end to end over a **real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` before any host is connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and -- unless ``--check`` stops after it --
   the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``), opening real asyncssh connections that
``run`` closes when it finishes.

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

The example is self-restoring: ``main`` snapshots each guarded host's
``SystemdServiceState`` and ``SystemdServiceEnabled`` before either phase, and a
cleanup deploy in a ``finally`` removes both staged units again
(``present=False, reload=False``), reloads once while the daemon is still up, and
restores the daemon's original running/enabled state whenever the deploy changed
it -- so the shared host is left as found. A cleanup failure never replaces the
apply error and exits non-zero only when the apply itself succeeded. ``--check``
stops after the dry plan and never runs that cleanup, because nothing was applied.

This example assumes the supporting software is already present: on Ubuntu
``networkctl`` ships in the ``systemd`` package, and the standalone
``provision_systemd_networkd.py --inventory inventory.json --present True`` is
an explicit no-op. The example does not provision it and only imports utility
functions from that script.

**Reloading reconfigures every matching link, including the one carrying the
session** -- a changed address or default route can drop the SSH connection.
Review the dry-run plan, and prefer a console session for the first run on a
remote machine. All four requests need root, and ``when=runs_networkd`` keeps
them on supported hosts whose networking a running networkd manages: the module
is supported on ``"Ubuntu"`` only (``SUPPORTED_FAMILIES = ("Ubuntu",)``). The
OpenRC Alpine host has no ``networkctl``, and Enterprise Linux splits networkd
into a separate package whose daemon ships stopped because NetworkManager is the
renderer there.

Run it with::

    uv run python examples/modules/systemd_networkd/systemd_networkd_reload.py \\
        --inventory inventory.json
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
    SystemdServiceEnabled,
    SystemdServiceState,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    systemd,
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
#: ``systemd-networkd`` actually manages, read from the provisioning helper's
#: ``SUPPORTED_FAMILIES`` (Ubuntu only).
NETWORKD_FAMILIES = SUPPORTED_FAMILIES

# Each host's original ``(running, enabled)`` daemon state, filled by ``main``
# before either phase runs and never mutated afterwards. The cleanup deploy reads
# only this static snapshot so its phases agree; offline it is empty.
ORIGINAL_SERVICE: dict[str, tuple[bool, bool]] = {}


def runs_networkd(host: Host) -> bool:
    """``when`` guard: a running networkd manages this host's links.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function so both deploy phases reach the
    same eligibility decision and the determinism guard holds.

    The module is supported on ``"Ubuntu"`` only. ``"Alpine"`` runs OpenRC and
    has no ``networkctl`` at all. ``"RedHat"`` is unsupported for the same
    connectivity reason: Enterprise Linux renders networking with NetworkManager
    and leaves the separate networkd daemon stopped, so the reload would fail,
    and the ``systemd.service`` request above would have to start a second
    network manager over the links NetworkManager already owns.
    """
    return host.family in NETWORKD_FAMILIES


async def snapshot_service(hosts: list[Host]) -> None:
    """Record each host's original ``systemd-networkd`` running/enabled state.

    Read through the inventory's own connections before either phase runs, so
    the cleanup deploy knows whether it has to put the daemon back.
    """
    if not hosts:
        return
    states = await gather_fact(hosts, SystemdServiceState, "systemd-networkd")
    enabled = await gather_fact(hosts, SystemdServiceEnabled, "systemd-networkd")
    for host in hosts:
        ORIGINAL_SERVICE[host.name] = (
            states[host.name] == "active",
            bool(enabled[host.name]),
        )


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


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove both staged units, reload once, and restore the daemon state.

    Branch-free apart from the ``ORIGINAL_SERVICE`` snapshot (a host never
    captured still removes the units but leaves the service alone), so both
    cleanup phases agree. Removal is staged with ``reload=False`` and followed
    by a single reload, the mirror of the deploy; the daemon is put back to its
    original ``(running, enabled)`` pair only when the deploy changed it.
    """
    yield op(
        systemd_networkd.network_unit,
        name=f"Remove {NETWORK_NAME}",
        filename=NETWORK_NAME,
        present=False,
        reload=False,
        sudo=True,
        when=runs_networkd,
    )
    yield op(
        systemd_networkd.network_unit,
        name=f"Remove {NETDEV_NAME}",
        filename=NETDEV_NAME,
        present=False,
        reload=False,
        sudo=True,
        when=runs_networkd,
    )
    yield op(
        systemd_networkd.reload,
        name="Reload networkd units after removal",
        sudo=True,
        when=runs_networkd,
    )
    original = ORIGINAL_SERVICE.get(host.name)
    if original is not None and original != (True, True):
        running, enabled_state = original
        yield op(
            systemd.service,
            name="Restore the systemd-networkd daemon state",
            service="systemd-networkd",
            running=running,
            enabled=enabled_state,
            sudo=True,
            when=runs_networkd,
        )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Snapshot the daemon state through the inventory's own connections
        # (closed below): cleanup restores it only if the deploy changed it.
        # Only the supported Ubuntu hosts are probed.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if runs_networkd(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard runs_networkd): " + ", ".join(skipped) + " =="
            )
        await snapshot_service(hosts)
        print("\n== Original systemd-networkd state (captured for cleanup) ==")
        print(
            json.dumps(
                {
                    name: {"running": running, "enabled": enabled_state}
                    for name, (running, enabled_state) in ORIGINAL_SERVICE.items()
                }
            )
        )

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
            # The writes are no-ops once converged; the reload always reports a
            # change.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove the staged units and put the daemon back whatever happened
            # above -- the shared host must come back as the sweep found it. A
            # cleanup failure must not replace the apply error: print it and
            # exit non-zero only when the apply succeeded.
            print("\n== Cleaning up staged units and daemon state ==")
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
    finally:
        # Close the snapshot connections the demo's ``run`` never owned.
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
