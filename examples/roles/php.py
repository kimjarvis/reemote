# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``php`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.php`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``php`` role mapping (``memory_limit``, ``enable_php_fpm``,
   ``webserver_daemon`` and the rest of the
   :class:`~reemote.roles.php.PhpVars` fields) is bound under the bare field
   names, and a bad value raises before any host is contacted. No call-site
   ``overrides`` are passed here, so precedence is just model defaults < the
   inventory role mapping.
3. Build the deploy -- ``php(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: its distribution read, its stray-config sweeps, its
   pool-directory read and its three checkpoints are barriers *inside* the body,
   not separate ``run()`` calls. ``run_waves`` owns the host connections and
   closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

Installing and running
----------------------

Unlike the apache role, php renders every template (``php.ini``, the APCu and
OpCache inis, the FPM pool) as a plain Python f-string, so it needs no template
extra. Run it with::

    uv run python examples/roles/php.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
and because the role's very first item is the ``LinuxDistribution`` barrier, it
parks there at once (``barrier: LinuxDistribution -> unknown until run``),
gathering no state, planning nothing and applying nothing. A converged rerun is
the honest preview: run the whole program a second time and it reports no change
and queues no handler, because the packages are installed, the cache stamp is
fresh, the packaged inis are already gone, every rendered file is byte-identical,
the pool is where it belongs and the unit is running and enabled.

The shipped ``inventory.json`` entries carry no ``php`` role mapping, so the role's
defaults apply on every host: FPM **off**, ``memory_limit = 256M``, and the
per-family conf tree -- the three version-derived paths and ``apache2`` as the
webserver on Ubuntu, the flat ``/etc`` tree and ``httpd`` on RedHat. Hosts in
neither family (the inventory's Alpine entries) emit nothing at all -- the role's
family guard is its body's opening ``if``, so such a host returns before its first
``yield`` and appears in no wave.

Undoing the demo
----------------

Every path the role writes is derived from the gathered release, so the undo pass
opens with the same ``LinuxDistribution`` barrier its own body does and derives
everything after it from :func:`~reemote.roles.php.resolve_php`: the FPM unit down
and off boot, the webserver unit the role's handler restarted down and off boot
too, the managed ``php.ini`` per conf path, the APCu and OpCache inis per
extension conf path, the pool file when FPM is configured, and finally one
package removal over the resolved package list -- ``apt.packages(present=False,
purge=True)`` on Debian (purge takes the rest of ``/etc/php/<version>`` with the
packages, the closest available equivalent of the pre-run state) or
``dnf.packages(present=False)`` on RedHat, where the unversioned ``php*`` names
leave nothing to purge.

The webserver half of the pass is issue #107's class A: the role's handler
restarts ``apache2`` (``httpd`` on EL) on the pass that installs PHP, and an
example that hands the next directory a server still holding port ``80`` makes it
die on ``could not bind to address [::]:80``. So the unit goes down and off boot
here -- stopped, not removed: the package belongs to the apache example, and the
sibling role examples' handlers restart it. The request is the resolver's own
``webserver_daemon``, so an inventory mapping that points the role at a different
unit gets that unit stopped, and because both facts read an absent unit as
inactive and unconfigured, a host with no Apache installed plans nothing.

Two things the pass does not touch: the pool directory stays -- the role created
it only when its ``FileExists`` read found nothing, and the pass cannot recover
that answer one run later -- and the apt-cache refresh leaves no artifact behind.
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
    files,
    op,
    resolve_vars,
    run_waves,
    server,
    systemd,
    validate_inventory,
)
from reemote.roles import PhpVars, php
from reemote.roles.php import TARGET_FAMILIES, resolve_php

# The variables the undo runs on: the model as the example resolved it -- no
# call-site overrides, and no ``php`` mapping in the shipped inventory, so the
# managed ``php.ini``, the APCu and the OpCache inis are all written and FPM is
# configured but not started. ``resolve_php`` below turns these into the version
# the host's release selects, which is what the pass has to name.
_UNDO_VARS = PhpVars()


def undo_php(host: Host) -> Generator[StageItem, Any]:
    """Take PHP's config, packages and restarted webserver back on Ubuntu/RedHat.

    The barrier comes first for the role's own reason -- the package list, the
    conf paths and both daemon names interpolate the resolved version -- and
    every request after it is a fact-gated removal. ``force=True`` appears on the
    two extension inis because those are packaged symlinks on Ubuntu, exactly the
    reading the role's own cleanup task needed it for (on RedHat the conf files
    are regular, so ``force`` is simply harmless).
    """
    if host.family not in TARGET_FAMILIES:
        return
    distribution = yield fact(server.LinuxDistribution)
    rv = resolve_php(_UNDO_VARS, distribution)
    yield op(
        systemd.service,
        name="Stop and disable the FPM unit the package started",
        service=rv.fpm_daemon,
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        systemd.service,
        name=f"Stop and disable {rv.webserver_daemon}",
        service=rv.webserver_daemon,
        running=False,
        enabled=False,
        sudo=True,
    )
    if _UNDO_VARS.use_managed_ini:
        for conf in rv.conf_paths:
            yield op(
                files.file,
                name=f"Remove {conf}/php.ini",
                path=f"{conf}/php.ini",
                present=False,
                sudo=True,
            )
    for filename in (rv.apc_filename, rv.opcache_filename):
        for ext in rv.ext_paths:
            yield op(
                files.file,
                name=f"Remove the {filename} config in {ext}",
                path=f"{ext}/{filename}",
                present=False,
                force=True,
                sudo=True,
            )
    if _UNDO_VARS.enable_php_fpm:
        yield op(
            files.file,
            name=f"Remove {rv.pool_conf_path}",
            path=rv.pool_conf_path,
            present=False,
            sudo=True,
        )
    if distribution.get("family") == "RedHat":
        # dnf has no purge: removing the unversioned ``php*`` names is the closest
        # equivalent to the pre-run state, exactly as ``setup-RedHat.yml`` installs
        # them without a cache refresh or a recommends knob.
        yield op(
            dnf.packages,
            name="Remove the PHP packages",
            packages=rv.packages,
            present=False,
            sudo=True,
        )
    else:
        # Purge is the point on Debian: it takes the rest of ``/etc/php/<version>``
        # with the packages, the closest available equivalent of the pre-run state.
        yield op(
            apt.packages,
            name="Remove the PHP packages",
            packages=rv.packages,
            present=False,
            purge=True,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the Ubuntu/RedHat hosts the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run_waves(entries, undo_php)
    print(
        "\n== Undo pass: php-fpm and the webserver stopped, "
        "its configs removed and its packages purged =="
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
        # inventory's php role mappings over the model defaults. A rejected
        # value raises here -- a pydantic ValidationError, which is a ValueError
        # -- not mid-run.
        vars_set = resolve_vars(PhpVars, "php", inventory)
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = php(vars_set)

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
        # A rejected role variable (pydantic's ValidationError is a ValueError),
        # or the role body's own hard error: the resolved PHP version is not
        # dotted digits. It is raised right after the distribution barrier and
        # before any request is built, so nothing is half-applied.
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
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded ``php*-fpm`` keeps listening on ``127.0.0.1:9000`` against
        # an ``/etc/php`` tree the pass has emptied.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
