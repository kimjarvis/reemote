# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: pin the docker and lusers group ids on real hosts of every family.

This is a *usage* example, not part of the library. It shows reemote's
``server.group`` operation, baseline ``server.group`` parity for adding
and removing system groups extended with the Ansible ``group`` module's
``gid`` reconciliation (issue #62): the deploy creates the ``docker``
group (the baseline's documented example), a ``lusers`` system group with
a fixed gid, and pins the ``developers`` group to a specific gid, all
elevated because ``groupadd``/``groupmod`` need root.

The operation is idempotent: it reads the ``Groups`` fact (the group names
in ``/etc/group``) and yields a ``groupadd`` only where the group is
absent, so a host that already has ``docker`` plans no change and a second
run is a no-op everywhere. ``system=True`` renders ``groupadd -r`` and
``gid=1500`` renders ``--gid 1500``; ``system`` only applies at creation,
but ``gid`` now reconciles too -- when the group is already present, the
``GroupDetails`` fact supplies its current numeric id, and a different,
known one is repaired with a ``groupmod -g`` rather than left drifted. An
unknown current gid (a malformed ``/etc/group`` row) is left alone rather
than guessed at, so the reconciliation never plans a change it cannot
justify; note that repairing a gid does not ``chown`` files still owned by
the old numeric id, the same limitation Ansible's ``group`` module has.
Removing a group is the mirror image: ``present=False`` yields
``groupdel`` only when the group is present.

Every failure mode of the run -- an unreachable host, a rejected elevation,
or a ``groupadd`` that exits non-zero (a gid already taken, for instance) --
reaches ``main`` as a typed error whose message already names the host, so
``main`` catches them and prints one line each instead of a traceback.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``): each plain ``Host``
lazily opens an asyncssh connection, reads ``/etc/group`` for real, and runs
``groupadd`` under sudo where needed.

No request carries a ``when`` guard: the state this operation manages exists
on every Linux distribution, so the deploy runs on the ``"Alpine"``,
``"Ubuntu"`` and ``"RedHat"`` hosts alike and no step renders as
``[skipped: when guard ...]`` in its lockstep slot. What does differ by family
is the escalator: ``is_alpine`` reads the static ``host.family`` and each
request passes ``sudo=not doas, doas=doas``, because the Alpine demo host
ships no ``sudo`` binary at all and its elevated commands have to ride the
driver's passwordless ``doas -n``. The command *backend* is named the same
static way (``busybox_accounts``) rather than left to the operation's own
probe: the probe resolves the ``addgroup`` applet to the busybox binary, so it
would answer correctly here (issue #89), but the static choice costs no fact
round-trip and holds the demo's commands fixed whatever each host carries.

The run is self-restoring: ``main`` snapshots the ``Groups`` and
``GroupDetails`` facts before applying, and a cleanup deploy in a ``finally``
removes the groups the example created and restores the earlier gid of any
existing group whose gid the deploy reconciled, so even a failed run leaves the
account table as it found it. ``--check`` (``-c``) stops after the read-only dry
plan and skips the cleanup because nothing is applied.

The inventory is read from the file named by ``--inventory`` (e.g. ``inventory.json``);
edit that file to target your machines.

Run it with::

    uv run python examples/modules/server/server_group.py --inventory inventory.json
"""

import asyncio
import json
import sys
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    GroupDetails,
    Groups,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    server,
    validate_inventory,
)

# The server provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_server`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_server import inventory_parser

# The groups the deploy manages, paired with the gid its request pins (``None``
# means the group is only created/removed, never reconciled). The cleanup
# deploy walks the same table to undo only what changed.
MANAGED_GROUPS = (
    ("docker", None),
    ("lusers", 1500),
    ("developers", 10000),
)


def is_alpine(host: Host) -> bool:
    """Whether the host escalates with ``doas`` rather than ``sudo``.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, so both deploy phases
    reach the same decision and the determinism guard holds. It is *not* a
    ``when`` guard -- no request is skipped on any host -- but the escalator
    choice: the Alpine demo host ships no ``sudo`` binary at all, so its
    elevated commands need the driver's passwordless ``doas -n``, while the
    Ubuntu and RedHat hosts elevate through ``sudo``.
    """
    return host.family == "Alpine"


def busybox_accounts(host: Host) -> bool:
    """Whether this host's group tools are the BusyBox applets.

    Reads only the static ``host.family``: the Alpine host's ``addgroup`` /
    ``delgroup`` really are busybox applets, while the Ubuntu and RedHat
    hosts use the shadow suite. Passing this as the operation's ``busybox=``
    argument pins the backend instead of letting the automatic probe answer
    it -- the probe resolves the ``addgroup`` applet to the busybox binary, so
    it gets this right even on the Ubuntu demo host, which has the binary
    installed without using it for account management (issue #89), while the
    static choice costs no extra fact round-trip. It selects command spelling,
    not eligibility: no request is skipped on any host.
    """
    return host.family == "Alpine"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create the docker group, the lusers system group, then pin developers' gid.

    The request sequence is identical in the prepare and apply phases -- the
    only per-host choices are the escalator and the ``busybox=`` backend, both
    read from the static ``host.family``; whether each group already exists is
    decided inside the operation against the freshly gathered ``Groups`` fact,
    and whether a present group's gid has drifted against ``GroupDetails``,
    per phase.
    """
    doas = is_alpine(host)
    busybox = busybox_accounts(host)
    yield op(
        server.group,
        name="Create docker group",
        group="docker",
        busybox=busybox,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        server.group,
        name="Create lusers system group",
        group="lusers",
        system=True,
        gid=1500,
        busybox=busybox,
        sudo=not doas,
        doas=doas,
    )
    yield op(
        server.group,
        name="Pin developers group gid",
        group="developers",
        gid=10000,
        busybox=busybox,
        sudo=not doas,
        doas=doas,
    )


async def _read_groups(
    inventory: list[dict[str, Any]],
) -> dict[str, tuple[frozenset[str], dict[str, Any]]]:
    """One unprivileged ``Groups`` + ``GroupDetails`` snapshot over every host.

    Each host is mapped to its pre-run group-name set and details table, so the
    cleanup deploy can remove only the groups this example created and restore
    the gid of a pre-existing group the deploy reconciled. Every connection
    opened here is closed again, whatever the gathers raise.
    """
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        names = await gather_fact(hosts, Groups)
        details = await gather_fact(hosts, GroupDetails)
        return {
            host.name: (frozenset(names[host.name]), details[host.name])
            for host in hosts
        }
    finally:
        await asyncio.gather(*(host.aclose() for host in hosts))


def build_cleanup(
    snapshot: dict[str, tuple[frozenset[str], dict[str, Any]]],
) -> Callable[[Host], Generator[OperationRequest]]:
    """Cleanup factory: remove created groups and restore reconciled gids.

    *snapshot* maps each host name to its pre-run group names and details. The
    returned deploy removes a managed group that was absent before the run and
    pins back the earlier gid of a group the deploy reconciled. Both phases
    look the host up in the frozen mapping, so the sequence is deterministic,
    and a run that already restored the account table is a no-op.
    """

    def cleanup_groups(host: Host) -> Generator[OperationRequest]:
        doas = is_alpine(host)
        busybox = busybox_accounts(host)
        prior_groups, prior_details = snapshot.get(
            host.name, (frozenset(), {})
        )
        for group, desired_gid in MANAGED_GROUPS:
            if group not in prior_groups:
                yield op(
                    server.group,
                    name=f"Remove the example {group} group",
                    group=group,
                    present=False,
                    busybox=busybox,
                    sudo=not doas,
                    doas=doas,
                )
            elif desired_gid is not None:
                prior_gid = (prior_details.get(group) or {}).get("gid")
                if prior_gid is not None and prior_gid != desired_gid:
                    yield op(
                        server.group,
                        name=f"Restore the {group} group gid",
                        group=group,
                        gid=prior_gid,
                        busybox=busybox,
                        sudo=not doas,
                        doas=doas,
                    )

    return cleanup_groups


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

        snapshot = await _read_groups(inventory)
        cleanup = build_cleanup(snapshot)

        # --dry: prepare phase only. The group list is still gathered over SSH
        # (read-only) so the plan reflects each host's real pre-deployment
        # state; nothing is created.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts. Step 1
            # creates docker where absent; step 2 creates lusers where absent;
            # step 3 reconciles developers' gid to 10000 only where the group is
            # present and its current gid differs, and plans no change otherwise.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Undo what this example changed whatever happened above -- the
            # shared hosts must come back as the sweep found them. A cleanup
            # failure must not replace the deploy's own error: print it and exit
            # non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up the example groups ==")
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
    except HostConnectionError as exc:
        # A host could not be reached over SSH at all. Report it plainly --
        # naming every unreachable host -- instead of dumping an asyncssh
        # traceback, and exit non-zero so the failure is script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except PrivilegeError as exc:
        # The host was reached but rejected the ``sudo=True`` elevation -- a
        # wrong ``sudo_password``, or a run-as user the login user may not
        # become. One line naming the host; the detail stays on ``__cause__``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # A ``groupadd`` invocation exited non-zero (a gid already taken by
        # another group, for instance). The typed message already names the
        # host, the credential-free command and its stderr, so print just that.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())