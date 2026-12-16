# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``server.Port`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/server/server_mounts.py``, it reads a single **fact**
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
4. Gather ``Port`` on every inventory host at once with the driver's ``gather_fact``
   helper -- it fans the fact's ``process`` coroutine out across the
   inventory with ``asyncio.gather`` and returns a host-name-keyed mapping
   -- then print each host's record with ``json.dumps(..., indent=2)``.

``Port`` mirrors the baseline's ``server.Port``: it prefers ``ss`` and falls
back to ``netstat`` when the ``Which`` fact reports no ``ss``, filters the
listing down to one port and returns a ``PortInfo`` record -- ``listening``,
``process`` and ``pid``.
``listening`` is decided by any socket row that survives the filter, while
the owner pair is best-effort: an unprivileged read sees the socket but not
the process behind it, so ``process``/``pid`` come back ``None`` even though
the port is plainly up. That distinction is the reason reemote answers with
a record rather than with the baseline's ``(process, pid)`` tuple, and the reason
``server.wait`` polls ``listening`` alone.

The port and protocol are passed to ``gather_fact`` as fact arguments,
forwarded to ``process`` verbatim; a port outside 1-65535 or an unknown
protocol is rejected with ``ValueError`` before anything is sent. This
example reads port 80 (usually up on a web server), port 53 over ``udp``
(the second protocol family the fact supports) and port 8765 (nothing
listens, so the record answers ``listening=False``) to show all three
outcomes.

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/server_port.py --inventory inventory.json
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
    Port,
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
        # fans Port.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so both SSH round-trips overlap instead of
        # running one host at a time. The 80 is forwarded to process as the
        # port argument; process picks ss (or netstat when the Which fact finds
        # no ss), then greps that tool's output for the port.
        http = await gather_fact(hosts, Port, 80)
        # A second protocol family: the "udp" argument selects the -lu/-up
        # variant of the listing, and the fact argument order is
        # ``process(host, port, protocol)``.
        dns = await gather_fact(hosts, Port, 53, "udp")
        # A port nothing listens on: the listing matches no row, which reads
        # as listening=False rather than as an error or an empty answer.
        closed = await gather_fact(hosts, Port, 8765)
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
        # typed error whose message already names the host. Print that message
        # -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: server.Port ==")
        print(
            json.dumps(
                {
                    "tcp/80": http[host.name],
                    "udp/53": dns[host.name],
                    "tcp/8765": closed[host.name],
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
