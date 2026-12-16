# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``server.TcpEndpoint`` fact on real hosts of every family.

This is a *usage* example, not part of the library. Like
``examples/modules/server/server_port.py``, it reads a single **fact**
directly over the *real SSH transport* (asyncssh) instead of driving the
two-phase execution model:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and parse
   it as JSON -- an inventory is just a list of dictionaries, which is exactly
   what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory. Each ``Host`` lazily opens an asyncssh
   connection from its ``connection`` data when a fact is gathered.
3. Gather ``TcpEndpoint`` on **every** inventory host -- the read needs no
   ``when`` guard. ``gather_fact`` takes no ``when`` parameter of its own, so a
   predicate could only ever have narrowed the host list before the fan-out;
   with nothing to exclude, every materialized host is connected and gathered.
   Hosts in the ``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"`` families all answer
   the same probe, and no name appears on a ``== Skipped ... ==`` line.
4. Print each host's record with ``json.dumps(..., indent=2)``.

``TcpEndpoint`` asks whether a TCP connect **from the host** to
``address:port`` succeeds, and returns a ``TcpEndpointInfo`` record whose
``reachable`` flag is that answer. Running the probe on the target keeps an
address in its role's meaning -- a LAN address, a hostname or a peer node --
so an endpoint the controller has no route to is still probeable. The fact
prefers bash's ``</dev/tcp/<address>/<port>`` redirection and falls back to
``nc -z`` on a host without bash (the Alpine demo image); a host with neither
tool raises ``CommandNotFoundError`` rather than reporting an endpoint that
never opens. Because the bash probe needs the address inside a quoted
command and the ``nc`` probe passes it as an argument, the address is
validated up front as a hostname or IP literal, and the port as 1-65535, on
both transports.

A refused connection, a timeout and an unresolvable name all collapse into
``reachable=False``; only a missing probe tool is an error rather than an
answer. This example probes two endpoints on loopback: port 22, where the
host's own SSH daemon listens (reachable), and port 8765, where nothing
listens (not reachable). It also evaluates ``is_reachable`` -- the module-level
predicate ``server.wait(host=...)`` polls -- against each record, so the raw
fact and the predicate that decides it are shown side by side.

**Prerequisite.** This example assumes the supporting software is already
present: run the standalone ``provision_server.py --inventory inventory.json
--present True`` first. The probe tool itself (bash on the systemd hosts, the
base image's ``nc`` on Alpine) is part of the image, and the example makes no
host changes (no ``--check``).

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/server_tcp_endpoint.py --inventory inventory.json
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
    gather_fact,
    server,
    validate_inventory,
)

# The shared provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_server`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_server import inventory_parser

# The address both probes use: the target's own loopback. Port 22 is where its
# SSH daemon listens; port 8765 has no listener.
PROBE_ADDRESS = "127.0.0.1"
OPEN_PORT = 22
CLOSED_PORT = 8765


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
        # fans TcpEndpoint.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so every SSH round-trip overlaps instead of
        # running one host at a time. The address and port are forwarded to
        # process positionally; process picks bash or nc through the Which
        # fact, runs the probe on the host and parses the open/closed answer.
        open_endpoint = await gather_fact(
            hosts, server.TcpEndpoint, PROBE_ADDRESS, OPEN_PORT
        )
        # An endpoint nothing listens on: the connect fails, which reads as
        # reachable=False rather than as an error.
        closed_endpoint = await gather_fact(
            hosts, server.TcpEndpoint, PROBE_ADDRESS, CLOSED_PORT
        )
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
        # typed error whose message already names the host; a host with neither
        # bash nor nc raises CommandNotFoundError (a CommandError subclass)
        # instead of answering "not reachable". Print the message -- no
        # traceback -- and exit non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: server.TcpEndpoint ==")
        print(
            json.dumps(
                {
                    "open": open_endpoint[host.name],
                    "open_reachable": server.is_reachable(open_endpoint[host.name]),
                    "closed": closed_endpoint[host.name],
                    "closed_reachable": server.is_reachable(
                        closed_endpoint[host.name]
                    ),
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
