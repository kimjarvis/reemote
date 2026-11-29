# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``haproxy`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.haproxy`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``haproxy`` role mapping (``frontend_port``, ``backend_servers``,
   ``backend_httpchk``, ``socket``, ``template`` and the rest of the
   :class:`~reemote.roles.haproxy.HaproxyVars` fields) is bound under the bare
   field names, the call-site ``HAPROXY_OVERRIDES`` below wins over them, and a
   bad value raises before any host is contacted.
3. Build the deploy -- ``haproxy(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: the ``/etc/default/haproxy`` existence read, the
   ``haproxy -v`` version probe and the handler notification are barriers
   *inside* the body, not separate ``run()`` calls. ``run_waves`` owns the host
   connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

The call-site ``overrides`` channel
-----------------------------------

``HAPROXY_OVERRIDES`` adds the one thing upstream's defaults cannot ship and
still validate -- a ``server`` line in the backend, since an empty
``haproxy_backend_servers`` renders a backend with no servers -- moves the
frontend off port ``80``, which the demo hosts already hand to another web
server, and shortens ``backend_httpchk`` to what a current HAProxy accepts.
That last one is a real constraint, not a stylistic choice: upstream's default
``HEAD / HTTP/1.1\\r\\nHost:localhost`` reaches the file as literal
backslash escapes, and HAProxy 2.8 (Ubuntu 24.04) rejects the resulting line --
``'option httpchk' : hiding headers or body at the end of the version string is
unsupported`` -- so the role's own ``validate: haproxy -f %s -c -q`` aborts the
install. The role keeps upstream's default verbatim; the example overrides the
variable, which is exactly the channel the role exposes for it.
Overrides and the inventory mapping both use the model's bare field
names, so ``roles.haproxy.frontend_port`` in the inventory and ``frontend_port``
here set the same field. Precedence is model defaults < inventory role mapping
< these overrides. Everything else stays
at upstream's ``defaults/main.yml``: ``hafrontend``/``habackend`` in ``http``
mode, ``roundrobin``, the ``HEAD / HTTP/1.1\\r\\nHost:localhost`` check, the
``/var/lib/haproxy`` chroot and stats socket, and the ``haproxy.cfg.j2`` template
bundled with the role.

Installing and running
----------------------

The role renders ``haproxy.cfg`` control-side with Jinja2, so it needs the
template extra::

    pip install "reemote[templates]"

Run it with::

    uv run python examples/roles/haproxy.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
``run_waves`` plans the package install and then stops at the family's first
barrier: ``barrier: FileExists -> unknown until run`` on an Ubuntu host (the
``/etc/default/haproxy`` read that gates the ``ENABLED=1`` edit) and
``barrier: haproxy -v -> unknown until run`` on a RedHat host, which never takes
that read. Facts are gathered over SSH but nothing is applied, and the config
wave the barrier feeds is deliberately not faked. A converged rerun is the
honest preview: run the whole program a second time and it reports no change and
queues no restart, because the package is installed, the ``ENABLED`` line is
there, the rendered ``haproxy.cfg`` and its ``0644`` are in place, and the unit
is running and enabled.

The role targets both the ``"Ubuntu"`` and the ``"RedHat"`` families -- apt or
dnf for the one package, and the ``/etc/default/haproxy`` edit only on the
Debian side, where the packaged file exists to be edited. Hosts outside both
families -- the inventory's ``alpine`` entry -- emit nothing at all: the role's
family guard is its body's opening ``if``, so such a host returns before its
first ``yield`` and appears in no wave.

Sharing the demo host
---------------------

The ``ubuntu`` demo host serves HTTP on port ``80`` (nginx) and on ``8080``
(apache2, left running by the Apache example), so a live run stops apache2 for
the duration and starts it again afterwards; the override moves the frontend to
``8080`` either way, since ``80`` is owned by the base image. The ``web1`` and
``web2`` RedHat hosts likewise carry whatever the other role examples left
behind. After a real run HAProxy is up on ``frontend_port``, its stats socket
lives at ``/var/lib/haproxy/stats``, and ``/etc/haproxy/haproxy.cfg`` holds the
rendered file (the packaged one is not restored on purge). To undo a real
run::

    ssh <user>@<ubuntu-host> 'sudo systemctl disable --now haproxy'
    ssh <user>@<ubuntu-host> 'sudo apt-get purge --auto-remove -y haproxy'
    ssh <user>@<ubuntu-host> 'sudo rm -rf /etc/haproxy'

The RedHat hosts take the same steps under ``dnf``, minus the purge -- the
package's own files stay unless ``dnf remove`` is run -- and never had the
``/etc/default/haproxy`` line written at all::

    ssh <user>@<redhat-host> 'sudo systemctl disable --now haproxy'
    ssh <user>@<redhat-host> 'sudo dnf remove -y haproxy'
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
from reemote.roles import HaproxyVars, haproxy

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``frontend_port``, ``backend_servers``)
# -- the same names the inventory's ``haproxy`` role mapping uses -- and win over
# it for every host. A backend server is the same mapping the inventory's
# ``roles.haproxy.backend_servers`` carries; ``resolve_vars`` validates it into a
# frozen ``BackendServer``, so the tuple stays hashable.
HAPROXY_OVERRIDES = {
    "frontend_port": 8080,
    "backend_servers": ({"name": "app1", "address": "127.0.0.1:3000"},),
    # Upstream's default carries a literal backslash-r backslash-n after the
    # version string, which a current HAProxy (2.8.30 on Ubuntu 24.04) refuses;
    # the modern spelling of the same check is the ``http-check send`` directive,
    # and the shortest accepted value is the request line alone.
    "backend_httpchk": "HEAD / HTTP/1.1",
}


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's haproxy role mappings, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            HaproxyVars, "haproxy", inventory, overrides=HAPROXY_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = haproxy(vars_set)

        # Dry preview: one wave deep. Facts are still gathered over SSH
        # (read-only) so the plan reflects each host's real pre-deployment
        # state, but the run parks on the family's first barrier -- the
        # FileExists read on Ubuntu, the version probe on RedHat -- and applies
        # nothing. run_waves owns the hosts it materializes and closes them
        # itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH, each barrier closing its own wave -- install, probe, config,
        # then the restart handler on the hosts whose config actually changed.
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
        # A rejected role variable (pydantic's ValidationError is a ValueError),
        # or the role body's own hard error: the ``haproxy -v`` probe exited
        # non-zero, its first line held no version for the role's regex, or the
        # template's ``version`` test was handed something it cannot compare.
        # Each is raised before the config wave is built, so nothing is
        # half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- a refused
        # ``apt-get install haproxy``, and, for this role, the config
        # validator's ``haproxy -f <spool> -c -q`` exiting non-zero, which
        # aborts the install before ``/etc/haproxy/haproxy.cfg`` is touched.
        # Print that message -- no traceback -- and exit non-zero so the failure
        # stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
