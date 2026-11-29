# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``passenger`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.passenger`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``passenger`` role mapping (``server_name``, ``app_root``, ``app_env``,
   ``user``, ``worker_processes``, ``worker_connections``,
   ``remove_default_vhost`` and the rest of the
   :class:`~reemote.roles.passenger.PassengerVars` fields) is bound under the
   bare field names, the call-site ``PASSENGER_OVERRIDES`` below wins over them,
   and a bad value raises before any host is contacted.
3. Build the deploy -- ``passenger(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware driver
   a role needs: the ``fact`` barrier that reads the release (its
   ``VERSION_CODENAME`` is the apt repository's suite and its ``name`` picks which
   arm of ``nginx.conf`` renders), the ``control`` barrier that fetches Phusion's
   signing key from the keyserver on the controller, the ``fact(hardware.Cpus)``
   barrier behind the ``worker_processes`` default, the ``notify`` checkpoint and
   the ``restart nginx`` handler all sit *inside* the body, not in separate
   ``run()`` calls. ``run_waves`` owns the host connections and closes them
   itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the key fetch is a
``control`` barrier and the two reads are ``fact`` barriers -- so
``passenger(vars_set)`` is *called*, not awaited.

What the overrides demonstrate
------------------------------

``PASSENGER_OVERRIDES`` is handed to ``resolve_vars`` and wins over the
inventory's ``passenger`` role mapping for every host. Two entries are practical
necessities rather than decoration:

* ``app_root`` -- the role's default ``/opt/example/public`` is the README's
  placeholder; the rendered vhost's ``root`` line has to point at a real Rack or
  Rails ``public`` directory or nginx serves nothing.
* ``server_name`` -- the default ``www.example.com`` lands in the vhost that also
  carries ``listen 80 default_server``, so it is the name clients actually
  resolve.

``worker_processes`` is deliberately **not** set: leaving it null is the role's
``"{{ ansible_processor_vcpus | default(ansible_processor_count) }}"`` default, so
the ``fact(hardware.Cpus)`` barrier supplies the count and the directive renders
the host's own number -- a value no static inventory could know.
``remove_default_vhost`` is likewise left at its default ``True``, which is what
keeps the config valid: the role's vhost declares ``default_server``, and
Ubuntu's packaged ``sites-enabled/default`` declares the same, so nginx refuses to
start while both are enabled. Overrides and the inventory mapping both use the
model's bare field names -- there is no key prefix anywhere. Precedence is model
defaults < inventory role mapping < these overrides.

Installing and running
----------------------

The role renders two Jinja2 templates, so it needs the optional extra:
``pip install "reemote[templates]"`` (``uv sync --extra templates``, or plain
``uv run`` in this repo). Run it with::

    uv run python examples/roles/passenger.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
``run_waves`` parks on the ``LinuxDistribution`` fact barrier and stops
(``barrier: LinuxDistribution -> unknown until run``), reading no further state
and applying nothing, because without the release neither the repository suite
nor a template arm can be chosen. A converged rerun is the honest preview: run
the whole program a second time and it reports no change and queues no restart,
because the keyring, the sources file and both packages are in place, the module
and vhost symlinks exist, the default site is gone, and both rendered files are
byte-identical with their ``root:root 0644`` metadata -- so the checkpoint
notifies nobody and the handler wave disappears.

One real-host note: the key is fetched from ``keyserver.ubuntu.com`` and the
packages from ``oss-binaries.phusionpassenger.com``, so the first pass needs both
reachable. The role only ever installs the distro's ``nginx`` plus the vendor's
``libnginx-mod-http-passenger`` package -- there is no source build and no
enterprise variant anywhere in its task list, so nothing else needs to be
prepared on the host.

Hosts outside the ``"Ubuntu"`` family emit nothing at all -- the role's family
guard is its body's opening ``if``, so such a host returns before its first
``yield`` and appears in no wave.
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
from reemote.roles import PassengerVars, passenger

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# The two path-ish entries point the rendered vhost at a real application and a
# name clients resolve; ``worker_processes`` and ``remove_default_vhost`` are
# left alone on purpose, so the CPU-count barrier supplies the directive and the
# packaged default site is removed as the role intends. Overrides use the
# model's bare field names -- the same names the inventory's ``passenger`` role
# mapping uses -- and win over it for every host.
PASSENGER_OVERRIDES = {
    "server_name": "passenger.example.com",
    "app_root": "/var/www/example/public",
    "app_env": "production",
}


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's passenger role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            PassengerVars, "passenger", inventory, overrides=PASSENGER_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = passenger(vars_set)

        # Dry preview: one wave deep. The run parks on the LinuxDistribution
        # fact barrier (the first item the body yields) and stops, reading no
        # further state and applying nothing. run_waves owns the hosts and
        # closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the release read, the keyserver fetch, the keyring, the
        # Phusion repository and both packages, the module symlink, the CPU
        # count, the two rendered files with their metadata, the vhost symlink
        # and the default-site removal, then the checkpoint and the
        # ``restart nginx`` handler it notifies.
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
        # or the role body's own hard error: the gathered distribution carries no
        # VERSION_CODENAME, so the repository line would get an empty suite, or
        # the CPU count could not be read for the ``worker_processes`` default.
        # Both are raised at their barrier, before any request is built, so
        # nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
