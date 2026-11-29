# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``php_pecl`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.php_pecl`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``php_pecl`` role mapping (``install_pecl``, ``package``, ``install_command``
   and ``extensions`` -- the :class:`~reemote.roles.php_pecl.PhpPeclVars`
   fields) is bound under the bare field names, and a bad value raises before
   any host is contacted. The call-site ``overrides`` below turn the
   otherwise-empty role into one that actually installs something (see
   "The call-site overrides channel").
3. Build the deploy -- ``php_pecl(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: the extension installs are ``act(Shell)`` barriers
   *inside* the body, not separate ``run()`` calls. ``run_waves`` owns the host
   connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data and runs the ``pecl`` command for real.
Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

Installing and running
----------------------

The role shells out to the ``pecl`` command the host already has and renders
nothing, so it needs no template extra. Run it with::

    uv run python examples/roles/php_pecl.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass plans the gated
package request and parks at the first extension barrier
(``barrier: Install PECL libaries (redis) -> unknown until run``), so no
``pecl`` command runs during the preview. A converged rerun is *not* fully
quiet: the package request reports no change, but the extension command runs
again on every pass -- ``pecl`` itself answers ``already installed`` -- which is
faithful to the upstream role (deviation D5).

The call-site overrides channel
-------------------------------

The role's defaults leave ``install_pecl`` off and ``extensions`` empty, so an
untouched inventory entry would do nothing. ``PHP_PECL_OVERRIDES`` supplies the
one example every reader wants -- install ``pecl`` and build the ``redis``
extension -- the same pair the upstream molecule converge sets. Precedence is
model defaults < the inventory role mapping < these overrides, so editing the
inventory still wins over nothing and the overrides only fill the gap the
defaults leave open.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the family guard is the body's opening ``if``, so such a host returns before its
first ``yield`` and appears in no wave. The two families differ in the package
request only (``apt.packages`` on Ubuntu, ``dnf.packages`` on RedHat); the
extension command is the identical ``yes '' | pecl install <ext>`` pipeline on
both.

**Building an extension needs a toolchain.** ``pecl install`` of a C extension
such as ``redis`` runs ``phpize``/``configure``/``make`` behind the scenes, so
``php-dev`` and a compiler must already be on the host -- upstream supplies them
with its molecule ``build-essential``/``@Development tools`` pre-tasks and its
``geerlingguy.php`` dependency, and this role (like
:mod:`reemote.roles.php_mysql`) does not. Turn ``install_pecl`` on to get
``php-pear`` itself, but stage the compiler and PHP headers separately. A build
that fails prints no ``install ok:``/``already installed`` marker, and the role
raises ``CommandError`` naming the command and the exit status -- which is the
correctly noisy version of upstream's silent ``failed_when``.
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import PhpPeclVars, php_pecl

#: The role's defaults leave it inert (``install_pecl`` off, no extensions), so
#: the example overrides the two fields that make it do something -- the exact
#: pair the upstream molecule converge uses. ``redis`` is the extension upstream
#: tests with; drop it (or the whole mapping) to run the no-op default.
PHP_PECL_OVERRIDES: dict[str, Any] = {
    "install_pecl": True,
    "extensions": ["redis"],
}


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's php_pecl role mappings (and the overrides above) over the
        # model defaults. A rejected value raises here -- a pydantic
        # ValidationError, which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            PhpPeclVars, "php_pecl", inventory, overrides=PHP_PECL_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = php_pecl(vars_set)

        # Dry preview: the package request is planned, then the first extension
        # barrier parks with ``unknown until run`` -- no ``pecl`` command runs.
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview) ==")
        print(report.tree())

        # Real run: the package wave (on its gate) then one barrier per
        # extension, each closing its own wave, applied over SSH.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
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
        # -- a multi-line install_command, an extension with a space in it. It
        # is raised before any host is contacted, so nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- a ``pecl``
        # build that printed no success marker (no toolchain), or a package
        # install that failed. Print that message -- no traceback -- and exit
        # non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
