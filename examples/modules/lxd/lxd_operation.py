# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: wait on an LXD background operation on real Ubuntu and RedHat hosts.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**
(asyncssh):

1. Read the inventory file named by the required ``-i``/``--inventory`` argument (e.g.
   ``inventory.json``) and parse it as JSON -- an inventory is just a list of
   dictionaries, which is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError`` naming
   the offending entry, *before* any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects. Every request is flagged ``sudo=True``, so the ``lxc`` client
   talks to the LXD daemon socket as root -- no password travels through
   operation arguments, plans or logs.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

``lxd.operation`` is the low-level primitive for LXD's asynchronous
mutations (image downloads, copies, migrations): ``wait=True`` polls the
``LxdOperations`` fact every ``interval`` seconds until the operation
leaves the running list or ``timeout`` expires (``WaitTimeoutError``);
``cancel=True`` cancels a still-running operation, idempotently. The
``OPERATION_ID`` constant below is a placeholder -- list live operations
with ``lxd_lxd_operations.py`` first. Waiting on an id that is no longer
registered succeeds at once, so the script runs even unedited.

The deploy yields the same wait request twice: waiting is STATELESS, so
BOTH requests run in the apply phase -- neither is a no-op; the second
simply finds the operation already finished (or unregistered) and
succeeds on its first poll.

**Host prerequisite.** This example assumes LXD is already provisioned on the
hosts and does not provision it: run the standalone sibling
``provision_lxd.py`` first with ``--inventory inventory.json --present True``
(the same script with ``--present False`` removes the snap and returns the
hosts to their pre-provision state). On Ubuntu and RedHat it installs the
``lxd`` snap (pinned to the ``6/stable`` channel), enables EPEL ``snapd`` and
its ``/usr/sbin`` wrappers on RedHat, runs ``lxd init --auto`` and adds the
login user to the ``lxd`` group. The example only imports utility functions
such as ``inventory_parser`` from that script.

Pass ``--check`` to stop after the dry-run plan without applying anything.
The example only waits on an operation id and creates nothing, so there is
nothing to undo.

Every request carries ``when=is_supported``, the declarative eligibility guard: the
predicate composes the ``"Ubuntu"`` and ``"RedHat"`` single-family guards, reading only
**static** inventory data -- ``host.family``, set by the ``"family"`` key of the inventory
entry -- and stays a stable module-level function, so the prepare and apply phases reach
the same skip decision. The driver skips a rejected request without materializing it, so on
hosts outside those two families neither the commands nor the facts behind them run,
and plan and log render the step as ``[skipped: when guard is_supported]`` in its
lockstep slot. The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``); replace it with your own file to target your machines.

Run it with::

    uv run python examples/modules/lxd/lxd_operation.py --inventory inventory.json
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
    WaitTimeoutError,
    format_log,
    format_plan,
    lxd,
    op,
    run,
    validate_inventory,
)

# The LXD provisioning helper sits beside this script; add its directory
# to sys.path so ``import provision_lxd`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_lxd import inventory_parser

# Placeholder operation UUID: replace with a live operation's id -- see
# lxd_lxd_operations.py. An unregistered id succeeds on the first poll.
OPERATION_ID = "00000000-0000-0000-0000-000000000000"

def is_ubuntu(host: Host) -> bool:
    """``when`` guard half: the host belongs to the ``"Ubuntu"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. One half of
    :func:`is_supported`, the guard this example's requests actually carry.
    """
    return host.family == "Ubuntu"


def is_redhat(host: Host) -> bool:
    """``when`` guard half: the host belongs to the ``"RedHat"`` OS family.

    The same static read of ``host.family``, and the other half of
    :func:`is_supported`. LXD reaches Enterprise Linux through the EPEL
    ``snapd`` package, which ``provision_lxd.py`` installs before this
    example deploys.
    """
    return host.family == "RedHat"


def is_supported(host: Host) -> bool:
    """``when`` guard: the host runs LXD, i.e. is Ubuntu or RedHat.

    Composes the two single-family guards, so it still reads only static
    inventory data inside a stable module-level function. Both families are
    the ones ``provision_lxd.py`` brings LXD up on before this example
    deploys (see the module docstring); the Alpine demo host fails the guard
    and is never contacted.
    """
    return is_ubuntu(host) or is_redhat(host)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Wait for OPERATION_ID to finish, twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    Querying background operations needs the LXD daemon socket, so every
    request is flagged ``sudo=True`` and rides under root.
    """
    yield op(
        lxd.operation,
        name="Wait for the background operation",
        operation_id=OPERATION_ID,
        wait=True,
        timeout=60.0,
        interval=5.0,
        sudo=True,
        when=is_supported,
    )
    yield op(
        lxd.operation,
        name="Wait for the background operation (again)",
        operation_id=OPERATION_ID,
        wait=True,
        timeout=60.0,
        interval=5.0,
        sudo=True,
        when=is_supported,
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

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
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
    except (
        CommandError,
        HostConnectionError,
        PrivilegeError,
        WaitTimeoutError,
    ) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # WaitTimeoutError raised when the operation outlives the timeout.
        # Print that message -- no traceback -- and exit non-zero so the
        # failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())