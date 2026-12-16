# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create, stack and remove a custom runlevel with ``openrc.custom_runlevel``.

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

``openrc.custom_runlevel`` is a reemote original with no baseline
counterpart: it manages the runlevel *directories themselves* under
``/etc/runlevels``, where ``openrc.runlevel`` only manages one service's
membership in an existing runlevel. A runlevel is just a directory of
service symlinks -- rc-update(8) ships no verb that creates one -- so
``present=True`` yields ``mkdir -p /etc/runlevels/<name>`` when the
``OpenrcRunlevels`` fact does not list it. ``stacked_to="default"`` then
yields ``rc-update -s add async default``, making ``async`` a *stacked*
runlevel: entering ``default`` also enters ``async``, so services assigned
to ``async`` (with ``openrc.runlevel``) start alongside the default set.
The stack shows up in the fact as an ``async`` entry inside ``default``'s
list, which is how the operation knows it is already stacked.

Removal is the interesting direction: rc-update(8) documents no verb that
*deletes* a runlevel, and deleting the directory alone would leave
dangling stack symlinks behind. ``present=False`` therefore unstacks
first -- one ``rc-update -s del async <target>`` per target whose list
names ``async``, in sorted target order -- then ``rm -rf
/etc/runlevels/async``. ``stacked_to`` is ignored on that direction:
removal always unstacks from *every* target the facts report.

The script exercises every branch of the operation:

* create ``async`` stacked onto ``default``, repeat it as a no-op, then remove
  it (unstack from ``default`` first, then delete the directory);
* create an unstacked custom runlevel (``stacked_to`` left ``None``: creation
  without stacking), repeat it as a no-op, then remove it;
* ask to remove a runlevel that does not exist, which the operation reports as
  ``does not exist`` with no command yielded (the absent-removal no-op branch).

A read-only ``OpenrcRunlevels`` snapshot is taken before the deploy: any of the
example's custom runlevels that already existed on a host are left untouched by
the deploy and by the cleanup, so the example never removes a runlevel it did
not create. The cleanup run in a ``finally`` removes the runlevels the example
did create, leaving the shared hosts exactly as the sweep found them. The
cleanup is skipped under ``--check`` so check mode makes no host changes.

The two phases tell the story differently, which is worth watching in the
output: the *plan* is computed against the pre-deployment state where ``async``
does not exist, so it shows the creation as a change, the identical second
request also as a change (prepare never sends, so its fact cache still sees the
original state), and the removal as "runlevel async does not exist" -- no
change. The *apply log* re-materializes each request against a fresh per-step
fact cache: the first creates and stacks, the second reports both as no-ops,
and the third now *sees* the runlevel the first step created, so it unstacks
from default and removes the directory. A plan is a prediction from one
snapshot; the apply phase decides each step from live state.

Validation happens while materializing: an empty runlevel name, or
stacking a runlevel onto itself, raises ``ValueError`` in the prepare
phase before anything is sent. ``stacked_to`` must name an *existing*
runlevel -- ``default`` always exists on a booted OpenRC host; a missing
target fails in ``rc-update`` at apply time as a ``CommandError``. The
standard runlevels are not special-cased: removing ``boot`` or ``default``
is legal OpenRC-wise and the operation does not guard against it, so keep
``present=False`` requests aimed at custom names like this example's.

``mkdir``/``rm`` under ``/etc/runlevels`` and ``rc-update -s`` write
root-owned state, so the requests are flagged ``doas=True`` and the driver
elevates their commands. ``doas`` rather than ``sudo`` because the Alpine
host has no ``sudo`` installed at all -- ``sudo rc-update`` would die with
``sh: sudo: not found`` (exit 127) before reaching OpenRC. ``doas`` is
passwordless here: reemote always runs ``doas -n``, which fails rather
than prompts, so the host must grant the login user a ``permit nopass``
rule in ``/etc/doas.conf`` (see ``examples/demonstrations/privilege/
privilege_doas.py``); without one the driver raises ``PrivilegeError``. No
target user is named, so the commands sent are bare ``doas -n mkdir -p
/etc/runlevels/async`` and friends (doas already targets root, so there is
no ``-u``).

Every request also carries ``when=is_alpine``, the declarative eligibility guard (see
``examples/demonstrations/composition/composed_when_guard.py``). Two rules make it
deterministic: the predicate reads only **static** inventory data -- ``host.family``,
set by the ``"family"`` key of the inventory entry -- never a mutable fact, and it is a
stable module-level function, so the prepare and apply phases reach the same skip
decision. ``when`` is a meta-parameter like ``doas``: captured on the request, never
forwarded to the operation, and skipped by the *driver*, so every host receives the
schedule its frozen snapshot selected (the deploy factory's conditionals read only
that snapshot, never a mutable fact) and each request still consumes its lockstep
slot. On a host the guard rejects, the plan and the run log render
the step as ``[skipped: when guard is_alpine]`` and none of its commands -- nor the
``OpenrcRunlevels`` fact behind it -- is materialized at all. The shared
``inventory.json`` holds hosts in the ``"Alpine"`` family alongside hosts in other
families, so the run visibly cycles the runlevels on the Alpine hosts and skips every
other one. ``--check`` (``-c``) stops after the dry plan without touching any host.

Run it with::

    uv run python examples/modules/openrc/openrc_custom_runlevel.py --inventory inventory.json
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
    OpenrcRunlevels,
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

# The custom runlevel to cycle. "async" is OpenRC's own documentation
# example of a stacked runlevel; the create -> remove cycle leaves no
# trace of it on the shared host.
RUNLEVEL = "async"

# The existing runlevel to stack onto: entering "default" (the runlevel a
# stock Alpine boot enters) will also enter "async" while the stack holds.
STACKED_TO = "default"

# A second custom runlevel created without stacking, and a name that is never
# created so the absent-removal no-op branch is exercised.
UNSTACKED_RUNLEVEL = "reemote-unstacked"
ABSENT_RUNLEVEL = "reemote-absent"

# Every custom runlevel name the snapshot checks for pre-existence, so the
# example never removes a runlevel it did not create.
MANAGED_RUNLEVELS = (RUNLEVEL, UNSTACKED_RUNLEVEL, ABSENT_RUNLEVEL)

# Per-host pre-existing managed runlevel names.
RunlevelSnapshot = frozenset[str]


def is_alpine(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Alpine"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. OpenRC itself is the reason for the guard: on a
    non-OpenRC host the runlevel tree and ``rc-update`` do not exist, so the
    driver skips every request instead.
    """
    return host.family == "Alpine"


async def _snapshot_original(hosts: list[Host]) -> dict[str, RunlevelSnapshot]:
    """Record which managed custom runlevels already exist on each host."""
    runlevels = await gather_fact(hosts, OpenrcRunlevels)
    snapshot: dict[str, RunlevelSnapshot] = {}
    for host in hosts:
        present = runlevels.get(host.name, {})
        snapshot[host.name] = frozenset(
            name for name in MANAGED_RUNLEVELS if name in present
        )
    return snapshot


def make_deploy(
    snapshot: dict[str, RunlevelSnapshot],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy factory: cycle the stacked and unstacked runlevels safely.

    The returned generator closes over *snapshot* (the managed runlevel names
    that already existed before the run). A pre-existing runlevel is left
    untouched; each absent runlevel is created, repeated as a no-op, and removed
    again, and the absent-removal no-op is exercised for a name that is never
    created.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        existing = snapshot.get(host.name, frozenset())
        if RUNLEVEL not in existing:
            yield op(
                openrc.custom_runlevel,
                name="Create async runlevel stacked on default",
                runlevel=RUNLEVEL,
                present=True,
                stacked_to=STACKED_TO,
                doas=True,
                when=is_alpine,
            )
            yield op(
                openrc.custom_runlevel,
                name="Re-create async runlevel (no-op)",
                runlevel=RUNLEVEL,
                present=True,
                stacked_to=STACKED_TO,
                doas=True,
                when=is_alpine,
            )
            yield op(
                openrc.custom_runlevel,
                name="Remove async runlevel (unstack first)",
                runlevel=RUNLEVEL,
                present=False,
                doas=True,
                when=is_alpine,
            )
        if UNSTACKED_RUNLEVEL not in existing:
            yield op(
                openrc.custom_runlevel,
                name="Create an unstacked custom runlevel",
                runlevel=UNSTACKED_RUNLEVEL,
                present=True,
                doas=True,
                when=is_alpine,
            )
            yield op(
                openrc.custom_runlevel,
                name="Re-create the unstacked custom runlevel (no-op)",
                runlevel=UNSTACKED_RUNLEVEL,
                present=True,
                doas=True,
                when=is_alpine,
            )
            yield op(
                openrc.custom_runlevel,
                name="Remove the unstacked custom runlevel",
                runlevel=UNSTACKED_RUNLEVEL,
                present=False,
                doas=True,
                when=is_alpine,
            )
        if ABSENT_RUNLEVEL not in existing:
            yield op(
                openrc.custom_runlevel,
                name="Remove an absent runlevel (no-op)",
                runlevel=ABSENT_RUNLEVEL,
                present=False,
                doas=True,
                when=is_alpine,
            )

    return deploy


def build_cleanup(
    snapshot: dict[str, RunlevelSnapshot],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: remove the custom runlevels this example created.

    Only names absent from the pre-run *snapshot* are removed, so a runlevel
    the host already had is left untouched. The deploy already removes what it
    created; repeating the removal in a ``finally`` guarantees a partial deploy
    leaves no example-created runlevel behind.
    """

    def cleanup(host: Host) -> Generator[OperationRequest]:
        existing = snapshot.get(host.name, frozenset())
        for name in (RUNLEVEL, UNSTACKED_RUNLEVEL):
            if name in existing:
                continue
            yield op(
                openrc.custom_runlevel,
                name=f"Remove the example runlevel {name}",
                runlevel=name,
                present=False,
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

        # Build both deploys ONCE, before either phase of either run: each closes
        # over the same frozen snapshot, so the two phases agree by construction.
        deploy = make_deploy(original)
        cleanup = build_cleanup(original)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent. A request the ``when`` guard rejects is
        # planned as [skipped: when guard is_alpine] without materializing it,
        # so its facts are not read on that host either.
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
            # Remove any custom runlevel this example created whatever happened
            # above -- the shared hosts must come back as the sweep found them.
            # A cleanup failure must not replace the deploy's own error: print it
            # and exit non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up custom runlevels ==")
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
