# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Converge a link's administrative state with ``systemd_networkd.link_state``.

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
is the read to inspect before touching a link. On systemd 249 (Ubuntu 22.04)
``networkctl list --json=short`` omits both ``Flags`` and ``FlagsString``, so
``NetworkdLinks`` appends each interface's ``/sys/class/net/<name>/flags`` in the
same round-trip and reads the same bit there; all three Ubuntu demo releases
therefore report the flag consistently and exercise both commands.

The target is a **dedicated temporary dummy link**, not a derived spare: the
demo hosts carry only ``lo`` and the netplan-managed ``eth0`` that carries the
session, so there is no spare NIC to toggle. Before the prepare phase ``main``
probes with ``ip link show dev rndummy0`` (an unprivileged, read-only check) and
creates ``DEMO_LINK`` (``rndummy0``) where absent with ``ip link add rndummy0
type dummy`` through the elevated ``Shell`` action (``sudo=True``). The link must
exist before the dry plan gathers ``NetworkdLinks``, because ``link_state``
raises ``OperationError`` for an interface the daemon does not know. A dummy
carries no traffic, so taking it down cannot drop the SSH session, and the name
is fixed and unique to this demo so a re-run after an interrupted run converges
on the same link.

The script yields the *same* request twice to show idempotence: because the
freshly created dummy link starts down, prepare plans both as changes (no command
is sent in prepare, so neither step sees the other), while apply runs
``networkctl up`` on the first and reports the second as a no-op, because the
fresh per-step fact cache now reads the flag the first step set. A final
``up=False`` request then takes the link down, exercising the other direction
(``networkctl down``); by that point the link is up, so the apply phase always
runs the command.

The example is self-restoring: after the apply phase -- or a failure partway
through it -- a cleanup step in a ``finally`` removes the dummy link again with
``ip link del rndummy0`` through the elevated ``Shell`` action, after the same
unprivileged probe so the removal is idempotent and leaves an absent link alone.
The fixed ``rndummy0`` name is reserved for this demo: a link that survived an
interrupted run is reused and removed by that cleanup, so do not give the name
to anything else. A cleanup failure never replaces the apply error and exits
non-zero only when the apply itself succeeded. ``--check`` is read-only: it
probes for the dummy link and reports the hosts where the example setup is absent
rather than creating or deleting anything, or prints the dry plan when the link
already exists.

This example assumes the supporting software is already present: on Ubuntu
``networkctl`` ships in the ``systemd`` package, and the standalone
``provision_systemd_networkd.py --inventory inventory.json --present True`` is
an explicit no-op. The example does not provision it and only imports utility
functions from that script.

**Taking down the interface carrying the SSH session drops the connection.**
Never point ``up=False`` at the host's default-route interface over SSH -- use an
out-of-band console, or a dedicated link such as the dummy this example creates.
Both actions need root (``networkctl`` asks the bus for a privileged write), hence
``sudo=True``, and the ``when=runs_networkd`` guard keeps the deploy on supported
Ubuntu hosts instead of failing on Alpine's OpenRC host with its missing
``networkctl`` or on Enterprise Linux where a separate networkd RPM meets
NetworkManager's ownership of the interfaces.

Run it with::

    uv run python examples/modules/systemd_networkd/systemd_networkd_link_state.py --inventory inventory.json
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
    OperationError,
    OperationRequest,
    PrivilegeError,
    Shell,
    format_log,
    format_plan,
    gather_action,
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

#: The dedicated, temporary dummy link the demo creates on each supported host.
#: The demo fleet's only links are ``lo`` and the netplan-managed ``eth0`` that
#: carries the session, so there is no spare NIC to toggle: the example
#: manufactures an isolated kernel interface instead and removes it in cleanup.
DEMO_LINK = "rndummy0"

#: Unprivileged existence probe for ``DEMO_LINK`` (exit 0 means present).
PROBE_COMMAND = f"ip link show dev {DEMO_LINK}"

#: Create ``DEMO_LINK`` as a kernel dummy device (needs root: ``sudo=True``).
CREATE_COMMAND = f"ip link add {DEMO_LINK} type dummy"

#: Remove ``DEMO_LINK`` again (needs root: ``sudo=True``).
DELETE_COMMAND = f"ip link del {DEMO_LINK}"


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
    renders networking with NetworkManager, so every link reads ``unmanaged``
    and ``networkctl up`` fails there, and starting the daemon would hand the
    interface carrying this session to a second network manager.
    """
    return host.family in NETWORKD_FAMILIES


async def link_missing_on(hosts: list[Host]) -> list[str]:
    """Names of hosts where ``DEMO_LINK`` does not exist yet.

    An unprivileged, read-only ``ip link show dev`` probe, so ``--check`` can
    call it without changing a host. ``gather_action`` closes the connections it
    opens when it finishes.
    """
    if not hosts:
        return []
    results = await gather_action(hosts, Shell, command=PROBE_COMMAND)
    return [host.name for host in hosts if results[host.name]["exit_status"] != 0]


async def create_demo_link(hosts: list[Host]) -> None:
    """Create ``DEMO_LINK`` on every host that does not already have it.

    Idempotent: the probe skips a host whose link survived an interrupted run,
    and ``ip link add`` runs only where the link is absent. The address-free
    dummy device starts down, which is the state the deploy's first ``up=True``
    step changes. The link has to exist before the prepare phase reads
    ``NetworkdLinks``, because ``link_state`` raises for an unknown interface.
    """
    if not hosts:
        print(f"{DEMO_LINK}: no supported hosts")
        return
    missing = await link_missing_on(hosts)
    if not missing:
        print(f"{DEMO_LINK}: already present on every host")
        return
    targets = [host for host in hosts if host.name in missing]
    results = await gather_action(targets, Shell, command=CREATE_COMMAND, sudo=True)
    for name, result in results.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name, CREATE_COMMAND, result["exit_status"], result["stderr"]
            )
    print(f"{DEMO_LINK}: created on " + ", ".join(results))


async def delete_demo_link(hosts: list[Host]) -> None:
    """Remove ``DEMO_LINK`` from every host where it is still present.

    Idempotent: the probe means an absent link needs no command, so cleanup
    succeeds even if bootstrap failed before creating anything.
    """
    if not hosts:
        return
    results = await gather_action(hosts, Shell, command=PROBE_COMMAND)
    present = [host for host in hosts if results[host.name]["exit_status"] == 0]
    if not present:
        print(f"{DEMO_LINK}: already absent on every host")
        return
    removed = await gather_action(present, Shell, command=DELETE_COMMAND, sudo=True)
    for name, result in removed.items():
        if result["exit_status"] != 0:
            raise CommandError(
                name, DELETE_COMMAND, result["exit_status"], result["stderr"]
            )
    print(f"{DEMO_LINK}: removed from " + ", ".join(removed))


def deploy(host: Host) -> Generator[OperationRequest]:
    """Bring the temporary dummy link up, show idempotence, then take it down.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the ``when`` guard expresses eligibility, not an ``if``. The link
    was created by ``create_demo_link`` before the prepare phase, so every
    supported host has it: the first ``up=True`` changes the freshly created
    (down) dummy, the second is an apply-phase no-op, and the final ``up=False``
    exercises ``networkctl down``. Cleanup removes the link afterwards.
    """
    yield op(
        systemd_networkd.link_state,
        name=f"Bring {DEMO_LINK} up",
        interface=DEMO_LINK,
        up=True,
        sudo=True,
        when=runs_networkd,
    )
    yield op(
        systemd_networkd.link_state,
        name=f"Re-assert {DEMO_LINK} is up (no-op)",
        interface=DEMO_LINK,
        up=True,
        sudo=True,
        when=runs_networkd,
    )
    yield op(
        systemd_networkd.link_state,
        name=f"Take {DEMO_LINK} down",
        interface=DEMO_LINK,
        up=False,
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

        # Only the supported Ubuntu hosts are contacted: Alpine runs OpenRC with
        # no networkctl, and Enterprise Linux splits networkd into a separate
        # RPM while rendering networking with NetworkManager.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if runs_networkd(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard runs_networkd): " + ", ".join(skipped) + " =="
            )

        if args.check:
            # Read-only preview: the unprivileged existence probe contacts the
            # hosts, but no create or delete command is sent. A scoped plan
            # needs the dummy link to exist already (link_state raises for an
            # unknown interface), so report any host missing it instead of
            # bootstrapping.
            print("\n== Check (read-only): probing the temporary dummy link ==")
            missing = await link_missing_on(hosts)
            if missing:
                print(
                    f"\nExample setup (dummy link {DEMO_LINK}) is absent on "
                    + ", ".join(missing)
                    + "; skipping the scoped plan (run without --check to create it)."
                )
                return
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        ok = False
        try:
            # Create the temporary dummy link before the prepare phase reads
            # NetworkdLinks: link_state raises OperationError for an interface
            # networkctl does not know, so the target must already exist.
            print("\n== Bootstrapping the temporary dummy link ==")
            await create_demo_link(hosts)

            # --dry: prepare phase only. Facts are gathered over SSH (read-only)
            # so the plan reflects each host's real state; no mutating command
            # is sent.
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))

            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove the temporary dummy link whatever happened above -- the
            # shared host must come back as the sweep found it, with no demo
            # residue. A cleanup failure must not replace the apply error:
            # print it and exit non-zero only when the apply succeeded.
            print("\n== Cleaning up the temporary dummy link ==")
            try:
                await delete_demo_link(hosts)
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
    except (CommandError, HostConnectionError, OperationError, PrivilegeError) as exc:
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close the snapshot connections the demo's ``run`` never owned.
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
