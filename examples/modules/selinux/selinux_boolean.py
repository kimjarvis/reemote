# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Enable an SELinux boolean persistently, with check-before-executing.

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
it finishes.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``selinux.boolean`` ports the baseline's operation of the same name: it sets one
kernel security boolean -- here ``httpd_can_network_connect``, the switch
that lets httpd open outbound network connections (needed by every reverse
proxy and web app that talks to a backend) -- to ``on`` or ``off``.
``persistent=True`` writes the updated policy (``setsebool -P``) so the
value survives reboot; the default ``persistent=False`` changes only the
running policy.

The operation is idempotent on the ``SEBoolean`` fact: it reads the current
value word and yields a ``setsebool`` only when it differs -- the
"check if change is needed before executing" enhancement the boolean
proposal asked for falls out of the fact-driven model, sparing the
expensive ``-P`` policy rewrite on an unchanged boolean. The script yields
the *same* request twice to show that idempotence across the two phases:
the prepare phase plans both as changes when the boolean is off (nothing
is sent in prepare, so both compare against the same pre-deployment
state), while the apply phase sets it on the first and reports the second
as a no-op, because the fresh per-step fact cache now sees the value the
first step produced.

``setsebool`` writes kernel and policy state, so both requests are flagged
``sudo=True`` and the driver elevates their commands over SSH.

Every request carries ``when=is_redhat``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``\"family\"`` key of the inventory entry -- and is a stable module-level function, so
the prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"RedHat"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot. The inventory is read from
``inventory.json`` in the current working directory; edit it there to target your
machines.

The script does not leave the boolean switched on: ``main`` reads each RedHat
host's current value word through the ``SEBoolean`` fact *before* the demo
deploy runs, and a restore pass driven from a ``finally`` runs
``selinux.boolean`` again with the captured value (also persistently), so even
an interrupted demo hands the host back its original setting. A host whose
boolean already matched plans no change in either pass; a host where the
boolean does not exist (the read answers ``""``) has nothing to restore.

Run it with::

    uv run python examples/modules/selinux/selinux_boolean.py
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
    SEBoolean,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    selinux,
    validate_inventory,
)

# The boolean to enable and the value word. Shared by both requests below so
# they carry identical operation kwargs (only the log ``name`` differs),
# which is what makes the second a guaranteed no-op in the apply phase.
BOOLEAN_NAME = "httpd_can_network_connect"
BOOLEAN_VALUE = "on"

# Each host's value word for that boolean captured before the demo deploy
# ran (``"on"``, ``"off"`` or ``""`` when the boolean is unknown), filled by
# ``main``. ``restore_deploy`` reads only this static snapshot, so its two
# phases agree, and offline it is empty -- the restore builds nothing.
ORIGINAL_VALUE: dict[str, str] = {}

def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Enable httpd_can_network_connect -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first request sets the boolean persistently; the second carries the
    same arguments and is a guaranteed no-op in the apply phase, because
    the first set is already visible through the fresh per-step fact cache.

    ``setsebool -P`` rewrites the policy store, so both requests are flagged
    ``sudo=True`` and the driver elevates their command over SSH.
    """
    yield op(
        selinux.boolean,
        name="Enable httpd_can_network_connect",
        bool_name=BOOLEAN_NAME,
        value=BOOLEAN_VALUE,
        persistent=True,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.boolean,
        name="Re-enable httpd_can_network_connect (no-op)",
        bool_name=BOOLEAN_NAME,
        value=BOOLEAN_VALUE,
        persistent=True,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the boolean value the capture found.

    Branches only on ``ORIGINAL_VALUE`` -- the pre-deployment snapshot -- so
    the restore pass stays deterministic across its phases. Restoring is
    itself fact-gated (``selinux.boolean`` compares against the live
    ``SEBoolean`` read), so a host that already started ``on`` plans a no-op
    here; a host whose boolean does not exist (``""``) yielded nothing the
    demo could undo and is left alone.
    """
    original = ORIGINAL_VALUE.get(host.name, "")
    if original in ("on", "off"):
        yield op(
            selinux.boolean,
            name=f"Restore {BOOLEAN_NAME} = {original}",
            bool_name=BOOLEAN_NAME,
            value=original,
            persistent=True,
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

        # Capture the boolean's current value on every RedHat host *before*
        # the demo flips it -- one read-only ``SEBoolean`` gather over the
        # inventory's own connections, which are closed below.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
        ORIGINAL_VALUE.update(
            await gather_fact(hosts, SEBoolean, BOOLEAN_NAME)
        )
        print("\n== Original boolean values (captured for the restore pass) ==")
        print(json.dumps(ORIGINAL_VALUE, indent=2))
        restore_needed = bool(ORIGINAL_VALUE)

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
        # applied ``setsebool -P`` is still handed back.
        if restore_needed:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the policy store altered, so it must
                # exit non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())