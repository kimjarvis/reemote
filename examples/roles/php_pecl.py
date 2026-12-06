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
``php-dev``/``php-devel`` and a compiler must be on the host -- upstream supplies
them with its molecule ``build-essential``/``@Development tools`` pre-tasks and
its ``geerlingguy.php`` dependency, while the role itself (like
:mod:`reemote.roles.php_mysql`) does not. This script mirrors the molecule
shape: it plans one small package request ahead of the role, so the demo run
stages its own build prerequisites. Turn ``install_pecl`` on and the role still
provides ``php-pear`` itself. A build
that fails prints no ``install ok:``/``already installed`` marker, and the role
raises ``CommandError`` naming the command and the exit status -- which is the
correctly noisy version of upstream's silent ``failed_when``.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run tears the demo down too. The pass
un-builds what the build installed and then un-installs what the install added:
one ``pecl uninstall`` action per configured extension -- reusing the role's own
:func:`~reemote.roles.php_pecl.pecl_install_command` on a model whose
``install_command`` reads ``"pecl uninstall"``, so the ``yes ''`` answer-feed and
the quoting are the same shell line the install ran -- then the
``php-pear`` package the role's ``install_pecl`` branch brought in, then this
script's own molecule-style build prerequisites (``build-essential``/``php-dev``,
``gcc``/``make``/``php-devel``) with ``purge=True``.

The uninstall action is the pass's first item because nothing may be purged
before it runs: ``pecl`` is the executable ``php-pear`` owns, so removing the
package first would leave the built extension, its ``.so`` and its ini behind
with no tool to take them back. That is also why the offline drain stops at the
action barrier -- see the harness's ``DRIVER_ONLY_ENTRYPOINTS`` note.

The stream closes with a stop and disable of the family's webserver unit,
``apache2`` on Debian and ``httpd`` on RedHat. That one is a boundary guarantee
rather than a reversal: :mod:`reemote.roles.php_pecl` names no unit at all -- no
``webserver_daemon`` variable, no handler, nothing a PECL build would restart --
so this pass has no restart of its own to undo, and an Apache the host is serving
with may well have been started by another example. Issue #107's class A is about
the state left between example directories rather than about who made it, so every
role demo here leaves port ``80`` free. It is stopped, never removed: the package is
not this script's. Both reads are fact-gated, so a unit that is already down and
off boot -- the case on a host that never ran the apache examples at all -- plans
neither a ``stop`` nor a ``disable``, and no request in this pass can start or
enable anything.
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
    act,
    apt,
    dnf,
    op,
    resolve_vars,
    run_waves,
    scoped,
    systemd,
    validate_inventory,
)
from reemote.roles import PhpPeclVars, php_pecl
from reemote.roles.php_pecl import (
    PECL_PACKAGE,
    TARGET_FAMILIES,
    pecl_install_command,
)

#: The role's defaults leave it inert (``install_pecl`` off, no extensions), so
#: the example overrides the two fields that make it do something -- the exact
#: pair the upstream molecule converge uses. ``redis`` is the extension upstream
#: tests with; drop it (or the whole mapping) to run the no-op default.
PHP_PECL_OVERRIDES: dict[str, Any] = {
    "install_pecl": True,
    "extensions": ["redis"],
}

#: The molecule pre-task packages, per family: the compiler, ``make`` and the
#: PHP headers (``phpize`` refuses to run without them). Module-level tuples so
#: the ``op()`` kwargs stay hashable across both deploy phases.
BUILD_PACKAGES: dict[str, tuple[str, ...]] = {
    "RedHat": ("gcc", "make", "php-devel"),
    "Ubuntu": ("build-essential", "php-dev"),
}

#: The unit each family serves port ``80`` with. The role resolves no such name --
#: it has no webserver variable and no handler -- so this is spelled out as the
#: fallback the sibling ``php_*`` resolvers use (the ``apache2`` of
#: :func:`~reemote.roles.php.resolve_php`, the ``httpd`` of
#: :data:`reemote.roles.php_redis.REDHAT_WEBSERVER_DAEMON`), for the boundary
#: guarantee described under "Undoing the demo".
WEB_SERVERS = {"Ubuntu": "apache2", "RedHat": "httpd"}


def build_prereqs(host: Host):
    """Yield the one family's build-toolchain package request.

    The equivalent of upstream molecule's ``build-essential``/
    ``@Development tools`` pre-task: installing the compiler and the PHP
    headers so the role's later ``pecl install`` can build. Writing system
    packages needs elevation, so the request carries ``sudo=True``. A host in
    neither family yields nothing -- the same guard the role body applies.
    """
    packages = BUILD_PACKAGES.get(host.family)
    if packages is None:
        return
    if host.family == "RedHat":
        yield op(dnf.packages, packages=packages, sudo=True)
    else:
        yield op(apt.packages, packages=packages, sudo=True)


# The variables the undo runs on: the demo's two overrides, with the
# install verb swapped for the uninstall one, so the role's own command
# builder renders the same ``yes '' | pecl ...`` shell line it installed
# with.
_UNDO_VARS = PhpPeclVars(
    **{**PHP_PECL_OVERRIDES, "install_command": "pecl uninstall"}
)


def undo_php_pecl(host: Host) -> Generator[StageItem, Any]:
    """Uninstall each built extension, then hand the packages back.

    The actions come first while ``pecl`` still exists, and the family guard is
    the role's own -- an off-target host contributed nothing to the demo
    and receives nothing here. The trailing request takes a serving Apache off
    port ``80``; it stops and disables, and never removes, a package that is not
    this script's.
    """
    if host.family not in TARGET_FAMILIES:
        return
    for extension in _UNDO_VARS.extensions:
        yield act(
            Shell,
            command=pecl_install_command(_UNDO_VARS, extension),
            name=f"Uninstall PECL libaries ({extension})",
            sudo=True,
        )
    build_packages = BUILD_PACKAGES.get(host.family, ())
    if host.family == "RedHat":
        yield op(
            dnf.packages,
            name="Remove pecl and the build prerequisites.",
            packages=(_UNDO_VARS.package or PECL_PACKAGE, *build_packages),
            present=False,
            sudo=True,
        )
    else:
        yield op(
            apt.packages,
            name="Remove pecl and the build prerequisites.",
            packages=(_UNDO_VARS.package or PECL_PACKAGE, *build_packages),
            present=False,
            purge=True,
            sudo=True,
        )
    yield op(
        systemd.service,
        name=f"Stop and disable {WEB_SERVERS[host.family]}",
        service=WEB_SERVERS[host.family],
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
    await run_waves(entries, undo_php_pecl)
    print(
        "\n== Undo pass: the built extension, php-pear and the build packages "
        "removed, port 80 free =="
    )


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
        # inventory's php_pecl role mappings (and the overrides above) over the
        # model defaults. A rejected value raises here -- a pydantic
        # ValidationError, which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            PhpPeclVars, "php_pecl", inventory, overrides=PHP_PECL_OVERRIDES
        )
        # One per-host generator embedding the toolchain pre-task and the role:
        # the build packages land first (one wave, idempotent on the package
        # facts), then php_pecl's own package request and extension barriers.
        # The scope labels put each stage in front of its lines in the wave
        # tree. A plain (non-async) factory, so it is called, not awaited.
        def deploy(host: Host):
            yield from scoped("build", build_prereqs)(host)
            yield from scoped("php_pecl", php_pecl(vars_set))(host)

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
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded compiled extension on an otherwise clean run must fail the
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
