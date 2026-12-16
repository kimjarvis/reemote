# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: start the web server on real hosts of every family, then wait until the init system reports it running.

This is a *usage* example, not part of the library. It shows reemote's
second kind of **non-shell** operation: ``server.wait_service`` does not run
a command string, it yields a ``WaitForFactCommand`` that the driver *polls*
-- re-reading the ``SystemdServiceState`` fact over each host's asyncssh
connection every ``interval`` seconds until the ``is_active`` predicate holds
or ``timeout`` expires (raising ``WaitTimeoutError`` and aborting the run).

The deploy is the two-step shape from the baseline's ``systemd.service`` +
``server.wait`` idiom. The service half is idempotent: it reads the unit's
state and yields ``systemctl start``/``enable`` (or, on Alpine,
``rc-service start``/``rc-update add``) only where the unit differs from the
request, so the second run plans no change. It needs root, hence the escalation
flag. The wait half is the non-idempotent one: like the baseline's
``server.wait`` it reads no facts and is always planned as a change -- whether
the service is *already* up is discovered at apply time by the driver's poll
loop, never at plan time. Deciding at plan time would read pre-deployment state
in the prepare phase and post-start state in the apply phase, and branching on
that would trip the determinism guard. The wait itself is unprivileged (both
``systemctl show`` and ``rc-status`` work as the login user), so it carries no
escalation flag.

**Two init systems, one descriptor.** ``server.wait_service`` is systemd's: it
polls ``SystemdServiceState``, and on the OpenRC host there is no such fact to
read -- that host has no ``systemctl`` at all. Rather than guard the Alpine host
away, the example asks the same question with the same public parts, in an
operation of its own: ``wait_openrc_service`` below yields the very
``WaitForFactCommand`` every wait in the module is built from, over the
``OpenrcStatus`` fact (``rc-status default``, one ``name [ state ]`` row per
service) and a ``ServiceStarted`` predicate. The descriptor is generic -- fact
class, arguments, predicate, bounds -- and the driver polls anything of that
shape, so the OpenRC host gets a real readiness wait rather than a skip. It is
the extension point ``server.wait``, ``server.wait_service`` and
``server.wait_url`` are themselves built on.

Like every predicate the module ships, ``ServiceStarted`` is a frozen dataclass
rather than a lambda: the deploy body runs twice, the predicate ends up inside
the yielded descriptor, and a frozen dataclass compares by value where a freshly
built function object would not. ``op()`` requests must stay hashable for the
same reason.

**Prerequisite.** This example assumes the supporting software is already
present: run the standalone ``provision_server.py --inventory inventory.json
--present True`` first. It puts the family's daemon on the box (``httpd`` on the
RedHat hosts, one of which has no web server installed at all, ``nginx`` on the
Ubuntu and Alpine ones, whose apk carries the ``/etc/init.d`` script). The
example does not provision it itself. ``daemon_reload`` rides the systemd
request so a unit installed by ``provision_server.py`` moments earlier is
visible to the manager; the gate reads ``SystemdNeedDaemonReload``, so a
converged host plans no reload.

Every failure mode of the run -- an unreachable host, a rejected elevation, a
``systemctl``/``rc-service`` that exits non-zero, or a wait that times out --
reaches ``main`` as a typed error whose message already names the host, so
``main`` catches them and prints one line each instead of a traceback.

Because the apply phase runs each step on every host concurrently and joins
before the next one, every host has *finished* its start command before any
host begins polling, and the poll loops then run in parallel; a slow host only
delays the step barrier, not the other hosts' polling.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``): each plain ``Host``
lazily opens an asyncssh connection, reads the service state for real, runs
``systemctl`` under ``sudo`` (``rc-service`` under ``doas`` on Alpine), and
polls until the service reports itself up.

No request carries a ``when`` guard, so no step renders as ``[skipped: when
guard ...]`` in its lockstep slot: every Linux service has a state to wait for,
and the ``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"`` hosts all get both the start
and the wait. What differs by family is the tool behind each -- ``httpd`` versus
``nginx``, ``systemd.service`` versus ``openrc.service``,
``server.wait_service`` versus ``wait_openrc_service`` -- and the escalator,
since the Alpine demo host ships no ``sudo``. All of it reads the static
``host.family``, never a mutable fact, so both deploy phases decide alike.

The run is self-restoring: a cleanup deploy in a ``finally`` stops and
disables the web server unit the deploy started, so the shared hosts come back
as the sweep found them. ``--check`` (``-c``) stops after the read-only dry
plan and skips the cleanup because nothing is applied.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/wait_for_httpd.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import AsyncGenerator, Generator
from dataclasses import dataclass
from pathlib import Path

from reemote import (
    Command,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OpContext,
    OpenrcStatus,
    OperationRequest,
    PrivilegeError,
    WaitForFactCommand,
    WaitTimeoutError,
    format_log,
    format_plan,
    op,
    openrc,
    run,
    server,
    systemd,
    validate_inventory,
)

# The shared provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_server`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_server import inventory_parser

# The runlevel ``openrc.service`` manages and ``OpenrcStatus`` reads: OpenRC's
# own default, the one Alpine's ``rc-update add`` writes to.
OPENRC_RUNLEVEL = "default"


def is_alpine(host: Host) -> bool:
    """Whether the host runs OpenRC (and escalates with ``doas``).

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but which tool answers
    each of the two questions: the Alpine demo host has no ``systemctl``, so its
    service is started by ``openrc.service`` and waited for through
    ``OpenrcStatus``, and it has no ``sudo``, so the start rides the driver's
    passwordless ``doas -n``.
    """
    return host.family == "Alpine"


def web_server_unit(host: Host) -> str:
    """The web server this family manages and runs (static data only).

    ``httpd`` on the RHEL-family hosts, ``nginx`` on the Ubuntu and Alpine
    ones -- the units ``provision_server.py`` installs.
    """
    return "httpd" if host.family == "RedHat" else "nginx"


@dataclass(frozen=True)
class ServiceStarted:
    """The OpenRC readiness predicate: one named service reports ``started``.

    The ``OpenrcStatus`` fact answers ``{service: running}`` for a whole
    runlevel, so the predicate has to know *which* service the wait is about --
    a field, where ``server.is_active`` needs none. Frozen, therefore hashable
    and value-equal: the deploy body is invoked once per phase and the
    descriptor is compared by value in the plan, which a lambda would not
    survive.
    """

    service: str

    def __call__(self, states: dict[str, bool]) -> bool:
        # Only ``started`` projects to True in the fact, so a service that is
        # missing from the runlevel (False) and one that crashed (False) both
        # keep the waiting going until the timeout says otherwise.
        return states.get(self.service, False)


async def wait_openrc_service(
    ctx: OpContext,
    service: str,
    timeout: float = 60.0,
    interval: float = 2.0,
    runlevel: str = OPENRC_RUNLEVEL,
    **kwargs,
) -> AsyncGenerator[Command]:
    """Wait for an OpenRC service to report ``started`` (example-local wait).

    The same construction ``server.wait_service`` performs for a systemd unit,
    aimed at the OpenRC fact instead: ``WaitForFactCommand`` carries the fact
    class, its arguments, the predicate and the bounds, and the driver polls it
    -- bypassing the per-step fact cache, which would pin the first answer --
    until the predicate holds or ``timeout`` expires. Like every wait this reads
    no facts of its own and always reports a change, so the request is identical
    in both phases. ``**kwargs`` absorbs any further global arguments.
    """
    ctx.changed = True
    ctx.reason = f"wait for {service} to be started in the {runlevel} runlevel"
    yield WaitForFactCommand(
        fact_cls=OpenrcStatus,
        args=(runlevel,),
        predicate=ServiceStarted(service=service),
        timeout=timeout,
        interval=interval,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Start and enable the web server, then wait for the init system to agree.

    Two requests on every host, with the same names, so each host's sequence is
    identical in the prepare and apply phases; which tool answers, the unit name
    and the escalator all come from the static ``host.family``. Only the service
    request is elevated; the wait polls as the login user.
    """
    doas = is_alpine(host)
    unit = web_server_unit(host)
    if doas:
        yield op(
            openrc.service,
            name="Start the web server",
            service=unit,
            running=True,
            enabled=True,
            doas=True,
        )
        yield op(
            wait_openrc_service,
            name="Wait for the web server to be started",
            service=unit,
            timeout=60.0,
            interval=2.0,
        )
    else:
        yield op(
            systemd.service,
            name="Start the web server",
            service=unit,
            running=True,
            enabled=True,
            daemon_reload=True,
            sudo=True,
        )
        yield op(
            server.wait_service,
            name="Wait for the web server to be started",
            service=unit,
            timeout=60.0,
            interval=2.0,
        )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Stop and disable the web server unit the deploy started.

    One request per host, using the same family branch as ``deploy``; the
    service operation is idempotent, so a unit already stopped and disabled
    plans no change.
    """
    doas = is_alpine(host)
    unit = web_server_unit(host)
    if doas:
        yield op(
            openrc.service,
            name="Stop the web server",
            service=unit,
            running=False,
            enabled=False,
            doas=True,
        )
    else:
        yield op(
            systemd.service,
            name="Stop the web server",
            service=unit,
            running=False,
            enabled=False,
            daemon_reload=True,
            sudo=True,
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

        # --dry: prepare phase only. The unit state is still gathered over SSH
        # (read-only) so the plan reflects each host's real pre-deployment state;
        # nothing is started and nothing is polled -- the wait is simply planned.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts. Step 1
            # starts and enables the service where needed; step 2 polls each
            # host's init system until it reports the service up (or raises
            # WaitTimeoutError after 60s).
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Stop and disable the web server whatever happened above -- the
            # shared hosts must come back as the sweep found them. A cleanup
            # failure must not replace the deploy's own error: print it and
            # exit non-zero only when the deploy itself succeeded.
            print("\n== Stopping the web server ==")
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
    except HostConnectionError as exc:
        # A host could not be reached over SSH at all. Report it plainly --
        # naming every unreachable host -- instead of dumping an asyncssh
        # traceback, and exit non-zero so the failure is script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except PrivilegeError as exc:
        # The host was reached but rejected the elevation -- a wrong
        # ``sudo_password``, a run-as user the login user may not become, or no
        # ``doas`` rule at all. One line naming the host; the detail stays on
        # ``__cause__``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # A ``systemctl``/``rc-service`` invocation exited non-zero (an unknown
        # or masked unit, for instance). The typed
        # message already names the host, the credential-free command and its
        # stderr, so print just that.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except WaitTimeoutError as exc:
        # The service never reported itself up within the timeout. The message
        # carries the host, the wait descriptor and the last polled record --
        # the state that never turned ``active``/``started`` -- which is
        # everything worth printing -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
