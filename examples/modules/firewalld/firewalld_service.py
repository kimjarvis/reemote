# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Define a custom firewalld service with ``firewalld.service``.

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

``firewalld.service`` is a reemote original (the baseline ships no firewalld
module): it manages the service *definition* -- a named port/protocol
bundle, here ``webapp`` with destination ports 8080/tcp and 8443/tcp, a
source-port range 6000-6010/tcp, the ``gre`` protocol and the
``nf_conntrack_ftp`` helper module -- so zones can open the app by name
(``firewalld.zone_service``) instead of scattering raw port rules.
Definitions live in the **permanent** configuration only
(firewalld has no runtime definition store), so this operation has no
``permanent`` argument; the runtime picks a new definition up on the
next reload. The listed members are additive -- the operation ensures
each port/source-port/protocol/module and the display text is present,
and never removes unlisted members from an existing definition. It is
idempotent on a single ``firewall-cmd --permanent --info-service`` probe
of the one definition -- not the ``FirewalldServices`` table, which
costs one CLI round-trip per definition and runs to ~50s on a modern
daemon (issue #115). The probe greps the definition's XML for the
``short``/``description`` display text in the same round-trip, because
``firewall-cmd`` never prints those two lines itself (issue #116) --
without that the operation would compare a desired text against an
always-empty CLI read and re-issue ``--set-short`` forever. The member
tuples are
module-level constants: ``op()`` requires hashable arguments, so lists
are rejected by design. The script yields the *same* request twice: on
a host without the definition the prepare phase plans both as changes,
while the apply phase creates it on the first and reports the second as
a no-op through the fresh per-step fact cache.

``firewall-cmd`` writes daemon state, so both requests are flagged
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

The script does not leave the definition behind: ``main`` re-reads the
permanent service table through the ``FirewalldServices`` fact before the
demo ensures the definition, and a restore pass driven from a ``finally``
acts on that captured snapshot -- deleting the whole definition when the
permanent table did not list it (``present=False``, followed by a reload
to drop the runtime copy). Members the demo added to a definition that
already existed are left in place: the operation is additive, so
``firewall-cmd`` offers no per-member removal for it. ``--check`` stops
after the dry plan and skips the restore, and the firewalld package
installed by the provisioner stays installed. Even an interrupted demo
therefore hands the host back its original firewall configuration.

Run it with::

    uv run python examples/modules/firewalld/firewalld_service.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    FirewalldServices,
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

# The service definition to ensure. Shared by both requests below so they
# carry identical operation kwargs (only the log ``name`` differs), which
# makes the second a guaranteed no-op in the apply phase. Tuples, not
# lists: op() arguments must be hashable.
SERVICE = "webapp"
PORTS = ("8080/tcp", "8443/tcp")
SOURCE_PORTS = ("6000-6010/tcp",)
PROTOCOLS = ("gre",)
MODULES = ("nf_conntrack_ftp",)
SHORT = "WebApp"
DESCRIPTION = "Application tier HTTP and HTTPS ports"

# The permanent service table re-read before the demo ensured the
# definition. Filled by ``main``; ``restore_deploy`` reads only this
# static snapshot, so its two phases agree, and offline it is empty --
# the restore builds nothing.
ORIGINAL_SERVICES: dict[str, dict] = {}


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Define the webapp service -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first request creates the definition and its members if missing;
    the second carries the same arguments and is a guaranteed no-op in the
    apply phase, because the first change is already visible through the
    fresh per-step fact cache.

    ``firewall-cmd`` writes daemon state, so both requests are flagged
    ``sudo=True`` and the driver elevates their commands over SSH.
    """
    yield op(
        firewalld.service,
        name="Define webapp service",
        service=SERVICE,
        ports=PORTS,
        source_ports=SOURCE_PORTS,
        protocols=PROTOCOLS,
        modules=MODULES,
        short=SHORT,
        description=DESCRIPTION,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        firewalld.service,
        name="Re-ensure webapp service (no-op)",
        service=SERVICE,
        ports=PORTS,
        source_ports=SOURCE_PORTS,
        protocols=PROTOCOLS,
        modules=MODULES,
        short=SHORT,
        description=DESCRIPTION,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the firewall state the capture found.

    Branches only on ``ORIGINAL_SERVICES`` -- the pre-deployment snapshot --
    so the restore pass stays deterministic across its phases. A definition
    the permanent table did not list before the demo is deleted whole
    (``present=False``, permanent-only) and a reload drops its lingering
    runtime copy; members the demo added to a pre-existing definition
    cannot be removed (the operation is additive, so firewall-cmd has no
    per-member removal), and the original display text of such a definition
    is left as the demo set it. An already-defined service planned no
    change in the demo and needs none in the restore either; a host never
    captured (or a non-RedHat host, via ``when``) builds nothing.
    Restoring is itself fact-gated, so a delete of an already-absent
    definition plans a no-op rather than a failing ``--delete-service``.
    """
    services = ORIGINAL_SERVICES.get(host.name)
    if services is not None and SERVICE not in services:
        yield op(
            firewalld.service,
            name=f"Delete the {SERVICE} service definition",
            service=SERVICE,
            present=False,
            sudo=True,
            when=is_redhat,
        )
        yield op(
            firewalld.reload,
            name=f"Drop {SERVICE} from the runtime",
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

        # Capture the permanent service table before the demo ensures the
        # definition. The restore pass deletes exactly the definitions
        # absent from here.
        ORIGINAL_SERVICES.update(await gather_fact(hosts, FirewalldServices))
        restore_needed = bool(ORIGINAL_SERVICES)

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
        # The undo pass runs even when the demo failed midway -- a
        # definition the first request created is still deleted again --
        # but not on a ``--check`` dry run, which made no host changes to
        # undo.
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