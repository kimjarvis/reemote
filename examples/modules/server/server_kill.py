# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: find a process's PID, then kill it -- in ONE deterministic deploy, on every family.

This is a *usage* example, not part of the library. It shows reemote's
``server.kill`` operation, baseline ``server.kill`` parity for sending a
signal to a running process. Like the baseline, the operation takes an explicit
``pid`` (and an optional ``signal``, default ``TERM``): discovering *which*
PID to kill is the caller's job, and this script demonstrates the
determinism-safe way to do it.

The deploy generator cannot read the ``Processes`` fact itself: it is
synchronous (there is nothing to ``await`` inside it), and branching it on
live process state would break the determinism guard -- the generator runs
twice (prepare against pre-deployment state, apply against live state), so
a state-dependent branch can yield a different request sequence per phase
and ``run_apply`` raises ``DeterminismError``. The sanctioned move is the
snapshot half of the ``two_deploy_split`` pattern:

1. A fact SNAPSHOT taken BEFORE the run: ``gather_fact`` fans the
   ``Processes`` read out across every inventory host and returns a
   ``{host.name: {pid: info}}`` mapping of the real process table.
2. ``build_kill(snapshot)`` -- a factory closing over that frozen mapping,
   returning the deploy. Its loop consults the snapshot, never live state,
   so the generator is a pure function of static input: prepare and apply
   yield the identical ``op(server.kill, pid=...)`` sequence and the
   determinism guard holds.

Unlike ``two_deploy_split`` no FIRST deploy is needed for the *snapshot*:
nothing that runs between the snapshot and the apply mutates the process
table, so one snapshot plus one complete prepare/apply cycle is the whole
story. (The full two-deploy split earns its keep when an earlier deploy step
changes the fact the second deploy branches on -- install nginx, then
configure it.)

**What gets killed is the daemon's master process**, and exactly one PID per
host: ``min`` of the matching set. nginx and httpd rewrite their own process
title (``nginx: master process ...``) and fork their workers from it, so the
master carries the lowest PID of the family and the workers exit when it does.
Killing every match instead would race with that shutdown -- the second
``kill`` would target a PID the first one had already reaped, exit non-zero and
abort the run with ``CommandError``.

The daemon is the family's own: ``process_name`` answers ``httpd`` for the
``"RedHat"`` hosts and ``nginx`` for the ``"Ubuntu"`` and ``"Alpine"`` ones, and
the match strips the BusyBox parser's trailing colon (``nginx`` rewrites its
argv, so the five-column ``ps`` yields the ``command`` ``"nginx:"`` where the
seven-column one reports the kernel's ``comm``, ``"httpd"``). No host is
filtered out of the fan-out and **no request carries a ``when`` guard**: a
process is a process on every Linux distribution, so all four hosts reach both
the snapshot and the kill, and no step renders as ``[skipped: when guard ...]``
in its lockstep slot. What differs by family is the daemon's name, the
unit that runs it and the escalator -- the Alpine demo host ships no ``sudo``
binary, so its request is flagged ``doas=True``. All three read the static
``host.family``, never a mutable fact, so both deploy phases decide alike.

**The example brings its own process to kill.** ``main`` runs two barriers
before the snapshot: ``provision_web_server`` from ``provision_server.py``
installs the family's web server (one RedHat host arrives without one), and
``start_web_server`` converges the *service* -- ``systemd.service``
(``systemctl start``/``enable``, with ``daemon_reload=True`` because the unit
file may be seconds old) on the systemd hosts, ``openrc.service``
(``rc-service nginx start``, ``rc-update add nginx default``) on the OpenRC
one. Both barriers complete before the gather, so the master PID is in the
table the deploy closes over -- and the run is repeatable by construction: a
second invocation starts the service again, snapshots the new PID and kills
that. Doing it this way is also why the example must not simply hope the
inventory is warm: a kill planned against a PID that has already exited is a
``CommandError``, not a no-op.

The operation itself is stateless and non-idempotent, exactly like
the baseline: it reads no fact and always yields one ``kill -<signal> <pid>``
command, so every planned kill shows as a change. The signal flag and the
PID are shell-quoted, so a signal string carrying metacharacters reaches
``kill`` literally. The request is elevated because the master process runs as
root; the run-as user and any password come from the inventory ``privilege``
section, never from the operation.

The trade-off: the snapshot is frozen. If the daemon exits between the snapshot
and the apply, ``kill`` targets a dead PID, exits non-zero and the run
fails with ``CommandError`` (the baseline behaves the same).

Every failure mode of the run -- an unreachable host, a rejected elevation, or
a ``kill`` that exits non-zero -- reaches ``main`` as a typed error whose
message already names the host, so ``main`` catches them and prints one
line each instead of a traceback.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``): each plain ``Host``
lazily opens an asyncssh connection, reads the process table for real, and
runs ``kill`` under ``sudo`` (or ``doas -n``) where needed.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/server/server_kill.py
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
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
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
from provision_server import provision_web_server

# The daemon to kill, chosen per family below, and the signal to send. TERM is
# the operation's own default and the graceful one: both masters shut their
# workers down on it.
SIGNAL = "TERM"


def is_alpine(host: Host) -> bool:
    """Whether the host runs OpenRC (and escalates with ``doas``).

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the choice of
    service tool and escalator: the Alpine demo host has no ``systemctl`` and no
    ``sudo``, so its service request is ``openrc.service`` under ``doas`` and so
    is its ``kill``, while the Ubuntu and RedHat hosts elevate with ``sudo``.
    """
    return host.family == "Alpine"


def process_name(host: Host) -> str:
    """The daemon this family runs, as the ``Processes`` fact names it.

    ``httpd`` on the RHEL-family hosts, ``nginx`` on the Ubuntu and Alpine
    ones -- the processes ``web_server_unit`` manages. ``host.family`` is
    inventory data, so the name is the same value in both deploy phases.
    """
    return "httpd" if host.family == "RedHat" else "nginx"


def web_server_unit(host: Host) -> str:
    """The web-server unit this family installs and starts (static data only).

    The unit name and :func:`process_name` agree by construction, which is what
    lets the barrier below guarantee that the process the snapshot looks for is
    running by the time it looks.
    """
    return "httpd" if host.family == "RedHat" else "nginx"


def start_web_server(host: Host) -> Generator[OperationRequest]:
    """Barrier deploy: bring the family's web server up, whatever the image did.

    One request per host, named identically across families so the steps pair in
    the log. It runs (and completes) before the snapshot, so the master process
    exists by the time the process table is read.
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


def build_kill(
    snapshot: dict[str, dict[int, dict]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Deploy factory: close over the frozen pre-run Processes snapshot.

    The returned generator filters ``snapshot.get(host.name, {})`` -- an
    ordinary dict taken BEFORE this deploy's prepare phase -- so both phases
    resolve the loop identically, and a host whose table holds no matching
    process simply yields nothing. Reading the live ``Processes`` fact here
    instead is impossible (the generator is synchronous) and branching on live
    host state would re-introduce the phase-dependent request sequence the
    determinism guard forbids. ``process_name`` and ``is_alpine`` read the
    static ``host.family``, so the family choice is frozen too.
    """

    def deploy(host: Host) -> Generator[OperationRequest]:
        name = process_name(host)
        doas = is_alpine(host)
        # ``command`` is the ps ``comm`` column. nginx and httpd rewrite their
        # process title, so on the BusyBox-style five-column parse the basename
        # of args' first word carries a trailing colon ("nginx:") where the
        # seven-column listing reports the plain "httpd" -- strip it and one
        # comparison covers both spellings.
        pids = sorted(
            pid
            for pid, info in snapshot.get(host.name, {}).items()
            if info["command"].rstrip(":") == name
        )
        if not pids:
            return
        # The master: it forks the workers, so it holds the lowest PID and its
        # shutdown takes the rest of the family with it.
        yield op(
            server.kill,
            name=f"Kill the {name} master ({pids[0]})",
            pid=pids[0],
            signal=SIGNAL,
            sudo=not doas,
            doas=doas,
        )

    return deploy


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # The two barriers: put the family's daemon on the box, then get it
        # running. Both complete before the gather below, which is what makes
        # the snapshot find a master on every host.
        print("\n== Provisioning the web server (provision_server.py) ==")
        await provision_web_server(inventory)
        print("\n== Starting the web server ==")
        await run(inventory, start_web_server)

        # The snapshot: one concurrent Processes read across every host, keyed
        # by host name, before the kill deploy runs. These hosts are ours to
        # close; run() below builds fresh ones from the same inventory.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        try:
            snapshot = await gather_fact(hosts, server.Processes)
        finally:
            for host in hosts:
                await host.aclose()
        print("== Pre-run snapshot (Processes) ==")
        # The Host objects outlive their connections, so the report can still
        # ask each one which daemon to look for.
        for host in hosts:
            processes = snapshot.get(host.name, {})
            pids = sorted(
                pid
                for pid, info in processes.items()
                if info["command"].rstrip(":") == process_name(host)
            )
            print(f"{host.name}: {pids[0] if pids else 'NONE'}")

        # Build the deploy ONCE, before either of its phases: both the dry
        # run and the real run use the very same callable closing over the
        # same frozen snapshot -- determinism by construction.
        deploy = build_kill(snapshot)

        # --dry: prepare phase only. The plan is honest because the loop
        # consults the pre-run snapshot, not some later state.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts. Each host's
        # master PID is killed under sudo (or doas); a host with no match idles.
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
        # A ``kill`` invocation exited non-zero -- most likely the PID
        # exited between the snapshot and the apply (the frozen-snapshot
        # trade-off), or a service command failed on the way up. The typed
        # message already names the host, the credential-free command and its
        # stderr, so print just that.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
