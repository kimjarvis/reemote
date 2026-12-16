# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: wait for hosts to become reachable with ``WaitForConnection``.

This is a *usage* example, not part of the library. It demonstrates
``WaitForConnection`` -- the action that waits for SSH connections to be
(re-)established, driven through ``gather_action`` exactly like ``Shell``:

1. Build the stand-in fleet, one host per family, carrying the ``tags``
   classifier the fan-out selects on. An action has no ``when``
   meta-parameter, so the family spread lives in the host list itself rather
   than in a guard -- every family is waited for, and the ``tags=`` keyword
   then demonstrates the fan-out's own native selection.
2. ``gather_action(hosts, WaitForConnection, timeout=..., retry=...,
   tags=...)`` waits for every SELECTED host concurrently. Each host is
   polled -- a connect attempt, retried every ``retry`` seconds -- until it
   succeeds or its ``timeout`` (seconds) is exhausted.
3. The awaited call is the barrier: it returns only once every selected host
   has connected, mapping ``host.name`` to ``None`` (the key's presence is
   the success signal -- no command is run). A host that never comes back
   raises the fatal ``ConnectionTimeoutError``, aggregated across hosts, and
   the script shows that path too.

The purpose is the reboot sequence between deploys::

    from reemote import (
        Host, Shell, WaitForConnection, gather_action, run,
    )

    # Deploy 1: configure the hosts (kernel args, packages, ...).
    plans, report, hosts = await run(INVENTORY, configure)

    # Reboot them with a Shell action -- immediate, outside any deploy.
    await gather_action(hosts, Shell, command="reboot", sudo=True)

    # Wait for every host to accept SSH again before continuing. The wait
    # discards the stale pre-reboot connections and retries until each host
    # is back; a host still down after `timeout` seconds aborts the script
    # with ConnectionTimeoutError rather than letting deploy 2 proceed. All
    # three families are waited for: the action opens a transport, so there is
    # nothing family-specific about it.
    hosts = [Host.from_inventory(entry) for entry in INVENTORY]
    await gather_action(hosts, WaitForConnection, timeout=300, retry=5)

    # Deploy 2: the hosts are reachable again, so this is safe to start.
    plans, report, hosts = await run(INVENTORY, finish)

This script contacts NO real host: rebooting the shared demo machines is not
something an example should do, and the wait needs so little of a transport
that the whole cycle can be shown in memory. ``WaitForConnection.process``
touches exactly two seams -- ``aclose`` to discard the stale pre-reboot
connection, then ``connect`` as the attempt itself, retried until it stops
raising -- and ``gather_action`` reads only ``name`` and ``tags``. So
``RebootingHost`` below subclasses ``Host`` and overrides ``connect`` to fail a
fixed number of times and then succeed: one host is already up, two are still
booting when the wait starts, and a fourth never comes back. The inherited
``aclose`` is already the right behaviour for a host that never connected, and
the stand-ins carry a TEST-NET address so nothing routable is named even by
accident.

Run it with::

    uv run python examples/core/actions/action_wait_for_connection.py
"""

import asyncio
import math
import sys
from typing import Any

from reemote import (
    ConnectionTimeoutError,
    Host,
    HostConnectionError,
    WaitForConnection,
    gather_action,
)

# A TEST-NET-1 address (RFC 5737): guaranteed unroutable, so a stand-in carries
# a real-looking connection mapping without naming any machine. The address is
# never resolved here -- ``connect`` below is overridden -- and the same
# reservation is what makes the never-comes-back host fail honestly however it
# is reached.
TEST_NET_ADDRESS = "192.0.2.1"

# The synthetic fleet: one stand-in per family plus a host the wait cannot
# recover, built here rather than read from ``inventory.json`` because nothing
# in the demonstration may contact a real machine. ``down_attempts`` is how
# many connect tries the host loses before it is back; ``math.inf`` never
# returns, and the ``db`` tag keeps it out of the successful wait so the
# timeout path stays a separate demonstration.
FLEET = (
    {"host": "ubuntu-1", "family": "Ubuntu", "down_attempts": 2, "tags": ("web",)},
    {"host": "redhat-1", "family": "RedHat", "down_attempts": 0, "tags": ("web",)},
    {"host": "alpine-1", "family": "Alpine", "down_attempts": 1, "tags": ("web",)},
    {"host": "dead-1", "family": "Ubuntu", "down_attempts": math.inf, "tags": ("db",)},
)


class RebootingHost(Host):
    """A stand-in whose SSH handshake fails a fixed number of times, then succeeds.

    Overriding ``connect`` is the whole fake: it is the only seam
    ``WaitForConnection`` uses to decide whether a host is back. ``down_attempts``
    counts the lost tries -- ``0`` is a host that never went down and connects at
    the first attempt, ``math.inf`` is one still powered off when the wait gives
    up. ``Host.aclose`` is inherited rather than overridden, because with no
    cached connection it simply returns.
    """

    def __init__(
        self,
        name: str,
        family: str,
        *,
        down_attempts: float = 0,
        tags: tuple[str, ...] = (),
    ) -> None:
        super().__init__(
            name=name,
            family=family,
            connection={"address": TEST_NET_ADDRESS, "known_hosts": None},
            tags=list(tags),
        )
        self.down_attempts = down_attempts
        self.attempts = 0

    async def connect(self) -> Any:
        """Fail the first ``down_attempts`` tries, then report the host as back."""
        self.attempts += 1
        if self.attempts <= self.down_attempts:
            raise HostConnectionError(
                [(self.name, TEST_NET_ADDRESS, OSError("no route to host"))]
            )
        # The real seam returns the asyncssh connection; the action ignores the
        # value entirely -- only the absence of an error is the success signal.
        return object()


async def main() -> None:
    hosts = [
        RebootingHost(
            entry["host"],
            entry["family"],
            down_attempts=entry["down_attempts"],
            tags=entry["tags"],
        )
        for entry in FLEET
    ]

    print("== Stand-in fleet (no real host is contacted) ==")
    for host in hosts:
        down = "never" if host.down_attempts == math.inf else int(host.down_attempts)
        print(f"{host.name} ({host.family}, tags={','.join(host.tags)}): down {down}")

    try:
        # Wait for the web-tagged hosts of every family. The await is the
        # barrier -- every one of them is reachable before the next line runs,
        # which is exactly the guarantee the next deploy needs after a reboot.
        # The Ubuntu and Alpine hosts lose two tries and one before they come
        # back, so their attempt counts show the retry loop rather than an
        # overnight success; ``retry`` is short only to keep the demo quick.
        connected = await gather_action(
            hosts,
            WaitForConnection,
            timeout=5,
            retry=0.05,
            tags=("web",),
        )
    except (HostConnectionError, ConnectionTimeoutError) as exc:
        # A library-level failure is a typed error naming the host(s). Print
        # it -- no traceback -- and exit non-zero. In the reboot sequence this
        # is the fatal path: a host that never came back aborts the script.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    print("\n== wait for the web-tagged hosts (every family came back) ==")
    by_name = {host.name: host for host in hosts}
    for name in connected:
        print(f"{name}: connected after {by_name[name].attempts} attempt(s)")
    print("== dead-1 skipped: tags=('web',) never selects the db host ==")

    # The timeout path: a host that never becomes reachable. Each attempt is
    # bounded by the remaining timeout, so even a hanging handshake cannot
    # outlive the 1-second budget; the retry period spaces the attempts.
    print("\n== wait for an unreachable host (expected timeout) ==")
    dead = [host for host in hosts if "web" not in host.tags]
    try:
        await gather_action(dead, WaitForConnection, timeout=1, retry=0.1)
    except ConnectionTimeoutError as exc:
        # The expected outcome of this demonstration, so the script still
        # exits 0. A real script would let this abort the run (SystemExit(1)).
        print(f"fatal, as designed: {exc}")
    else:
        print("ERROR: the unreachable host unexpectedly connected", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
