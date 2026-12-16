# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Map a Linux login to a confined SELinux user with ``selinux.login``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and parse
   it as JSON -- an inventory is just a list of dictionaries, which is exactly what
   JSON expresses -- then validate it up front with ``validate_inventory`` so a
   malformed file fails with an ``InventoryError`` naming the offending entry, *before*
   any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host``
lazily opens an asyncssh connection from its ``connection`` data, gathers
facts and runs commands for real, and ``run`` closes those connections when
it finishes.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

``selinux.login`` is a reemote original (the baseline ships no login
operation): it manages the Linux-user -> SELinux-user mapping, the core of
least-privilege confined-user management. Here the login ``nobody`` is
mapped to ``staff_u`` with range ``s0`` -- the confined-administrator user
whose roles (``staff_r``, ``sysadm_r``) the ``SEUser`` fact reports -- so
the account stops landing in the unconfined domain the ``__default__``
fallback assigns. ``nobody`` is deliberate: ``semanage`` validates the
login against NSS (a name with no account fails), the account exists on
every host, and it never owns a real session, so its confined label is
inert. With ``present=True`` (the default) an unmapped login is
added (``semanage login -a``) and an existing mapping is modified in place
(``-m``) when its user or range differs; ``present=False`` removes the
mapping (``-d``), returning the login to the fallback.

Idempotence reads the ``SELogin`` fact and compares both the SELinux user
*and* the MLS/MCS range (the Service column newer semanage releases print
is ignored -- the operation never manages it). The deploy exercises every
branch in order: it maps ``nobody`` to a temporary ``user_u`` (``-a``) and
repeats it (the second request a no-op in apply), modifies the mapping to
``staff_u`` (``-m``) and repeats that (no-op), deletes the mapping (``-d``)
and repeats the delete (no-op). The repeats are planned as changes in
prepare and reported as no-ops in apply once the prior step's write is
visible through the fresh per-step fact cache. The mapping takes effect at
the user's *next* login -- existing sessions keep the context they started
with.

``semanage login`` writes the root-owned policy store, so all requests are
flagged ``sudo=True`` and the driver elevates their commands over SSH.

Every request carries ``when=is_redhat``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``\"family\"`` key of the inventory entry -- and is a stable module-level function, so
the prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"RedHat"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot.

The script assumes the supporting SELinux tooling is already provisioned on
its hosts: run the standalone ``provision_selinux.py --inventory inventory.json
--present True`` first. It does not provision the tooling itself. It reads the
inventory file named by ``--inventory`` (e.g. ``inventory.json``), validated
up front with ``validate_inventory``. After printing the prepare-phase plan
``--check`` stops before the apply run, so no host is changed.

The script does not leave the login confined: ``main`` reads each RedHat
host's ``nobody`` row through the ``SELogin`` fact *before* the demo deploy
runs, and a restore pass driven from a ``finally`` acts on that captured
snapshot -- deleting the mapping (``semanage login -d``, a no-op since the
demo already deleted it) when the login was only covered by ``__default__``
before, or re-ensuring the original SELinux user and range when it had one
(fact-gated, so a host that already carried it plans a no-op). Even an
interrupted demo therefore hands the host back its original login table.

Run it with::

    uv run python examples/modules/selinux/selinux_login.py --inventory inventory.json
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
    SELogin,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    selinux,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_selinux`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_selinux import inventory_parser

# The mapping to ensure: the nobody login confined to staff_u at range s0.
# The deploy first maps it to a temporary user (``LOGIN_TEMP_SEUSER``),
# modifies that to ``LOGIN_SEUSER``, then removes the mapping again.
LOGIN_USER = "nobody"
LOGIN_SEUSER = "staff_u"
LOGIN_TEMP_SEUSER = "user_u"
LOGIN_RANGE = "s0"

# Each host's ``(seuser, mls_range)`` row for that login captured before
# the demo ran -- ``None`` when the login had no explicit mapping --
# filled by ``main``. ``restore_deploy`` reads only this static snapshot,
# so its two phases agree, and offline it is empty -- nothing is restored.
ORIGINAL_MAPPING: dict[str, tuple[str, str] | None] = {}

def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Add, modify and delete the nobody mapping, with repeats.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    It maps nobody to a temporary SELinux user and repeats it (apply-phase
    no-op), modifies the mapping to ``staff_u`` and repeats that (no-op),
    then removes the mapping and repeats the delete (no-op). Each repeat is
    planned as a change in prepare and reported as a no-op in apply once the
    prior step's write is visible through the fresh per-step fact cache.

    ``semanage login`` writes the policy store, so all requests are flagged
    ``sudo=True`` and the driver elevates their command over SSH.
    """
    yield op(
        selinux.login,
        name=f"Map nobody to {LOGIN_TEMP_SEUSER}",
        user=LOGIN_USER,
        seuser=LOGIN_TEMP_SEUSER,
        mls_range=LOGIN_RANGE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.login,
        name=f"Re-map nobody to {LOGIN_TEMP_SEUSER} (no-op)",
        user=LOGIN_USER,
        seuser=LOGIN_TEMP_SEUSER,
        mls_range=LOGIN_RANGE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.login,
        name=f"Modify nobody to {LOGIN_SEUSER}",
        user=LOGIN_USER,
        seuser=LOGIN_SEUSER,
        mls_range=LOGIN_RANGE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.login,
        name=f"Re-map nobody to {LOGIN_SEUSER} (no-op)",
        user=LOGIN_USER,
        seuser=LOGIN_SEUSER,
        mls_range=LOGIN_RANGE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.login,
        name=f"Remove the {LOGIN_USER} mapping",
        user=LOGIN_USER,
        seuser=LOGIN_SEUSER,
        present=False,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.login,
        name=f"Re-remove the {LOGIN_USER} mapping (no-op)",
        user=LOGIN_USER,
        seuser=LOGIN_SEUSER,
        present=False,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the login mapping the capture found.

    Branches only on ``ORIGINAL_MAPPING`` -- the pre-deployment snapshot --
    so the restore pass stays deterministic across its phases. The demo
    deploy ends with the mapping removed, so a login that had no explicit
    row is deleted again (``present=False``, a fact-gated no-op), while one
    that carried a row is re-ensured at its original SELinux user and range
    (also fact-gated, so a row happened to match ``staff_u`` now needs the
    add). A host never captured yields nothing.
    """
    if host.name not in ORIGINAL_MAPPING:
        return
    original = ORIGINAL_MAPPING[host.name]
    if original is None:
        yield op(
            selinux.login,
            name=f"Remove the {LOGIN_USER} mapping",
            user=LOGIN_USER,
            seuser=LOGIN_SEUSER,
            present=False,
            sudo=True,
            when=is_redhat,
        )
    else:
        yield op(
            selinux.login,
            name=f"Restore {LOGIN_USER} = {original[0]} {original[1]}",
            user=LOGIN_USER,
            seuser=original[0],
            mls_range=original[1],
            sudo=True,
            when=is_redhat,
        )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    restore_needed = False
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Capture the login's current mapping on every RedHat host
        # *before* the demo adds one -- one read-only ``SELogin`` gather
        # over the inventory's own connections, which are closed below.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
        ORIGINAL_MAPPING.clear()
        for name, logins in (await gather_fact(hosts, SELogin)).items():
            entry = logins.get(LOGIN_USER)
            ORIGINAL_MAPPING[name] = (
                (entry["seuser"], entry["mls_range"]) if entry else None
            )
        print("\n== Original login mappings (captured for the restore pass) ==")
        print(json.dumps(ORIGINAL_MAPPING, indent=2))
        restore_needed = bool(ORIGINAL_MAPPING)

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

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
    finally:
        # Close the capture connections the demo's ``run`` never owned.
        await asyncio.gather(*(host.aclose() for host in hosts))
        # The undo pass runs even when the demo failed midway -- a partially
        # applied ``semanage login -a`` is still handed back.
        if restore_needed and not args.check:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the policy store altered, so it must
                # exit non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())