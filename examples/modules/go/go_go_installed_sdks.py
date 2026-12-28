# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``go.GoInstalledSDKs`` fact on real hosts of all three families.

This is a *usage* example, not part of the library. Like
``examples/modules/gem/gem_gem_remote_versions.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model -- the target hosts are not hard-coded: the inventory
comes from the file named by ``--inventory`` (e.g. ``inventory.json``):

1. Read the inventory file named by ``--inventory`` and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON
   expresses -- then validate it up front with ``validate_inventory`` so a
   malformed file fails with an ``InventoryError`` naming the offending entry,
   *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather on every one of them, with no ``when`` predicate filtering the host
   list: the three families the supplied inventory holds -- ``"Alpine"``,
   ``"Ubuntu"`` and ``"RedHat"`` -- are all supported by the sibling
   ``provision_go.py`` helper, and the scan is the same loop everywhere, so it is
   one fan-out over the whole inventory rather than per-family work and every
   host is connected and printed.
4. Gather ``GoInstalledSDKs`` twice on those hosts at once with the driver's
   ``gather_fact`` helper -- with its explicit ``search_dirs`` argument and with
   the default (no argument) -- then print each host's version -> binary-path
   mapping with ``json.dumps(..., indent=2)``. The two gathers exercise both the
   parameterized command builder and the fact's default search directories.

``GoInstalledSDKs`` lists the side-by-side Go SDKs a host keeps: a POSIX loop
probes every executable ``bin/go`` under a ``go*``-prefixed or any other
subdirectory of each search directory and prints its version line, and the
parser maps the ``go``-prefixed version field (its prefix stripped) to the
binary path. The explicit scan adds the distribution-package layout's
``/usr/lib`` to the fact's default ``/usr/local`` and ``/opt``, so the toolchain
the family's own package installs (Ubuntu's ``/usr/lib/go`` and versioned
``/usr/lib/go-<major.minor>``, Enterprise Linux's ``/usr/lib/golang``, Alpine's
``/usr/lib/go``) appears in the answer
too; the default gather reads only the tarball-install locations. One path
matching both glob shapes lands twice and collapses in the mapping; two SDKs
reporting the same version share the key, the later scan winning.

Unlike the sibling go facts this one needs no toolchain guard at all: the loop
never invokes ``go`` itself, only the SDK binaries it finds, so it works even
on a host with no ``go`` on ``PATH`` -- and a host with none of the scan
directories answers ``{}``. The search directories are a module-level tuple so
gather_fact can hash the explicit-pass argument into a stable fact-cache entry.
This example
assumes go is already provisioned on every host: run the standalone
``provision_go.py --inventory inventory.json --present True`` first, so at least
one SDK binary stands on every demo host. It does not provision go itself -- it
only imports the shared ``inventory_parser`` utility from the helper -- and it
leaves the supporting software installed.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

Run it with::

    uv run python examples/modules/go/go_go_installed_sdks.py --inventory inventory.json
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    GoInstalledSDKs,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    gather_fact,
    validate_inventory,
)

# The go provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_go`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_go import inventory_parser

# The directories scanned: the fact's default tarball-install roots plus
# /usr/lib, where every family's package ships its SDK -- Ubuntu's deb
# ``/usr/lib/go/bin/go`` (or its versioned ``go-<major.minor>`` sibling),
# Enterprise Linux's RPM ``/usr/lib/golang/bin/go`` and Alpine's apk
# ``/usr/lib/go/bin/go``, all under a ``go``-prefixed name -- the shape
# provision_go.py's install produces. A tuple, so gather_fact hashes it into a
# stable fact-cache entry.
SEARCH_DIRS = ("/usr/local", "/opt", "/usr/lib")


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front: nothing is filtered out,
        # so each family's host is connected and gets its own scan.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across the hosts concurrently: gather_fact
        # forwards the search_dirs argument, renders the scan loop with each
        # directory shlex-quoted, and keys the fact cache by the arguments --
        # every host answers its own version -> path mapping.
        sdks = await gather_fact(hosts, GoInstalledSDKs, SEARCH_DIRS)
        # The same fact with no argument: the default ``("/usr/local", "/opt")``
        # scan, independently cached and printed alongside the explicit scan.
        defaults = await gather_fact(hosts, GoInstalledSDKs)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, and it fails
        # before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports an unreachable host, a failed command or a
        # rejected sudo credential as a typed error whose message already names
        # the host. The scan itself cannot fail on a missing toolchain -- it
        # never runs ``go`` -- so the errors reaching here are the connection
        # and privilege ones. Print that message -- no traceback -- and exit
        # non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: go.GoInstalledSDKs({', '.join(SEARCH_DIRS)}) ==")
        print(json.dumps(sdks[host.name], indent=2))
        print(f"== {host.name}: go.GoInstalledSDKs (default dirs) ==")
        print(json.dumps(defaults[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
