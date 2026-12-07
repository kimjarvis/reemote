# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Define a custom firewalld service with ``firewalld.service``.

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

``firewalld.service`` is a reemote original (the baseline ships no firewalld
module): it manages the service *definition* -- a named port/protocol
bundle, here ``webapp`` with 8080/tcp and 8443/tcp -- so zones can open
the app by name (``firewalld.zone_service``) instead of scattering raw
port rules. Definitions live in the **permanent** configuration only
(firewalld has no runtime definition store), so this operation has no
``permanent`` argument; the runtime picks a new definition up on the
next reload. The listed members are additive -- the operation ensures
each port/source-port/protocol/module and the display text is present,
and never removes unlisted members from an existing definition. It is
idempotent on a single ``firewall-cmd --permanent --info-service`` probe
of the one definition -- not the ``FirewalldServices`` table, which
costs one CLI round-trip per definition and runs to ~50s on a modern
daemon (issue #115). The probe greps the definition's XML for the
``short``/``description`` display text in the same round-trip, because
``firewall-cmd`` never prints those two lines itself (issue #116) --
without that the operation would compare a desired text against an
always-empty CLI read and re-issue ``--set-short`` forever. The member
tuples are
module-level constants: ``op()`` requires hashable arguments, so lists
are rejected by design. The script yields the *same* request twice: on
a host without the definition the prepare phase plans both as changes,
while the apply phase creates it on the first and reports the second as
a no-op through the fresh per-step fact cache.

``firewall-cmd`` writes daemon state, so both requests are flagged
``sudo=True`` and the driver elevates their commands over SSH.

The demo hosts ship without firewalld, so ``main`` first drives a small
idempotent *install deploy* (``dnf.packages`` + ``systemd.service`` +
``firewalld.reload`` under ``sudo=True``) to install firewalld, start and
enable the daemon, and sync its runtime state, then runs the deploy below.
firewalld's daemon performs the privileged kernel work, so ``firewall-cmd``
mutations succeed even when sudo lands in a confined SELinux domain.

The trailing ``firewalld.reload`` is the second half of that prerequisite:
definitions are permanent-only, so the zone and runtime views a later pass
reads only include ``webapp`` once the permanent configuration has been
applied to the runtime. Re-running the script on a host it never cleaned up
is therefore a genuine convergence demo rather than a
``NAME_CONFLICT: new_service(): 'webapp'`` failure.

Every request carries ``when=is_redhat``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``\"family\"`` key of the inventory entry -- and is a stable module-level function, so
the prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"RedHat"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot. The inventory is read from
``inventory.json`` in the current working directory; edit it there to target your
machines.

The script does not leave the definition (or the daemon) behind: ``main``
probes each RedHat host's firewalld daemon state *before* the install run,
re-reads the permanent service table through the ``FirewalldServices``
fact after it, and a restore pass driven from a ``finally`` acts on those
captured snapshots -- deleting the whole definition when the permanent
table did not list it (``present=False``, followed by a reload to drop
the runtime copy), and returning the daemon to its original
running/enabled state. Members the demo added to a definition that
already existed are left in place: the operation is additive, so
``firewall-cmd`` offers no per-member removal for it. The firewalld
package itself stays installed: like every other in-example package
install it is a prerequisite, not a demo mutation. Even an interrupted
demo therefore hands the host back its original firewall configuration.

Run it with::

    uv run python examples/modules/firewalld/firewalld_service.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    FirewalldServices,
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

# The service definition to ensure. Shared by both requests below so they
# carry identical operation kwargs (only the log ``name`` differs), which
# makes the second a guaranteed no-op in the apply phase. Tuples, not
# lists: op() arguments must be hashable.
SERVICE = "webapp"
PORTS = ("8080/tcp", "8443/tcp")
SHORT = "WebApp"
DESCRIPTION = "Application tier HTTP and HTTPS ports"

# Each host's firewalld daemon state (running, enabled) probed *before*
# the install run started it, and the permanent service table re-read
# after the install (and its reload) and before the demo ensured the
# definition. Both are filled by ``main``; ``restore_deploy`` reads only
# these static snapshots, so its two phases agree, and offline they are
# empty -- the restore builds nothing.
ORIGINAL_DAEMON: dict[str, tuple[bool, bool]] = {}
ORIGINAL_SERVICES: dict[str, dict] = {}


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
    """Install firewalld, start/enable the daemon and sync its runtime state.

    The package and the unit are branch-free and idempotent: an
    already-installed package and an already-running, enabled service plan
    and apply as no change. The reload is stateless -- it always reports a
    change, always costs one ``firewall-cmd --reload`` -- because it is not
    managing host state but bringing the permanent-only definitions into the
    runtime the deploy's later reads and zone attachments see.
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
    # Carry the permanent-only definitions (this script's ``webapp`` included,
    # whatever an earlier run left behind) into the runtime, so the deploy
    # below never re-creates a definition the daemon already knows.
    yield op(
        firewalld.reload,
        name="Apply the permanent configuration to the runtime",
        sudo=True,
        when=is_redhat,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Define the webapp service -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first request creates the definition and its members if missing;
    the second carries the same arguments and is a guaranteed no-op in the
    apply phase, because the first change is already visible through the
    fresh per-step fact cache.

    ``firewall-cmd`` writes daemon state, so both requests are flagged
    ``sudo=True`` and the driver elevates their commands over SSH.
    """
    yield op(
        firewalld.service,
        name="Define webapp service",
        service=SERVICE,
        ports=PORTS,
        short=SHORT,
        description=DESCRIPTION,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        firewalld.service,
        name="Re-ensure webapp service (no-op)",
        service=SERVICE,
        ports=PORTS,
        short=SHORT,
        description=DESCRIPTION,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the firewall state the capture found.

    Branches only on ``ORIGINAL_SERVICES``/``ORIGINAL_DAEMON`` -- the
    pre-deployment snapshots -- so the restore pass stays deterministic
    across its phases. A definition the permanent table did not list
    before the demo is deleted whole (``present=False``, permanent-only)
    and a reload drops its lingering runtime copy; members the demo
    added to a pre-existing definition cannot be removed (the operation
    is additive, so firewall-cmd has no per-member removal), and the
    original display text of such a definition is left as the demo set
    it. A daemon the host was not already running/enabled is returned to
    its original state. An already-defined service (or an already-running
    daemon) planned no change in the demo and needs none in the restore
    either; a host never captured (or a non-RedHat host, via ``when``)
    builds nothing. Restoring is itself fact-gated, so a delete of an
    already-absent definition plans a no-op rather than a failing
    ``--delete-service``.
    """
    services = ORIGINAL_SERVICES.get(host.name)
    if services is not None and SERVICE not in services:
        yield op(
            firewalld.service,
            name=f"Delete the {SERVICE} service definition",
            service=SERVICE,
            present=False,
            sudo=True,
            when=is_redhat,
        )
        yield op(
            firewalld.reload,
            name=f"Drop {SERVICE} from the runtime",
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
        # running. Install firewalld, start/enable it and reload it into the
        # runtime configuration (idempotent, sudo=True) so the deploy below
        # reads real zones, its mutations reach a live daemon and the
        # permanent-only definition it manages is already in the runtime. The
        # reload is what makes this run safe to repeat on a shared host: it
        # converges the runtime state instead of assuming a pristine one.
        # firewalld's daemon does the privileged kernel work, so these succeed
        # even under a confined sudo domain.
        await run(inventory, install)

        # Capture the permanent service table after the install's reload
        # synchronized the scopes -- before the demo ensures the
        # definition. The restore pass deletes exactly the definitions
        # absent from here.
        ORIGINAL_SERVICES.update(
            await gather_fact(hosts, FirewalldServices)
        )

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
        # The undo pass runs even when the demo failed midway -- a
        # definition the first request created is still deleted again, as
        # is a daemon the install run started on a host that did not have
        # it running.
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