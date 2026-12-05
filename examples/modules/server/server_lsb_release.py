# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``server.LsbRelease`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/server/server_arch.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model:

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Provision the command, then gather the fact on **every** inventory host -- no
   ``when`` guard filters the list. ``main`` first awaits
   ``provision_server_tools`` from the sibling ``provision_server.py``, which
   installs the family's own owner of ``/usr/bin/lsb_release`` (``lsb-release``
   with ``apt.packages``, ``lsb-release-minimal`` with ``apk.packages`` on
   Alpine, whose base image carries neither that nor a ``locale`` binary, and on
   Enterprise Linux the EPEL RPM -- enabled by an ``epel-release`` request and
   named by a repository probe rather than assumed, because the two Enterprise
   Linux majors do not agree on the spelling and neither ships the package in its
   own repositories). The gather then runs on every
   inventory entry: ``gather_fact`` takes no ``when`` parameter of its own, and
   with every host eligible there is nothing to skip, so hosts in the
   ``\"Alpine\"``, ``\"Ubuntu\"`` and ``\"RedHat\"`` families all answer the
   read and no host is named on a ``== Skipped ... ==`` line.
4. Gather ``LsbRelease`` on every inventory host at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's release info with
   ``json.dumps(..., indent=2)``.

``LsbRelease`` mirrors the baseline's ``server.LsbRelease``: it runs
``lsb_release -ca`` and returns the release information as a dict with
lower-cased, last-word keys (e.g. ``{"id": "Ubuntu", "description":
"Ubuntu 18.04.3 LTS", "release": "18.04", "codename": "bionic"}``), so a
deploy can branch on a distribution's id or release. A host where
``lsb_release`` is not installed exits 127, which the library raises as
``CommandNotFoundError`` (a ``CommandError`` subclass) -- which is why step 3
installs the command first rather than filtering the hosts that lack it.

The three families answer the same command with their own release data: Ubuntu
reports its LTS codename, the CentOS Stream hosts report ``id: CentOS`` with no
codename, and Alpine's ``lsb-release-minimal`` reports ``id: Alpine`` and
``codename: n/a``. One request, three distributions' answers -- the
point of gathering it on every host instead of guarding the read by family.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory is read from ``inventory.json`` in the current working directory; edit it
there to target your machines.

Run it with::

    uv run python examples/modules/server/server_lsb_release.py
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
    LsbRelease,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The shared provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_server`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_server import provision_server_tools


async def main() -> None:
    hosts: list[Host] = []
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Put ``lsb_release`` on every host before the gather, so the example runs
        # even on an image that never shipped it (see provision_server.py). Each
        # family gets its own package through its own package manager, and the
        # install is idempotent: the Ubuntu host already has the deb and plans
        # nothing, so only the hosts missing the binary do real work. Provisioning
        # is inside the same ``try`` as the gather below because the Enterprise
        # Linux half of it contacts the hosts too -- an unreachable host or a
        # refused escalation has to land on the typed error report, not a
        # traceback.
        print("\n== Provisioning server tools (provision_server.py) ==")
        await provision_server_tools(inventory)

        # Materialize every inventory entry: the read needs no family guard, so no
        # host is filtered out of the fan-out below and none is skipped.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across every inventory host concurrently: gather_fact
        # fans LsbRelease.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so both SSH round-trips overlap instead of
        # running one host at a time. process runs ``lsb_release -ca`` and
        # returns the release info with normalized keys.
        releases = await gather_fact(hosts, LsbRelease)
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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports an unreachable host, a failed fact or provisioning
        # command, or a command that is not installed (CommandNotFoundError, a
        # CommandError subclass) as a typed error whose message already names the
        # host. Print that message -- no traceback -- and exit non-zero so the
        # failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: server.LsbRelease ==")
        print(json.dumps(releases[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
