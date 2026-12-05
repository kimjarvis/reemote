# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``apache_php_fpm`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.apache_php_fpm`; this script is the runnable artifact -- a
plain ``main()`` that does what every reemote program does, with no shared
runner and no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``apache_php_fpm`` role mapping (``server_root``, ``service`` and
   ``restart_state`` -- the :class:`~reemote.roles.apache_php_fpm.ApachePhpFpmVars`
   fields) is bound under the bare field names, and a bad value raises before
   any host is contacted. The role ships no defaults of its own upstream, so
   the model defaults are the whole story unless the inventory overrides them.
3. Build the deploy -- ``apache_php_fpm(vars_set)`` is the role's whole task
   list, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs: its handler gate is a ``checkpoint``
   barrier *inside* the body, not a separate ``run()`` call. ``run_waves`` owns
   the host connections and closes them itself.

Prerequisite
------------

The role only symlinks ``mods-available/proxy.load`` and
``mods-available/proxy_fcgi.load`` into ``mods-enabled`` and restarts the
service, so Apache must already be installed -- upstream that guarantee is the
``geerlingguy.apache`` meta-dependency, and the faithful reemote form is to run
the migrated :func:`reemote.roles.apache` role first (or compose it with
``scoped``). On a host where ``apache2`` is absent the symlinks still land
(pointing at files that do not exist), and the handler restart fails.

Installing and running
----------------------

No extra is needed beyond the library itself -- the role renders nothing, it is
two symlinks and one handler::

    pip install reemote

Run it with::

    uv run python examples/roles/apache_php_fpm.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- ``run_waves`` plans the two ``files.link`` requests, parks on the
``checkpoint("configure done")`` barrier and stops (``barrier: configure done
-> unknown until run``), applying nothing. A converged rerun is the honest
preview: run the whole program a second time and it reports no change anywhere
-- both symlinks exist and point at their ``mods-available`` targets, so the
checkpoint names nobody and the handler wave is absent.

Hosts outside the ``"Ubuntu"`` family emit nothing at all -- the role's family
guard is its body's opening ``if``, so such a host returns before its first
``yield`` and appears in no wave. The RedHat entries of the shipped inventory
are therefore skipped.

Sharing the demo host
---------------------

The ``ubuntu`` demo host also runs the other role examples, and its Apache
handler restarts (and thereby starts) ``apache2`` -- which binds ports 80/443
and fails with "Address already in use" while ``nginx`` owns them. Stop nginx
before the real run and restore it afterwards::

    ssh <user>@<ubuntu-host> 'sudo systemctl stop nginx'
    uv run python examples/roles/apache_php_fpm.py
    ssh <user>@<ubuntu-host> 'sudo systemctl stop apache2; sudo systemctl disable apache2; sudo systemctl reset-failed apache2 nginx; sudo systemctl start nginx; sudo systemctl enable nginx'

The role leaves the two proxy symlinks in ``mods-enabled``; removing them again
(``sudo rm /etc/apache2/mods-enabled/proxy.load
/etc/apache2/mods-enabled/proxy_fcgi.load``) and restarting apache2 returns the
host to its pre-run state.

Undoing the demo
----------------

The cleanup this section used to hand to the operator is now the program's own:
like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally`` that removes the two symlinks the role created in ``mods-enabled``
(``proxy.load`` and ``proxy_fcgi.load``), the same ``rm`` the recipe above
recommended. The paths come from the model's ``server_root`` and the role's own
:data:`~reemote.roles.apache_php_fpm.PROXY_MODULES`, so the pass needs no barrier
and runs as one wave of two fact-gated requests -- an apache tree without them
plans nothing.

What the pass deliberately does *not* do is restart ``apache2``. The role's
handler restarts the unit because the play assumed a running webserver, but
whether apache2 should be up at all is host context the demo does not own -- the
shipped demo host runs nginx and keeps apache2 stopped, and a restart request
would start it. Load state the operator did not ask to change is left alone.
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
from reemote.roles import ApachePhpFpmVars, apache_php_fpm
from reemote.roles.apache_php_fpm import PROXY_MODULES

# The variables the undo runs on: the model as the demo resolved it -- no
# call-site overrides, and no ``apache_php_fpm`` mapping in the inventory,
# so ``server_root`` is the role's own ``/etc/apache2``.
_UNDO_VARS = ApachePhpFpmVars()


def undo_apache_php_fpm(host: Host) -> Generator[OperationRequest]:
    """Take the two ``mods-enabled`` symlinks back out.

    ``files.link(present=False)`` removes the link only, never its target,
    so ``mods-available`` keeps the packaged ``.load`` files the next enable
    would point at.
    """
    if host.family != "Ubuntu":
        return
    for mod in PROXY_MODULES:
        yield op(
            files.link,
            name=f"Disable Apache module {mod}",
            path=f"{_UNDO_VARS.server_root}/mods-enabled/{mod}",
            present=False,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the Ubuntu hosts the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if not entries:
        print("\n== Undo pass: no Ubuntu entries, nothing to hand back ==")
        return
    await run(entries, undo_apache_php_fpm)
    print("\n== Undo pass: the two proxy module symlinks removed ==")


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
        # inventory's apache_php_fpm role mapping over the model defaults. A
        # rejected value raises here -- a pydantic ValidationError, which is a
        # ValueError -- not mid-run.
        vars_set = resolve_vars(ApachePhpFpmVars, "apache_php_fpm", inventory)
        # The role's whole task list: one per-host generator, barrier and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = apache_php_fpm(vars_set)

        # Dry preview: one wave deep. run_waves plans the two symlink
        # requests, parks on the checkpoint("configure done") barrier and
        # stops, applying nothing. run_waves owns the hosts it materializes
        # and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the symlink wave, the checkpoint the handler gate reads,
        # then the restart handler on the hosts it selected.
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
        # handler restart of an apache2 that cannot bind its ports or is not
        # installed at all. Print that message -- no traceback -- and exit
        # non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded mods-enabled symlink on an otherwise clean run must fail the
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
