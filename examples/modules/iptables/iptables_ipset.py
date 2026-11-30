# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: manage an ipset blacklist on real Ubuntu and RedHat hosts.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**
(asyncssh):

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects. Every request is elevated (``sudo`` -- both target families ship
   it) and carries the ``is_iptables_host`` ``when`` guard: ipset
   mutations need CAP_NET_ADMIN, so the commands ride under root.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

``iptables.ipset`` manages the performance companion to iptables rules:
one ``-m set --match-set`` rule (``iptables.rule``'s ``match_set``
argument) replaces thousands of per-address rules. It is idempotent on
the ``IpSets`` fact: a missing set is created with the requested type
(``-exist`` tolerates a stale fact read), missing entries are added in
sorted order, and an existing set of a *different* type raises
``ValueError`` rather than silently recreating it. Membership is
additive -- entries not listed are left alone; ``present=False`` with
entries removes just those, and with no entries destroys the whole set.
Tuple arguments (not lists) keep every request hashable.

Creating a set changes no packet flow until a rule references it, and
the members here are documentation addresses (RFC 5737 TEST-NET-2/3),
so this example is safe to run against a live host.

The deploy yields the same request twice: in the prepare phase (where
nothing is sent) both plan as changes, but in the apply phase the second
request's fresh per-step fact cache sees the created set and both
entries, and reports everything already present.

The ``iptables``/``ipset`` binaries are not present on every target host --
the Ubuntu host lacks ``ipset`` -- so ``main`` first awaits
``provision_iptables`` from the sibling ``provision_iptables.py``, which
installs the two packages through the family's own manager (``apt``/``dnf``)
under ``sudo``, idempotently, before the deploy runs. The ipset fact is
exit-masked, so the prepare phase reads it cleanly either way.

Every request carries the same ``when`` guard, ``is_iptables_host``: the
deploy runs on the Ubuntu and RedHat hosts, while the Alpine host has no
netfilter and reports a ``[skipped: when guard is_iptables_host]`` line
per request instead -- its plan and log rows stay in lockstep with the
elevated ``sudo`` the Ubuntu and RedHat hosts use. The inventory is read
from ``inventory.json`` in the current working directory; edit it there to
target your machines.

Run it with::

    uv run python examples/modules/iptables/iptables_ipset.py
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
    iptables,
    op,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_iptables`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_iptables import provision_iptables


def is_iptables_host(host: Host) -> bool:
    """``when`` guard: the host is in the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The iptables
    module drives the netfilter ``iptables``/``ipset`` clients; the
    ``"Alpine"`` family has no netfilter and is skipped on purpose.
    """
    return host.family in ("Ubuntu", "RedHat")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the blacklist set and its two members twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    ipset create/add need CAP_NET_ADMIN, so every request is flagged
    ``sudo=True`` and carries ``when=is_iptables_host`` -- Alpine's kernel
    has no netfilter for the commands to talk to.
    """
    yield op(
        iptables.ipset,
        name="Ensure the blacklist ipset and its entries",
        set_name="blacklist",
        set_type="hash:ip",
        entries=("192.0.2.10", "198.51.100.23"),
        sudo=True,
        when=is_iptables_host,
    )
    yield op(
        iptables.ipset,
        name="Ensure the blacklist ipset and its entries (again)",
        set_name="blacklist",
        set_type="hash:ip",
        entries=("192.0.2.10", "198.51.100.23"),
        sudo=True,
        when=is_iptables_host,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install iptables/ipset on the Ubuntu and RedHat hosts before the
        # deploy below reads or mutates firewall state, so the example
        # runs even on a host that never shipped the tools (the helper
        # contacts no Alpine host; see provision_iptables.py).
        print("\n== Provisioning iptables (provision_iptables.py) ==")
        await provision_iptables(inventory)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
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