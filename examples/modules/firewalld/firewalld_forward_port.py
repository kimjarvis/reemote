# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Forward a port in a firewalld zone with ``firewalld.forward_port``.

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

``firewalld.forward_port`` is a reemote original (the baseline ships no
firewalld module): it redirects traffic arriving at ``port``/``protocol``
to ``to_port`` and/or ``to_addr``. The script manages two rules: port
80/tcp redirected to 8080 on the same host (the classic "unprivileged app
behind the well-known port" setup) and port 5432/tcp redirected to
10.0.0.5:5432 on another machine. At least one of ``to_port``/``to_addr``
is required (a ``ValueError`` otherwise); the remote rule additionally
needs masquerading enabled on the zone (``firewalld.masquerade``) for the
return path -- the same-host redirect does not. The operation is
idempotent on the ``FirewalldZones`` fact's ``forward_ports`` list, whose
canonical ``port=80:proto=tcp:toport=8080:toaddr=`` spelling
firewall-cmd prints; the same-host rule passes an explicit empty
``to_addr=""`` so the value the operation builds matches that listing
and repeated runs converge. With the default ``permanent=True`` it
dual-applies, permanent first. The script yields each rule twice: the
prepare phase plans the changes when the forwards are missing, while the
apply phase adds each on its first request and reports the second as a
no-op through the fresh per-step fact cache.

``firewall-cmd`` writes daemon state, so all four requests are flagged
``sudo=True`` and the driver elevates their commands over SSH.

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

The script does not leave the forwards in place: ``main`` re-reads the
permanent zone table through the ``FirewalldZones`` fact before the demo
adds the rules, and a restore pass driven from a ``finally`` acts on
that captured snapshot -- removing each forwarding rule when the zone
did not list it (``present=False``). ``--check`` stops after the dry plan
and skips the restore, and the firewalld package installed by the
provisioner stays installed. Even an interrupted demo therefore hands
the host back its original firewall configuration.

Run it with::

    uv run python examples/modules/firewalld/firewalld_forward_port.py --inventory inventory.json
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

# The zone and the two forwarding rules to ensure. Each rule is yielded
# twice with identical operation kwargs (only the log ``name`` differs),
# which makes the second request a guaranteed no-op in the apply phase.
# The same-host rule passes an explicit empty ``to_addr=""`` so the value
# the operation builds matches firewall-cmd's ``...:toaddr=`` listing.
ZONE = "public"
PORT = "80"
PROTOCOL = "tcp"
TO_PORT = "8080"
REMOTE_PORT = "5432"
REMOTE_TO_PORT = "5432"
TO_ADDR = "10.0.0.5"

# The permanent zone table re-read before the demo added the forward.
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
    """Forward 80/tcp to 8080 and 5432/tcp to 10.0.0.5:5432 -- twice each.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    Each rule's first request adds it to both scopes if missing; the
    second carries the same arguments and is a guaranteed no-op in the
    apply phase, because the first addition is already visible through
    the fresh per-step fact cache.

    ``firewall-cmd`` writes daemon state, so all four requests are flagged
    ``sudo=True`` and the driver elevates their commands over SSH.
    """
    yield op(
        firewalld.forward_port,
        name="Forward 80/tcp to 8080",
        zone=ZONE,
        port=PORT,
        protocol=PROTOCOL,
        to_port=TO_PORT,
        to_addr="",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        firewalld.forward_port,
        name="Forward 5432/tcp to 10.0.0.5:5432",
        zone=ZONE,
        port=REMOTE_PORT,
        protocol=PROTOCOL,
        to_port=REMOTE_TO_PORT,
        to_addr=TO_ADDR,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        firewalld.forward_port,
        name="Re-ensure 80 to 8080 forward (no-op)",
        zone=ZONE,
        port=PORT,
        protocol=PROTOCOL,
        to_port=TO_PORT,
        to_addr="",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        firewalld.forward_port,
        name="Re-ensure 5432 to 10.0.0.5:5432 forward (no-op)",
        zone=ZONE,
        port=REMOTE_PORT,
        protocol=PROTOCOL,
        to_port=REMOTE_TO_PORT,
        to_addr=TO_ADDR,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the firewall state the capture found.

    Branches only on ``ORIGINAL_ZONES`` -- the pre-deployment snapshot --
    so the restore pass stays deterministic across its phases. Each
    forwarding rule the zone did not list before the demo is removed
    again (``present=False``, dual-scope like the addition; both the
    ``port=...:toport=...`` and the ``:toaddr=``-terminated listing
    spellings count as present, so a pre-existing rule is left alone). An
    already-listed forward planned no change in the demo and needs none
    in the restore either; a host never captured (or a non-RedHat host,
    via ``when``) builds nothing. Restoring is itself fact-gated, so a
    removal of an already-absent rule plans a no-op rather than a failing
    ``--remove-forward-port``.
    """
    zones = ORIGINAL_ZONES.get(host.name)
    if zones is not None:
        record = zones.get(ZONE)
        if record is not None:
            for port, to_port, to_addr in (
                (PORT, TO_PORT, ""),
                (REMOTE_PORT, REMOTE_TO_PORT, TO_ADDR),
            ):
                forward = f"port={port}:proto={PROTOCOL}:toport={to_port}:toaddr={to_addr}"
                listed = any(
                    entry in (forward, forward.removesuffix(":toaddr="))
                    for entry in record["forward_ports"]
                )
                if not listed:
                    yield op(
                        firewalld.forward_port,
                        name=f"Remove the {port}/{PROTOCOL} forward",
                        zone=ZONE,
                        port=port,
                        protocol=PROTOCOL,
                        to_port=to_port,
                        to_addr=to_addr,
                        present=False,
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

        # Capture the permanent zone table before the demo adds the forward.
        # The restore pass removes exactly the forwards the zone did not
        # list here.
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
        # The undo pass runs even when the demo failed midway -- a partially
        # applied ``--add-forward-port`` is still handed back -- but not on a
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