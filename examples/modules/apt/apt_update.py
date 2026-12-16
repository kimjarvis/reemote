# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Update apt repositories -- the standalone, stateless package-list refresh.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information (address, username and client
   key), which is exactly what JSON expresses -- and validate it up front with
   ``validate_inventory``, so a malformed file fails with an ``InventoryError`` naming
   the offending entry before any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan without touching any host).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes. The inventory is read
from the file named by ``--inventory`` (e.g. ``inventory.json``); edit that file to
target your machines.

``apt.update`` mirrors the baseline's ``apt.update``: it refreshes the package
lists with the bare ``apt-get update`` -- no non-interactive wrapper, since
``update`` asks no questions. By default it is **non-idempotent**: it reads
no fact and always reports a change, exactly like the stateless
``update=True`` prefix of ``apt.packages``. The script therefore yields the
always-update request first, then a second request with
``cache_valid_time=300``: in the apply phase the first update touches
``/var/lib/apt/periodic/update-success-stamp`` and the second sees a fresh
stamp and skips with no change, while in the prepare phase both requests
compare against the pre-deployment stamp. ``wait_for_lock=True`` (or an
int) makes apt wait for its lock instead of failing instantly, useful when
unattended-upgrades may hold it right after boot.

``cache_valid_time`` (Ansible's ``apt`` module option of the same name) gates
that yield on the in-namespace ``AptUpdateStamp`` fact -- the mtime of
``/var/lib/apt/periodic/update-success-stamp``, which ``apt-get update``
itself touches on success (the operation never yields a separate
``touch``). When ``cache_valid_time > 0`` and the stamp is at most that many
seconds old, the operation returns with reason ``apt update skipped, cache
is fresh`` and no change is reported, making it idempotent within that
window. The age is compared against the *controller's* UTC clock (Ansible's
shape -- a fact read of the target's clock would double the gather for a
gate that is only ever approximate); a missing or unreadable stamp counts
as stale, so the update still runs; ``cache_valid_time=0`` (the default)
keeps the always-update behaviour. This is the reversal of the earlier
"the baseline's ``cache_time`` is deliberately dropped" decision -- with
``AptUpdateStamp`` in-namespace, the Ansible-shaped parameter is expressible
without breaking the namespaces' zero-cross-module-import invariant (the
baseline reads the stamp through its ``files.File``/``server.Date`` pair).
The baseline's ``cache_time`` keyword is still absorbed by ``**kwargs``
with no effect -- the first-class spelling is ``cache_valid_time``,
matching Ansible. The example's first request keeps the default
(always update); its second sets ``cache_valid_time=300`` to demonstrate
the freshness skip.

Refreshing the lists writes to the root-owned ``/var/lib/apt`` state, so
the request is flagged ``sudo=True`` and the driver elevates its command.

Like the other apt examples, the request carries ``when=is_ubuntu``: the
predicate reads only static inventory data (``host.family``) and is a stable
module-level function, so both phases reach the same skip decision. The
driver skips a rejected request without materializing it -- the
``apt-get update`` command never runs on a non-Ubuntu host -- and plan and
log render ``[skipped: when guard is_ubuntu]``. The inventory file holds hosts
in the ``"Ubuntu"`` family alongside hosts in other families, so each run
refreshes the Ubuntu hosts and skips every other one. The example reads the
inventory file named by ``--inventory`` (e.g. ``inventory.json``) and assumes
the module's supporting software is already provisioned with
``provision_apt.py --inventory inventory.json --present True``; it does not
provision it itself. ``--check`` (``-c``) stops after the dry plan without
touching any host. The example creates no files of its own to clean up; it
only refreshes apt's index state, which apt re-fetches on demand.

Run it with::

    uv run python examples/modules/apt/apt_update.py --inventory inventory.json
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
    apt,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The apt provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_apt`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_apt import inventory_parser


def is_ubuntu(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. apt itself is the reason for the guard: on a
    non-Ubuntu host the request below would fail on a missing ``apt-get``
    binary, so the driver skips it instead.
    """
    return host.family == "Ubuntu"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Update once unconditionally, then again behind the freshness gate.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first request keeps the default ``cache_valid_time=0`` and always
    reports a change, exercising the stateless update path. The second reads
    the ``AptUpdateStamp`` fact through ``cache_valid_time=300``: in the
    apply phase the first update has just touched the stamp, so the second
    skips with no change; in the prepare phase both requests compare against
    the pre-deployment stamp.

    Refreshing the lists writes to the root-owned /var/lib/apt state, so both
    requests are flagged ``sudo=True`` and the driver elevates their commands
    over SSH.
    """
    yield op(
        apt.update,
        name="Update apt repositories",
        sudo=True,
        when=is_ubuntu,
    )
    yield op(
        apt.update,
        name="Update apt repositories again (freshness gate, no-op)",
        cache_valid_time=300,
        sudo=True,
        when=is_ubuntu,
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

        # --dry: prepare phase only. The first request plans a change without
        # reading a fact; the second reads ``AptUpdateStamp`` to decide
        # freshness. No command that mutates a host is sent. A request the
        # ``when`` guard rejects is planned as [skipped: when guard is_ubuntu]
        # without materializing it.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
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


if __name__ == "__main__":
    asyncio.run(main())