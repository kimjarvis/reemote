# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install snap packages by name with channel idempotence.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from ``inventory.json`` in the current working directory -- an
   inventory is just a list of dictionaries, each holding a host's name plus its SSH
   ``connection`` information (address, username and client key), which is exactly what
   JSON expresses -- and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` naming the offending entry before any
   host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes. The inventory is read from
``inventory.json`` in the current working directory; edit it there to target your
machines.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``snap.package`` installs (or with ``present=False`` removes) snaps by name,
or moves an installed snap between tracking ``channel``s -- here one store
snap, the kind of baseline tooling a deploy ensures on a machine. It reads
the ``SnapPackage`` fact once per requested name: ``None`` means not
installed (so ``present=True`` installs it), while an installed snap tracked
on a different ``channel`` yields a ``snap refresh --channel=`` switch (snap
has no separate ``switch`` verb). An installed snap already on the requested
channel is a no-op, so re-running converges. ``channel`` defaults to
``latest/stable``; ``classic=True`` would add snap's ``--classic``
confinement flag to installs only (the shape most non-store snaps need).
the baseline's ``requires_command`` gating on ``snap`` is deliberately dropped,
matching the fact: the guarded command reads an absent package as ``None``
rather than failing.

The script yields the *same* install request twice to show that idempotence
across the two phases: the prepare phase plans both as changes (nothing is
installed yet, so both compare against the same pre-deployment state), while
the apply phase installs on the first and reports the second as a no-op,
because the fresh per-step fact cache now sees the snap the first step
installed.

Installing a snap writes system state, so the requests are flagged
``sudo=True`` and the driver elevates their commands (both demo families this
example runs on carry passwordless ``sudo`` -- Ubuntu by default, the
Enterprise Linux hosts the same way).

Every request also carries ``when=is_ubuntu_or_redhat``, the declarative eligibility
guard (see ``examples/demonstrations/composition/composed_when_guard.py``). Two rules
make it deterministic: the predicate reads only **static** inventory data --
``host.family``, set by the ``"family"`` key of the inventory entry -- never a mutable
fact, and it is a stable module-level function, so the prepare and apply phases reach
the same skip decision. ``when`` is a meta-parameter like ``sudo``: captured on the
request, never forwarded to the operation, and skipped by the *driver*, so every host
keeps the identical two-request schedule (no ``if`` in the deploy body) and each
request still consumes its lockstep slot. On a host the guard rejects, the plan and
the run log render the step as ``[skipped: when guard is_ubuntu_or_redhat]`` and none
of its commands -- nor the ``SnapPackage`` fact behind it -- is materialized at all,
which is exactly why a snap operation must be guarded rather than run blind on a host
without ``snap``. The shared ``inventory.json`` in the current working directory holds
one host in the ``"Ubuntu"`` family and two in the ``"RedHat"`` family alongside one
in ``"Alpine"``, so the run installs on those three and visibly skips the Alpine one.

Enterprise Linux ships no snap client, so the example provisions it itself before
deploying: ``main`` first awaits ``provision_snap`` from the sibling
``provision_snap.py``, which installs the EPEL ``snapd`` RPM with ``dnf.packages`` and
then enables ``snapd.service``/``snapd.socket`` and links ``/snap`` -- the two things
that RPM leaves to the operator. The Ubuntu half is absent from the helper because
Ubuntu ships snapd in its base image, and the Alpine family is skipped by the guard
above, so no host is contacted by a step it does not need.

Because installing a snap mutates shared system state on the demo hosts, this
script is shipped verified (compile-checked and exercised end to end against
``SimulatedHost`` in the pytest suite), not by being run against that shared
inventory.

Run it with::

    uv run python examples/modules/snap/snap_package.py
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
    format_log,
    format_plan,
    op,
    run,
    snap,
    validate_inventory,
)

# The snap provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_snap`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_snap import provision_snap

# The snaps to ensure, as a tuple -- OperationRequest kwargs must stay
# hashable. Shared by both requests below so they carry identical operation
# kwargs (only the log ``name`` differs).
BASELINE_SNAPS = ("vlc",)



def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. snap is what the guard is for: Ubuntu ships the
    client and ``provision_snap.py`` installs it on the RedHat hosts, while on
    the Alpine host outside both families every request below would fail on a
    missing ``snap`` binary, so the driver skips them all instead.
    """
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install baseline snaps -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError),
    and identical on every host: eligibility is expressed with the
    ``when=is_ubuntu_or_redhat`` guard each request carries, not with an
    ``if``.
    The first request installs whatever is missing; the second carries the
    same arguments and is a guaranteed no-op in the apply phase, because the
    first install is already visible through the fresh per-step fact cache.

    Installing a snap writes system state, so both requests are flagged
    ``sudo=True`` and the driver elevates their commands over SSH.
    """
    yield op(
        snap.package,
        name="Install baseline snaps",
        packages=BASELINE_SNAPS,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        snap.package,
        name="Re-install baseline snaps (no-op)",
        packages=BASELINE_SNAPS,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install and start snapd on the RedHat hosts before anything below
        # reads or installs a snap, so the example runs even on a host where
        # the client was never installed (see provision_snap.py).
        print("\n== Provisioning snap (provision_snap.py) ==")
        await provision_snap(inventory)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent. A request the ``when`` guard rejects is
        # planned as [skipped: when guard is_ubuntu_or_redhat] without
        # materializing it, so its fact is not read on that host either.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts over SSH.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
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
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
