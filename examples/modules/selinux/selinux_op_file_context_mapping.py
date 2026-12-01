# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage a persistent fcontext rule, then relabel the tree it covers.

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

``selinux.file_context_mapping`` ports the baseline's operation of the same
name: it manages one *persistent* rule in the local fcontext database --
here ``/web(/.*)?`` labelled ``httpd_sys_content_t``, so a custom web root
and everything under it keeps the httpd type across relabels. With
``present=True`` (the default) it adds the rule (``semanage fcontext -a``)
or changes an existing rule's type (``-m``); ``present=False`` deletes it
(``-d``). Idempotence reads the ``FileContextMapping`` fact: the first two
requests carry identical kwargs, so the prepare phase plans both as changes
when the rule is absent or mistyped, while the apply phase writes on the
first and reports the second as a no-op through the fresh per-step fact
cache.

The third request is the documented remedy for the operation's own
limitation: ``semanage fcontext`` changes the *database*, never the labels
existing files already carry. ``selinux.restorecon`` reapplies the database
to the tree (``restorecon -R /web``), and because it runs *after* the
mapping step in the same deploy, the fresh per-step state sees the new rule
-- the composition the fact-operation pairing table recommends. ``restorecon``
is stateless and always reports a change, since reemote has no fact that
compares a whole tree against the database.

``semanage`` and ``restorecon`` write root-owned policy and labels, so every
request is flagged ``sudo=True`` and the driver elevates its commands over
SSH.

Every request carries ``when=is_redhat``, the declarative eligibility guard: the
predicate reads only **static** inventory data -- ``host.family``, set by the
``\"family\"`` key of the inventory entry -- and is a stable module-level function, so
the prepare and apply phases reach the same skip decision. The driver skips a rejected
request without materializing it, so on hosts outside the ``"RedHat"`` family neither
the commands nor the facts behind them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot. The inventory is read from
``inventory.json`` in the current working directory; edit it there to target your
machines.

Nothing is left on the host. ``main`` first probes ``/web`` with the
``FileExists`` fact and reads the current ``/web(/.*)?`` rule through the
``FileContextMapping`` fact, storing both in a static snapshot; a provision
pass creates the tree with ``files.directory`` only where the probe found
it missing, so the demo's ``restorecon`` always has a real target. A
restore pass driven from a ``finally`` reads only that snapshot: a rule
the capture did not find is deleted again (``present=False``), a rule that
carried a different type is changed back to it, and the tree is either
relabelled from the restored database (it pre-existed) or removed (this
script created it). Even an interrupted demo therefore leaves the host
exactly as it was found.

Run it with::

    uv run python examples/modules/selinux/selinux_op_file_context_mapping.py
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    FileContextMapping,
    FileExists,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    files,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    selinux,
    validate_inventory,
)

# The persistent rule: a custom web root and everything under it keeps the
# httpd content type. WEB_ROOT is the tree restorecon relabels once the rule
# is in the database -- and the tree main provisions when it is missing.
MAPPING_TARGET = "/web(/.*)?"
CONTENT_TYPE = "httpd_sys_content_t"
WEB_ROOT = "/web"

# Whether WEB_ROOT existed, and the type MAPPING_TARGET's rule carried (or
# ``None`` when it had no rule), captured before the demo ran. Filled by
# ``main``; ``provision_deploy`` and ``restore_deploy`` read only these
# static snapshots, so their phases agree, and offline they are empty --
# neither pass builds anything.
ORIGINAL_DIR: dict[str, bool] = {}
ORIGINAL_TYPE: dict[str, str | None] = {}

def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the /web fcontext rule -- twice -- then relabel the tree.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first two requests carry identical kwargs, making the second a
    guaranteed no-op in the apply phase; the third relabels /web against the
    database the first step just wrote.

    ``semanage fcontext`` and ``restorecon`` write root-owned state, so all
    requests are flagged ``sudo=True`` and the driver elevates their
    commands over SSH.
    """
    yield op(
        selinux.file_context_mapping,
        name="Map /web to httpd_sys_content_t",
        target=MAPPING_TARGET,
        se_type=CONTENT_TYPE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.file_context_mapping,
        name="Re-map /web (no-op)",
        target=MAPPING_TARGET,
        se_type=CONTENT_TYPE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.restorecon,
        name="Relabel /web from the database",
        path=WEB_ROOT,
        recurse=True,
        sudo=True,
        when=is_redhat,
    )


def provision_deploy(host: Host) -> Generator[OperationRequest]:
    """Create the /web tree where the probe found it missing.

    Branches only on the ``ORIGINAL_DIR`` snapshot, so both phases of this
    pass agree. ``files.directory`` is itself fact-gated, and a host that
    already had the tree (or was never captured) yields nothing here.
    """
    if ORIGINAL_DIR.get(host.name) is not False:
        return
    yield op(
        files.directory,
        name="Provision the /web tree",
        path=WEB_ROOT,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the rule and tree the capture found.

    Branches only on the snapshots, so the restore pass stays
    deterministic. The rule edit mirrors the capture: no rule before means
    delete the demo's, a different type means change it back, an equal one
    means nothing. Then the tree: a pre-existing ``/web`` is relabelled
    from the just-restored database (the reverse of the demo's restorecon
    step), one this script provisioned is removed outright -- a
    pre-existing tree is never deleted.
    """
    if host.name not in ORIGINAL_TYPE:
        return
    original = ORIGINAL_TYPE[host.name]
    if original is None:
        yield op(
            selinux.file_context_mapping,
            name="Delete the /web fcontext rule",
            target=MAPPING_TARGET,
            se_type=CONTENT_TYPE,
            present=False,
            sudo=True,
            when=is_redhat,
        )
    elif original != CONTENT_TYPE:
        yield op(
            selinux.file_context_mapping,
            name=f"Restore /web rule = {original}",
            target=MAPPING_TARGET,
            se_type=original,
            sudo=True,
            when=is_redhat,
        )
    if ORIGINAL_DIR.get(host.name):
        yield op(
            selinux.restorecon,
            name="Relabel /web back from the database",
            path=WEB_ROOT,
            recurse=True,
            sudo=True,
            when=is_redhat,
        )
    else:
        yield op(
            files.directory,
            name="Remove the provisioned /web tree",
            path=WEB_ROOT,
            present=False,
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

        # Probe the tree and read the rule on every RedHat host *before*
        # the demo writes either -- read-only gathers over the inventory's
        # own connections, which are closed below.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
        ORIGINAL_DIR.update(await gather_fact(hosts, FileExists, WEB_ROOT))
        mappings = await gather_fact(hosts, FileContextMapping, MAPPING_TARGET)
        ORIGINAL_TYPE.update(
            {name: (context or {}).get("type") for name, context in mappings.items()}
        )
        print("\n== Original rule and tree (captured for the provision/restore passes) ==")
        print(json.dumps({"dir": ORIGINAL_DIR, "type": ORIGINAL_TYPE}, indent=2))
        restore_needed = bool(ORIGINAL_TYPE)

        # Give the demo a real tree before it runs: this pass creates /web
        # only where the probe above found it missing.
        if False in ORIGINAL_DIR.values():
            print("\n== Provision pass (create the demo's target) ==")
            _, provision_report, _ = await run(inventory, provision_deploy)
            assert provision_report is not None
            print(format_log(provision_report))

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
        # The undo pass runs even when the demo (or provisioning) failed
        # midway -- a partially written rule or tree is still handed back.
        if restore_needed:
            print("\n== Restore pass (undo the demo) ==")
            try:
                _, restore_report, _ = await run(inventory, restore_deploy)
                assert restore_report is not None
                print(format_log(restore_report))
            except (CommandError, HostConnectionError, PrivilegeError) as exc:
                # A failed restore leaves the fcontext database altered, so
                # it must exit non-zero even when the demo itself succeeded.
                print(f"\nERROR: restore pass failed: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())