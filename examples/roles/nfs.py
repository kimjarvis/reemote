# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``nfs`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.nfs`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``nfs`` role mapping (``exports`` -- the variable of
   :class:`~reemote.roles.nfs.NfsVars`) is bound under the bare field name,
   and a bad value
   raises before any host is contacted.
3. Build the deploy -- ``nfs(vars_set)`` is the role's whole task list and its
   handler, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs: the ``checkpoint("exports done")`` that
   reads the exports change and selects the ``reload nfs`` hosts, and the
   ``exportfs -ra`` command itself, both sit *inside* the body rather than in a
   gather-then-run split. ``run_waves`` owns the host connections and closes
   them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

Installing and running
----------------------

No extra dependency: the role writes ``/etc/exports`` from a plain Python join
over ``exports`` (the template is a static comment header plus one line per
export), so neither Jinja2 nor PyYAML is needed -- unlike the memcached and
apache roles. Run it with::

    uv run python examples/roles/nfs.py

The role variable channel
-------------------------

``exports`` is the role's only meaningful variable, and it belongs in the
inventory entry's ``roles`` mapping, beside ``host``/``connection`` --
reemote's ``host_vars`` mechanism::

    [
      {
        "host": "ubuntu",
        "family": "Ubuntu",
        "connection": {"address": "192.168.0.181",
                       "username": "supervisor",
                       "key_path": "~/.ssh/id_ed25519"},
        "roles": {
          "nfs": {
            "exports": ["/srv/nfs 192.0.2.0/24(rw,sync,no_subtree_check)"]
          }
        }
      }
    ]

Each line begins with the directory to export, so a non-empty list also creates
those directories and starts and enables ``nfs-kernel-server``. This script
passes no call-site ``overrides``, so the role's own default applies
(``exports: []``): ``/etc/exports`` is written with nothing but the
template's comment header and the service task stays skipped -- exactly what
running the role with no variables does. Add the mapping above to see the
export directories, the gated service start and the same handler.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the role reads no
facts, its barriers are the checkpoint and the handler command -- so
``nfs(vars_set)`` is *called*, not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass plans the request
wave and parks on the ``checkpoint`` barrier (``run_waves`` stops there: the
notification read needs a real apply report), so nothing is applied. A
converged rerun is the honest preview: run the whole program a second time and
it reports no change anywhere, the notification set is empty, and the handler
wave never appears -- the apt cache stamp is fresh, the packages are installed,
``/etc/exports`` is byte-identical with root:root ``0644`` metadata, and (with
exports configured) the service is running and enabled.

Hosts outside the ``"Ubuntu"`` family emit nothing at all -- the role's family
guard is its body's opening ``if``, so such a host returns before its first
``yield`` and appears in no wave.

Undoing the demo
----------------

The role serves one family and its undo pass follows suit: the unit
down-and-disabled, then one ``apt.packages(present=False, purge=True)`` over the
role's own :data:`~reemote.roles.nfs.NFS_PACKAGES`. Purge is the point -- it is
what takes ``/etc/exports`` and the ``/etc/default/nfs-*`` scaffolding back with
the two packages, so the file the role templated does not outlive them, and the
``nfs-*`` units go with it.

Two things the pass does not do. It does not un-write individual export lines:
with the defaults this demo runs -- no ``nfs`` mapping in the shipped inventory,
so an empty ``exports`` -- the render *is* the distro's stock ``/etc/exports``
header byte-for-byte, and there is nothing of the demo's in it to find. And it
leaves any export directory standing: a directory an operator's inventory
pointed the role at may hold files the demo does not own, and the kernel's
export table goes with the daemon anyway.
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
    systemd,
    validate_inventory,
)
from reemote.roles import NfsVars, nfs
from reemote.roles.nfs import NFS_PACKAGES, NFS_SERVER_DAEMON


def undo_nfs(host: Host) -> Generator[OperationRequest]:
    """Hand the NFS server back on the one family the role serves.

    Service first, packages second, both named from the role's own constants.
    ``host.family`` is static inventory data, so the pass is one barrier-free
    wave, and every request is fact-gated: the Alpine entry of the shipped
    inventory and a host that never had the packages both plan nothing at all.
    """
    if host.family != "Ubuntu":
        return
    yield op(
        systemd.service,
        name="Stop and disable nfs-kernel-server",
        service=NFS_SERVER_DAEMON,
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        apt.packages,
        name="Remove the NFS packages",
        packages=NFS_PACKAGES,
        present=False,
        purge=True,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the Ubuntu hosts the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if not entries:
        print("\n== Undo pass: no Ubuntu entries, nothing to hand back ==")
        return
    await run(entries, undo_nfs)
    print("\n== Undo pass: nfs-kernel-server stopped and the NFS packages purged ==")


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
        # inventory's nfs role mapping over the model defaults. A rejected
        # value raises here -- a pydantic ValidationError, which is a ValueError
        # -- not mid-play, where Ansible's directory loop would have failed.
        vars_set = resolve_vars(NfsVars, "nfs", inventory)
        # The role's whole task list and handler: one per-host generator,
        # barriers and all. A plain (non-async) factory, so it is called, not
        # awaited.
        deploy = nfs(vars_set)

        # Dry preview: the request wave is planned, then the run parks on the
        # checkpoint barrier -- the notification read needs a real apply report,
        # so the handler's exportfs stays unplanned (like Ansible's --check
        # skipping handlers). Nothing is applied. run_waves owns the hosts and
        # closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the checkpoint) ==")
        print(report.tree())

        # Real run: the configure wave (install, export directories, exports
        # file plus its metadata companion, gated service start/enable), the
        # checkpoint, then `reload nfs` on the notified hosts only.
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
        # A rejected role variable: pydantic's ValidationError is a ValueError,
        # raised by resolve_vars before any host is contacted. An empty or
        # path-less export line lands here too, not in the directory loop.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error naming
        # the host and the failing command -- which includes the handler's
        # `exportfs -ra`, whose non-zero exit the role raises itself. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded nfs-kernel-server keeps its units enabled and
        # ``/etc/exports`` being read at every boot.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
