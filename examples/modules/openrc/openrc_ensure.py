# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install a package and ensure its service by composing apk + openrc.

This is a *usage* example, not part of the library. It is reemote's answer
to the proposed ``openrc.ensure`` operation: no combined install-and-enable
operation exists, because the two halves already compose in a deploy --
``apk.packages`` installs the package, ``openrc.service`` enables and
starts the service it ships -- and the driver's lockstep execution gives
the composition the ordering guarantee a bespoke operation would have to
build itself.

It shows how an application drives reemote's two-phase execution model
end to end over a **real SSH transport** (asyncssh):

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
no-op; the example only imports ``inventory_parser`` from that helper. The ``nginx``
package is an example artifact, not supporting software: the example installs it and
its cleanup uninstalls it, so the shared hosts come back as the sweep found them.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

The pair is demonstrated on ``nginx``: Alpine's package ships the
``/etc/init.d/nginx`` script, so installing it is what makes the service
manageable at all. Request 1 (``apk.packages``) reads the
``ApkInstalledPackages`` fact and runs ``apk add nginx`` only when the
package is missing; request 2 (``openrc.service``) reads the
``OpenrcServices``/``OpenrcEnabled`` facts and starts the service
(``rc-service nginx start``) and assigns it to the default runlevel
(``rc-update add nginx default``) only where each is missing. Each half is
idempotent against its own facts -- the composition inherits that, with no
combined fact or "ensure" state machine to maintain.

The ordering is the point: the apply phase runs in *lockstep*, one request
index at a time across all hosts -- every host finishes the install step
before any host begins the service step -- so the service request always
sees the init script the install step just delivered, and its fresh
per-step fact cache reads the post-install state. That is why the pair can
live in one deploy while the sysctl recipe's edit-then-move needs two
runs: nothing here validates a controller-side artifact between steps
(``files.move``'s prepare-phase ``src`` check is what forces that split).

The script then yields the *same pair again* to show idempotence across
the two phases: the prepare phase plans the repeats as changes when nginx
is absent (nothing is sent in prepare, so every request compares against
the same pre-deployment state -- the service half even plans against a
host where nginx is not installed yet), while the apply phase reports both
repeats as no-ops, because the fresh per-step fact caches now see what the
first pair produced. On a host where ``nginx`` is already installed, running
and enabled in the ``default`` runlevel the whole deploy is a no-op.

A read-only snapshot taken before the deploy records whether ``nginx`` was
already installed and its service state. If nginx was absent, the cleanup run
in a ``finally`` stops and disables the service and uninstalls the package, so
the deploy leaves no example artifact behind. If nginx was already installed,
the cleanup instead restores its captured running and default-runlevel state and
leaves the package in place. The cleanup is skipped under ``--check`` so check
mode makes no host changes.

Both halves write root-owned state (the apk database, the service and
runlevel trees), so every request is flagged ``doas=True`` and the driver
elevates their commands. ``doas`` rather than ``sudo`` because the Alpine
host has no ``sudo`` installed at all -- ``sudo apk add`` would die with
``sh: sudo: not found`` (exit 127) before reaching apk. ``doas`` is
passwordless here: reemote always runs ``doas -n``, which fails rather
than prompts, so the host must grant the login user a ``permit nopass``
rule in ``/etc/doas.conf`` (see ``examples/demonstrations/privilege/
privilege_doas.py``); without one the driver raises ``PrivilegeError``.

Every request also carries ``when=is_alpine``, the declarative eligibility
guard (see ``examples/demonstrations/composition/composed_when_guard.py``). Two rules
make it deterministic: the predicate reads only **static** inventory data --
``host.family``, set by the ``"family"`` key of the inventory entry -- never a
mutable fact, and it is a stable module-level function, so the prepare and
apply phases reach the same skip decision. ``when`` is a meta-parameter like
``doas``: captured on the request, never forwarded to the operation, and
skipped by the *driver*, so every host keeps the identical four-request
schedule (no ``if`` in the deploy body) and each request still consumes its
lockstep slot. On a host the guard rejects, the plan and the run log render
the step as ``[skipped: when guard is_alpine]`` and none of its commands --
nor the facts behind it -- is materialized at all: neither apk nor OpenRC
exists on the systemd hosts the shared inventory also holds, so the guard
is what keeps both halves off them. ``--check`` (``-c``) stops after the dry
plan without touching any host.

Run it with::

    uv run python examples/modules/openrc/openrc_ensure.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path

from reemote import (
    ApkInstalledPackages,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OpenrcEnabled,
    OpenrcServices,
    OperationRequest,
    PrivilegeError,
    apk,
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

# The package to install, as a tuple -- OperationRequest kwargs must stay
# hashable -- and the service it ships. Alpine's nginx package installs
# /etc/init.d/nginx, so the service name matches the package name here.
PACKAGES = ("nginx",)
SERVICE = "nginx"
RUNLEVEL = "default"

# Per-host pre-deploy state: (was_installed, was_running, was_enabled).
EnsureSnapshot = tuple[bool, bool, bool]


def is_alpine(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Alpine"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. Both halves need the guard: a non-Alpine host
    has neither ``apk`` nor OpenRC, so every request below would fail on a
    missing binary and the driver skips them all instead.
    """
    return host.family == "Alpine"


async def _snapshot_original(hosts: list[Host]) -> dict[str, EnsureSnapshot]:
    """Read whether nginx is installed and its pre-deploy service state."""
    installed = await gather_fact(hosts, ApkInstalledPackages)
    states = await gather_fact(hosts, OpenrcServices, RUNLEVEL)
    enabled = await gather_fact(hosts, OpenrcEnabled, RUNLEVEL)
    snapshot: dict[str, EnsureSnapshot] = {}
    for host in hosts:
        names = {entry["name"] for entry in installed.get(host.name, [])}
        snapshot[host.name] = (
            SERVICE in names,
            states.get(host.name, {}).get(SERVICE) == "started",
            enabled.get(host.name, {}).get(SERVICE, False),
        )
    return snapshot


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install nginx then ensure its service -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError),
    and identical on every host: eligibility is expressed with the
    ``when=is_alpine`` guard each request carries, not with an ``if``. The
    lockstep apply runs the install on every host before the service
    request runs anywhere, so the service half always sees the init script
    the install delivered. The repeated pair is a guaranteed no-op in the
    apply phase, because each half's fresh per-step fact cache sees the
    state the first pair produced.

    Both halves write root-owned state, so all requests are flagged
    ``doas=True`` (the host has no ``sudo``) and the driver elevates their
    commands over SSH with passwordless ``doas -n``.
    """
    yield op(
        apk.packages,
        name="Install nginx",
        packages=PACKAGES,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.service,
        name="Ensure nginx running and enabled",
        service=SERVICE,
        running=True,
        enabled=True,
        runlevel=RUNLEVEL,
        doas=True,
        when=is_alpine,
    )
    yield op(
        apk.packages,
        name="Re-install nginx (no-op)",
        packages=PACKAGES,
        doas=True,
        when=is_alpine,
    )
    yield op(
        openrc.service,
        name="Re-ensure nginx (no-op)",
        service=SERVICE,
        running=True,
        enabled=True,
        runlevel=RUNLEVEL,
        doas=True,
        when=is_alpine,
    )


def build_cleanup(
    original: dict[str, EnsureSnapshot],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: undo the example's nginx install or restore its state.

    If nginx was absent before the run, the cleanup stops and disables the
    service and then uninstalls the package. If nginx was already installed, the
    package is left alone and the captured running and default-runlevel state is
    restored. The cleanup runs in a ``finally`` so a partial deploy leaves the
    hosts as the snapshot found them.
    """

    def cleanup(host: Host) -> Generator[OperationRequest]:
        state = original.get(host.name)
        if state is None:
            return
        was_installed, was_running, was_enabled = state
        if was_installed:
            yield op(
                openrc.service,
                name="Restore the nginx service state",
                service=SERVICE,
                running=was_running,
                enabled=was_enabled,
                runlevel=RUNLEVEL,
                doas=True,
                when=is_alpine,
            )
        else:
            yield op(
                openrc.service,
                name="Stop and disable the nginx service this example installed",
                service=SERVICE,
                running=False,
                enabled=False,
                runlevel=RUNLEVEL,
                doas=True,
                when=is_alpine,
            )
            yield op(
                apk.packages,
                name="Uninstall the nginx package this example installed",
                packages=PACKAGES,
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
            # Undo the example's nginx install or restore its service state
            # whatever happened above -- the shared hosts must come back as the
            # sweep found them. A cleanup failure must not replace the deploy's
            # own error: print it and exit non-zero only when the deploy itself
            # succeeded.
            print("\n== Cleaning up the example nginx install ==")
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
