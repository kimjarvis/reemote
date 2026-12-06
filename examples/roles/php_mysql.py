# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``php_mysql`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.php_mysql`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``php_mysql`` role mapping (``package``, ``enablerepo``, the two daemon
   names and the handler gates -- the
   :class:`~reemote.roles.php_mysql.PhpMySqlVars` fields) is bound under the
   bare field names, and a bad value raises before any host is contacted. No
   call-site ``overrides`` are passed here, so precedence is just model
   defaults < the inventory role mapping.
3. Build the deploy -- ``php_mysql(vars_set)`` is the role's whole task list,
   one per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: the distribution read and the ``install done``
   checkpoint are barriers *inside* the body, not separate ``run()`` calls.
   ``run_waves`` owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

Installing and running
----------------------

The role installs one package and renders nothing, so it needs no template
extra. Run it with::

    uv run python examples/roles/php_mysql.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- the role's very first item is the ``LinuxDistribution`` barrier, so it
parks there at once (``barrier: LinuxDistribution -> unknown until run``),
gathering no state, planning nothing and applying nothing. A converged rerun
is the honest preview: run the whole program a second time and it reports no
change and queues no restart, because the package is installed and the
checkpoint then names nobody.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. The two families differ in
one request only: ``apt.packages`` of ``php<version>-mysql`` on Ubuntu,
``dnf.packages`` of ``php-mysqlnd`` (plus any ``--enablerepo`` from the
mapping's ``enablerepo``) on RedHat.

**Shared demo hosts.** The upstream role's notify runs its two handlers, and
the model defaults restart the webserver unit -- ``apache2`` on Ubuntu,
``httpd`` on RedHat -- on the pass that installs the package. On a host where
another server owns port 80 (the shipped ``ubuntu`` demo host runs nginx while
apache2 sits failed), restart the webserver first or point the mapping's
``webserver_daemon`` at the unit that actually serves, the same as an operator
setting ``php_webserver_daemon``; ``enable_webserver: false`` keeps the
extension install from touching any webserver at all.

Undoing the demo
----------------

The program does not leave the extension behind: like the apache example's
restore pass, ``main`` ends with an undo pass in a ``finally``, so a failed or
interrupted run tears the demo down too. The pass hands the one package back --
``apt.packages(present=False, purge=True)`` on Ubuntu, ``dnf.packages(present=False)``
on RedHat -- through the role's own :func:`~reemote.roles.php_mysql.resolve_mysql`,
because this family is the one extension whose Debian name is *not* a constant:
``php<version>-mysql`` interpolates the php role's resolved version, so the undo
reads the same ``LinuxDistribution`` fact the role does and takes whatever answer
it gets. The same resolution names the webserver unit, and the pass stops and
disables it -- ``apache2`` on Ubuntu, ``httpd`` on RedHat. That half used to be
refused here, on the grounds that an extension added to a running PHP needs a
restart to load it while removal needs no such favour, and that a demo should not
touch a daemon it did not install. Issue #107's class A residue outweighs it: the
handler restarts a *running* unit, which leaves it holding port ``80`` for the
next example directory to die on with ``could not bind to address [::]:80``. So
the teardown takes the unit down without removing it -- the package belongs to the
apache role's example, not this one -- and reuses the resolver's answer rather
than hardcoding a second name. Every request is fact-gated: a host with no Apache
installed answers ``inactive`` and an empty ``UnitFileState``, so it sends neither
a ``stop`` nor a ``disable``, and an already-clean host plans nothing at all.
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
    PrivilegeError,
    StageItem,
    apt,
    dnf,
    fact,
    op,
    resolve_vars,
    run_waves,
    server,
    systemd,
    validate_inventory,
)
from reemote.roles import PhpMySqlVars, php_mysql
from reemote.roles.php_mysql import TARGET_FAMILIES, resolve_mysql

# The variables the undo runs on: the model as the demo resolved it -- no
# call-site overrides, and no ``package`` in any inventory mapping, so the
# version-interpolated name is what the role installed.
_UNDO_VARS = PhpMySqlVars()


def undo_php_mysql(host: Host) -> Generator[StageItem, Any]:
    """Hand the extension package back and take the restarted webserver down.

    The distribution read comes first because the Ubuntu package name cannot
    be named without it -- the same reason the role leads with the barrier, and
    the reason the unit name is taken from the same resolution the packages are.
    """
    if host.family not in TARGET_FAMILIES:
        return
    distribution = yield fact(server.LinuxDistribution)
    resolved = resolve_mysql(_UNDO_VARS, host.family, distribution)
    packages = resolved.packages
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove PHP MySQL dependencies (Debian).",
            packages=packages,
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove PHP MySQL dependencies (RedHat).",
            packages=packages,
            present=False,
            sudo=True,
        )
    yield op(
        systemd.service,
        name=f"Stop and disable {resolved.webserver_daemon}",
        service=resolved.webserver_daemon,
        running=False,
        enabled=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run_waves(entries, undo_php_mysql)
    print("\n== Undo pass: the php-mysql package removed, port 80 free ==")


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
        # inventory's php_mysql role mappings over the model defaults. A
        # rejected value raises here -- a pydantic ValidationError, which is a
        # ValueError -- not mid-run.
        vars_set = resolve_vars(PhpMySqlVars, "php_mysql", inventory)
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = php_mysql(vars_set)

        # Dry preview: one wave deep. The role's first item is the
        # LinuxDistribution barrier, so the run parks there before gathering any
        # state, plans nothing and applies nothing. run_waves owns the hosts it
        # materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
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
        # -- a non-Literal fpm_state, an empty package name, a version that is
        # not dotted digits. It is raised before any host is contacted, so
        # nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- a package
        # install that fails, or a handler restart of a unit that cannot bind
        # its ports. Print that message -- no traceback -- and exit non-zero so
        # the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded extension package on an otherwise clean run must fail the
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
