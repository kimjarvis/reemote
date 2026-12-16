# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``server.HttpEndpoint`` fact on real hosts of every family.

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
3. Gather ``HttpEndpoint`` on **every** inventory host -- the read needs no
   ``when`` guard. ``gather_fact`` takes no ``when`` parameter of its own, so a
   predicate could only ever have narrowed the host list before the fan-out;
   with nothing to exclude, every materialized host is connected and gathered.
   Hosts in the ``"Alpine"``, ``"Ubuntu"`` and ``"RedHat"`` families all answer
   the same command, and no name appears on a ``== Skipped ... ==`` line.
4. Print each host's record with ``json.dumps(..., indent=2)``.

``HttpEndpoint`` runs ``curl -s -w '\\n%{http_code}' <url>`` **on the host**
and returns an ``HttpEndpointInfo`` record: the response ``status`` code (or
``None`` when the endpoint could not be reached -- curl prints its ``000``
write-out for a refused connection or failed transfer) and the response
``body`` as text. Running curl on the target keeps a ``localhost`` URL meaning
the target's own loopback, which is what a readiness check for a daemon on
that host needs; the controller does not need a route to it.

The URL is validated up front and must start with ``http://`` or ``https://``:
a poll must never reach a ``file://`` or another local scheme through the
host's curl. A non-2xx response is not an error here -- the status code is the
answer, so ``403`` and ``404`` are observable records rather than exceptions.
Only a missing ``curl`` raises ``CommandNotFoundError``.

This example probes two endpoints. ``http://localhost/`` is the page the
family's web server serves once started (the ``nginx``/``httpd`` packages
provisioned by ``provision_server.py``); while the service is stopped the
record reports ``status: None`` with an empty body, which is the same answer
an unreachable endpoint gives. ``http://127.0.0.1:8765/`` points at a port
nothing listens on, so it always shows the unreachable form. The example also
evaluates ``EndpointReady`` -- the frozen readiness predicate
``server.wait_url`` builds from its arguments -- against the first record, so
the raw fact and the predicate that decides readiness from it are shown side
by side.

**Prerequisite.** This example assumes the supporting software is already
present: run the standalone ``provision_server.py --inventory inventory.json
--present True`` first so ``curl`` is installed on every host. It does not
provision anything itself, and it makes no host changes (no ``--check``).

Every host's connection is closed with ``aclose`` once the facts are gathered.
``gather_fact`` and ``process`` are coroutines, so ``main`` is async and driven
by ``asyncio.run``.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/server_http_endpoint.py --inventory inventory.json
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

# The web server's page once it runs, and a port nothing listens on. Both are
# host-local URLs, so the target's own loopback answers each one.
WEB_URL = "http://localhost/"
CLOSED_URL = "http://127.0.0.1:8765/"

# The readiness predicate server.wait_url builds: any HTTP answer in these
# codes counts as ready, while an unreachable endpoint reports None and is not.
READY = server.EndpointReady(statuses=(200, 403, 404))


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
        # fans HttpEndpoint.process out with asyncio.gather and returns a
        # host-name-keyed mapping, so every SSH round-trip overlaps instead of
        # running one host at a time. The URL is forwarded to process as the
        # url argument; process runs the host's curl and parses the status
        # code and body out of its output.
        web = await gather_fact(hosts, server.HttpEndpoint, WEB_URL)
        # A closed port: curl reaches nothing, so the record reports status
        # None with an empty body rather than raising or timing out.
        closed = await gather_fact(hosts, server.HttpEndpoint, CLOSED_URL)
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
        # The library reports an unreachable host, a missing curl
        # (CommandNotFoundError, a CommandError subclass) or a failed fact
        # command as a typed error whose message already names the host. Print
        # that message -- no traceback -- and exit non-zero so the failure
        # stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: server.HttpEndpoint ==")
        print(
            json.dumps(
                {
                    "web": web[host.name],
                    "web_ready": READY(web[host.name]),
                    "closed": closed[host.name],
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
