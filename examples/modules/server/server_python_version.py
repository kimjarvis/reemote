# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``server.PythonVersion`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/server/server_arch.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and parse
   it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather the fact on **every** inventory host -- the read needs no ``when``
   guard. ``gather_fact`` takes no ``when`` parameter of its own, so a
   predicate could only ever have narrowed the host list before the fan-out;
   with nothing to exclude, every materialized host is connected and
   gathered. Hosts in the ``\"Alpine\"``, ``\"Ubuntu\"`` and ``\"RedHat\"``
   families all answer the same command, and no name appears on a
   ``== Skipped ... ==`` line.
4. Gather ``PythonVersion`` on every inventory host at once with the driver's
   ``gather_fact`` helper -- it fans the fact's ``process`` coroutine out
   across the inventory with ``asyncio.gather`` and returns a
   host-name-keyed mapping -- then print each host's version entry with
   ``json.dumps(..., indent=2)``.

``PythonVersion`` asks one interpreter to print its own
``sys.version_info`` triple -- ``<command> -c 'import sys;
print("{}.{}.{}".format(*sys.version_info[:3]))'`` -- and returns the
parsed ``PythonVersionInfo`` dict (``major``, ``minor``, ``micro`` as
ints). The ``command`` argument selects which interpreter answers: bare
``python``/``python3`` on the PATH, a versioned name such as
``python3.12``, or an absolute path -- a virtualenv's ``bin/python``
included, which is how a deploy checks what environment a ``pip.venv``
request would target. The interpreter's own report is the only reliable
source: a distro's ``python3`` symlink chain says nothing about the
version the running interpreter reports, and a stale ``pyvenv.cfg`` says
even less.

The fact is the *strict* read: the command runs bare, so a host without
the named interpreter exits 127 and surfaces as ``CommandNotFoundError``
-- this script gathers the default ``python3``, which every demo host
ships, and a failed read is reported as the usual one-line typed error.
The tolerant, may-be-absent question -- an *already-created* virtualenv's
own interpreter -- is a different, guarded read that lives in the ``pip``
namespace (the private ``_VirtualenvPython`` probe ``pip.venv`` and
``pip.virtualenv`` reconcile against), not this fact.

Every host's connection is closed with ``aclose`` once the facts are
gathered. ``gather_fact`` and ``process`` are coroutines, so ``main`` is
async and driven by ``asyncio.run``.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/server_python_version.py --inventory inventory.json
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
    PythonVersion,
    gather_fact,
    validate_inventory,
)

# The shared provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_server`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_server import inventory_parser


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry: the read needs no family guard,
        # so no host is filtered out of the fan-out below and none is skipped.
        hosts = [Host.from_inventory(entry) for entry in inventory]
        # Gather the fact across every inventory host concurrently: gather_fact
        # fans PythonVersion.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so both SSH round-trips overlap instead
        # of running one host at a time. process runs the default
        # ``python3 -c`` snippet and returns the parsed version entry; to
        # ask a different interpreter instead, pass it along:
        # ``gather_fact(hosts, PythonVersion, "python3.12")``.
        versions = await gather_fact(hosts, PythonVersion)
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
    except (CommandError, HostConnectionError, ValueError) as exc:
        # The library reports an unreachable host or a missing interpreter
        # (the strict bare read exits 127 as CommandNotFoundError) as a
        # typed error whose message already names the host; a version the
        # interpreter printed but that parses to no major.minor.micro triple
        # is the ValueError the fact raises. Print that message -- no
        # traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: server.PythonVersion ==")
        print(json.dumps(versions[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
