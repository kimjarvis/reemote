# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``openrc.OpenrcConfigFile`` fact on real Alpine servers.

This is a *usage* example, not part of the library. Like
``examples/modules/apk/apk_apk_repositories.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model -- but the target host is not hard-coded: the
inventory comes from the file named by ``--inventory`` (e.g. ``inventory.json``):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which is
   exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Guard the gather with a ``when`` predicate, the same style as the deploy
   meta-parameter (see ``examples/demonstrations/
   composed_when_guard.py``): ``is_alpine`` reads only **static** inventory
   data -- ``host.family`` -- and the fact is gathered on the hosts that pass
   it. ``gather_fact`` itself takes no ``when`` parameter, so the predicate
   filters the host list before the fan-out -- the direct equivalent of a
   driver-side skip. The shared ``inventory.json`` holds Alpine hosts alongside
   hosts in other families, so the run prints each Alpine result plus a
   ``== Skipped (when guard is_alpine): ... ==`` line naming every other one.
4. Gather ``OpenrcConfigFile`` three times on the guarded hosts at once with the
   driver's ``gather_fact`` helper -- it fans the fact's ``process`` coroutine
   out across the inventory with ``asyncio.gather``, forwarding the path as the
   fact's argument, and returns a host-name-keyed mapping -- first for the
   system-wide ``/etc/rc.conf``, then for an existing per-service file
   ``/etc/conf.d/crond``, and finally for a path that does not exist, then
   print each host's raw content (or ``null`` for the absent path) with
   ``json.dumps(..., indent=2)``.

``OpenrcConfigFile`` reports the managed file's text verbatim -- comments,
blank lines and ordering included -- or ``None`` when the file is absent; an
existing but empty file is ``""``, which keeps the two cases distinguishable
for the ``openrc.config`` operation's unset path. It is the raw-content
counterpart of ``openrc.config`` (which rewrites the file through the
spool-and-install write family rather than parsing it into key/value pairs and
losing the distro's comments); the fact only reads, never mutates, and its
command checks ``test -e`` behind a ``#reemote-openrcconfig`` marker before
``cat``-ing the file.

The inventory is read from the file named by ``--inventory`` (e.g.
``inventory.json``; point it at your own file to target your machines); hosts
outside the ``"Alpine"`` family are skipped by the ``when`` guard. OpenRC ships
with Alpine, so the standalone ``provision_openrc.py --inventory inventory.json
--present True`` prerequisite is an explicit no-op and this fact makes no host
changes; the fact script only imports ``inventory_parser`` from it.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/openrc/openrc_openrc_config_file.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OpenrcConfigFile,
    gather_fact,
    validate_inventory,
)

# The OpenRC provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_openrc`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_openrc import inventory_parser

# The system-wide OpenRC configuration file.
RC_CONF = "/etc/rc.conf"

# A stock per-service configuration file (crond ships with Alpine).
SERVICE_CONF = "/etc/conf.d/crond"

# A path no Alpine host carries, so the gather exercises the None-on-absent
# answer alongside the two real configuration files.
ABSENT_PATH = "/etc/conf.d/reemote-example-absent"


def is_alpine(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Alpine"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "Alpine"


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front, then guard the gather
        # below -- a skipped host never reaches the fan-out at all.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        # Apply the ``when`` guard before the fan-out: gather_fact has no
        # ``when`` parameter of its own, so filtering the host list with the
        # predicate is the equivalent of the driver skipping a guarded
        # request on ineligible hosts -- the skipped hosts are never
        # connected, exactly as a skipped request is never materialized.
        hosts = [host for host in all_hosts if is_alpine(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_alpine): " + ", ".join(skipped) + " ==")
        # Gather the fact across the guarded hosts concurrently: gather_fact
        # fans OpenrcConfigFile.process out with asyncio.gather, forwarding
        # the path as the fact's argument, and returns a host-name-keyed
        # mapping. process reports the file text verbatim or None when absent;
        # the absent path exercises that branch.
        rc_conf = await gather_fact(hosts, OpenrcConfigFile, RC_CONF)
        service_conf = await gather_fact(hosts, OpenrcConfigFile, SERVICE_CONF)
        absent_file = await gather_fact(hosts, OpenrcConfigFile, ABSENT_PATH)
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
    except (CommandError, HostConnectionError) as exc:
        # The library reports an unreachable host or a failed fact command as a
        # typed error whose message already names the host. The content gather
        # itself tolerates an absent file (the test guard prints nothing), so a
        # CommandError here means the connection broke. Print that message --
        # no traceback -- and exit non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: openrc.OpenrcConfigFile({RC_CONF!r}) ==")
        print(json.dumps(rc_conf[host.name], indent=2))
        print(f"== {host.name}: openrc.OpenrcConfigFile({SERVICE_CONF!r}) ==")
        print(json.dumps(service_conf[host.name], indent=2))
        print(f"== {host.name}: openrc.OpenrcConfigFile({ABSENT_PATH!r}) ==")
        print(json.dumps(absent_file[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
