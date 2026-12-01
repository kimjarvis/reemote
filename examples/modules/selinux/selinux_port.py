# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Label a network port for SELinux, with add/modify/delete idempotence.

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

``selinux.port`` ports the baseline's operation of the same name and adds the
*modify* capability the port proposal asked for: it labels tcp/8080
``http_port_t`` so httpd may bind the alternate port. With ``present=True``
(the default) an unlabelled port is added (``semanage port -a``) and a port
already carrying a *different* type is modified in place (``-m``) -- the
update scenario the baseline's add/remove-only operation could not express;
``present=False`` deletes the label (``-d``).

Idempotence dispatches on tooling: when ``sepolicy`` is installed the
operation compares the ``SEPort`` fact (the port's specific label), and
otherwise falls back to the ``SEPorts`` table (``semanage port -ln``) --
both answer "what type does this port carry now", so the check-before-
executing holds either way. The script yields the *same* request twice:
the prepare phase plans both as changes when the label is absent (nothing
is sent in prepare), while the apply phase labels on the first and reports
the second as a no-op through the fresh per-step fact cache.

``semanage port`` writes the root-owned policy store, so both requests are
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

The script does not leave tcp/8080 labelled: ``main`` reads each RedHat host's
current port labels through the ``SEPorts`` fact *before* the demo deploy
runs, and a restore pass driven from a ``finally`` acts on that captured
snapshot -- deleting the label when the port carried none (``semanage port
-d``) or re-adding the original type when it carried a different one. Even
an interrupted demo therefore hands the host back its original port table.
A host whose port already carried ``http_port_t`` planned no change in the
demo and needs none in the restore either.

Run it with::

    uv run python examples/modules/selinux/selinux_port.py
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
    SEPorts,
    format_log,
    format_plan,
    gather_fact,
    op,
    run,
    selinux,
    validate_inventory,
)

# The port to label: httpd's alternate listening port. Shared by both
# requests below so they carry identical operation kwargs (only the log
# ``name`` differs), which makes the second a guaranteed no-op in apply.
PORT_PROTOCOL = "tcp"
PORT_NUMBER = 8080
PORT_TYPE = "http_port_t"

# Each host's tcp port-label map (port number -> SELinux type) captured
# before the demo deploy ran, filled by ``main``. ``restore_deploy`` reads
# only this static snapshot, so its two phases agree, and offline it is
# empty -- the restore builds nothing.
ORIGINAL_LABELS: dict[str, dict[int, str]] = {}


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Label tcp/8080 http_port_t -- twice, to show idempotence.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError).
    The first request adds (or modifies) the label; the second carries the
    same arguments and is a guaranteed no-op in the apply phase, because
    the first label is already visible through the fresh per-step fact
    cache.

    ``semanage port`` writes the policy store, so both requests are flagged
    ``sudo=True`` and the driver elevates their command over SSH.
    """
    yield op(
        selinux.port,
        name="Label tcp/8080 http_port_t",
        protocol=PORT_PROTOCOL,
        port_num=PORT_NUMBER,
        se_type=PORT_TYPE,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        selinux.port,
        name="Re-label tcp/8080 (no-op)",
        protocol=PORT_PROTOCOL,
        port_num=PORT_NUMBER,
        se_type=PORT_TYPE,
        sudo=True,
        when=is_redhat,
    )


def restore_deploy(host: Host) -> Generator[OperationRequest]:
    """Hand each host back the port table the capture found.

    Branches only on ``ORIGINAL_LABELS`` -- the pre-deployment snapshot --
    so the restore pass stays deterministic across its phases. A port that
    carried *no* specific label is deleted (``present=False``), one that
    carried a *different* type is relabelled back to it, and the port that
    already matched ``PORT_TYPE`` (or a host never captured) needs nothing.
    Restoring is itself fact-gated, so a delete on an already-unlabelled
    port plans a no-op rather than a failing ``semanage port -d``.
    """
    labels = ORIGINAL_LABELS.get(host.name)
    if labels is None:
        return
    original = labels.get(PORT_NUMBER)
    if original is None:
        yield op(
            selinux.port,
            name=f"Delete {PORT_PROTOCOL}/{PORT_NUMBER} label",
            protocol=PORT_PROTOCOL,
            port_num=PORT_NUMBER,
            se_type=PORT_TYPE,
            present=False,
            sudo=True,
            when=is_redhat,
        )
    elif original != PORT_TYPE:
        yield op(
            selinux.port,
            name=f"Restore {PORT_PROTOCOL}/{PORT_NUMBER} = {original}",
            protocol=PORT_PROTOCOL,
            port_num=PORT_NUMBER,
            se_type=original,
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

        # Capture the current tcp port labels on every RedHat host *before*
        # the demo labels 8080 -- one read-only ``SEPorts`` gather over the
        # inventory's own connections, which are closed below.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_redhat(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_redhat): " + ", ".join(skipped) + " ==")
        ORIGINAL_LABELS.update(
            await gather_fact(hosts, SEPorts, PORT_PROTOCOL)
        )
        print("\n== Original port labels (captured for the restore pass) ==")
        print(json.dumps(ORIGINAL_LABELS, indent=2))
        restore_needed = bool(ORIGINAL_LABELS)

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
        # applied ``semanage port -a`` is still handed back.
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