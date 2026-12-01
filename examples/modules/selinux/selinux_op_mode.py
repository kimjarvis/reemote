# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Switch the SELinux runtime mode with ``selinux.mode``.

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

``selinux.mode`` is a reemote original (the baseline ships no mode operation):
it sets the *runtime* enforcing state with ``setenforce`` -- here
``enforcing``, the secure default; ``permissive`` logs denials without
enforcing them, the troubleshooting half-step. The operation is idempotent
on the ``Mode`` fact: it compares the runtime mode and yields a
``setenforce`` only when it differs. The script yields the *same* request
twice: on a permissive host the prepare phase plans both as changes, while
the apply phase switches on the first and reports the second as a no-op
through the fresh per-step fact cache; on an already-enforcing host both
are no-ops in both phases.

Two boundaries are deliberate. The runtime switch does **not** touch
``/etc/selinux/config`` -- the boot-time mode is a file edit, managed by
the ``selinux.config`` spool-and-install operation in
``examples/modules/selinux/selinux_config.py``. And a *disabled* subsystem
cannot be enabled at runtime at all: ``setenforce`` refuses, so the
operation raises a ``ValueError`` pointing at that operation and at
``selinux.autorelabel`` (a disabled-to-enforcing transition needs a full
relabel and a reboot). The ``Mode`` fact's ``config_mode`` field is how a
deploy tells "enforcing now but permissive after reboot" apart from a fully
enforcing host before deciding to run this operation.

``setenforce`` writes kernel state, so both requests are flagged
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

The script leaves no host in a mode it was not found in: ``main`` reads every
RedHat host's runtime mode through the ``Mode`` fact *before* the demo deploy
runs, and a restore pass driven from a ``finally`` runs ``selinux.mode`` again
with each host's captured mode -- so even an interrupted or partially failed
demo hands the host back. A host that started permissive ends permissive; a
host that already enforced SELinux plans no change in either pass. Hosts whose
captured mode is not a valid ``setenforce`` target (``disabled``, or never
captured) are skipped -- the demo raised for those before changing anything.

Run it with::

    uv run python examples/modules/selinux/selinux_op_mode.py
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
    Mode,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    selinux,
    validate_inventory,
)

# The runtime mode to ensure. Shared by both requests below so they carry
# identical operation kwargs (only the log ``name`` differs), which makes
# the second a guaranteed no-op in the apply phase.
TARGET_MODE = "enforcing"

# Each host's runtime mode captured before the demo deploy ran, filled by
# ``main`` from the ``Mode`` fact. ``restore_deploy`` reads only this static
# snapshot, so its prepare and apply phases agree, and offline it is empty --
# the restore generator then builds nothing.
ORIGINAL_MODE: dict[str, str] = {}

def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure enforcing mode -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first request switches the runtime mode if it differs; the second
    carries the same arguments and is a guaranteed no-op in the apply
    phase, because the first switch is already visible through the fresh
    per-step fact cache.

    ``setenforce`` writes kernel state, so both requests are flagged
    ``sudo=True`` and the driver elevates their command over SSH.
    """
    yield op(
        selinux.mode,
        name="Ensure SELinux enforcing",
        mode=TARGET_MODE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.mode,
        name="Re-ensure SELinux enforcing (no-op)",
        mode=TARGET_MODE,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the runtime mode the capture found it in.

    Branches only on ``ORIGINAL_MODE`` -- a snapshot taken before the demo
    deploy ran -- so the restore pass is as deterministic across its two
    phases as any other deploy. A host that already enforced the target mode
    plans no change here either; a host whose captured mode is not a valid
    ``setenforce`` target (``disabled`` or empty) yielded no demo change
    either and is left alone.
    """
    original = ORIGINAL_MODE.get(host.name, "")
    if original in ("enforcing", "permissive"):
        yield op(
            selinux.mode,
            name=f"Restore {original} mode",
            mode=original,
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

        # Capture each RedHat host's runtime mode *before* the demo touches
        # anything: the read is the plain ``Mode`` fact gather over the
        # inventory's own connections, which are closed below.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
        for name, info in (await gather_fact(hosts, Mode)).items():
            ORIGINAL_MODE[name] = info["mode"]
        print("\n== Original runtime modes (captured for the restore pass) ==")
        print(json.dumps(ORIGINAL_MODE, indent=2))
        restore_needed = bool(ORIGINAL_MODE)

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
        # The undo pass runs even when the demo failed midway -- as much of
        # the captured state as still holds gets handed back either way.
        if restore_needed:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the host altered, so it must exit
                # non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())