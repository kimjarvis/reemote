# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: update an LXD instance's configuration on real Ubuntu and RedHat hosts.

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

``lxd.instance_config`` is the dedicated reconciliation half of
``lxd.instance`` for an instance that must already exist. It reads the
``LxdInstanceConfig`` fact (the REST instance document via ``lxc
query``) and compares desired keys against the instance's OWN config --
an inherited profile value is not an own key, so setting it IS a change.
Drifted ``devices`` are removed and re-added, and a ``profiles`` tuple
is assigned wholesale when it differs (``None`` leaves the current list
alone). Config keys are only SET, never unset. A missing instance raises
``OperationError`` in prepare, so the script bootstraps ``web1`` first (see
below).

The deploy yields the same set request twice: the second is a guaranteed
no-op in the apply phase, because the first set is visible to it through
the fresh per-step fact cache (in the prepare phase, where nothing is
sent, both plan as changes).

**Host prerequisite.** This example assumes LXD is already provisioned on the
hosts and does not provision it: run the standalone sibling
``provision_lxd.py`` first with ``--inventory inventory.json --present True``
(the same script with ``--present False`` removes the snap and returns the
hosts to their pre-provision state). On Ubuntu and RedHat it installs the
``lxd`` snap (pinned to the ``6/stable`` channel), enables EPEL ``snapd`` and
its ``/usr/sbin`` wrappers on RedHat, runs ``lxd init --auto`` and adds the
login user to the ``lxd`` group. The example only imports utility functions
such as ``inventory_parser`` from that script.

The example first runs a bootstrap deploy that creates the ``web1`` instance
(``lxd.instance``) so the guarded configuration can reconcile against it. With
``--check`` it probes that setup with a dry plan, reports hosts where ``web1``
is missing and stops, otherwise printing the guarded dry plan without changing
any host. After the main deploy a ``finally`` cleanup deploy removes ``web1``
(and with it the configuration) even when the apply failed -- skipped under
``--check``; a cleanup failure does not mask an apply failure, and exits
non-zero after a successful apply.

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

    uv run python examples/modules/lxd/lxd_instance_config.py --inventory inventory.json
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
    """Create the web1 instance the guarded configuration targets.

    ``lxd.instance_config`` raises ``OperationError`` in prepare on a missing
    instance, so ``web1`` has to exist before the main run's prepare phase reads
    ``LxdInstanceConfig``. ``lxd.instance`` is idempotent on the ``LxdInstances``
    fact, so a sweep that died before cleanup converges without re-creating it;
    the request carries ``sudo=True`` and ``when=is_supported``.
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
    """Set web1's memory limit, twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    Configuring an instance needs the LXD daemon socket, so every request
    is flagged ``sudo=True`` and rides under root.
    """
    yield op(
        lxd.instance_config,
        name="Set web1 memory limit",
        instance="web1",
        config=("limits.memory=2GB",),
        sudo=True,
        when=is_supported,
    )
    yield op(
        lxd.instance_config,
        name="Set web1 memory limit (again)",
        instance="web1",
        config=("limits.memory=2GB",),
        sudo=True,
        when=is_supported,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the web1 instance (and its configuration) after the main deploy.

    ``present=False`` stops a running instance then deletes it, restoring the
    host to its pre-example state; the request carries ``sudo=True`` and the
    same ``when=is_supported`` guard as the deploy.
    """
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
            # Read-only preview: probe the bootstrap deploy with a dry plan. A
            # missing instance makes the guarded deploy's prepare read fail, so
            # report the hosts that need bootstrap instead of creating anything.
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
            # Create the web1 instance before the deploy's prepare phase reads
            # ``LxdInstanceConfig`` (see bootstrap()).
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
    except (CommandError, HostConnectionError, OperationError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # OperationError a missing instance raises in prepare. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())