# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``drush`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.drush`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``drush`` role mapping (``launcher_version``, ``launcher_path``,
   ``launcher_phar_url``, ``launcher_install`` and the rest of the
   :class:`~reemote.roles.drush.DrushVars` fields) is bound under the bare
   field names, and a bad value -- or one of the two scoped-out opt-in flags set
   to true -- raises before any host is contacted.
3. Build the deploy -- ``drush(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: the role's two ``fact`` barriers (the ``FileLink`` /
   ``File`` reads that answer the role's ``stat`` register) sit *inside* the
   body, not in separate ``run()`` calls. ``run_waves`` owns the host
   connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the phar's fetch
happens inside the ``files.download_url`` operation, on the control-side
``_fetch_url_bytes`` seam, not as factory or barrier IO -- so ``drush(vars_set)``
is *called*, not awaited.

Installing and running
----------------------

The role needs no extra: the launcher path has no templates at all (the role's
only Jinja2 interpolation is the phar URL's version substitution, which the
library rebuilds with a format template). Run it with::

    uv run python examples/roles/drush.py

The phar is fetched **control-side** (``files.download_url``) and spooled to the
host, so the machine running this script -- not the target -- needs egress to
``github.com``. The target needs PHP to *run* drush -- the launcher is a phar
that executes ``php`` -- but this role does not install PHP (the Ansible role
does not either; its README lists PHP as a prerequisite).

``main`` drives the deploy twice: a ``dry=True`` preview first, then the real
apply. The dry pass is one wave deep -- the role's first item is the
``FileLink`` fact barrier, so the run parks there (``barrier: FileLink ->
unknown until run``), reads no state and fetches nothing. This differs from the
old two-phase script, whose ``dry`` prepare pass fetched the phar control-side
to plan the sha1 comparison. A converged rerun is the honest preview: run the
whole program a second time and it reports no change -- the directory matches,
the phar's sha1 matches (``content already up to date``), the mode matches. The
phar is still fetched on every *real* pass, because the sha1 comparison must
read the body; the no-change claim is about the host, not the fetch count.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` target families -- and hosts
with ``launcher_install`` false -- emit nothing at all: both gates are the
body's opening ``if``, so such a host returns before its first ``yield`` and
appears in no wave. The RedHat target runs the identical stream: every launcher
operation is a family-agnostic ``files`` request, so the same three waves
install the same phar there.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the launcher back too. The
role's whole transaction is a single file -- the ``drush.phar`` downloaded to
``drush_launcher_path`` -- so the pass is one request, and it is the same
request the role's own cleanup task already makes: ``files.file(present=False,
force=True)``, ``force`` because the path may hold the symlink the role replaces
rather than the file it installed.

The directory that holds it stays. On the default path that is
``/usr/local/bin``, a system directory the demo only asserted existed; deleting
it would be the teardown removing something it did not create. Nor is there a
package to un-install: the role downloads the phar itself, which is why this
pass has no manager request at all, and the PHP the launcher runs is the host's.

The path is read from ``DrushVars()`` rather than written a second time, so a
site that moves ``drush_launcher_path`` in its inventory moves the undo with it.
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
    validate_inventory,
)
from reemote.roles import DrushVars, drush
from reemote.roles.drush import TARGET_FAMILIES

# The variables the undo runs on. The demo passed no ``overrides``, so this
# is the model on its defaults -- which is exactly what ``resolve_vars``
# answered for an inventory entry with no ``drush`` mapping.
_UNDO_VARS = DrushVars()


def undo_drush(host: Host) -> Generator[OperationRequest]:
    """Remove the launcher file, whatever kind it is.

    One static request: the path is a validated variable, so the pass needs
    neither the ``FileLink`` nor the ``File`` fact the deploy reads.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        files.file,
        name="Remove the Drush launcher.",
        path=_UNDO_VARS.launcher_path,
        present=False,
        force=True,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_drush)
    print("\n== Undo pass: the drush launcher removed ==")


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
        # inventory's drush role mapping over the model defaults. A rejected
        # value -- a relative path, an opt-in branch set true -- or a key in
        # the mapping that names no field raises here, not mid-run.
        vars_set = resolve_vars(DrushVars, "drush", inventory)

        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = drush(vars_set)

        # Dry preview: one wave deep. The role's first item is the FileLink
        # fact barrier on the launcher path, so the run parks there before
        # reading any state, fetching nothing and applying no request.
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: the two fact barriers, then the one request wave -- the
        # symlink cleanup when needed, the directory, the phar download and the
        # executable bit. Three waves, every host, every pass.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        # The control-side phar fetch also lands here: URLError/HTTPError are
        # OSError subclasses.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable: pydantic's ValidationError and a
        # RoleVarsError for an unknown key in the drush mapping are both a
        # ValueError, and
        # each is raised before any request runs, so nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # Every host-level failure is a typed error naming the host and the
        # failing command. Print that, no traceback, and exit non-zero so the
        # failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded launcher on an otherwise clean run must fail the program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
