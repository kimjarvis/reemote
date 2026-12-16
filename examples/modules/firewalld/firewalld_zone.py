# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage a custom firewalld zone with ``firewalld.zone``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
   parse it as JSON -- an inventory is just a list of dictionaries, which is exactly
   what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host``
lazily opens an asyncssh connection from its ``connection`` data, gathers
facts and runs commands for real, and ``run`` closes those connections when
it finishes. ``run`` is a coroutine, so ``main`` is async and driven by
``asyncio.run``.

``firewalld.zone`` is a reemote original (the baseline ships no firewalld
module): it manages the zone's *existence and properties* -- target,
short and description -- not the rules inside it (those are the
membership operations, e.g. ``firewalld.zone_service``). It is idempotent
on the ``FirewalldZones`` fact: existence is permanent-only (a new zone
appears at runtime after a reload), and its properties (target, short,
description) are permanent-only too -- firewall-cmd rejects a runtime
``--set-target``/``--set-short``/``--set-description`` ("Option can be used
only with --permanent"), so they are set in the permanent scope and the
runtime copy inherits them on the reload below. The fact sources the
``short``/``description`` from each zone's definition XML, not the
``--list-all-zones`` text -- firewall-cmd never prints the display lines
(issue #116) -- so a matching text converges as a no-op instead of
re-issuing ``--set-short`` on every apply. The script yields the
*same* request twice and then a
``firewalld.reload``: on a host without the zone the prepare phase plans
both zone requests as changes, while the apply phase creates it on the
first and reports the second as a no-op through the fresh per-step fact
cache; the reload (stateless -- it always runs) then copies the new zone
into the runtime configuration so later membership operations find it
in both scopes.

``firewall-cmd`` writes daemon state, so every request is flagged
``sudo=True`` and the driver elevates its commands over SSH.

The example assumes firewalld is already installed and running on the
supported hosts: run ``provision_firewalld.py --inventory inventory.json
--present True`` first if it is not. The example does not provision the
daemon itself -- it only imports the shared inventory parser from that
script. firewalld's daemon performs the privileged kernel work, so
``firewall-cmd`` mutations succeed even when sudo lands in a confined
SELinux domain.

Every request carries ``when=is_redhat``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``\"family\"`` key of the inventory entry -- and is a stable module-level function, so
the prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"RedHat"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot. The inventory is read from
the file named by ``--inventory`` (e.g. ``inventory.json``); edit that file to
target your machines.

The script does not leave the zone behind: ``main`` re-reads the permanent
zone table through the ``FirewalldZones`` fact before the demo ensures the
zone, and a restore pass driven from a ``finally`` acts on that captured
snapshot -- deleting a zone the permanent table did not list
(``present=False``, permanent-only) and reloading so the runtime copy goes
with it, or restoring the original target/short/description on a zone that
already existed. ``--check`` stops after the dry plan and skips the restore,
and the firewalld package installed by the provisioner stays installed.
Even an interrupted demo therefore hands the host back its original
firewall configuration.

Run it with::

    uv run python examples/modules/firewalld/firewalld_zone.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    FirewalldZones,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    firewalld,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_firewalld import SUPPORTED_FAMILIES, inventory_parser

# The custom zone to ensure, with its properties. Shared by both zone
# requests below so they carry identical operation kwargs (only the log
# ``name`` differs), which makes the second a guaranteed no-op in the
# apply phase.
ZONE = "webapp"
ZONE_TARGET = "ACCEPT"
ZONE_SHORT = "WebApp"
ZONE_DESCRIPTION = "Application tier zone"

# The permanent zone table re-read before the demo ensured the zone.
# Filled by ``main``; ``restore_deploy`` reads only this static snapshot,
# so its two phases agree, and offline it is empty -- the restore builds
# nothing.
ORIGINAL_ZONES: dict[str, dict] = {}


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the webapp zone -- twice, to show idempotence -- then reload.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first request creates the zone and sets its properties if needed;
    the second carries the same arguments and is a guaranteed no-op in the
    apply phase, because the first change is already visible through the
    fresh per-step fact cache. The reload is stateless (it always runs)
    and copies the new permanent zone into the runtime configuration.

    ``firewall-cmd`` writes daemon state, so every request is flagged
    ``sudo=True`` and the driver elevates its commands over SSH.
    """
    yield op(
        firewalld.zone,
        name="Ensure webapp zone",
        zone=ZONE,
        target=ZONE_TARGET,
        short=ZONE_SHORT,
        description=ZONE_DESCRIPTION,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        firewalld.zone,
        name="Re-ensure webapp zone (no-op)",
        zone=ZONE,
        target=ZONE_TARGET,
        short=ZONE_SHORT,
        description=ZONE_DESCRIPTION,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        firewalld.reload,
        name="Apply permanent zone to runtime",
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the firewall state the capture found.

    Branches only on ``ORIGINAL_ZONES`` -- the pre-deployment snapshot --
    so the restore pass stays deterministic across its phases. A zone the
    permanent table did not list before the demo is deleted again
    (``present=False``, permanent-only) and a reload drops its lingering
    runtime copy; a zone that already existed gets its captured
    target/short/description handed back (an originally unset
    short/description is left as the demo set it -- firewall-cmd has no way
    to unset one and the demo hosts do not carry such a zone). An
    already-ensured zone planned no change in the demo and needs none in
    the restore either; a host never captured (or a non-RedHat host, via
    ``when``) builds nothing. Restoring is itself fact-gated, so a delete
    of an already-absent zone plans a no-op rather than a failing
    ``--delete-zone``.
    """
    zones = ORIGINAL_ZONES.get(host.name)
    if zones is not None:
        record = zones.get(ZONE)
        if record is None:
            yield op(
                firewalld.zone,
                name=f"Delete the {ZONE} zone",
                zone=ZONE,
                present=False,
                sudo=True,
                when=is_redhat,
            )
            yield op(
                firewalld.reload,
                name=f"Drop {ZONE} from the runtime",
                sudo=True,
                when=is_redhat,
            )
        else:
            yield op(
                firewalld.zone,
                name=f"Restore the {ZONE} zone properties",
                zone=ZONE,
                target=record["target"],
                short=record["short"] or None,
                description=record["description"] or None,
                sudo=True,
                when=is_redhat,
            )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    restore_needed = False
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")

        # Capture the permanent zone table before the demo ensures the zone.
        # The restore pass deletes exactly the zones absent from here.
        ORIGINAL_ZONES.update(await gather_fact(hosts, FirewalldZones, permanent=True))
        restore_needed = bool(ORIGINAL_ZONES)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close the capture connections the demo's ``run`` never owned.
        await asyncio.gather(*(host.aclose() for host in hosts))
        # The undo pass runs even when the demo failed midway -- a zone the
        # first request created is still deleted again -- but not on a
        # ``--check`` dry run, which made no host changes to undo.
        if restore_needed and not args.check:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the firewall configuration altered,
                # so it must exit non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())