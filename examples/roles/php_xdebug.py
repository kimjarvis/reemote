# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``php_xdebug`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.php_xdebug`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and no
framework:

1. Read the target hosts from ``inventory.json`` in the current working directory
   and validate it up front with ``validate_inventory``, so a malformed file fails
   with an ``InventoryError`` naming the offending entry before any host is
   materialized or connected.
2. Resolve **two** roles' variables. ``php_xdebug`` depends on
   :mod:`reemote.roles.php` and takes its dependency's ``VarsSet`` as an argument,
   so both models are resolved from the same inventory here. Each role reads only
   its own mapping in the entry's ``roles`` dict -- the ``php`` mapping binds
   :class:`~reemote.roles.php.PhpVars`, the ``php_xdebug`` mapping binds
   :class:`~reemote.roles.php_xdebug.PhpXdebugVars` -- so the two variable sets
   cannot be mistaken for each other's typos.
3. Build the deploy -- ``php_xdebug(xdebug_v, php_v)`` -- and drive it with
   ``run_waves``. One call is enough: the role's dependency is a ``yield from``
   inside its own body, so php's distribution read, its three checkpoints and its
   handler wave run as part of this stream, ahead of xdebug's setup wave, its
   build gate and its own checkpoint. There is nothing to sequence here by hand.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` and
never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh connection
from its ``connection`` data, gathers facts and runs commands for real. Edit
``inventory.json`` in the current working directory to target your machines.

Two requirements the role cannot satisfy from the control machine alone:

* the **control** machine needs internet egress to ``xdebug.org`` -- the tarball is
  fetched control-side by ``files.unarchive`` and spooled to the host;
* the **host** needs ``tar``, ``phpize`` (from the dependency's
  ``php<version>-dev`` package, which php installs on this same stream) and a C
  toolchain (``build-essential``, which the role installs itself).

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

Installing and running
----------------------

The role's one template is pure variable substitution, rendered as a Python
f-string, so no template extra is needed::

    uv run python examples/roles/php_xdebug.py

``main`` drives the deploy twice, exactly like an operation example: a ``dry=True``
preview first, then the real apply. The dry pass is one wave deep, and because the
role's very first item is php's ``LinuxDistribution`` barrier, it parks there at
once -- ``barrier: LinuxDistribution -> unknown until run`` -- gathering no state,
planning nothing and applying nothing. A converged rerun is the honest preview: run
the whole program a second time and the packages are installed, the tarball is
extracted, ``modules/xdebug.so`` exists so the build action is skipped, the module
and every ini are byte-identical and no handler is queued.

On a *fresh* host the tree shows ``Restart apache2 (handler)`` twice, in two
different waves: once from php's own handler wave, because php changed something,
and once from xdebug's, because the ini write notified it. That is faithful to the
roles' two separate handler sets and to the driver having no de-duplication --
php's notifications are deliberately not folded into xdebug's checkpoint, since
borrowing them would restart the webserver for php's reasons rather than Xdebug's.

Hosts outside the ``"Ubuntu"`` family emit nothing at all: php's family guard
returns a ``PhpOutputs`` with no version, and the role returns on that before its
first own request.

Undoing the demo
----------------

Like the elasticsearch and php_mysql undo passes, ``main`` ends by handing the
host back -- but only what *this* role made. The stream leads with the same
``LinuxDistribution`` barrier its dependency does, because every ini it has to
un-write is named for the resolved PHP version
(``/etc/php/<version>/<sapi>/conf.d/20-xdebug.ini``); the pass reaches those
paths through :func:`~reemote.roles.php.resolve_php`, so it cannot drift from the
role it undoes. Then the built module in the extension directory, then the
source tree the ``unarchive`` extracted under the workspace.

Two things stay, on purpose. ``build-essential`` is this role's own install but
a compiler collection the host needs for anything else arrives through it too,
and the ``apache_php_fpm`` precedent is that a demo does not unmake what it
merely depended on; the ``php`` role's packages, pools and config files are the
dependency's, not this role's.

What does not stay is the port. The dependency's handler restarted ``apache2``
on the pass that installed PHP, which is issue #107's class A: an example that
hands the next directory a server still holding ``:80`` makes it die on
``could not bind to address [::]:80``. So the pass closes by taking that unit
down and off boot -- stopped, not removed, since the package belongs to the
apache example. The unit named is the resolver's own ``webserver_daemon``, so an
inventory mapping that points the dependency at a different server gets that
server stopped, and a host with no Apache installed reads ``inactive`` with an
empty ``UnitFileState`` and plans nothing. Nothing here restarts a daemon any
more, and that is now the point: the running unit is the thing still holding the
loaded module in memory, so stopping it is what finishes the unload.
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
    Shell,
    StageItem,
    fact,
    files,
    gather_action,
    op,
    resolve_vars,
    run_waves,
    server,
    systemd,
    validate_inventory,
)
from reemote.roles import PhpVars, PhpXdebugVars, php_xdebug
from reemote.roles.php import resolve_php
from reemote.roles.php_xdebug import DEBIAN_CONFIG_FILENAME, DEBIAN_MODULE_PATH

# The variables the undo runs on: the models as the demo resolved them -- no
# call-site overrides, and no ``php_xdebug`` mapping in the shipped inventory, so
# the role's Debian fallbacks are the paths it wrote. The ini destinations, by
# contrast, interpolate the *dependency's* resolved version and so arrive below,
# after the distribution read.
_UNDO_VARS = PhpXdebugVars()
_UNDO_PHP_VARS = PhpVars()
_MODULE_PATH = _UNDO_VARS.module_path or DEBIAN_MODULE_PATH
_INSTALLED_SO = f"{_MODULE_PATH}/xdebug-{_UNDO_VARS.version}.so"
_SRC_DIR = f"{_UNDO_VARS.workspace}/xdebug-{_UNDO_VARS.version}"

#: Ubuntu codenames whose default gcc enforces C23 (implicit function
#: declarations are hard errors). The xdebug source triggers the same class
#: of failure as daemonize: ``phpize && ./configure && make`` aborts on
#: an implicit declaration.
GCC_C23_CODENAMES = frozenset({"resolute"})

#: Shell command the capability gate runs on each Ubuntu host.
GCC_C23_PROBE = '. /etc/os-release && echo "$VERSION_CODENAME"'


async def xdebug_capable(
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """Inventory entries whose gcc can compile the xdebug extension.

    Only Ubuntu hosts are probed (the role's family guard drops others).
    Returns ``None`` when no Ubuntu entry exists (nothing to gate);
    otherwise the full inventory minus hosts on a C23-strict release.
    """
    ubuntu = [e for e in entries if e.get("family") == "Ubuntu"]
    if not ubuntu:
        return None
    blocked: set[str] = set()
    hosts = [Host.from_inventory(e) for e in ubuntu]
    try:
        results = await gather_action(hosts, Shell, command=GCC_C23_PROBE)
    finally:
        await asyncio.gather(*(h.aclose() for h in hosts))
    for e in ubuntu:
        result = results[e["host"]]
        stdout = (result["stdout"] if result else "").strip()
        if result and stdout in GCC_C23_CODENAMES:
            blocked.add(e["host"])
    return [e for e in entries if e["host"] not in blocked]


def undo_php_xdebug(host: Host) -> Generator[StageItem, Any]:
    """Unload the extension, delete the build, take the restarted webserver down.

    The barrier comes first for the role's own reason: the ini
    destinations interpolate the version the ``include_vars`` table selects, so
    there is nothing to name until ``LinuxDistribution`` answers. Everything
    after it is a plain fact-gated removal -- ``force=True`` on the ini because
    a stock host's CLI ``conf.d`` entry is a symlink, the way the role's own CLI
    disable task found it -- except the last request, which is a fact-gated stop
    and disable of the unit the dependency's handler had restarted.
    """
    if host.family != "Ubuntu":
        return
    distribution = yield fact(server.LinuxDistribution)
    resolved = resolve_php(_UNDO_PHP_VARS, distribution)
    for ext in resolved.ext_paths:
        yield op(
            files.file,
            name=f"Remove the Xdebug ini from {ext}",
            path=f"{ext}/{DEBIAN_CONFIG_FILENAME}",
            present=False,
            force=True,
            sudo=True,
        )
    yield op(
        files.file,
        name=f"Remove {_INSTALLED_SO}",
        path=_INSTALLED_SO,
        present=False,
        sudo=True,
    )
    yield op(
        files.directory,
        name=f"Remove {_SRC_DIR}",
        path=_SRC_DIR,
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
    """Run the undo deploy over the Ubuntu hosts the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if not entries:
        print("\n== Undo pass: no Ubuntu entries, nothing to hand back ==")
        return
    await run_waves(entries, undo_php_xdebug)
    print(
        "\n== Undo pass: the Xdebug module unwritten, "
        "its build tree removed and port 80 free =="
    )


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo finally
    # below: while it is still ``None`` no host was contacted, so there is
    # nothing to hand back. ``demo_ok`` distinguishes the two ways the program
    # can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in entries))

        # Capability gate (issue #120 section 4): Ubuntu 26.04 resolute
        # defaults to gcc-15 / C23 where implicit function declarations are
        # hard errors -- xdebug's ``phpize && ./configure && make`` build
        # aborts. Skip such hosts cleanly.
        capable = await xdebug_capable(entries)
        if capable is not None:
            if not any(e.get("family") == "Ubuntu" for e in capable):
                print(
                    "\n== Skipped: every Ubuntu host in this inventory runs a "
                    "gcc-15/C23 release that cannot build xdebug =="
                )
                return
            entries = capable

        inventory = entries

        # Two roles, one inventory: each resolves only from its own mapping in
        # the entry's `roles` dict, so `php_xdebug` keys stay the child role's
        # rather than being reported as the parent's typos.
        php_v = resolve_vars(PhpVars, "php", inventory)
        xdebug_v = resolve_vars(PhpXdebugVars, "php_xdebug", inventory)

        # The role's whole task list -- dependency included. A plain (non-async)
        # factory, so it is called, not awaited.
        deploy = php_xdebug(xdebug_v, php_v)

        # Dry preview: one wave deep. The stream's first item is php's
        # LinuxDistribution barrier, so the run parks there before gathering any
        # state, plans nothing and applies nothing. run_waves owns the hosts it
        # materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts over
        # SSH, each barrier closing its own wave -- php's waves first, because the
        # body yields them before its own.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's own
        # message already names the file and the reason, so print just that -- no
        # host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The message
        # names the offending entry by its list index, which is the whole report --
        # and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError, and
        # a key naming no field in the role mapping is a RoleVarsError), or the
        # role body's own hard error -- the dependency's PHP version is not dotted
        # digits. Both are raised before anything of xdebug's is applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # Every host-level failure is a typed error naming the host and the failing
        # command -- here, most likely the ``phpize && ./configure && make`` build.
        # Print that message, no traceback, and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded ``20-xdebug.ini`` fails every PHP process that cannot find
        # the module it names.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
