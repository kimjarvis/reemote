# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage an OpenRC service's runtime and boot state with ``openrc.service``.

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

``openrc.service`` ports the baseline's operation of the same name: it manages
one service -- here ``crond``, the cron daemon every stock Alpine install
ships -- along two independent axes. ``running=True`` compares the
``OpenrcServices`` fact and starts the service with ``rc-service <name>
start`` only when it is not running (``running=False`` stops it, and
``running=None`` leaves the runtime state alone); ``enabled=True`` compares
the ``OpenrcEnabled`` fact and assigns the service to the runlevel with
``rc-update add`` only when it is not assigned (``enabled=False`` removes
it, ``enabled=None`` leaves the boot state alone). The first request sets
both, so it converges runtime *and* boot state in one operation. The
baseline's arbitrary ``command`` option is deliberately dropped (an escape
hatch for any rc-service verb defeats the typed-descriptor model --
``server.shell`` covers the rare custom verb), so that keyword is absorbed
with no effect.

The script exercises every branch of the operation, with the converge requests
repeated to show idempotence across the two phases:

* ensure ``crond`` running and enabled in the ``default`` runlevel, then repeat
  the same request (the prepare phase plans both as changes when crond is not
  running; the apply phase starts on the first and reports the second as a no-op
  because the fresh per-step fact cache sees the first step's state);
* reload a *different* service, ``sshd``, with ``running=None, reloaded=True``
  (``rc-service sshd reload`` re-reads configuration without a restart, and the
  reload is gated on the service already running);
* restart ``crond`` with ``running=None, restarted=True``;
* stop and disable ``crond`` in one request (``running=False,
  enabled=False``), then repeat that request as a no-op;
* start ``crond`` again with ``running=True`` while leaving its disabled boot
  state alone (``enabled=None``), then re-enable it in the ``default`` runlevel
  and repeat the enable as a no-op;
* enable ``crond`` in the non-default ``boot`` runlevel, then disable it there
  again -- exercising the ``runlevel`` argument on both branches.

The service it reloads is ``sshd`` and not ``crond``, because ``reload`` only
exists where the init script implements it: busybox's ``/etc/init.d/crond``
defines a ``depend()`` function and nothing else, and OpenRC changed what
asking for the missing verb costs -- Alpine 3.22 answers ``crond: unknown
function `reload'`` and exits 1, 3.25 accepts the call and does nothing.
``sshd`` is the service both releases agree on: its script defines
``reload()`` (a ``SIGHUP``, which re-reads ``/etc/sshd_config`` without
dropping the very session the transport rides on), and it is already running
on every Alpine host, so the reload needs no install and changes no state the
example did not ask for.

Like ``restarted=True``, the reload is gated on the service actually running --
reloading a stopped service is meaningless, so both flags yield nothing when the
``OpenrcServices`` fact reads False at the moment the request is materialized.

``rc-service`` and ``rc-update`` write root-owned state, so the requests
are flagged ``doas=True`` and the driver elevates their commands. ``doas``
rather than ``sudo`` because the Alpine host has no ``sudo`` installed at
all -- ``sudo rc-service`` would die with ``sh: sudo: not found`` (exit 127)
before reaching OpenRC. ``doas`` is passwordless here: reemote always runs
``doas -n``, which fails rather than prompts, so the host must grant the
login user a ``permit nopass`` rule in ``/etc/doas.conf`` (see
``examples/demonstrations/privilege/privilege_doas.py``); without one the
driver raises ``PrivilegeError``. No target user is named, so the command
sent is a bare ``doas -n rc-service crond start`` (doas already targets
root, so there is no ``-u``).

A read-only snapshot taken before the deploy records whether ``crond`` was
running and which of the ``default`` and ``boot`` runlevels held it, as the
runlevel ``rc-status`` listings report them. The cleanup run in a ``finally``
restores that captured state: it converges the running state first, while
``crond`` is still assigned to the ``default`` runlevel, because
``openrc.service`` reads runtime state from that runlevel's ``rc-status``
listing and removing the membership first would make a still-running crond read
as stopped and leave the daemon behind; it then converges both runlevel
memberships through ``openrc.runlevel``. Both the snapshot and the runtime
restore read those listings, so a crond running outside both runlevels is
captured as stopped, and a partial deploy that leaves crond running while
unassigned is read as stopped by the runtime restore too. The cleanup is
skipped under ``--check`` so check mode makes no host changes.

Every request also carries ``when=is_alpine``, the declarative eligibility guard (see
``examples/demonstrations/composition/composed_when_guard.py``). Two rules make it
deterministic: the predicate reads only **static** inventory data -- ``host.family``,
set by the ``"family"`` key of the inventory entry -- never a mutable fact, and it is a
stable module-level function, so the prepare and apply phases reach the same skip
decision. ``when`` is a meta-parameter like ``doas``: captured on the request, never
forwarded to the operation, and skipped by the *driver*, so every host keeps the
identical request schedule (no ``if`` in the deploy body) and each request still
consumes its lockstep slot. On a host the guard rejects, the plan and the run log render
the step as ``[skipped: when guard is_alpine]`` and none of its commands -- nor the
``OpenrcServices``/``OpenrcEnabled`` facts behind it -- is materialized at all, which is
exactly why an init system's operations must be guarded rather than run blind on a host
without OpenRC. The shared ``inventory.json`` holds hosts in the ``"Alpine"`` family
alongside hosts in other families, so the run visibly manages crond on the Alpine hosts
and skips every other one. ``--check`` (``-c``) stops after the dry plan without touching
any host.

Run it with::

    uv run python examples/modules/openrc/openrc_service.py --inventory inventory.json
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
    OpenrcServices,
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

# The service to manage: crond ships with every stock Alpine install, so the
# example needs no package installation first (see openrc_ensure.py for the
# install-then-enable composition).
SERVICE = "crond"

# The service to reload: a reload is only defined where the init script offers
# it, and busybox's crond offers none -- asking gives ``unknown function
# `reload'`` and exit 1 on Alpine 3.22, silence and exit 0 on 3.25. sshd defines
# ``reload()`` on both releases (a ``SIGHUP``, which re-reads its configuration
# without ending existing connections) and is running on both, so it demonstrates
# the verb the operation actually supports.
RELOAD_SERVICE = "sshd"

# The multi-user runlevel a stock Alpine boot enters, and the non-default
# runlevel used to exercise the ``runlevel`` argument on both enable branches.
SERVICE_RUNLEVEL = "default"
EXTRA_RUNLEVEL = "boot"

# Per-host pre-deploy state: (was_running, enabled_in_default, enabled_in_boot).
ServiceSnapshot = tuple[bool, bool, bool]


def is_alpine(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Alpine"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. OpenRC itself is the reason for the guard: on a
    non-OpenRC host every request below would fail on a missing
    ``rc-service``/``rc-update`` binary, so the driver skips them all instead.
    """
    return host.family == "Alpine"


async def _snapshot_original(hosts: list[Host]) -> dict[str, ServiceSnapshot]:
    """Read crond's pre-deploy runtime and runlevel state over the Alpine hosts.

    ``OpenrcServices`` gives the raw state words for the ``default`` and
    ``boot`` runlevels, and ``OpenrcEnabled`` gives membership in each. A
    service counts as running when either runlevel reports ``started``; its
    boot assignments are read separately so the cleanup can restore each one.
    """
    default_states = await gather_fact(hosts, OpenrcServices, SERVICE_RUNLEVEL)
    boot_states = await gather_fact(hosts, OpenrcServices, EXTRA_RUNLEVEL)
    default_enabled = await gather_fact(hosts, OpenrcEnabled, SERVICE_RUNLEVEL)
    boot_enabled = await gather_fact(hosts, OpenrcEnabled, EXTRA_RUNLEVEL)
    snapshot: dict[str, ServiceSnapshot] = {}
    for host in hosts:
        default_state = default_states.get(host.name, {}).get(SERVICE)
        boot_state = boot_states.get(host.name, {}).get(SERVICE)
        snapshot[host.name] = (
            default_state == "started" or boot_state == "started",
            default_enabled.get(host.name, {}).get(SERVICE, False),
            boot_enabled.get(host.name, {}).get(SERVICE, False),
        )
    return snapshot


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise start, reload, restart, stop, enable and disable on crond.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError),
    and identical on every host: eligibility is expressed with the
    ``when=is_alpine`` guard each request carries, not with an ``if``. The
    converge requests are repeated to show the fresh per-step fact cache
    turning each repeat into a no-op in the apply phase.

    ``rc-service``/``rc-update`` write root-owned state, so all requests are
    flagged ``doas=True`` (the host has no ``sudo``) and the driver elevates
    their commands over SSH with passwordless ``doas -n``.
    """
    yield op(
        openrc.service,
        name="Ensure crond running and enabled",
        service=SERVICE,
        running=True,
        enabled=True,
        runlevel=SERVICE_RUNLEVEL,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.service,
        name="Re-ensure crond (no-op)",
        service=SERVICE,
        running=True,
        enabled=True,
        runlevel=SERVICE_RUNLEVEL,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.service,
        name="Reload sshd configuration",
        service=RELOAD_SERVICE,
        running=None,
        reloaded=True,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.service,
        name="Restart crond",
        service=SERVICE,
        running=None,
        restarted=True,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.service,
        name="Stop and disable crond",
        service=SERVICE,
        running=False,
        enabled=False,
        runlevel=SERVICE_RUNLEVEL,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.service,
        name="Re-stop and re-disable crond (no-op)",
        service=SERVICE,
        running=False,
        enabled=False,
        runlevel=SERVICE_RUNLEVEL,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.service,
        name="Start crond again",
        service=SERVICE,
        running=True,
        enabled=None,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.service,
        name="Enable crond in the default runlevel",
        service=SERVICE,
        running=None,
        enabled=True,
        runlevel=SERVICE_RUNLEVEL,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.service,
        name="Re-enable crond in the default runlevel (no-op)",
        service=SERVICE,
        running=None,
        enabled=True,
        runlevel=SERVICE_RUNLEVEL,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.service,
        name="Enable crond in the boot runlevel",
        service=SERVICE,
        running=None,
        enabled=True,
        runlevel=EXTRA_RUNLEVEL,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.service,
        name="Disable crond in the boot runlevel",
        service=SERVICE,
        running=None,
        enabled=False,
        runlevel=EXTRA_RUNLEVEL,
        doas=True,
        when=is_alpine,
    )


def build_cleanup(
    original: dict[str, ServiceSnapshot],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: restore crond's captured running and runlevel state.

    The cleanup runs in a ``finally`` so crond's runtime state and both runlevel
    memberships return to what the snapshot captured. The runtime state is
    restored first, while crond is still assigned to the ``default`` runlevel:
    ``openrc.service`` reads the running state from the runlevel's ``rc-status``
    listing, so removing the membership first would make a still-running crond
    read as stopped and leave the daemon behind. The runtime request carries
    ``enabled=None`` and each membership is converged through
    ``openrc.runlevel`` afterwards. Both the snapshot and the runtime restore
    read those runlevel listings, so a crond running outside both runlevels is
    captured as stopped, and a partial deploy that leaves crond running after
    its default membership was removed and before it was re-added is read as
    stopped by the runtime restore too.
    """

    def cleanup(host: Host) -> Generator[OperationRequest]:
        state = original.get(host.name)
        if state is None:
            return
        was_running, was_enabled_default, was_enabled_boot = state
        yield op(
            openrc.service,
            name="Restore crond's running state",
            service=SERVICE,
            running=was_running,
            enabled=None,
            runlevel=SERVICE_RUNLEVEL,
            doas=True,
            when=is_alpine,
        )
        yield op(
            openrc.runlevel,
            name="Restore crond's default runlevel membership",
            service=SERVICE,
            runlevel=SERVICE_RUNLEVEL,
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
            # Restore crond whatever happened above -- the shared hosts must
            # come back as the sweep found them. A cleanup failure must not
            # replace the deploy's own error: print it and exit non-zero only
            # when the deploy itself succeeded.
            print("\n== Cleaning up crond and its runlevel assignments ==")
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
