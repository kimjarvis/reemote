# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``apache`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.apache`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``apache`` role mapping (``listen_port``, ``vhosts``, ``mods_enabled``,
   ``state`` and the rest of the
   :class:`~reemote.roles.apache.ApacheVars` fields) is bound under the bare
   field names, the
   call-site ``APACHE_OVERRIDES`` below wins over them, and a bad value raises
   before any host is contacted.
3. Build the deploy -- ``apache(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: its version probe, its certificate reads and its
   configure checkpoint are barriers *inside* the body, not separate ``run()``
   calls. ``run_waves`` owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

The call-site ``overrides`` channel
-----------------------------------

``APACHE_OVERRIDES`` (``listen_port=8080`` and one ``example.com`` vhost) is
handed to ``resolve_vars`` and wins over the inventory's ``apache`` role
mapping for every host. Overrides and the inventory mapping both use the
model's bare field names -- there is no key prefix anywhere -- so
``roles.apache.listen_port`` in the inventory and ``listen_port`` here set the
same field. Precedence is model defaults < inventory role mapping < these
overrides. The shipped ``inventory.json`` carries no ``apache`` role mapping,
so these overrides decide the listen port and the vhosts: Apache listens on
``8080``
and serves one ``example.com`` vhost out of ``/var/www/vhosts/example_com``.

Moving the port, then putting it back
-------------------------------------

That ``8080`` is a deliberate detour, and ``RESTORE_OVERRIDES`` undoes it. The
program ends with a third pass over the ``"RedHat"`` entries only, resolving the
same role with the model's own defaults for the two keys the demo moved
(``listen_port`` back to ``80``, ``vhosts`` empty). The role converges its own
change exactly as it converges any other: the ``Listen`` line in
``conf/httpd.conf`` is rewritten, the rendered ``vhosts.conf`` loses its
``VirtualHost`` block, and the restart handler picks the config up -- so the
machine is left serving ``80`` again.

That pass lives in a ``finally`` around the demo pass, not in the last few
statements of it, so it runs even when the demo is interrupted: Ctrl-C, a host
error part-way through a wave or a rejected variable leaves the machine parked
mid-detour on ``8080``, which is precisely the state the pass exists to clear.
Because it converges rather than assumes, the ordinary case -- a host the demo
already handed back -- reports no change. The one interruption no ``finally``
can cover is a ``kill -9``; the process dies without unwinding, the port stays
moved, and running this example again repairs it.

Why bother: ``examples/modules/server/`` waits on precisely that port.
``server_op_wait.py`` polls ``Port(80)``, ``server_wait_host.py`` polls
``TcpEndpoint(<address>, 80)`` and ``server_wait_url.py`` polls
``http://localhost/``, and a host parked on ``8080`` makes all three run out of
timeout. Only the *port* is handed back on the RedHat hosts; the Ubuntu entry
keeps its ``8080`` configuration, because apache2 and nginx share that machine
and the detour is what keeps the two servers apart.

Handing the service back too
----------------------------

Restoring the listen port is not the end of the teardown, and issue #107's class
A residue is why: a restored RedHat host is left serving ``80``, httpd running
and enabled on boot, so the next directory that starts a web server -- the
systemd module's ``systemd_service.py``, the website article's nginx --
dies on ``could not bind to address [::]:80``. The ``finally`` therefore ends
with a second, ordinary ``run`` pass: one ``systemd.service`` request per host the
role actually served (both families, not just the restored ones), asking for
``running=False`` and ``enabled=False`` -- the state the demo found the unit in.
It cannot be folded into the restore pass by setting ``state="stopped"`` and
``enabled=False`` instead: the role's final service task sits *before* its handler
wave, and the restored ``Listen`` line and re-rendered ``vhosts.conf`` notify, so
the handler would ``systemctl restart`` httpd straight back onto port 80.

The request is fact-gated, so a unit that is already down and off boot sends
nothing, and the pass converges on a rerun. The package stays installed -- the
role's install is part of what the example demonstrates, and the sibling role
examples' handlers restart these units, so a purged daemon would break them.
What the run leaves converged is exactly that: the packages, the two
``LoadModule`` stubs and a ``vhosts.conf`` carrying nothing but its global
settings line, with nothing listening.

Installing and running
----------------------

The role renders its ``vhosts.conf`` control-side with Jinja2, so it needs the
template extra::

    pip install "reemote[templates]"

Run it with::

    uv run python examples/roles/apache.py

``main`` drives the demo deploy twice, exactly like an operation example -- a
``dry=True`` preview first, then the real apply -- and finishes with the restore
and stop passes above, in a ``finally`` so that they run even when the demo is
interrupted. The restore pass needs no preview of its own. The dry pass is one
wave deep --
``run_waves`` plans the install requests, parks on the ``apache -v``
version-probe barrier and stops (``barrier: apache -v -> unknown until run``),
gathering facts over SSH but applying nothing. Convergence is what each apply is
measured against: re-run the demo apply against a host already parked on
``8080`` and it reports no change and queues no restart, because the packages
are installed, the cache stamp is fresh, ``ports.conf`` (``httpd.conf`` on
RedHat) matches, every mod stub and symlink is in place, the rendered vhosts
file is byte-identical and the unit is running and enabled -- the offline suite
pins that rerun for both families. Two live runs of the *whole* program do each
report the port moving, and that is the restore pass working rather than a
convergence failure.

The role targets both the ``"Ubuntu"`` and the ``"RedHat"`` families: an Ubuntu
host gets the apt ``apache2`` branch, a RedHat host the dnf ``httpd`` branch
(the ``LoadModule`` stubs, the ``conf.d`` vhosts file, and the RHEL 8+
``httpd-ssl-gencerts`` step). Hosts outside both families -- Alpine, say --
emit nothing at all: the role's family guard is its body's opening ``if``, so
such a host returns before its first ``yield`` and appears in no wave. **The
shipped ``inventory.json`` is live-demo data:** its ``web1``/``web2`` entries
declare the ``"RedHat"`` family, so running this program against it installs
and configures ``httpd`` on those machines -- they were inert while the role
was Ubuntu-only. The two teardown passes then hand the listen port back and put
each unit down and off boot, so every host ends the run installed but silent,
with port ``80`` free for the next directory.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    op,
    resolve_vars,
    run,
    run_waves,
    systemd,
    validate_inventory,
)
from reemote.roles import ApacheVars, apache
from reemote.roles.apache import DEBIAN_SERVICE, REDHAT_SERVICE, TARGET_FAMILIES

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``listen_port``, ``vhosts``) -- the
# same names the inventory's ``apache`` role mapping uses -- and win over it
# for every host. A vhost is the same mapping the inventory's
# ``roles.apache.vhosts`` carries; ``resolve_vars`` validates it into a frozen
# ``VHost``, so the tuple stays hashable.
APACHE_OVERRIDES = {
    "listen_port": 8080,
    "vhosts": (
        {"servername": "example.com", "documentroot": "/var/www/vhosts/example_com"},
    ),
}

# The restore pass's overrides: the two keys the demo pass moved, set back to
# what :class:`~reemote.roles.apache.ApacheVars` defaults them to. Overriding
# them explicitly (rather than passing no overrides at all) keeps the teardown
# independent of any ``roles.apache`` mapping the inventory happens to carry --
# the shipped one carries none, so both routes agree. ``listen_port`` restores
# the ``Listen 80`` line, and the empty ``vhosts`` re-renders ``vhosts.conf``
# with its global settings line and no ``VirtualHost`` block, so nothing
# shadows the distro's own ``/var/www/html`` site on port 80.
RESTORE_OVERRIDES = {"listen_port": 80, "vhosts": ()}

# The unit each served family runs the role's Apache under, taken from the role
# module's own constants so the teardown can never drift from what the demo
# started. ``TARGET_FAMILIES`` is the role's family guard, reused here as the
# teardown's filter.
WEB_SERVICES = {"Ubuntu": DEBIAN_SERVICE, "RedHat": REDHAT_SERVICE}


def stop_apache(host: Host) -> Generator[OperationRequest]:
    """Take the family's Apache unit down and off boot, leaving it installed.

    The mirror of the role's final service task rather than a third view of it:
    the same ``systemd.service`` operation, the two axes the demo moved set back
    to ``False``. Hosts outside :data:`~reemote.roles.apache.TARGET_FAMILIES`
    return before the ``yield``, exactly as the role's family guard does for
    them, and the request is fact-gated, so a unit the demo never got running
    sends nothing.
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


async def restore_listen_port(inventory: list[dict]) -> None:
    """Hand the demo's port detour back on the hosts that took it.

    A second view of the same inventory -- the family key of each entry is
    inventory data, so filtering on it selects the machines to restore without
    a fact read. Those RedHat hosts are the ones the server-module wait
    examples probe on port 80, and the role converges the detour with itself:
    the same ``apache`` factory, the same ``run_waves`` driver,
    ``RESTORE_OVERRIDES`` in place of the demo's. The port change notifies, so
    this is the pass whose handler wave restarts httpd into the restored
    config; the Ubuntu entry keeps 8080, where apache2 and nginx do not
    collide.
    """
    redhat = [entry for entry in inventory if entry.get("family") == "RedHat"]
    if not redhat:
        print("\n== Restore pass: no RedHat entries, nothing to hand back ==")
        return
    restore_vars = resolve_vars(
        ApacheVars, "apache", redhat, overrides=RESTORE_OVERRIDES
    )
    report, _hosts = await run_waves(redhat, apache(restore_vars))
    print("\n== Wave tree (restore pass: RedHat hosts back on port 80) ==")
    print(report.tree())


async def free_port_80(inventory: list[dict]) -> None:
    """Put every Apache the demo started back down and off boot.

    The same inventory filter as the role's family guard -- the ``family`` key is
    inventory data, so the machines to stop are selected without a fact read.
    Unlike the restore pass this runs on both served families: the invariant is
    that no example directory leaves a server holding port ``80``, and the
    Ubuntu entry's apache2 is on ``8080`` only until the next ``Listen`` edit.
    """
    served = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not served:
        print("\n== Stop pass: no Ubuntu or RedHat entries, nothing to stop ==")
        return
    await run(served, stop_apache)
    print("\n== Stop pass: Apache stopped and disabled, port 80 free ==")


async def main() -> None:
    # Armed as soon as a validated inventory exists, and read by the teardown
    # below: while it is still ``None`` no host has been contacted, so there is
    # no port to hand back. ``demo_ok`` distinguishes the two ways the program
    # can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        inventory = entries
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's apache role mappings, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            ApacheVars, "apache", inventory, overrides=APACHE_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = apache(vars_set)

        # Dry preview: one wave deep. Facts are still gathered over SSH
        # (read-only) so the plan reflects each host's real pre-deployment
        # state, but the run parks on the apache -v barrier and applies nothing.
        # run_waves owns the hosts it materializes and closes them itself.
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
        # or the role body's own hard error: the apache -v probe exited non-zero,
        # its output was not a version banner, the probed version has no
        # 2.2/2.4 variable table, or (RedHat, RHEL 8+) httpd-ssl-gencerts
        # failed. Each is raised before the configure wave is
        # built, so nothing is half-applied.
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
        # The teardown the restructure is for: it runs whether the demo pass
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C -- and an interrupted pass is exactly when the
        # hosts are parked mid-detour and the server-module waits would time
        # out. Only the ``inventory is None`` case skips it, which means no
        # host was ever contacted.
        #
        # Catching ``Exception`` here rather than the typed list above is
        # deliberate: a teardown that fails for a reason the demo pass happened
        # not to hit still gets one printed line instead of a traceback, while
        # a second Ctrl-C stays a ``BaseException`` and escapes. Re-raising only
        # when ``demo_ok`` is set keeps the exit status honest in both
        # directions -- a stranded port on an otherwise clean run must fail the
        # program, and a teardown hiccup on a run that already failed must not
        # replace the error those handlers are propagating.
        if inventory is not None:
            try:
                await restore_listen_port(inventory)
                await free_port_80(inventory)
            except Exception as exc:
                print(f"\nERROR: restore pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
