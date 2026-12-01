# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Forward a port in a firewalld zone with ``firewalld.forward_port``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host``
lazily opens an asyncssh connection from its ``connection`` data, gathers
facts and runs commands for real, and ``run`` closes those connections when
it finishes. ``run`` is a coroutine, so ``main`` is async and driven by
``asyncio.run``.

``firewalld.forward_port`` is a reemote original (the baseline ships no
firewalld module): it redirects traffic arriving at ``port``/``protocol``
to ``to_port`` and/or ``to_addr`` -- here port 80/tcp to 8080 on the same
host, the classic "unprivileged app behind the well-known port" setup.
At least one of ``to_port``/``to_addr`` is required (a ``ValueError``
otherwise); ``to_addr`` alone redirects to another machine and needs
masquerading enabled on the zone (``firewalld.masquerade``) -- a
same-host port redirect as shown here does not. The operation is
idempotent on the ``FirewalldZones`` fact's ``forward_ports`` list, whose
canonical ``port=80:proto=tcp:toport=8080:toaddr=`` spelling the
operation builds itself, so the comparison never depends on how the
rule was typed. With the default ``permanent=True`` it dual-applies,
permanent first. The script yields the *same* request twice: the prepare
phase plans both as changes when the forward is missing, while the apply
phase adds it on the first and reports the second as a no-op through the
fresh per-step fact cache.

``firewall-cmd`` writes daemon state, so both requests are flagged
``sudo=True`` and the driver elevates their commands over SSH.

The demo hosts ship without firewalld, so ``main`` first drives a small
idempotent *install deploy* (``dnf.packages`` + ``systemd.service`` under
``sudo=True``) to install firewalld and start/enable the daemon, then runs
the deploy below. firewalld's daemon performs the privileged kernel work,
so ``firewall-cmd`` mutations succeed even when sudo lands in a confined
SELinux domain.

Every request carries ``when=is_redhat``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``\"family\"`` key of the inventory entry -- and is a stable module-level function, so
the prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"RedHat"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot. The inventory is read from
``inventory.json`` in the current working directory; edit it there to target your
machines.

The script does not leave the forward in place, nor the daemon it started
running: ``main`` probes each RedHat host's firewalld daemon state
*before* the install run, re-reads the permanent zone table through the
``FirewalldZones`` fact after it, and a restore pass driven from a
``finally`` acts on those captured snapshots -- removing the forwarding
rule when the zone did not list it (``present=False``) and returning
the daemon to its original running/enabled state. The firewalld package
itself stays installed: like every other in-example package install it
is a prerequisite, not a demo mutation. Even an interrupted demo
therefore hands the host back its original firewall configuration.

Run it with::

    uv run python examples/modules/firewalld/firewalld_forward_port.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    FirewalldZones,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    Shell,
    dnf,
    firewalld,
    format_log,
    format_plan,
    gather_action,
    gather_fact,
    op,
    run,
    systemd,
    validate_inventory,
)

# The zone and forward to ensure. Shared by both requests below so they
# carry identical operation kwargs (only the log ``name`` differs), which
# makes the second a guaranteed no-op in the apply phase.
ZONE = "public"
PORT = "80"
PROTOCOL = "tcp"
TO_PORT = "8080"

# Each host's firewalld daemon state (running, enabled) probed *before*
# the install run started it, and the permanent zone table re-read after
# the install and before the demo added the forward. Both are filled by
# ``main``; ``restore_deploy`` reads only these static snapshots, so its
# two phases agree, and offline they are empty -- the restore builds
# nothing.
ORIGINAL_DAEMON: dict[str, tuple[bool, bool]] = {}
ORIGINAL_ZONES: dict[str, dict] = {}


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "RedHat"


async def probe_daemon(hosts: list[Host]) -> None:
    """Measure the firewalld daemon state before the install run touches it.

    Two ``systemctl`` questions, no root needed to ask them; the trailing
    ``true`` keeps the shell green so a host with no firewalld unit at all
    still answers (``inactive``/``unknown`` lines). ``Shell`` reports the
    exit status as data, so the parse just looks for the exact report
    words on their own lines -- ``inactive`` must not read as active.
    """
    results = await gather_action(
        hosts,
        Shell,
        command=(
            "systemctl is-active firewalld 2>/dev/null; "
            "systemctl is-enabled firewalld 2>/dev/null; true"
        ),
    )
    for name, result in results.items():
        lines = result["stdout"].splitlines()
        ORIGINAL_DAEMON[name] = ("active" in lines, "enabled" in lines)


def install(host: Host) -> Generator[OperationRequest]:
    """Install firewalld and start/enable the daemon the deploy needs.

    Branch-free and idempotent: an already-installed package and an
    already-running, enabled service plan and apply as no change.
    """
    yield op(
        dnf.packages,
        name="Install firewalld",
        packages=("firewalld",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        systemd.service,
        name="Start and enable firewalld",
        service="firewalld",
        running=True,
        enabled=True,
        sudo=True,
        when=is_redhat,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Forward 80/tcp to 8080 -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first request adds the forward to both scopes if missing; the
    second carries the same arguments and is a guaranteed no-op in the
    apply phase, because the first addition is already visible through
    the fresh per-step fact cache.

    ``firewall-cmd`` writes daemon state, so both requests are flagged
    ``sudo=True`` and the driver elevates their commands over SSH.
    """
    yield op(
        firewalld.forward_port,
        name="Forward 80/tcp to 8080",
        zone=ZONE,
        port=PORT,
        protocol=PROTOCOL,
        to_port=TO_PORT,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        firewalld.forward_port,
        name="Re-ensure 80 to 8080 forward (no-op)",
        zone=ZONE,
        port=PORT,
        protocol=PROTOCOL,
        to_port=TO_PORT,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the firewall state the capture found.

    Branches only on ``ORIGINAL_ZONES``/``ORIGINAL_DAEMON`` -- the
    pre-deployment snapshots -- so the restore pass stays deterministic
    across its phases. A forwarding rule the zone did not list before
    the demo is removed again (``present=False``, dual-scope like the
    addition; both the ``port=...:toport=...`` and the
    ``:toaddr=``-terminated listing spellings count as present, so a
    pre-existing rule is left alone); a daemon the host was not already
    running/enabled is returned to its original state. An already-
    listed forward (or an already-running daemon) planned no change in
    the demo and needs none in the restore either; a host never
    captured (or a non-RedHat host, via ``when``) builds nothing.
    Restoring is itself fact-gated, so a removal of an already-absent
    rule plans a no-op rather than a failing ``--remove-forward-port``.
    """
    zones = ORIGINAL_ZONES.get(host.name)
    if zones is not None:
        record = zones.get(ZONE)
        if record is not None:
            forward = f"port={PORT}:proto={PROTOCOL}:toport={TO_PORT}"
            listed = any(
                entry in (forward, forward + ":toaddr=")
                for entry in record["forward_ports"]
            )
            if not listed:
                yield op(
                    firewalld.forward_port,
                    name=f"Remove the {PORT}/{PROTOCOL} forward",
                    zone=ZONE,
                    port=PORT,
                    protocol=PROTOCOL,
                    to_port=TO_PORT,
                    present=False,
                    sudo=True,
                    when=is_redhat,
                )
    daemon = ORIGINAL_DAEMON.get(host.name)
    if daemon is not None and daemon != (True, True):
        running, enabled = daemon
        yield op(
            systemd.service,
            name="Restore the firewalld daemon state",
            service="firewalld",
            running=running,
            enabled=enabled,
            sudo=True,
            when=is_redhat,
        )


async def main() -> None:
    hosts: list[Host] = []
    restore_needed = False
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Capture first, through the inventory's own connections (closed
        # below): the daemon state *before* the install run starts and
        # enables it, so an install the host did not already have is
        # undone too.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
        await probe_daemon(hosts)
        restore_needed = bool(ORIGINAL_DAEMON)
        print("\n== Original daemon state (captured for the restore pass) ==")
        print(json.dumps({name: list(state) for name, state in ORIGINAL_DAEMON.items()}))

        # Prerequisite run: the demo hosts ship without firewalld, and every
        # firewall-cmd command (and the FirewalldZones fact) needs the daemon
        # running. Install firewalld and start/enable it first (idempotent,
        # sudo=True) so the deploy below reads real zones and its mutations
        # reach a live daemon. firewalld's daemon does the privileged kernel
        # work, so these succeed even under a confined sudo domain.
        await run(inventory, install)

        # Capture the permanent zone table now that the daemon answers
        # ``firewall-cmd`` -- before the demo adds the forward. The
        # restore pass removes exactly the forwards the zone did not
        # list here.
        ORIGINAL_ZONES.update(await gather_fact(hosts, FirewalldZones, permanent=True))

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close the capture connections the demo's ``run`` never owned.
        await asyncio.gather(*(host.aclose() for host in hosts))
        # The undo pass runs even when the demo failed midway -- a partially
        # applied ``--add-forward-port`` is still handed back, as is a daemon
        # the install run started on a host that did not have it running.
        if restore_needed:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the firewall configuration altered,
                # so it must exit non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())