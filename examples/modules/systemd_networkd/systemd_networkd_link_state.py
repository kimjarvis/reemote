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

The target name is **derived, not assumed**. ``main`` gathers ``NetworkdLinks``
on the guarded family before either phase runs and stores one name per host in
``TARGETS``: ``INTERFACE`` wherever the daemon really knows ``eth1``, otherwise
the first link that is neither ``lo`` nor configured by a ``.network`` file. A
single-NIC host has no spare NIC -- the demo fleet ships ``eth0`` plus Docker,
incus and LXD bridges and nothing else -- and naming a link ``networkctl`` has
never seen is exactly the ``OperationError`` the operation raises on purpose, so
the derived spare (a virtual bridge or container port that carries no traffic)
is what the request names. ``has_spare_interface`` is the second ``when`` guard:
a host the snapshot found nothing for plans nothing instead of failing. Filling
the snapshot outside ``deploy`` is what keeps both phases building the same
request.

The script yields the *same* request twice to show idempotence: where the spare
is down, prepare plans both as changes (no command is sent in prepare, so
neither step sees the other), while apply runs ``networkctl up`` on the first and
reports the second as a no-op, because the fresh per-step fact cache now reads
the flag the first step set. A spare that is already up -- the normal state for a
running bridge -- converges on both steps, sending nothing.

**Taking down the interface carrying the SSH session drops the connection.**
Never point ``up=False`` at the host's default-route interface over SSH -- use an
out-of-band console, or gate the request with a ``when`` predicate on
``host.tags`` so only the intended spare NICs are targeted. The derived fallback
honours the same rule from the other side: ``pick_spare_link`` skips every link a
``.network`` file configures, so what it names is a bridge or container port and
not the interface carrying the session. Both actions need
root (``networkctl`` asks the bus for a privileged write), hence ``sudo=True``,
and the ``when=(runs_networkd, has_spare_interface)`` tuple keeps the script on
hosts whose links a running networkd manages -- instead of failing on the OpenRC
host's missing ``networkctl``, on Enterprise Linux where NetworkManager owns the
interfaces, or on a host the snapshot found no spare link for.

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

# The interface to enable -- a spare NIC or bridge port, never the one carrying
# the connection. Must match the name in `networkctl list`, and it is only the
# *preferred* name: `pick_spare_link` falls back to a link the host actually has
# when networkctl does not know this one.
INTERFACE = "eth1"

#: Names that are never a fallback target. The loopback carries nothing, and a
#: link with a ``.network`` file is one networkd was told to address -- on every
#: host in the fleet that is the interface holding the default route.
NEVER_SPARE = ("lo",)

# Each host's derived target link, filled by ``main`` before either phase runs
# and never mutated afterwards. A snapshot rather than a fact read inside the
# deploy: the prepare and apply phases must build the same request, and a name
# ``networkctl`` does not know is a hard ``OperationError`` (issue #125,
# finding 14: ``eth1`` exists on none of the demo hosts).
TARGETS: dict[str, str] = {}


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


def pick_spare_link(
    links: dict[str, NetworkdLinkInfo],
    preferred: str = INTERFACE,
) -> str | None:
    """The link this host should have ``networkctl up`` run against.

    Pure: it takes a gathered ``NetworkdLinks`` table and answers a name, or
    None when the host has nothing spare. *preferred* wins whenever the daemon
    knows it, so a host with a real second NIC demos the documented call
    unchanged. Otherwise the first entry networkd lists is taken, skipping
    ``NEVER_SPARE`` and every link with a ``network_file``: bridges and
    container ports are what a spare looks like on a single-NIC host, while the
    netplan-configured interface is the one carrying the session. ``networkctl
    list`` reports links in kernel index order, so the answer is stable for a
    given topology.
    """
    if preferred in links:
        return preferred
    for name, info in links.items():
        if name in NEVER_SPARE or info["network_file"] is not None:
            continue
        return name
    return None


def has_spare_interface(host: Host) -> bool:
    """``when`` guard: the derived snapshot found this host a link to name.

    Reads ``TARGETS`` -- captured before either phase and static afterwards, so
    both phases reach the same decision -- rather than a fact. A host with no
    spare link plans nothing here instead of raising the unknown-interface
    ``OperationError``.
    """
    return host.name in TARGETS


def deploy(host: Host) -> Generator[OperationRequest]:
    """Enable the spare interface -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases; the ``when`` tuple expresses eligibility, not an ``if``. The name is
    the derived one, and a host with nothing spare is skipped by
    ``has_spare_interface``, so the fallback never reaches the operation with a
    name networkctl does not know.
    """
    interface = TARGETS.get(host.name, INTERFACE)
    yield op(
        systemd_networkd.link_state,
        name=f"Bring {interface} up",
        interface=interface,
        up=True,
        sudo=True,
        when=(runs_networkd, has_spare_interface),
    )
    yield op(
        systemd_networkd.link_state,
        name=f"Re-assert {interface} is up (no-op)",
        interface=interface,
        up=True,
        sudo=True,
        when=(runs_networkd, has_spare_interface),
    )


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Derive the target first, through the inventory's own connections
        # (closed below): `eth1` is a name the demo fleet does not have, and an
        # unknown interface is a hard error rather than a no-op. Only the guarded
        # family is probed -- `networkctl` is absent on OpenRC, and Enterprise
        # Linux answers an empty table while its daemon sits stopped under
        # NetworkManager, so neither would contribute a candidate.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if runs_networkd(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print(
                "\n== Skipped (when guard runs_networkd): " + ", ".join(skipped) + " =="
            )
        if hosts:
            for name, table in (await gather_fact(hosts, NetworkdLinks)).items():
                spare = pick_spare_link(table)
                if spare is not None:
                    TARGETS[name] = spare
        print("\n== Derived target links (captured before either phase) ==")
        print(json.dumps(TARGETS))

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
    finally:
        # Close the snapshot connections the demo's ``run`` never owned.
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
