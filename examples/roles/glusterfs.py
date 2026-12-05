# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``glusterfs`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.glusterfs`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``glusterfs`` role mapping (``daemon``, ``ppa_use``, ``ppa_version``,
   ``default_release`` and the rest of the
   :class:`~reemote.roles.glusterfs.GlusterfsVars` fields) is bound under the
   bare field names, the call-site ``GLUSTERFS_OVERRIDES`` below wins over them,
   and a bad value raises before any host is contacted.
3. Build the deploy -- ``glusterfs(vars_set)`` is the role's whole task list,
   one per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: its reinstall gate is a ``checkpoint`` barrier *inside*
   the body, not a separate ``run()`` call. ``run_waves`` owns the host
   connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

The call-site ``overrides`` channel
-----------------------------------

``GLUSTERFS_OVERRIDES`` pins ``ppa_version="11"``. The upstream role's default
(``glusterfs_ppa_version: "7"``) predates modern Ubuntu releases -- the
``glusterfs-7`` PPA publishes no noble suite, so ``apt-get update`` would fail
on it -- while ``ppa:gluster/glusterfs-11`` publishes jammy and noble.
Overrides use the model's bare field names and win over the inventory's
``glusterfs`` role mapping for every host. Precedence is model defaults <
inventory role mapping < these overrides. The shipped ``inventory.json`` carries
no ``glusterfs`` role mapping, so these overrides decide the site.

Installing and running
----------------------

No extra is needed beyond the library itself -- the role renders nothing, it is
packages and one unit::

    pip install reemote

Run it with::

    uv run python examples/roles/glusterfs.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- ``run_waves`` plans the setup requests (the dependency packages, plus the
PPA when ``ppa_use`` is set), parks on the ``checkpoint("setup done")`` barrier
and stops (``barrier: setup done -> unknown until run``), gathering nothing and
applying nothing. A converged rerun is the honest preview: run the whole
program a second time and it reports no change anywhere, because the
dependencies and both GlusterFS packages are installed, the PPA already exists,
and the ``glusterd`` unit is running and enabled.

Hosts outside the ``"Ubuntu"`` family emit nothing at all -- the role's family
guard is its body's opening ``if``, so such a host returns before its first
``yield`` and appears in no wave. The RedHat entries of the shipped inventory
are therefore skipped.

Sharing the demo host
---------------------

The ``ubuntu`` demo host also runs the other role examples. This role leaves
``glusterd`` listening on its cluster ports (24007-24009 and the bricked
ports) with no volumes configured, which affects no other role. To stop and
disable it again after a real run::

    ssh <user>@<ubuntu-host> 'sudo systemctl disable --now glusterd'

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the store back too. Two
requests, no barrier: the two packages in ``GLUSTERFS_PACKAGES`` purged, then
the PPA the setup stage added -- ``apt.ppa(present=False)`` with the same
``ppa:gluster/glusterfs-<version>`` source, which is what takes the
``sources.list.d`` entry (and its Launchpad key) back out.

The source string is rebuilt from ``GlusterfsVars(**GLUSTERFS_OVERRIDES)`` --
``ppa_version`` is the demo's own ``"11"`` -- so the pass reads a variable
rather than asking the host, and the family guard is the same ``"Ubuntu"`` test
the role's body opens with.

``dirmngr`` and ``software-properties-common`` stay installed. They are the
mechanism ``apt.ppa`` itself drives, every other vendor-repository example in
this corpus asks for them too, and they would have to be removed *after* the PPA
anyway: with no ``apt-add-repository`` on the host there is nothing left to take
the entry out. No volume, peer or brick is created by this role, so the purge
leaves no data behind -- and ``/var/lib/glusterd`` is package payload.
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
    apt,
    op,
    resolve_vars,
    run,
    run_waves,
    validate_inventory,
)
from reemote.roles import GlusterfsVars, glusterfs
from reemote.roles.glusterfs import GLUSTERFS_PACKAGES

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``ppa_version``) -- the same names the
# inventory's ``glusterfs`` role mapping uses -- and win over it for every
# host. See the docstring: the pinned version is the one whose PPA publishes
# suites current Ubuntu releases ship.
GLUSTERFS_OVERRIDES = {
    "ppa_version": "11",
}


# The variables the undo runs on: the demo's own overrides, so the PPA
# source handed back is the source the setup stage added.
_UNDO_VARS = GlusterfsVars(**GLUSTERFS_OVERRIDES)


def undo_glusterfs(host: Host) -> Generator[OperationRequest]:
    """Purge the two packages, then drop the PPA they came from.

    The order is the install's reversed: the software first, the
    repository last. Both requests are fact-gated.
    """
    if host.family != "Ubuntu":
        return
    yield op(
        apt.packages,
        name="Remove GlusterFS.",
        packages=GLUSTERFS_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )
    yield op(
        apt.ppa,
        name="Remove the GlusterFS PPA.",
        src=f"ppa:gluster/glusterfs-{_UNDO_VARS.ppa_version}",
        present=False,
        update_cache=True,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the Ubuntu hosts the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if not entries:
        print("\n== Undo pass: no Ubuntu entries, nothing to hand back ==")
        return
    await run(entries, undo_glusterfs)
    print("\n== Undo pass: GlusterFS purged and its PPA removed ==")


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
        # inventory's glusterfs role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            GlusterfsVars, "glusterfs", inventory, overrides=GLUSTERFS_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barrier and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = glusterfs(vars_set)

        # Dry preview: one wave deep. run_waves plans the setup requests, parks
        # on the checkpoint("setup done") barrier and stops, applying nothing.
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts over
        # SSH -- the setup wave, the checkpoint the reinstall gate reads, then
        # the install-and-service wave.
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
        # whose message names the host and the failing command -- including a
        # PPA whose archive has no suite for the host's release, which fails
        # inside the apt refresh the add rides. Print that message -- no
        # traceback -- and exit non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded vendor repository on an otherwise clean run must fail the
        # program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
