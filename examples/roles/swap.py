# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``swap`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.swap`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``swap`` role mapping (``file_path``, ``size_mb``, ``swappiness``,
   ``sysctl_file``, ``state``, ``create_command`` and ``test_mode`` -- the
   :class:`~reemote.roles.swap.SwapVars` fields, under their bare names) is
   bound there, the call-site ``SWAP_OVERRIDES`` below wins over them, and a
   bad value raises before any host is contacted.
3. Build the deploy -- ``swap(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: the resize/teardown branch is decided by a
   ``fact(files.File)`` barrier *inside* the body, not by a separate ``run()``
   call. ``run_waves`` owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

The call-site ``overrides`` channel
-----------------------------------

``SWAP_OVERRIDES`` pins ``swappiness=10`` -- the value reemote's own
``sysctl.setting`` example tunes ``vm.swappiness`` to, and the usual
database-host tuning -- instead of the role default of ``60``. Overrides
use the model's bare field names (``swappiness``) -- the same names the
inventory's ``swap`` role mapping uses -- and win over it for every host.
Precedence is model defaults < inventory role mapping < these overrides. The
shipped ``inventory.json`` carries no ``swap`` role mapping, so these overrides
decide the site.

Installing and running
----------------------

No extra is needed beyond the library itself -- the role templates nothing::

    pip install reemote

Run it with::

    uv run python examples/roles/swap.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- ``run_waves`` plans the ``server.fstab`` request, parks on the
``fact(files.File)`` barrier and stops (``barrier: Check if swap file exists
-> unknown until run``), gathering nothing and applying nothing. Whether the
build commands (``dd``/``mkswap``/``swapon``) run at all is exactly what that
read decides, so the honest preview is the rerun: run the whole program a
second time and it reports no change anywhere, because the fstab line is
there, the file exists at the wanted size at ``0600`` root:root, and
``vm.swappiness`` already reads ``10``.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. The ``alpine`` entry of the
shipped inventory is therefore skipped, while ``ubuntu`` (Ubuntu) and ``web1``
and ``web2`` (RedHat) each run the identical stream: upstream ships no
``vars/<family>.yml`` and its CI runs the same play on ``rockylinux10``, so there
is nothing for the role to branch on.

Sharing the demo hosts
---------------------

The ``ubuntu``, ``web1`` and ``web2`` demo hosts also run the other role
examples. On each one this role adds a ``/swapfile`` line to ``/etc/fstab``,
writes ``/etc/sysctl.d/90-swap.conf`` and activates 512 MB of swap -- none of
which affects any other role. The program no longer leaves that for the operator:
the pass described under ``Undoing the demo`` below drives the role's own absent
state over the same hosts and then takes the swappiness tuning back.

Undoing the demo
----------------

The suggestion above -- rerun the program with ``"state": "absent"`` -- is now the
program's own ending, and it takes the shape a caller of a role would take:
``undo_demo`` resolves the *same* role a second time with one variable changed and
drives that deploy through :func:`~reemote.run_waves`. The role's body does the
rest exactly as it does for any operator: the ``server.fstab`` request goes out
with ``present=False``, the ``files.File`` read decides whether there is anything
to deactivate, ``swapoff`` runs only if the swap is live, and the file is removed
with ``force=True``. Nothing is hand-rolled beside it, so the teardown cannot drift
from what the role considers its own absent state.

One wave follows the role's pass, because ``state="absent"`` stops at the file --
upstream never revisits ``vm.swappiness`` either. :func:`undo_swap` removes the
``/etc/sysctl.d/90-swap.conf`` drop-in the demo created and asks the kernel for the
value :class:`~reemote.roles.swap.SwapVars` defaults to, which is the kernel's own
default and so what an untouched host reads. ``persist=False`` keeps
``sysctl.setting`` from writing a replacement file while doing it, and
``ignore_errors=True`` tolerates a container, where the key is read-only: the
durable half of the change is the drop-in, and that goes either way.

Two honest limits. The absent pass removes whatever sits at ``file_path``, so a
host that arrived with its own ``/swapfile`` loses it -- the same thing the role
does for its own operator, and unavoidable without a pre-run snapshot. And the
``/etc/sysctl.d`` directory the demo ensured stays: it belongs to the distro, and
an empty drop-in directory is the state every host ships in.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    files,
    op,
    resolve_vars,
    run,
    run_waves,
    sysctl,
    validate_inventory,
)
from reemote.roles import SwapVars, swap
from reemote.roles.swap import SWAPPINESS_KEY, TARGET_FAMILIES

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``swappiness``) -- the same names the
# inventory's ``swap`` role mapping uses -- and win over it for every host.
# See the docstring: 10 is the value reemote's sysctl.setting example tunes
# vm.swappiness to; the role default of 60 is the kernel's own default.
SWAP_OVERRIDES = {
    "swappiness": 10,
}


# The runtime value to hand back: the model's own default, which is the
# kernel's default too -- what ``vm.swappiness`` reads on a host nothing
# has tuned. The demo overrode it to 10, and its drop-in was the writer.
DEFAULT_SWAPPINESS = SwapVars().swappiness

# The variables the undo names the drop-in from: the model with this
# demo's call-site override folded in, so ``sysctl_file`` is the path the
# deploy wrote (the inventory carries no ``swap`` mapping).
_UNDO_VARS = SwapVars(**SWAP_OVERRIDES)


def undo_swap(host: Host) -> Generator[OperationRequest]:
    """Take back the swappiness tuning the ``absent`` state skips.

    Two requests, no barrier: the drop-in path and the sysctl key are both
    frozen in the model and the role, and each request is fact-gated, so a
    host that never ran the demo plans nothing here.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        files.file,
        name="Remove the swappiness drop-in.",
        path=_UNDO_VARS.sysctl_file,
        present=False,
        sudo=True,
    )
    yield op(
        sysctl.setting,
        name="Restore the kernel's default swappiness.",
        key=SWAPPINESS_KEY,
        value=DEFAULT_SWAPPINESS,
        persist=False,
        sysctl_set=True,
        ignore_errors=True,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the role's own ``absent`` state, then the sysctl cleanup it skips."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    # The role-run-again shape: the same factory the demo drove, resolved over
    # the same inventory with one variable turned around -- and resolved before
    # any host is contacted, exactly as ``main`` does. The role's own body then
    # drops the fstab line, deactivates and deletes the swap file.
    absent = resolve_vars(
        SwapVars,
        "swap",
        inventory,
        overrides={**SWAP_OVERRIDES, "state": "absent"},
    )
    await run_waves(entries, swap(absent))
    await run(entries, undo_swap)
    print("\n== Undo pass: swap file, fstab line and drop-in removed ==")


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo finally
    # below: while it is still ``None`` no host was contacted, so there is
    # nothing to hand back. ``demo_ok`` distinguishes the two ways the program
    # can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's swap role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(SwapVars, "swap", inventory, overrides=SWAP_OVERRIDES)
        # The role's whole task list: one per-host generator, barrier and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = swap(vars_set)

        # Dry preview: one wave deep. run_waves plans the fstab request, parks
        # on the fact(files.File) barrier and stops, applying nothing -- the
        # size decision and every command after it stay unknown until run.
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the fstab wave closed by the size read, then the build
        # commands each closing their own wave, then the sysctl wave.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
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
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError)
        # or a typoed role-mapping key (RoleVarsError). Both are raised while
        # the inventory is resolved, so no host was contacted.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # four the body raises itself when dd, mkswap, swapon or swapoff exits
        # non-zero. Print that message -- no traceback -- and exit non-zero so
        # the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded swap file or swappiness drop-in on an otherwise clean run
        # must fail the program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
