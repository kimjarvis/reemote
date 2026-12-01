# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Map a Linux login to a confined SELinux user with ``selinux.login``.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read ``inventory.json`` from the current working directory and parse it as JSON -- an
   inventory is just a list of dictionaries, which is exactly what JSON expresses --
   then validate it up front with ``validate_inventory`` so a malformed file fails with
   an ``InventoryError`` naming the offending entry, *before* any host is materialized
   or connected.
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
is ignored -- the operation never manages it). The script yields the *same*
request twice: the prepare phase plans both as changes when the mapping is
absent or different, while the apply phase writes on the first and reports
the second as a no-op through the fresh per-step fact cache. The mapping
takes effect at the user's *next* login -- existing sessions keep the
context they started with.

``semanage login`` writes the root-owned policy store, so both requests are
flagged ``sudo=True`` and the driver elevates their commands over SSH.

Every request carries ``when=is_redhat``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``\"family\"`` key of the inventory entry -- and is a stable module-level function, so
the prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"RedHat"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot. The inventory is read from
``inventory.json`` in the current working directory; edit it there to target your
machines.

The script does not leave the login confined: ``main`` reads each RedHat
host's ``nobody`` row through the ``SELogin`` fact *before* the demo deploy
runs, and a restore pass driven from a ``finally`` acts on that captured
snapshot -- deleting the mapping (``semanage login -d``) when the login
was only covered by ``__default__`` before, or re-ensuring the original
SELinux user and range when it had one. Even an interrupted demo
therefore hands the host back its original login table.

Run it with::

    uv run python examples/modules/selinux/selinux_login.py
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

# The mapping to ensure: the nobody login confined to staff_u at range s0.
# Shared by both requests below so they carry identical operation kwargs
# (only the log ``name`` differs), which makes the second a guaranteed
# no-op in the apply phase.
LOGIN_USER = "nobody"
LOGIN_SEUSER = "staff_u"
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
    """Map nobody to staff_u -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first request adds (or modifies) the mapping; the second carries
    the same arguments and is a guaranteed no-op in the apply phase,
    because the first mapping is already visible through the fresh
    per-step fact cache.

    ``semanage login`` writes the policy store, so both requests are
    flagged ``sudo=True`` and the driver elevates their command over SSH.
    """
    yield op(
        selinux.login,
        name="Map nobody to staff_u",
        user=LOGIN_USER,
        seuser=LOGIN_SEUSER,
        mls_range=LOGIN_RANGE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.login,
        name="Re-map nobody to staff_u (no-op)",
        user=LOGIN_USER,
        seuser=LOGIN_SEUSER,
        mls_range=LOGIN_RANGE,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the login mapping the capture found.

    Branches only on ``ORIGINAL_MAPPING`` -- the pre-deployment snapshot --
    so the restore pass stays deterministic across its phases. A login the
    demo newly mapped is deleted again (``present=False``, which returns it
    to the ``__default__`` fallback); one that carried a *different* row is
    re-ensured at its original SELinux user and range. A login already
    mapped exactly as the demo asks (or a host never captured) yields
    nothing.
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
    elif original != (LOGIN_SEUSER, LOGIN_RANGE):
        yield op(
            selinux.login,
            name=f"Restore {LOGIN_USER} = {original[0]} {original[1]}",
            user=LOGIN_USER,
            seuser=original[0],
            mls_range=original[1],
            sudo=True,
            when=is_redhat,
        )


async def main() -> None:
    hosts: list[Host] = []
    restore_needed = False
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Capture the login's current mapping on every RedHat host
        # *before* the demo adds one -- one read-only ``SELogin`` gather
        # over the inventory's own connections, which are closed below.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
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
        if restore_needed:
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