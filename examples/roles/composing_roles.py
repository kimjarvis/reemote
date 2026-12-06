# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Compose two shipped roles -- ``apache`` then ``php`` -- in one program.

The single-role examples (``examples/roles/apache.py``, ``examples/roles/php.py``)
answer "how do I *run* this role?". This one answers the other half: "how do I
*use* a role as a component inside my own deploy?" -- the reason a role factory
returns a plain ``Deploy`` (a callable ``host -> generator``) rather than driving
itself.

A role is library code, so a parent deploy composes it the same way it composes
any other deploy:

* ``apache(vars_set)`` and ``php(vars_set)`` are *sync* factories -- called, not
  awaited -- each returning a per-host generator that yields the role's whole
  task list, barriers and all, and then **returns its outputs**
  (:class:`~reemote.roles.apache.ApacheOutputs`,
  :class:`~reemote.roles.php.PhpOutputs`).
* ``yield from scoped("apache", apache(v))(host)`` embeds that generator in the
  parent's own body. :func:`~reemote.scoped` tags every item the child yields
  with a report path (so the wave tree shows which role emitted what), forwards
  the driver's ``send()`` values inward -- the child's barriers still receive
  their results -- and propagates the child's ``return`` value outward, which is
  what lets the parent capture the outputs with an ordinary assignment.
* ``run_waves`` returns a ``WaveReport`` and the hosts it materialized; it never
  surfaces a role's return value. So a composing program reads outputs the only
  way it can: the parent generator closes over a dict and stores what
  ``yield from`` hands back, per host.

Captured outputs are *data*, not a log line, and that is the payoff of composing:
the parent branches on them. Here it installs ``php`` only where ``apache``
actually published a version -- a host apache's family guard skipped returns
``ApacheOutputs(version="")`` before its first ``yield``, so the parent reads that
empty version and moves on instead of stacking a dependent role on a host that is
not serving.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for real.
Edit ``inventory.json`` in the current working directory to target your machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

Installing and running
----------------------

The ``apache`` role renders its ``vhosts.conf`` control-side with Jinja2, so this
program needs the template extra (``php`` renders its own templates as plain
f-strings and adds nothing)::

    pip install "reemote[templates]"

Run it with::

    uv run python examples/roles/composing_roles.py

``main`` drives the composed deploy twice, exactly like the single-role examples:
a ``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- the composed body parks on apache's first barrier (the ``apache2 -v`` probe)
*before* any capture line runs, so both output dicts stay empty. A dry run plans;
it does not publish outputs. Only the real apply populates them, which is why the
"Captured role outputs" block prints after the second ``run_waves``.

The two roles target different families: apache deploys on ``"Ubuntu"`` and
``"RedHat"``, php only on ``"Ubuntu"`` -- each guard is its role body's opening
``if``. A host outside *both* (an Alpine one, say) emits nothing and still gets
an entry in each dict: apache's guard ``return``s ``ApacheOutputs(version="")``,
and the parent, reading that empty version, stores ``PhpOutputs(version=None)``
without even reaching php. A RedHat host shows the other half of the lesson:
apache serves httpd and publishes a version, so the parent *does* embed php --
and php's own guard returns ``PhpOutputs(version=None)`` before its first
``yield``, so a stacked role never leaks onto the wrong family. Note the shipped
``inventory.json``: its ``web1``/``web2`` entries declare ``"RedHat"``, so a live
run now configures httpd on them.

Undoing the demo
----------------

A composed program tears its composition down the same way it built it -- as one
pass per component, from a ``finally`` that runs on failure and on Ctrl-C too. The
two halves take the two different routes a role undo can take.

``apache`` is undone by *running the role again with different parameters*: the
same factory, the same driver, ``RESTORE_OVERRIDES`` putting ``listen_port`` back
on 80 and dropping the demo's vhost, so the role converges the config back to the
distro's own and its handler restarts the unit into it. That is the apache
example's restore pass, and it keeps that pass's one carve-out: only the RedHat
entries have their *configuration* handed back. On the Ubuntu demo host ``80``
belongs to the nginx example, so apache2 keeps its ``8080`` config and its vhost
-- the same configuration the sibling example leaves behind.

The third pass is the stop the sibling example added for the same reason: it runs
after the restore, over both served families, and asks for one ``systemd.service``
request per host with ``running=False`` and ``enabled=False``. It has to be a
separate pass because the restore pass's own notify restarts the unit into the
restored config, so folding ``state="stopped"`` into ``RESTORE_OVERRIDES`` would
leave httpd back on ``80`` by the time the handlers ran. Issue #107's class A
residue is what it clears: a restored host is running and enabled on boot, and the
next directory that starts a server -- the website article's nginx, the systemd
module's ``systemd_service.py`` -- dies on ``could not bind to address [::]:80``.
The request is fact-gated, so a unit already down and off boot sends nothing, and
the package stays installed for the role examples that depend on it.

``php`` is undone by *removing what it wrote*, because the role has no ``absent``
state to converge on. The pass is the one ``examples/roles/php.py`` runs -- it
leads with the same ``LinuxDistribution`` barrier the role does, since the FPM
unit name, every conf path and the package list all interpolate the version the
``include_vars`` table selects, and it derives them from
:func:`~reemote.roles.php.resolve_php` so it cannot drift: FPM down and off boot,
the managed ``php.ini`` and both extension inis, the pool file when FPM is
configured, then one ``apt.packages(purge=True)`` over the resolved list, which is
what takes the rest of ``/etc/php/<version>`` with the packages. Running php's
teardown *before* the apache restore is deliberate: purging ``libapache2-mod-php``
removes an include apache2's config references, so the converge that follows reads
a config that no longer mentions PHP at all.

No pass decides whether *apache2* should be *serving* on the Ubuntu host -- only
that nothing should be listening when the directory is done with it -- and none
touches the ``pool.d`` directory the php role only created when its
existence read found nothing -- the same refusals the two single-role examples'
passes make.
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
    StageItem,
    apt,
    fact,
    files,
    op,
    resolve_vars,
    run,
    run_waves,
    scoped,
    server,
    systemd,
    validate_inventory,
)
from reemote.roles import (
    ApacheOutputs,
    ApacheVars,
    PhpOutputs,
    PhpVars,
    apache,
    php,
)
from reemote.roles.apache import DEBIAN_SERVICE, REDHAT_SERVICE, TARGET_FAMILIES
from reemote.roles.php import resolve_php

# Each role's variables are resolved separately, from its own mapping in the
# entry's ``roles`` dict, with its own call-site ``overrides``. One inventory
# carries both roles' variables side by
# side without collision: the ``apache`` mapping binds ApacheVars, the ``php``
# mapping binds PhpVars, and neither sees the other's keys. Overrides use the
# same bare field names and win over the inventory for every host.
#
# The apache override moves it off port 80 onto 8080 with one vhost, matching
# examples/roles/apache.py, so a shared demo host does not collide with the nginx
# example. The php override raises its memory limit -- the in-code channel for a
# value the inventory does not carry.
APACHE_OVERRIDES = {
    "listen_port": 8080,
    "vhosts": (
        {"servername": "example.com", "documentroot": "/var/www/vhosts/example_com"},
    ),
}
PHP_OVERRIDES = {"memory_limit": "512M"}

# The apache restore pass's overrides: the two keys the demo moved, set back to
# what :class:`~reemote.roles.apache.ApacheVars` defaults them to -- the same
# pair ``examples/roles/apache.py`` hands its own restore pass. Overriding them
# explicitly, rather than passing no overrides, keeps the teardown independent of
# any ``roles.apache`` mapping the inventory happens to carry.
RESTORE_OVERRIDES = {"listen_port": 80, "vhosts": ()}

# The variables the php teardown runs on: the model as ``main`` resolved it.
# ``PHP_OVERRIDES`` moves ``memory_limit`` alone, which reaches no path the pass
# has to name, so the bare model is exactly what the role wrote.
_UNDO_PHP_VARS = PhpVars()

# The unit each served family runs the composed Apache under, read from the role
# module's own constants so the stop pass can never drift from what the demo
# started. ``TARGET_FAMILIES`` is apache's family guard, reused as the filter.
WEB_SERVICES = {"Ubuntu": DEBIAN_SERVICE, "RedHat": REDHAT_SERVICE}


def stop_apache(host: Host) -> Generator[OperationRequest]:
    """Take the composed Apache down and off boot, leaving it installed.

    The mirror of the role's final service task, over both families apache
    served -- including the Ubuntu entry whose ``8080`` config is deliberately
    not restored. The guard is the role's own: a host outside
    :data:`~reemote.roles.apache.TARGET_FAMILIES` returns before the ``yield``,
    and the request is fact-gated, so a unit the demo never got running sends
    nothing.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        systemd.service,
        name=f"Stop and disable {WEB_SERVICES[host.family]}",
        service=WEB_SERVICES[host.family],
        running=False,
        enabled=False,
        sudo=True,
    )


def undo_php(host: Host) -> Generator[StageItem, Any]:
    """Take the php half of the composition back out, on the one family it ran.

    The barrier comes first for the role's own reason: the package list, the conf
    paths and both daemon names interpolate the version the ``include_vars`` table
    selects for the gathered release, so nothing can be named before
    ``LinuxDistribution`` answers. Everything after it is a fact-gated removal --
    ``force=True`` on the two extension inis because those are packaged symlinks
    on Ubuntu -- and a RedHat host, which php's own guard never served, returns
    here too.
    """
    if host.family != "Ubuntu":
        return
    distribution = yield fact(server.LinuxDistribution)
    rv = resolve_php(_UNDO_PHP_VARS, distribution)
    yield op(
        systemd.service,
        name="Stop and disable the FPM unit the package started",
        service=rv.fpm_daemon,
        running=False,
        enabled=False,
        sudo=True,
    )
    if _UNDO_PHP_VARS.use_managed_ini:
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
    if _UNDO_PHP_VARS.enable_php_fpm:
        yield op(
            files.file,
            name=f"Remove {rv.pool_conf_path}",
            path=rv.pool_conf_path,
            present=False,
            sudo=True,
        )
    yield op(
        apt.packages,
        name="Remove the PHP packages",
        packages=rv.packages,
        present=False,
        purge=True,
        sudo=True,
    )


async def undo_php_pass(inventory: list[dict[str, Any]]) -> None:
    """Run the php teardown over the Ubuntu entries the composed role served."""
    ubuntu = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if not ubuntu:
        print("\n== Undo pass (php): no Ubuntu entries, nothing to hand back ==")
        return
    report, _hosts = await run_waves(ubuntu, undo_php)
    print("\n== Wave tree (undo pass: php configs and packages handed back) ==")
    print(report.tree())


async def undo_apache_pass(inventory: list[dict[str, Any]]) -> None:
    """Hand the apache half back by converging the role on its default variables.

    Not ``files`` removals but the role itself: ``apache2``/``httpd`` is a packaged
    daemon this demo only reconfigured, so the way back is the config the role
    converges on with ``RESTORE_OVERRIDES``. Only the RedHat entries -- the family
    whose ``80`` no other example claims -- and the notify the port move raises is
    what restarts the unit into the restored config. The stop pass below is what
    keeps that restart from leaving the port occupied afterwards.
    """
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    if not redhat:
        print("\n== Undo pass (apache): no RedHat entries, nothing to hand back ==")
        return
    restore_vars = resolve_vars(
        ApacheVars, "apache", redhat, overrides=RESTORE_OVERRIDES
    )
    report, _hosts = await run_waves(redhat, apache(restore_vars))
    print("\n== Wave tree (undo pass: RedHat hosts back on port 80) ==")
    print(report.tree())


async def stop_apache_pass(inventory: list[dict[str, Any]]) -> None:
    """Put every Apache the composition started down and off boot.

    Runs last, after the restore pass's handler wave: the config converge restarts
    httpd into port ``80``, so a stop issued earlier would be undone by it. The
    family filter is the role's own guard, so the pass covers the Ubuntu entry too
    -- the invariant is that no directory hands the next one a busy port ``80``.
    """
    served = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not served:
        print("\n== Undo pass (stop): no Ubuntu or RedHat entries, nothing to stop ==")
        return
    await run(served, stop_apache)
    print("\n== Undo pass (stop): Apache stopped and disabled, port 80 free ==")


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Undo both composed roles -- php's artifacts first, apache's config after."""
    await undo_php_pass(inventory)
    await undo_apache_pass(inventory)
    await stop_apache_pass(inventory)


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo finally
    # below: while it is still ``None`` no host was contacted, so there is nothing
    # to hand back. ``demo_ok`` distinguishes the two ways the program can fail --
    # see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve both roles' variables before any host is contacted. A rejected
        # value raises here -- a pydantic ValidationError, which is a ValueError
        # -- not mid-run.
        apache_vars = resolve_vars(
            ApacheVars, "apache", inventory, overrides=APACHE_OVERRIDES
        )
        php_vars = resolve_vars(
            PhpVars, "php", inventory, overrides=PHP_OVERRIDES
        )

        # The parent captures each child's outputs here. run_waves never returns
        # a role's outputs, so the composing generator closes over these dicts
        # and stores what `yield from` hands back, keyed by host name.
        apache_outputs: dict[str, ApacheOutputs] = {}
        php_outputs: dict[str, PhpOutputs] = {}

        # One per-host generator that embeds both role factories -- the whole
        # lesson. A role is a Deploy, so a parent composes it with
        # `yield from scoped(...)` and captures its return value. The dict
        # assignments mutate the enclosing scope, so no `nonlocal` is needed.
        def site(host: Host):
            apache_out = yield from scoped("apache", apache(apache_vars))(host)
            apache_outputs[host.name] = apache_out

            # Consume the output as data: apache publishes version="" for a host
            # its family guard skipped, so php runs only where apache is serving.
            # That decision -- reading a child's return value to drive the parent
            # -- is why you compose instead of running two scripts.
            if not apache_out.version:
                php_outputs[host.name] = PhpOutputs(version=None)
                return

            php_out = yield from scoped("php", php(php_vars))(host)
            php_outputs[host.name] = php_out

        # Dry preview: one wave deep. The composed body parks on apache's first
        # barrier (the apache2 -v probe) before any capture line runs, so both
        # dicts stay empty -- a dry run plans, it does not publish outputs.
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, site, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave of both roles, planned and applied in lockstep
        # across hosts over SSH, each barrier closing its own wave. The scope
        # labels ("apache", "php") now show which role emitted each line.
        report, _hosts = await run_waves(inventory, site)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())

        # The payoff: the outputs the two roles returned, read back as ordinary
        # Python values the parent can branch on, log or hand to a third role.
        print("\n== Captured role outputs ==")
        for entry in inventory:
            name = entry["host"]
            print(f"{name}: apache={apache_outputs.get(name)} php={php_outputs.get(name)}")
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
        # A rejected role variable from either resolve_vars (pydantic's
        # ValidationError is a ValueError), or a role body's own hard error:
        # apache's -v probe exited non-zero or its banner named an unsupported
        # version, or php resolved a version that is not dotted digits. Each is
        # raised before the offending role builds its configure wave, so nothing
        # is half-applied.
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
        # The undo pass the restructure is for: it runs whether the composition
        # converged, raised one of the errors above or was cut short between two
        # waves by Ctrl-C -- and an interrupted compose is exactly when a host is
        # left on ``8080`` with a PHP stack nothing configures. Broad ``Exception``
        # catching, ``demo_ok``-gated re-raise: same contract as the apache
        # example's restore finally.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"\nERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
