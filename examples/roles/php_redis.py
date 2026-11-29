# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``php_redis`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.php_redis`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``php_redis`` role mapping (``package``, ``enablerepo``, the two daemon names
   and the handler gates -- the :class:`~reemote.roles.php_redis.PhpRedisVars`
   fields) is bound under the bare field names, and a bad value raises before any
   host is contacted. No call-site ``overrides`` are passed here, so precedence
   is just model defaults < the inventory role mapping.
3. Build the deploy -- ``php_redis(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware driver
   a role needs: the distribution read and the ``install done`` checkpoint are
   barriers *inside* the body, not separate ``run()`` calls. ``run_waves`` owns
   the host connections and closes them itself.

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

    uv run python examples/roles/php_redis.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
the role's very first item is the ``LinuxDistribution`` barrier, so it parks
there at once (``barrier: LinuxDistribution -> unknown until run``), gathering no
state, planning nothing and applying nothing. A converged rerun is the honest
preview: run the whole program a second time and it reports no change and queues
no restart, because the package is installed and the checkpoint then names
nobody -- so the handler wave is not appended at all, and the stream is two
waves instead of three.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. The two families differ only
in the module and the package name: ``apt.packages`` of the static ``php-redis``
on Ubuntu, ``dnf.packages`` of ``php-pecl-redis5`` on RedHat, and both stream the
same three waves. There is no repository step ahead of the install (unlike the
sibling :mod:`~reemote.roles.php_memcached` role, which reads ``dnf repolist``
and shells ``dnf config-manager`` first): instead the RedHat transaction carries
``--enablerepo=epel``, because ``php_enablerepo`` is literally ``epel`` in the
upstream ``defaults/main.yml`` -- not the empty string the other php roles use.
Set the mapping's ``enablerepo`` to ``""`` to drop the flag, or to
``"remi,epel"`` as the upstream README suggests; on Ubuntu the variable is inert.

**Scoped-out branch.** ``php_redis_install_from_source`` exists upstream and
defaults to ``false``; this migration implements the default path only, so
setting the mapping's ``install_from_source`` to ``true`` raises at resolution
time, before any host is contacted, rather than quietly doing something else.

**Shared demo hosts.** The upstream role's task notifies two handlers that live
in its dependency role (``geerlingguy.php``), and this role carries their
effective behaviour: the model defaults restart the webserver unit --
``apache2`` on Ubuntu, ``httpd`` on RedHat -- on the pass that installs the
package. On a host where another server owns the port the default unit would need
(the shipped ``ubuntu`` demo host runs nginx on ``:80`` while apache2 serves
``:8080``), restart the webserver first or point the mapping's
``webserver_daemon`` at the unit that actually serves, the same as an operator
setting ``php_webserver_daemon``; ``enable_webserver: false`` keeps the extension
install from touching any webserver at all. ``enable_php_fpm: true`` adds the
chained ``restart php-fpm`` handler after it.

**Third-party PHP repositories.** The Debian package name is the static
``php-redis`` upstream chose, because on a stock Ubuntu host that package tracks
the distro's default PHP. Where a PPA takes over PHP packaging the same name
tracks *its* default instead, and a Sury repository whose default series is newer
than the installed PHP will drag a whole second PHP stack in as a dependency.
Pinning the mapping's ``package`` to the series actually installed
(``php8.3-redis``) is exactly what the README's ``php_redis_package`` variable
exists for: it shows the Debian/Ubuntu default and describes the knob as "which
package to install which provides the PhpRedis extension". It is also the reason
the package name is a role variable rather than a constant: nothing else about
the stream changes.
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import PhpRedisVars, php_redis


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's php_redis role mappings over the model defaults. A
        # rejected value raises here -- a pydantic ValidationError, which is a
        # ValueError -- not mid-run.
        vars_set = resolve_vars(PhpRedisVars, "php_redis", inventory)
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = php_redis(vars_set)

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
        # not dotted digits, or ``install_from_source: true`` on the branch this
        # migration scopes out. It is raised before any host is contacted, so
        # nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- a package
        # install that fails (on RedHat, an ``--enablerepo=epel`` transaction on
        # a host with no EPEL), or a handler restart of a unit that cannot bind
        # its ports. Print that message -- no traceback -- and exit non-zero so
        # the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
