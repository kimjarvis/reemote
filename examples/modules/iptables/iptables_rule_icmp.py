# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: allow ICMP/ICMPv6 with typed matchers on every inventory host.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**
(asyncssh):

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects. Every request is elevated (``sudo`` on the Ubuntu/RedHat
   hosts, ``doas`` on the sudo-less Alpine one): iptables mutations need
   CAP_NET_ADMIN, so the commands ride under root.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

ICMP is the one matcher class a firewall ruleset cannot do without --
ping, and on IPv6 the neighbour-discovery and router-advertisement types
SLAAC depends on -- and it is exactly where a naive ``-m <protocol>``
guess breaks idempotence (issue #49). ``iptables.rule`` now carries typed
ICMP matchers: ``icmp_type`` for IPv4 ``-p icmp`` and
``icmpv6_type``/``icmpv6_code`` for IPv6 ``-p ipv6-icmp``. A symbolic
type (``echo-request``) is normalized to the numeric form
``iptables-save`` prints (``8``), and the protocol match module is looked
up rather than guessed, so ``-p ipv6-icmp`` records ``-m icmp6`` -- the
rule definition read back from the fact compares equal and the operation
converges instead of re-appending on every deploy.

The script allows IPv4 ping and the IPv6 echo plus SLAAC types, each
request yielded twice: in the prepare phase (where nothing is sent) both
plan as changes, but in the apply phase the second request's fresh
per-step fact cache sees the first ``-A`` and reports the rule exists.
Adding ACCEPT rules only widens what is allowed -- it never drops the
deploy's own SSH session -- so this example is safe to run live.

The ``iptables`` binary is not present on every demo host -- the Alpine
host ships neither it nor ``ipset`` -- so ``main`` first awaits
``provision_iptables`` from the sibling ``provision_iptables.py``, which
installs the packages through the family's own manager (``apt``/``dnf``/
``apk``) and escalator idempotently before the deploy runs. The iptables
facts are exit-masked, so the prepare phase reads them cleanly either way.

No request carries a ``when`` guard: the deploy runs on every host in the
inventory -- the Alpine host, both RedHat hosts and the Ubuntu one -- so
plan and log show a line per host instead of a ``[skipped: when guard
...]`` one. Elevation is picked per family in the deploy body from the
host's static ``family`` (``is_alpine``): the Alpine demo host has no
``sudo`` binary at all, so its commands ride the driver's passwordless
``doas -n`` while the Ubuntu and RedHat hosts elevate through ``sudo`` --
the same split the ``gem`` examples use. The inventory is read from
``inventory.json`` in the current working directory; edit it there to
target your machines.

Run it with::

    uv run python examples/modules/iptables/iptables_rule_icmp.py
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

# The ICMPv6 types SLAAC and ping need, by their symbolic iptables names.
# Each normalizes to its numeric code (128..136) so the rule converges.
ICMPV6_SLAAC_TYPES = (
    "echo-request",
    "echo-reply",
    "router-solicitation",
    "router-advertisement",
    "neighbour-solicitation",
    "neighbour-advertisement",
)



def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the escalator
    choice: the Alpine demo host ships no ``sudo`` binary at all, so its
    elevated iptables commands need the driver's passwordless ``doas -n``,
    while the Ubuntu and RedHat hosts elevate through ``sudo``.
    """
    return host.family == "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Allow IPv4 ping and the IPv6 SLAAC/echo types, each twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    iptables -A needs CAP_NET_ADMIN, so every request is elevated -- with
    ``doas`` on Alpine and ``sudo`` on the other two families, read from
    the host's static ``family`` above.
    """
    doas = is_alpine(host)
    # IPv4 ping: -p icmp --icmp-type echo-request, normalized to 8.
    for _ in range(2):
        yield op(
            iptables.rule,
            name="Allow IPv4 ICMP echo-request (ping)",
            chain="INPUT",
            jump="ACCEPT",
            protocol="icmp",
            icmp_type="echo-request",
            sudo=not doas,
            doas=doas,
        )
    # IPv6: the echo plus neighbour-discovery/router types SLAAC needs.
    # -p ipv6-icmp loads the icmp6 match module, recorded so each rule
    # converges against ip6tables-save instead of re-appending.
    for icmpv6_type in ICMPV6_SLAAC_TYPES:
        for _ in range(2):
            yield op(
                iptables.rule,
                name=f"Allow IPv6 ICMPv6 {icmpv6_type}",
                chain="INPUT",
                jump="ACCEPT",
                version=6,
                protocol="ipv6-icmp",
                icmpv6_type=icmpv6_type,
                sudo=not doas,
                doas=doas,
            )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install iptables on every host of the three families before the
        # deploy below reads or mutates firewall state, so the example runs
        # even on a host that never shipped the tools (see
        # provision_iptables.py).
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
