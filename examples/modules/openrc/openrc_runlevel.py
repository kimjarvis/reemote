# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Assign a service to an OpenRC runlevel with ``openrc.runlevel``.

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
real, and ``run`` closes those connections when it finishes. The inventory is read from
the file named by ``--inventory`` (e.g. ``inventory.json``); edit that file to target
your machines.

The example assumes the module's supporting software is already provisioned with
``provision_openrc.py --inventory inventory.json --present True``; it does not
provision it itself. OpenRC ships with Alpine, so that prerequisite is an explicit
no-op; the example only imports ``inventory_parser`` from that helper.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``openrc.runlevel`` is a reemote original with no baseline counterpart:
the baseline folds the boot assignment into ``openrc.service``'s ``enabled``
option, so managing an assignment *without* touching the runtime state
needs the whole service operation with ``running=None``. This standalone
operation is the dedicated runlevel-membership verb: ``enabled=True``
(default) compares the ``OpenrcEnabled`` fact for the requested ``runlevel``
(default ``"default"``) and yields ``rc-update add <service> <runlevel>``
only when the service is not assigned; ``enabled=False`` yields
``rc-update del`` only when it is. The runtime state is never touched --
assigning a service to a runlevel only means it *will* start when that
runlevel is entered (at boot, or via ``openrc <runlevel>``).

The example assigns ``crond`` -- which every stock Alpine install ships -- in
both the ``default`` (boot-persistence) and non-default ``boot`` runlevels, and
exercises every branch:

* assign ``crond`` to ``default`` twice (the prepare phase plans both as changes
  when crond is not yet assigned; the apply phase adds on the first and reports
  the second as a no-op through the fresh per-step fact cache);
* remove it from ``default`` twice (``enabled=False`` renders ``rc-update del
  crond default``), then assign it back and repeat the no-op, so the deploy
  ends with ``crond`` assigned to ``default``;
* assign it to the non-default ``boot`` runlevel twice, then remove it from
  ``boot`` twice, leaving ``crond`` unassigned in ``boot``.

A read-only ``OpenrcEnabled`` snapshot of both runlevels is taken before the
deploy. The cleanup run in a ``finally`` restores each captured membership, so
the shared hosts come back exactly as the sweep found them even if the deploy
fails partway or a host started in a different state. The cleanup is skipped
under ``--check`` so check mode makes no host changes.

There is no existence validation: the baseline's enabled branch does not check
the init script either, so a service without an ``/etc/init.d`` script --
or a runlevel that does not exist -- fails in ``rc-update`` itself at apply
time as a ``CommandError``. The ``boot`` runlevel exists on every stock Alpine
host; ``crond`` is already a known service, so both directions stay safe.

``rc-update`` writes the root-owned ``/etc/runlevels`` tree, so the
requests are flagged ``doas=True`` and the driver elevates their commands.
``doas`` rather than ``sudo`` because the Alpine host has no ``sudo``
installed at all -- ``sudo rc-update`` would die with ``sh: sudo: not
found`` (exit 127) before reaching OpenRC. ``doas`` is passwordless here:
reemote always runs ``doas -n``, which fails rather than prompts, so the
host must grant the login user a ``permit nopass`` rule in
``/etc/doas.conf`` (see ``examples/demonstrations/privilege/
privilege_doas.py``); without one the driver raises ``PrivilegeError``. No
target user is named, so the command sent is a bare ``doas -n rc-update add
crond default`` (doas already targets root, so there is no ``-u``).

Every request also carries ``when=is_alpine``, the declarative eligibility guard (see
``examples/demonstrations/composition/composed_when_guard.py``). Two rules make it
deterministic: the predicate reads only **static** inventory data -- ``host.family``,
set by the ``"family"`` key of the inventory entry -- never a mutable fact, and it is a
stable module-level function, so the prepare and apply phases reach the same skip
decision. ``when`` is a meta-parameter like ``doas``: captured on the request, never
forwarded to the operation, and skipped by the *driver*, so every host keeps the
identical ten-request schedule (no ``if`` in the deploy body) and each request still
consumes its lockstep slot. On a host the guard rejects, the plan and the run log render
the step as ``[skipped: when guard is_alpine]`` and none of its commands -- nor the
``OpenrcEnabled`` facts behind it -- is materialized at all. The shared
``inventory.json`` holds hosts in the ``"Alpine"`` family alongside hosts in other
families, so the run visibly manages crond on the Alpine hosts and skips every other
one. ``--check`` (``-c``) stops after the dry plan without touching any host.

Run it with::

    uv run python examples/modules/openrc/openrc_runlevel.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OpenrcEnabled,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
    op,
    openrc,
    run,
    validate_inventory,
)

# The OpenRC provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_openrc`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_openrc import inventory_parser

# The service to assign: crond ships with every stock Alpine install, so the
# example needs no package installation first.
SERVICE = "crond"

# The runlevel to assign it to: "default" is the multi-user runlevel a stock
# Alpine boot enters, so membership here is what starts crond at boot. "boot"
# is the non-default runlevel used to exercise the runlevel argument.
RUNLEVEL = "default"
EXTRA_RUNLEVEL = "boot"

# Per-host pre-deploy membership: (enabled_in_default, enabled_in_boot).
RunlevelSnapshot = tuple[bool, bool]


def is_alpine(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Alpine"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. OpenRC itself is the reason for the guard: on a
    non-OpenRC host every request below would fail on a missing ``rc-update``
    binary, so the driver skips them all instead.
    """
    return host.family == "Alpine"


async def _snapshot_original(hosts: list[Host]) -> dict[str, RunlevelSnapshot]:
    """Read crond's pre-deploy membership in the default and boot runlevels."""
    default_enabled = await gather_fact(hosts, OpenrcEnabled, RUNLEVEL)
    boot_enabled = await gather_fact(hosts, OpenrcEnabled, EXTRA_RUNLEVEL)
    snapshot: dict[str, RunlevelSnapshot] = {}
    for host in hosts:
        snapshot[host.name] = (
            default_enabled.get(host.name, {}).get(SERVICE, False),
            boot_enabled.get(host.name, {}).get(SERVICE, False),
        )
    return snapshot


def deploy(host: Host) -> Generator[OperationRequest]:
    """Assign, remove and re-assign crond in default and boot runlevels.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError),
    and identical on every host: eligibility is expressed with the
    ``when=is_alpine`` guard each request carries, not with an ``if``. Each
    change is followed by the same request again to show the fresh per-step
    fact cache turning the repeat into a no-op in the apply phase. Neither
    request touches whether crond is running.

    ``rc-update`` writes the root-owned runlevel tree, so all requests are
    flagged ``doas=True`` (the host has no ``sudo``) and the driver elevates
    their commands over SSH with passwordless ``doas -n``.
    """
    yield op(
        openrc.runlevel,
        name="Assign crond to the default runlevel",
        service=SERVICE,
        runlevel=RUNLEVEL,
        enabled=True,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.runlevel,
        name="Re-assign crond to the default runlevel (no-op)",
        service=SERVICE,
        runlevel=RUNLEVEL,
        enabled=True,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.runlevel,
        name="Remove crond from the default runlevel",
        service=SERVICE,
        runlevel=RUNLEVEL,
        enabled=False,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.runlevel,
        name="Re-remove crond from the default runlevel (no-op)",
        service=SERVICE,
        runlevel=RUNLEVEL,
        enabled=False,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.runlevel,
        name="Restore crond's default runlevel assignment",
        service=SERVICE,
        runlevel=RUNLEVEL,
        enabled=True,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.runlevel,
        name="Re-restore crond's default runlevel assignment (no-op)",
        service=SERVICE,
        runlevel=RUNLEVEL,
        enabled=True,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.runlevel,
        name="Assign crond to the boot runlevel",
        service=SERVICE,
        runlevel=EXTRA_RUNLEVEL,
        enabled=True,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.runlevel,
        name="Re-assign crond to the boot runlevel (no-op)",
        service=SERVICE,
        runlevel=EXTRA_RUNLEVEL,
        enabled=True,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.runlevel,
        name="Remove crond from the boot runlevel",
        service=SERVICE,
        runlevel=EXTRA_RUNLEVEL,
        enabled=False,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.runlevel,
        name="Re-remove crond from the boot runlevel (no-op)",
        service=SERVICE,
        runlevel=EXTRA_RUNLEVEL,
        enabled=False,
        doas=True,
        when=is_alpine,
    )


def build_cleanup(
    original: dict[str, RunlevelSnapshot],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: restore crond's captured membership in both runlevels.

    The deploy leaves ``crond`` assigned to ``default`` and unassigned in
    ``boot``; restoring in a ``finally`` returns each membership to the
    snapshot's value, even if the deploy fails partway or the host started in
    a different state.
    """

    def cleanup(host: Host) -> Generator[OperationRequest]:
        state = original.get(host.name)
        if state is None:
            return
        was_enabled_default, was_enabled_boot = state
        yield op(
            openrc.runlevel,
            name="Restore crond's default runlevel membership",
            service=SERVICE,
            runlevel=RUNLEVEL,
            enabled=was_enabled_default,
            doas=True,
            when=is_alpine,
        )
        yield op(
            openrc.runlevel,
            name="Restore crond's boot runlevel membership",
            service=SERVICE,
            runlevel=EXTRA_RUNLEVEL,
            enabled=was_enabled_boot,
            doas=True,
            when=is_alpine,
        )

    return cleanup


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_alpine(host)]
        skipped = [host.name for host in all_hosts if not is_alpine(host)]
        if skipped:
            print("\n== Skipped (when guard is_alpine): " + ", ".join(skipped) + " ==")
        if not hosts:
            print("\n== No host in the 'Alpine' family; nothing to do ==")
            return
        original = await _snapshot_original(hosts)
        cleanup = build_cleanup(original)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent. A request the ``when`` guard rejects is
        # planned as [skipped: when guard is_alpine] without materializing it,
        # so its fact is not read on that host either.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))
        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Restore crond's runlevel assignments whatever happened above --
            # the shared hosts must come back as the sweep found them. A cleanup
            # failure must not replace the deploy's own error: print it and exit
            # non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up crond's runlevel assignments ==")
            try:
                _, cleanup_report, _ = await run(inventory, cleanup)
                assert cleanup_report is not None
                print(format_log(cleanup_report))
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
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


if __name__ == "__main__":
    asyncio.run(main())
