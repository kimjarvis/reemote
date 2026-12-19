# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: copy an LXD instance on real Ubuntu and RedHat hosts.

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
   (``--check`` probes the example bootstrap setup read-only and stops before any
   change).

``lxd.instance_copy`` copies an instance to a new name, locally or to
another configured remote (``dest_remote``). On the SAME daemon it is
idempotent on the DESTINATION's existence -- the ``LxdInstances`` fact
is read and an existing destination is a no-op (no refresh semantics;
delete it first to re-copy). A CROSS-REMOTE copy cannot read the
destination's fact through this host's CLI scope, so it is STATELESS and
always yields; the CLI itself fails if the destination name is taken.
``instance_only=True`` drops the snapshots, ``stateless=True`` drops the
runtime state. The source must already exist (the CLI fails the copy at
apply time otherwise), so the script bootstraps ``web1`` first (see below).

The deploy yields the same local copy request twice: the second is a
guaranteed no-op in the apply phase, because the first copy's destination
is visible to it through the fresh per-step fact cache (in the prepare
phase, where nothing is sent, both plan as changes).

**Host prerequisite.** This example assumes LXD is already provisioned on the
hosts and does not provision it: run the standalone sibling
``provision_lxd.py`` first with ``--inventory inventory.json --present True``
(the same script with ``--present False`` removes the snap and returns the
hosts to their pre-provision state). On Ubuntu and RedHat it installs the
``lxd`` snap (pinned to the ``6/stable`` channel), enables EPEL ``snapd`` and
its ``/usr/sbin`` wrappers on RedHat, runs ``lxd init --auto`` and adds the
login user to the ``lxd`` group. The example only imports utility functions
such as ``inventory_parser`` from that script.

The example first runs a bootstrap deploy that creates the ``web1`` source
instance (``lxd.instance``). With ``--check`` it probes that setup with a dry
plan, reports hosts where ``web1`` is missing and stops, otherwise printing the
guarded dry plan without changing any host. After the main deploy a ``finally``
cleanup deploy removes the ``web1-copy`` destination and then the ``web1`` source
even when the apply failed -- skipped under ``--check``; a cleanup failure does
not mask an apply failure, and exits non-zero after a successful apply.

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

    uv run python examples/modules/lxd/lxd_instance_copy.py --inventory inventory.json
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


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Create the web1 source instance the guarded copy needs.

    The copy's source must already exist -- ``lxc copy`` fails at apply time on
    a missing one and the ``LxdInstances`` fact read in prepare needs the daemon
    up -- so ``web1`` is created before the main run. ``lxd.instance`` is
    idempotent on the ``LxdInstances`` fact, so a sweep that died before cleanup
    converges without re-creating it; the request carries ``sudo=True`` and
    ``when=is_supported``.
    """
    yield op(
        lxd.instance,
        name="Create the example web1 instance",
        instance="web1",
        image="ubuntu:24.04",
        profiles=("default",),
        sudo=True,
        when=is_supported,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure web1 is copied to web1-copy, twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    Copying an instance needs the LXD daemon socket, so every request is
    flagged ``sudo=True`` and rides under root.
    """
    yield op(
        lxd.instance_copy,
        name="Copy web1 to web1-copy",
        instance="web1",
        dest_instance="web1-copy",
        sudo=True,
        when=is_supported,
    )
    yield op(
        lxd.instance_copy,
        name="Copy web1 to web1-copy (again)",
        instance="web1",
        dest_instance="web1-copy",
        sudo=True,
        when=is_supported,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the web1-copy destination and the web1 source after the main deploy.

    The destination goes first, then the source, both with ``present=False`` so
    a running instance is stopped and deleted; each request carries ``sudo=True``
    and the same ``when=is_supported`` guard as the deploy.
    """
    yield op(
        lxd.instance,
        name="Remove web1-copy instance",
        instance="web1-copy",
        present=False,
        sudo=True,
        when=is_supported,
    )
    yield op(
        lxd.instance,
        name="Remove web1 instance",
        instance="web1",
        present=False,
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

        if args.check:
            # Read-only preview: probe the bootstrap deploy with a dry plan. The
            # source must exist before the guarded copy's prepare read, so report
            # the hosts that need bootstrap instead of creating anything.
            print("\n== Check (read-only): probing the example setup ==")
            bootstrap_plans, _, _hosts = await run(inventory, bootstrap, dry=True)
            print("\n== Bootstrap plan (prepare phase, --dry) ==")
            print(format_plan(bootstrap_plans))
            missing = [
                host_name
                for host_name, host_plans in bootstrap_plans.items()
                if any(planned.changed for planned in host_plans)
            ]
            if missing:
                print(
                    "\nExample instance web1 is not present on "
                    + ", ".join(missing)
                    + "; skipping the guarded plan "
                    "(run without --check to create it)."
                )
                return
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Guarded plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        ok = False
        try:
            # Create the web1 source instance before the copy deploy runs (see
            # bootstrap()).
            print("\n== Bootstrapping the example instance ==")
            await run(inventory, bootstrap)
            # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
            # so the plan reflects each host's real pre-deployment state; no command
            # that mutates a host is sent.
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Guarded plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove this example's artifacts after both success and failure; a
            # cleanup error must not replace the apply failure, but exits
            # non-zero after a successful apply.
            print("\n== Cleaning up example artifacts ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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
        # whose message names the host and the failing command -- including the
        # CLI's failure to copy a missing source at apply time. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())