# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: persist the live iptables rules to disk on real Ubuntu and RedHat hosts.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport**
(asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which is
   exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects. Every request is elevated (``sudo`` -- both target families ship
   it) and carries the ``is_iptables_host`` ``when`` guard: writing under
   ``/etc`` needs root, and the descriptor wraps the redirect in
   ``sh -c`` so the elevation covers the write (a bare
   ``sudo iptables-save > /etc/...`` would open the redirect as the
   login user).
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan and makes no host changes).

``iptables.save`` is idempotent on the ``IptablesPersistence`` fact: it
compares the live ``iptables-save`` output against the snapshot file
with comment lines stripped (the save header's timestamp changes every
run, so raw equality would always drift) and writes only when they
differ. The default path is ``/etc/iptables/rules.v4`` -- the
iptables-persistent location, so a host running
netfilter-persistent reloads exactly these rules at boot. Pass
``path=...`` for another snapshot file, ``version=6`` for the IPv6
family (default ``rules.v6``). Reloading at boot is the distro service's
job, not this operation's; uploading a snapshot *from* the controller is
``files.put`` + ``iptables.restore`` (see ``iptables_restore.py``).

Note the save overwrites the snapshot with whatever is live *now* --
run it after the rule operations that should survive the reboot, as the
last step of a firewall deploy.

The deploy yields the same save request twice: in the prepare phase
(where nothing is sent) both plan as changes, but in the apply phase the
second request's fresh per-step fact cache sees the first write and
reports the rules already match the file.

This example assumes iptables and ipset are already provisioned on every target
host: run the standalone ``provision_iptables.py --inventory inventory.json
--present True`` first. This example does not provision iptables itself. It
makes its own host changes and undoes them: the cleanup deploy removes the
persisted snapshot file with ``files.file present=False`` in a ``finally``, so
the host is left without the snapshot it wrote. The snapshot's parent
directory is left in place -- it may pre-exist or hold other files. A cleanup
failure is printed on its own and never masks the deploy's error.

``iptables.save`` redirects into the snapshot but does not create a missing
parent directory, so the deploy picks the path per family --
``/etc/sysconfig/iptables`` on RedHat (whose parent ships with the distro),
``/etc/iptables/rules.v4`` on Ubuntu -- and precedes each save with an
idempotent ``files.directory`` op that creates that snapshot directory when
the family does not already carry it.

Every request carries the same ``when`` guard, ``is_iptables_host``: the
deploy runs on the Ubuntu and RedHat hosts, while the Alpine host has no
netfilter and reports a ``[skipped: when guard is_iptables_host]`` line
per request instead -- its plan and log rows stay in lockstep with the
elevated ``sudo`` the Ubuntu and RedHat hosts use. The inventory is read from
the file named by ``--inventory`` (e.g. ``inventory.json``); edit it to
target your machines.

Run it with::

    uv run python examples/modules/iptables/iptables_save.py --inventory inventory.json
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
    files,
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
from provision_iptables import inventory_parser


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
    """Save the live rules to the family's snapshot path twice.

    The only branch reads the host's static ``family`` (never a mutable
    fact), so prepare and apply compute the same snapshot path and the
    request sequence stays identical across the two phases -- a branch on
    a fact would raise DeterminismError.

    The write lands under ``/etc``, so every request is flagged
    ``sudo=True`` -- and the sh -c-wrapped redirect rides under root --
    while ``when=is_iptables_host`` keeps the whole deploy off the Alpine
    host, whose kernel has no netfilter.
    """
    if host.family == "RedHat":
        path = "/etc/sysconfig/iptables"
        parent = "/etc/sysconfig"
    else:
        path = "/etc/iptables/rules.v4"
        parent = "/etc/iptables"
    yield op(
        files.directory,
        name="Ensure the snapshot directory exists",
        path=parent,
        sudo=True,
        when=is_iptables_host,
    )
    yield op(
        iptables.save,
        name="Persist the live iptables rules",
        path=path,
        sudo=True,
        when=is_iptables_host,
    )
    yield op(
        iptables.save,
        name="Persist the live iptables rules (again)",
        path=path,
        sudo=True,
        when=is_iptables_host,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the persisted snapshot file again.

    The family branch reads only the static ``host.family`` -- the same path
    :func:`deploy` writes -- and removes the file with ``files.file
    present=False``; an absent file is a no-op, so the shared host is left as
    found even if the deploy never wrote it. The parent directory is left in
    place: it may pre-exist or hold other files.
    """
    if host.family == "RedHat":
        path = "/etc/sysconfig/iptables"
    else:
        path = "/etc/iptables/rules.v4"
    yield op(
        files.file,
        name="Remove the persisted iptables snapshot",
        path=path,
        present=False,
        sudo=True,
        when=is_iptables_host,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Undo this example's host changes whatever happened above (see
            # cleanup()). A cleanup failure must not replace the deploy's own
            # error: print it and exit non-zero only when the deploy itself
            # succeeded.
            print("\n== Cleanup pass (undo the example) ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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