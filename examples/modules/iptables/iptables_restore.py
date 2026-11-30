# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: atomically restore an uploaded rule snapshot on every inventory host.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**
(asyncssh):

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects: first ``files.put`` uploads the snapshot (unprivileged scp
   into ``/tmp``), then ``iptables.restore`` loads it elevated (``sudo``
   on the Ubuntu/RedHat hosts, ``doas`` on the sudo-less Alpine one).
3. Run the prepare phase to get a plan, and the apply phase to execute it.

``iptables.restore`` is the atomic bulk-apply surface: iptables-restore
applies the whole file or fails without partial state -- the resolution
of the ``bulk_rule(rules=[...])`` proposal, which cannot exist because
``op()`` arguments must be hashable. The path is HOST-side (reemote
transfers are IO-only), so a controller-side snapshot rides ``files.put``
first: the source here is a module-level ``io.BytesIO``, seekable and
identity-stable across phases (a fresh stream inside the generator would
trip the determinism guard). The restore is idempotent on the
``IptablesPersistence`` fact: when the file already reproduces the live
rules, loading it changes nothing and is skipped.

**This example is compile-checked by the test suite, not executed
against the shared demo hosts**: a restore with the default
``noflush=False`` replaces the entire live rule set. The snapshot below
keeps INPUT's policy ACCEPT and an explicit SSH ACCEPT rule so a real
run could not lock the deploy out, but replacing a production firewall
is always an operator decision.

The deploy yields the restore twice. In the prepare phase the snapshot
file does not exist yet (the put has not run), so both restores plan as
changes; in the apply phase the first restore loads the uploaded file
and the second's fresh per-step fact cache sees live rules matching it
and reports no change.

The ``iptables`` binary is not present on every demo host -- the Alpine
host ships neither it nor ``ipset`` -- so ``main`` first awaits
``provision_iptables`` from the sibling ``provision_iptables.py``, which
installs the packages through the family's own manager (``apt``/``dnf``/
``apk``) and escalator idempotently; the ``IptablesPersistence`` fact is
exit-masked, so prepare reads it cleanly and the restore rides the freshly
installed ``iptables-restore``.

No request carries a ``when`` guard: the deploy would run on every host in
the inventory -- the Alpine host, both RedHat hosts and the Ubuntu one --
so plan and log show a line per host instead of a ``[skipped: when guard
...]`` one. Elevation is picked per family in the deploy body from the
host's static ``family`` (``is_alpine``): the Alpine demo host has no
``sudo`` binary at all, so its restores ride the driver's passwordless
``doas -n`` while the Ubuntu and RedHat hosts elevate through ``sudo`` --
the same split the ``gem`` examples use. The inventory is read from
``inventory.json`` in the current working directory; edit it there to
target your machines.

Run it with::

    uv run python examples/modules/iptables/iptables_restore.py
"""

import asyncio
import io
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
    files,
    format_log,
    format_plan,
    iptables,
    op,
    run,
    validate_inventory,
)

# The snapshot in iptables-restore format, created once on the control
# machine: the same BytesIO object is passed to the put in every phase
# (OperationRequest compares streams by identity). The rule set keeps
# INPUT permissive and SSH explicitly allowed.
RULES_V4 = io.BytesIO(
    b"*filter\n"
    b":INPUT ACCEPT [0:0]\n"
    b":FORWARD ACCEPT [0:0]\n"
    b":OUTPUT ACCEPT [0:0]\n"
    b"-A INPUT -p tcp -m tcp --dport 22 -j ACCEPT\n"
    b"COMMIT\n"
)

# The host-side snapshot path: under /tmp, writable by whatever account
# the inventory logs in as, so the unprivileged scp transfer can write it;
# iptables-restore then reads it elevated through the sh -c wrapper.
REMOTE_RULES = "/tmp/reemote-rules.v4"

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_iptables`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_iptables import provision_iptables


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
    """Upload the snapshot, then restore it twice.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).

    The put is an unprivileged transfer (sudo/su do not apply to
    transfers); the restores need CAP_NET_ADMIN and are elevated --
    ``doas`` on Alpine, ``sudo`` otherwise, read from the host's static
    ``family`` above.
    """
    doas = is_alpine(host)
    yield op(
        files.put,
        name="Upload the rule snapshot",
        src=RULES_V4,
        dest=REMOTE_RULES,
    )
    yield op(
        iptables.restore,
        name="Restore the rule snapshot",
        path=REMOTE_RULES,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        iptables.restore,
        name="Restore the rule snapshot (again)",
        path=REMOTE_RULES,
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
        # so the plan reflects each host's real pre-deployment state; no content
        # is transferred and no command that mutates a host is sent.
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