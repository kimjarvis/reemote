# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Re-apply configuration to live links with ``systemd_networkd.reconfigure_links``.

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

``networkctl`` ships in Ubuntu's ``systemd`` package, so the standalone
``provision_systemd_networkd.py --inventory inventory.json --present True``
prerequisite is an explicit no-op on this Ubuntu-only module (``SUPPORTED_FAMILIES =
("Ubuntu",)``): there is no supporting software to install, and the example assumes
it is already present. The example imports only utility functions from that helper
and never provisions.

``systemd_networkd.reconfigure_links`` names the interfaces to act on as a
**tuple** (``op()`` rejects an unhashable argument, so a list fails at the deploy
line) and runs a single ``networkctl reconfigure br0 vnet0`` naming every
interface. With ``renew=True`` it runs ``networkctl renew`` instead, which asks
for a fresh DHCP lease rather than re-applying the unit.

Neither name is taken on faith. ``main`` gathers ``NetworkdLinks`` on the guarded
family before either phase runs and stores what each host really has: the
reconfigure pair where both links exist, otherwise the first spare links the
daemon lists, and for the renew the one link networkd actually configures
(issue #125, finding 14 -- the fleet is a single-NIC host with Docker and
container bridges, so ``br0`` and ``vnet0`` are libvirt names it never had, and
``networkctl renew`` on an unmanaged bridge answers ``Interface docker0 is not
managed by systemd-networkd``). ``has_reconfigure_links`` and ``has_lease_link``
are the second ``when`` guard on the two requests, so a host with no candidate
plans nothing instead of sending a command the daemon rejects. The snapshot is
filled outside ``deploy``, which is what keeps both phases building the same
requests.

Unlike most operations this one is **deliberately stateless**: no fact records
"these links already have this unit applied", so every request yields a command
and reports a change -- the ``firewalld.reload`` precedent. That is why the script
does *not* repeat a request to demo idempotence (the second copy would run the
same command again), and why the two requests here differ: reconfigure the bridge
members, then renew the DHCP client's lease. Convergence lives in
``network_unit``, which chains ``networkctl reload`` only when a file actually
changed; call this operation as an explicit remediation step, or guard it with a
``when`` predicate, rather than putting it on every run.

Because both actions apply the running daemon's existing configuration (or ask the
DHCP server for the lease the link already holds) and write no persistent state,
the example has **no cleanup pass to add**: there is no file, package or service
change to undo. Its host effect is the runtime reapply/renew itself.

Note the upstream distinction between the three actions, which is easy to conflate:
``reload`` re-reads the unit files, ``reconfigure`` re-applies the units it already
has to the named links *without* re-reading them, and a ``.link`` file is applied by
neither -- renaming and device properties belong to systemd-udevd.

**Both actions reconfigure a live interface**, so reconfiguring the one carrying
the session can change its address or routes mid-run. Keep the target list to
interfaces you own out of band, and review the dry-run plan first: the derived
reconfigure list is exactly that -- links with no ``.network`` file, so bridges
and container ports rather than the WAN interface. The renew request is the
deliberate exception, because only a managed link can renew a lease at all; on a
single-NIC host that is the interface carrying the session, and a renew re-asks
for the address the link already holds instead of re-applying its unit. Each
request needs root, hence ``sudo=True``; the
``when=(runs_networkd, ...)`` guards keep the script on hosts whose links a
running networkd owns and that have a candidate to name, instead of failing on
the OpenRC ``alpine`` host's missing ``networkctl`` or on Enterprise Linux, where
NetworkManager does -- the module is supported on host OS families ``Ubuntu``
only (``SUPPORTED_FAMILIES = ("Ubuntu",)``).

Run it with::

    uv run python examples/modules/systemd_networkd/systemd_networkd_reconfigure_links.py \\
        --inventory inventory.json

``--check`` (also ``-c``) runs the dry plan and stops before the apply phase, so no
link is reconfigured or renewed.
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
    NetworkdLinkInfo,
    NetworkdLinks,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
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

# The bridge and its member ports: the documented pair, virtual links whose
# configuration the deploy just changed and which never carry the SSH session.
# An immutable tuple, since ``op()`` hashes every argument -- and a *preference*:
# ``pick_reconfigure_links`` falls back to the host's own spare links when the
# daemon does not know both names.
BRIDGE_LINKS = ("br0", "vnet0")

# The interface whose DHCP lease should be renewed, again preferred rather than
# assumed. Kept separate from the reconfigure list because ``renew`` is a
# different command with a different effect (ask the server again) than
# ``reconfigure`` (re-apply the unit).
DHCP_LINK = "eth0"

#: Names that are never a reconfigure candidate: the loopback carries nothing,
#: and a link with a ``.network`` file is the configured interface the session
#: runs over, which is what ``renew`` targets instead.
NEVER_SPARE = ("lo",)

#: How many spare links one derived reconfigure request may name -- enough to
#: show that a single command takes several names, without the whole table.
SPARE_LIMIT = 2

# Each host's derived targets, filled by ``main`` before either phase runs and
# never mutated afterwards, so the prepare and apply phases agree (the same
# snapshot idiom the ``firewalld`` examples use for their restore pass).
# ``RECONFIGURE`` holds the tuple to name, ``LEASE`` the one interface to renew;
# a host missing from a table has nothing for that request to do.
RECONFIGURE: dict[str, tuple[str, ...]] = {}
LEASE: dict[str, str] = {}


#: The families this deploy can act on: those whose links a running
#: ``systemd-networkd`` actually manages, read from the provisioning helper's
#: ``SUPPORTED_FAMILIES`` (Ubuntu only).
NETWORKD_FAMILIES = SUPPORTED_FAMILIES


def runs_networkd(host: Host) -> bool:
    """``when`` guard: a running networkd manages this host's links.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function so both deploy phases reach the
    same eligibility decision and the determinism guard holds.

    Only ``"Ubuntu"`` is in ``SUPPORTED_FAMILIES``: Ubuntu ships ``networkctl``
    in its ``systemd`` package and owns its links with networkd. ``"Alpine"``
    runs OpenRC and has no ``networkctl`` at all. ``"RedHat"`` is excluded for
    the same connectivity reason: Enterprise Linux renders networking with
    NetworkManager, so the daemon sits stopped and every link reads ``unmanaged``
    -- there is no networkd to ask for a reapply or a renew, and starting it
    would hand the interface carrying this session to a second network manager.
    """
    return host.family in NETWORKD_FAMILIES


def pick_reconfigure_links(
    links: dict[str, NetworkdLinkInfo],
    preferred: tuple[str, ...] = BRIDGE_LINKS,
) -> tuple[str, ...]:
    """The links this host has for ``networkctl reconfigure`` to name.

    Pure. The documented pair wins whenever the daemon knows **both**, so a host
    with a real bridge and tap still demos the two-name call. Otherwise every
    link networkd lists but does not configure -- a bridge or container port,
    never the interface holding the session -- is a candidate, capped at
    ``SPARE_LIMIT`` so one command names a few links instead of the whole table.
    ``networkctl reconfigure`` accepts an unmanaged link (live probing on the
    fleet exited 0 for ``docker0``), which is why a spare is a safe fallback at
    all. An empty tuple means there is nothing to reconfigure.
    """
    if all(name in links for name in preferred):
        return tuple(preferred)
    spare = [
        name
        for name, info in links.items()
        if name not in NEVER_SPARE and info["network_file"] is None
    ]
    return tuple(spare[:SPARE_LIMIT])


def pick_lease_link(
    links: dict[str, NetworkdLinkInfo],
    preferred: str = DHCP_LINK,
) -> str | None:
    """The link whose DHCP lease ``networkctl renew`` can be asked about.

    Pure. *preferred* first, then the first link networkd was told to configure
    -- the one with a ``network_file``. That inversion of the reconfigure rule
    is the command's own: ``renew`` refuses an unmanaged bridge with ``Failed to
    renew dynamic configuration of interface docker0: Interface docker0 is not
    managed by systemd-networkd``, while the netplan-configured interface answers
    0. None means the host has no managed link to renew.
    """
    if preferred in links:
        return preferred
    for name, info in links.items():
        if name in NEVER_SPARE or info["network_file"] is None:
            continue
        return name
    return None


def has_reconfigure_links(host: Host) -> bool:
    """``when`` guard: the snapshot found this host links worth naming."""
    return host.name in RECONFIGURE


def has_lease_link(host: Host) -> bool:
    """``when`` guard: the snapshot found this host a managed link to renew."""
    return host.name in LEASE


def deploy(host: Host) -> Generator[OperationRequest]:
    """Reapply networkd to the spare links, then renew a managed lease.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the ``when`` tuples express eligibility, not an ``if``. Both names
    come from the snapshot, and the request the snapshot left without a candidate
    is the one that guard skips -- a stateless operation reports a change every
    time, so naming a link the daemon rejects would be a failure rather than a
    no-op.
    """
    reconfigure = RECONFIGURE.get(host.name, BRIDGE_LINKS)
    lease = LEASE.get(host.name, DHCP_LINK)
    yield op(
        systemd_networkd.reconfigure_links,
        name=f"Reconfigure {', '.join(reconfigure)}",
        interfaces=reconfigure,
        sudo=True,
        when=(runs_networkd, has_reconfigure_links),
    )
    yield op(
        systemd_networkd.reconfigure_links,
        name=f"Renew {lease}'s lease",
        interfaces=(lease,),
        renew=True,
        sudo=True,
        when=(runs_networkd, has_lease_link),
    )


async def main(argv: list[str] | None = None) -> None:
    hosts: list[Host] = []
    try:
        parser = inventory_parser()
        parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
        args = parser.parse_args(argv)
        inventory_path = args.inventory

        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Derive the targets first, through the inventory's own connections
        # (closed below): both requests name live links, and this fleet has
        # neither the libvirt bridge pair nor an ``eth0`` that networkd owns
        # everywhere. Only the guarded family is probed -- ``networkctl`` is
        # absent on OpenRC, and Enterprise Linux answers an empty table while its
        # daemon sits stopped under NetworkManager.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if runs_networkd(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard runs_networkd): " + ", ".join(skipped) + " =="
            )
        if hosts:
            for name, table in (await gather_fact(hosts, NetworkdLinks)).items():
                reconfigure = pick_reconfigure_links(table)
                if reconfigure:
                    RECONFIGURE[name] = reconfigure
                lease = pick_lease_link(table)
                if lease is not None:
                    LEASE[name] = lease
        print("\n== Derived reconfigure links (captured before either phase) ==")
        print(json.dumps({name: list(links) for name, links in RECONFIGURE.items()}))
        print("== Derived lease links (captured before either phase) ==")
        print(json.dumps(LEASE))

        # --dry: prepare phase only. Facts are gathered over SSH (read-only) so
        # the plan reflects each host's real state; no mutating command is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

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
    finally:
        # Close the snapshot connections the demo's ``run`` never owned.
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
