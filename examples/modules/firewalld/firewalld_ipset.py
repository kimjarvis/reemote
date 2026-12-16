# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage an ipset and its entries with ``firewalld.ipset``.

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

``firewalld.ipset`` is a reemote original (the baseline ships no firewalld
module): it manages a named IP set -- here ``blocked``, a ``hash:ip``
set created with the ``family=inet`` option and holding two addresses --
the dynamic block/allow list a zone rule references as ``ipset:blocked``
(bind it with ``firewalld.source``). Existence is permanent-only
(``--new-ipset`` has no runtime form; the runtime copy appears after a
reload), while entries dual-apply with the default ``permanent=True``.
Creation options are applied by ``--new-ipset`` alone; changing an
existing set's options needs a destroy/recreate. Entries are additive:
the operation ensures each listed entry is present and never removes
unlisted ones, so an
intrusion responder's runtime additions survive a config-management
run. An existing set whose ``type`` differs from ``ipset_type`` raises
``ValueError`` rather than silently rebuilding it. The entry tuples are
module-level constants: ``op()`` requires hashable arguments, so lists
are rejected by design. The script yields the *same* request twice: on
a host without the set the prepare phase plans both as changes, while
the apply phase creates it on the first and reports the second as a
no-op through the fresh per-step fact cache.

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

The script does not leave the set behind: ``main`` re-reads the
permanent ipset table through the ``FirewalldIpSets`` fact before the
demo ensures the set, and a restore pass driven from a ``finally`` acts
on that captured snapshot -- deleting the whole set when the permanent
table did not list it (``present=False`` with no entries, followed by a
reload to drop the runtime copy) or removing only the entries the demo
added to a pre-existing set. ``--check`` stops after the dry plan and
skips the restore, and the firewalld package installed by the
provisioner stays installed. Even an interrupted demo therefore hands
the host back its original firewall configuration.

Run it with::

    uv run python examples/modules/firewalld/firewalld_ipset.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    FirewalldIpSets,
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

# The ipset to ensure. Shared by both requests below so they carry
# identical operation kwargs (only the log ``name`` differs), which makes
# the second a guaranteed no-op in the apply phase. Tuples, not lists:
# op() arguments must be hashable.
IPSET_NAME = "blocked"
IPSET_TYPE = "hash:ip"
ENTRIES = ("203.0.113.50", "198.51.100.25")
IPSET_OPTIONS = ("family=inet",)

# The permanent ipset table re-read before the demo ensured the set.
# Filled by ``main``; ``restore_deploy`` reads only this static snapshot,
# so its two phases agree, and offline it is empty -- the restore builds
# nothing.
ORIGINAL_IPSETS: dict[str, dict] = {}


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family in SUPPORTED_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the blocked ipset -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first request creates the set (permanent) and adds the entries to
    the scopes where the set exists; the second carries the same
    arguments and is a guaranteed no-op in the apply phase, because the
    first change is already visible through the fresh per-step fact
    cache.

    ``firewall-cmd`` writes daemon state, so both requests are flagged
    ``sudo=True`` and the driver elevates their commands over SSH.
    """
    yield op(
        firewalld.ipset,
        name="Ensure blocked ipset",
        ipset_name=IPSET_NAME,
        ipset_type=IPSET_TYPE,
        entries=ENTRIES,
        options=IPSET_OPTIONS,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        firewalld.ipset,
        name="Re-ensure blocked ipset (no-op)",
        ipset_name=IPSET_NAME,
        ipset_type=IPSET_TYPE,
        entries=ENTRIES,
        options=IPSET_OPTIONS,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the firewall state the capture found.

    Branches only on ``ORIGINAL_IPSETS`` -- the pre-deployment snapshot
    -- so the restore pass stays deterministic across its phases. A set
    the permanent table did not list before the demo is deleted whole
    (``present=False`` with no entries, permanent-only) and a reload
    drops its lingering runtime copy; a set that already existed gets
    only the entries the demo added removed again (entries are additive,
    so removal must name them). An already-ensured set planned no change
    in the demo and needs none in the restore either; a host never
    captured (or a non-RedHat host, via ``when``) builds nothing.
    Restoring is itself fact-gated, so a delete of an already-absent set
    plans a no-op rather than a failing ``--delete-ipset``.
    """
    ipsets = ORIGINAL_IPSETS.get(host.name)
    if ipsets is not None:
        record = ipsets.get(IPSET_NAME)
        if record is None:
            yield op(
                firewalld.ipset,
                name=f"Delete the {IPSET_NAME} ipset",
                ipset_name=IPSET_NAME,
                present=False,
                sudo=True,
                when=is_redhat,
            )
            yield op(
                firewalld.reload,
                name=f"Drop {IPSET_NAME} from the runtime",
                sudo=True,
                when=is_redhat,
            )
        else:
            added = tuple(
                entry for entry in ENTRIES if entry not in record["entries"]
            )
            if added:
                yield op(
                    firewalld.ipset,
                    name=f"Remove the demo entries from {IPSET_NAME}",
                    ipset_name=IPSET_NAME,
                    entries=added,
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

        # Capture the permanent ipset table before the demo ensures the set.
        # The restore pass deletes exactly the sets (and entries) absent
        # from here.
        ORIGINAL_IPSETS.update(
            await gather_fact(hosts, FirewalldIpSets, permanent=True)
        )
        restore_needed = bool(ORIGINAL_IPSETS)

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
        # The undo pass runs even when the demo failed midway -- a set the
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