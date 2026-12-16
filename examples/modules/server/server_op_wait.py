# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: start the web server on real hosts of every family, then wait until its port is listening.

This is a *usage* example, not part of the library. It shows the port half of
reemote's second kind of **non-shell** operation: ``server.wait`` runs no
command string, it yields a ``WaitForFactCommand`` that the driver *polls* --
re-gathering the ``Port`` fact over each host's asyncssh connection every
``interval`` seconds until the ``is_listening`` predicate holds or ``timeout``
expires (raising ``WaitTimeoutError`` and aborting the run).

``server.wait`` mirrors the baseline's ``server.wait(port=...)``, the only option
upstream has. The baseline polls remotely: a ``while true`` shell loop over
``netstat`` with a fixed one second sleep and *no* timeout at all, so a port
that never opens hangs the run forever. Here the wait is described, not
scripted: the driver polls the fact and ``timeout`` bounds it, and ``interval``
is adjustable. The default interval is 1s rather than ``wait_service``'s 5s --
a port on its way up usually appears within a second, where a unit's start
takes longer.

The deploy is the two-step shape from the baseline's ``systemd.service`` +
``server.wait`` idiom, and it pairs with
``examples/modules/server/wait_for_httpd.py``: same start, two different
readiness questions. ``server.wait_service`` there asks the init system whether
the service reports itself started; this asks the kernel's socket table whether
anything is *listening* -- which is the stronger claim, since a service can be
started while still binding, and it is the only question a host without
``systemctl`` can answer at all.

**The start is the family's own tool.** The first request branches on the
static ``host.family`` rather than guarding the host away: ``systemd.service``
(``systemctl start``/``enable``) on the Ubuntu and RedHat hosts,
``openrc.service`` (``rc-service nginx start``, ``rc-update add nginx
default``) on the Alpine one, which ships no ``systemctl``. Both requests carry
the same name and the same ``running``/``enabled`` arguments, so each host's
sequence stays identical in the prepare and apply phases and the step pairs
across families in the log. ``daemon_reload=True`` rides the systemd request
because the web-server package ``provision_server.py`` installs may have added
unit files moments earlier -- the gate reads ``SystemdNeedDaemonReload``, so a
host whose unit files are unchanged plans no reload at all.

**Prerequisite.** This example assumes the supporting software is already
present: run the standalone ``provision_server.py --inventory inventory.json
--present True`` first. It puts ``nginx`` on the Ubuntu and Alpine hosts and
``httpd`` on the RedHat ones, so the service request below always has
something to manage and the port really does open. ``httpd`` on Alpine's repo
is not needed -- its ``nginx`` apk brings the ``/etc/init.d/nginx`` script
the OpenRC request runs. The example does not provision it itself.

The service half is the idempotent one: it reads the unit's state and yields
commands only where it differs from the request, so a converged host plans no
service change while the wait is planned again. ``server.wait`` is the
non-idempotent half: like every wait it reads no facts and is always planned as
a change -- whether the port is *already* open is discovered at apply time by
the driver's poll loop, never at plan time. Deciding at plan time would read
pre-deployment state in the prepare phase and post-start state in the apply
phase, and branching on that would trip the determinism guard.

The wait itself is unprivileged (``ss -ltnp`` works as the login user), so it
carries no escalation flag -- and that is deliberate, because it also decides
*what* the fact reports. An unprivileged listing shows the socket but not the
process owning it, so ``Port`` keeps presence in its own ``listening`` flag
instead of inferring it from an owner, and ``is_listening`` reads that flag
alone. The fact prefers ``ss`` and falls back to ``netstat`` where there is
none, which is exactly the Alpine case: that host has no ``ss`` but its BusyBox
``netstat`` prints the same table. A bad port or protocol (outside 1-65535, or
not ``tcp``/``udp``) is rejected by ``ValueError``/``TypeError`` at plan time,
before anything is sent.

Every failure mode of the run -- an unreachable host, a rejected elevation, an
``systemctl``/``rc-service`` that exits non-zero, or a wait that times out --
reaches ``main`` as a typed error whose message already names the host, so
``main`` catches them and prints one line each instead of a traceback.

Because the apply phase runs each step on every host concurrently and joins
before the next one, every host has *finished* its start command before any
host begins polling, and the poll loops then run in parallel; a slow host only
delays the step barrier, not the other hosts' polling.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory``, seeds its ``listening_ports`` seam and never
touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection, reads the service state for real, runs ``systemctl`` under ``sudo``
(or ``rc-service`` under the driver's passwordless ``doas -n``), and polls the
socket table until port 80 answers.

No request carries a ``when`` guard, so no step renders as ``[skipped: when
guard ...]`` in its lockstep slot: a listening socket is a socket on every
Linux distribution, and the ``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"`` hosts
all get both the start request and the wait. What differs by family is the
service tool and the unit name -- ``web_server_unit`` answers ``httpd`` for the
RedHat hosts and ``nginx`` for the other two -- and the escalator, since the
Alpine demo host ships no ``sudo`` binary. All three read the static
``host.family``, never a mutable fact, so both deploy phases decide alike.

The run is self-restoring: a cleanup deploy in a ``finally`` stops and
disables the web server unit the deploy started, so the shared hosts come back
as the sweep found them. ``--check`` (``-c``) stops after the read-only dry
plan and skips the cleanup because nothing is applied.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/server_op_wait.py --inventory inventory.json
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

# Every demo web server binds this port on all interfaces, so the socket-table
# poll really does answer once the service is up.
WEB_PORT = 80


def is_alpine(host: Host) -> bool:
    """Whether the host runs OpenRC (and escalates with ``doas``).

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the choice of
    service tool and escalator: the Alpine demo host has no ``systemctl`` and
    no ``sudo``, so its request is ``openrc.service`` under ``doas``, while the
    Ubuntu and RedHat hosts manage the unit through ``systemd.service`` under
    ``sudo``.
    """
    return host.family == "Alpine"


def web_server_unit(host: Host) -> str:
    """The web server this family manages and runs (static data only).

    ``httpd`` on the RHEL-family hosts, ``nginx`` on the Ubuntu and Alpine
    ones -- the units ``provision_server.py`` installs.
    ``host.family`` is inventory data, so the name is the same value in both
    deploy phases.
    """
    return "httpd" if host.family == "RedHat" else "nginx"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Start the family's web server, then wait until its port answers.

    Two requests on every host, with the same names, so each host's sequence is
    identical in the prepare and apply phases; ``web_server_unit`` and the
    service tool read only the static ``host.family``. Only the start is
    elevated -- ``Port`` polls as the login user -- and which of the modules'
    states is already in place is decided inside each operation.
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
    # The wait takes the port positionally (the baseline's only option) plus the
    # two bounds it does not have: "udp" would be the other protocol family,
    # and an already-open port is satisfied by the very first poll -- a zero
    # timeout still polls once.
    yield op(
        server.wait,
        name=f"Wait for the web server to listen on port {WEB_PORT}",
        port=WEB_PORT,
        timeout=45.0,
        interval=1.0,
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
        # (read-only) so the plan reflects each host's real pre-deployment
        # state; nothing is started and nothing is polled -- the wait is simply
        # planned, always as a change, and its loggable form names the fact the
        # apply phase will poll.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts. Step 1
            # starts and enables the unit where it differs; step 2 polls each
            # host's socket table until port 80 is listening (or raises
            # WaitTimeoutError after 45s).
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
        # Port 80 never started listening within the timeout. The message
        # carries the host, the wait descriptor and the last polled ``Port``
        # record -- including the ``listening`` flag that stayed false --
        # which is everything worth printing. No traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
