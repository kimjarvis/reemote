# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``systemd_journald`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.systemd_journald`; this script is the runnable artifact -- a
plain ``main()`` that does what every reemote program does, with no shared
runner and no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` naming the offending entry
   before any host is materialized or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``journald`` role mapping (``persistent``, ``max_disk_size``, ``per_user``,
   ...) is bound under the bare field names, the call-site
   ``JOURNALD_OVERRIDES`` below wins over them, and a bad value -- a negative
   size, a misspelled key -- raises before any host is contacted, which is
   what the upstream role's ``assert_role_vars.yml`` tasks do mid-play.
3. Build the deploy -- ``systemd_journald(vars_set)`` is the role's whole task
   list, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs: the ``systemd-tmpfiles --create``
   application and the ``configure done`` checkpoint that decides which hosts
   restart journald are barriers *inside* the body, not separate ``run()``
   calls. ``run_waves`` owns the host connections and closes them itself.

What it writes
--------------

``JOURNALD_OVERRIDES`` switches the journal to persistent storage capped at
512 MiB on each Ubuntu/RedHat target: the ``/var/log/journal`` store created
``2755 root:systemd-journal``, the vendor tmpfiles snippet re-applied over it,
and a ``[Journal]`` drop-in at
``/etc/systemd/journald.conf.d/99-linux-system-roles-journald.conf`` carrying
``Storage=persistent`` and ``SystemMaxUse=512M`` alongside the rate-limit
defaults. The drop-in write is the role's sole notifying request, so the first
run ends by restarting both ``systemd-journald.service`` and
``systemd-journal-flush.service`` through the handler.

The same variables are what an inventory entry carries, so a host can just as
well be configured there::

    "roles": {"journald": {"persistent": true, "max_disk_size": 1024}}

The role renders the drop-in with a plain settings tuple, not Jinja2, so this
example needs no extra beyond ``pip install reemote``.

Installing and running
----------------------

Run it with::

    uv run python examples/roles/systemd_journald.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. One wave is all the preview
shows: every host parks on the ``systemd-tmpfiles`` action barrier before the
drop-in is built, and a dry pass never runs a barrier. Run the whole program a
second time and it reports no change: the directories, the units and the
drop-in all converge, so the checkpoint notifies no handler and journald
stays up.

Hosts outside the Ubuntu and RedHat families emit nothing at all -- the role's
family guard is its body's opening ``if``, so such a host returns before its
first ``yield`` and appears in no wave.

Undoing the demo
----------------

Like the other role examples, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the host back too. The role
has no uninstall flag, so the pass is one plain ``run()`` of the same library
operation the role's configure wave uses, with ``present=False``: it removes
the managed drop-in and restarts journald, which returns the daemon to the
vendor configuration. The two directories survive -- the drop-in directory may
hold unmanaged files, and an empty ``/var/log/journal`` is the normal resting
state of a host that once ran the persistent journal -- which the pass says so
in its closing line.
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
    op,
    resolve_vars,
    run,
    run_waves,
    validate_inventory,
)
from reemote.modules import systemd_journald as journald
from reemote.roles import JournaldVars, systemd_journald
from reemote.roles.systemd_journald import DROPIN_NAME, TARGET_FAMILIES

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names -- the same names the inventory's
# ``journald`` role mapping uses -- and win over it for every host. Zero means
# "render no line", the upstream role's own sentinel, so only the two size
# lines and the storage line join the defaults below.
JOURNALD_OVERRIDES = {
    "persistent": True,
    "max_disk_size": 512,
}


def undo_journald(host: Host) -> Generator[OperationRequest]:
    """Remove the demo's drop-in and let journald fall back to the vendor file.

    The same ``config`` operation the role's configure wave runs, flipped to
    ``present=False``: the removal is content-idempotent, and ``restarted``
    (left at its default) flushes the old settings out of the running daemon.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        journald.config,
        name="Remove the demo journald drop-in.",
        settings=(),
        dropin_name=DROPIN_NAME,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Hand the hosts back: one request wave, no barriers, on target families."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_journald)
    print(
        "\n== Undo pass: drop-in removed and journald restarted;"
        " the (empty) directories stay =="
    )


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo
    # finally below: while it is still ``None`` no host was contacted, so
    # there is nothing to hand back. ``demo_ok`` distinguishes the two ways
    # the program can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's journald role mappings, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            JournaldVars, "journald", inventory, overrides=JOURNALD_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = systemd_journald(vars_set)

        # Dry preview: nothing is applied. Every host parks on the tmpfiles
        # action barrier that closes wave 0, so the preview plans the install
        # wave only -- the honest one-wave dry (§16.6).
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH, each barrier closing its own wave.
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
        # or the role body's own hard error: the tmpfiles barrier exiting
        # non-zero. Both carry the host name and the reason; nothing past the
        # failing wave was attempted.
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
        # The undo pass: it runs whether the demo converged, raised one of the
        # errors above or was cut short between two waves by Ctrl-C. Broad
        # ``Exception`` catching, ``demo_ok``-gated re-raise -- same contract
        # as the systemd example's finally: a stranded drop-in on an otherwise
        # clean run must fail the program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
