# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``aws_inspector`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.aws_inspector`; this script is the runnable artifact -- a
plain ``main()`` that does what every reemote program does, with no shared
runner and no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``aws_inspector`` role mapping (``url``, ``installer_dest``, ``state``,
   ``enabled``, ``role_test_mode``, ``proxy_enabled``, ``https_proxy``,
   ``http_proxy``, ``no_proxy`` -- the nine fields of
   :class:`~reemote.roles.aws_inspector.AwsInspectorVars`) is bound under the
   bare field names, and a bad value raises before any host is contacted. Before
   resolution the example supplies ``role_test_mode=True`` only where the
   inventory omits it. That is upstream's documented non-EC2 setting and keeps
   the demo from running the vendor installer against the instance metadata
   service; an explicit ``role_test_mode=False`` in an entry's ``roles`` mapping
   opts that host into a real installation.
3. Build the deploy -- ``aws_inspector(vars_set)`` is the role's whole task
   list, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs: its ``creates:`` ``stat`` and its
   installer ``act`` are barriers *inside* the body, not separate ``run()``
   calls. ``run_waves`` owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

Installing and running
----------------------

The role needs no extra (its one template is a plain f-string render), but it
fetches the vendor installer **control-side** (``files.download_url``), so the
machine running this script -- not the target host -- needs egress to
``inspector-agent.amazonaws.com``. Run it with::

    uv run python examples/roles/aws_inspector.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass plans the
download wave and parks on the ``configure done`` checkpoint -- applying
nothing. A converged rerun is the honest preview: run the whole program a
second time and it reports no change, because the installer content matches,
the init script exists (so the installer act never runs), the unit is already
running and enabled, and the handler only queues on a proxy-fragment rewrite.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. The shipped inventory's
``alpine`` entry is exactly that witness.

Note on the real agents: upstream's README says to set
``aws_inspector_role_test_mode: true`` when running the role *outside* EC2 --
the installer itself needs AWS Inspector to be enabled for the account's
region, and demo hosts are not EC2 instances. The example therefore defaults
missing inventory values to ``role_test_mode=True`` while preserving an
explicit ``False``. The offline test suite covers both modes; the default live
run is a download/checkpoint/convergence preview, not an agent registration.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the agent back too. The pass is
this role's documented manual recipe written as requests: the unit down and
disabled first, then the three files the demo put in place -- the vendor init
script, the proxy fragment and the spooled installer.

``awsagent`` is the case where the service request is load-bearing rather than
redundant. Nothing here came from a package: the vendor ``install`` script wrote
``/etc/init.d/awsagent`` and registered it, so no package removal will ever take
that unit away, and this directory's packaged daemons (memcached, redis) issue
no such request precisely because their scriptlets do the stopping. The request
is fact-gated all the same, so the default demo path -- ``role_test_mode``, where
the installer and service waves never open -- sends nothing.

The agent's own tree is deliberately not chased. The role names no path for it
and ships no uninstall task, so guessing one would have the teardown delete
software it never claimed to install; the three paths above are the whole file
surface the demo touched through reemote.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    files,
    op,
    resolve_vars,
    run,
    run_waves,
    systemd,
    validate_inventory,
)
from reemote.roles import AwsInspectorVars, aws_inspector
from reemote.roles.aws_inspector import ENV_PATH, INIT_SCRIPT, SERVICE, TARGET_FAMILIES

# The variables the undo runs on. ``installer_dest`` is the one path of
# this pass that an operator can move; the init script, its env fragment and
# the unit name are the vendor's own and stay module constants.
_UNDO_VARS = AwsInspectorVars()


def undo_aws_inspector(host: Host) -> Generator[OperationRequest]:
    """Take the unit down, then the three files it came from.

    One ``systemd.service`` request and one loop over three static paths, so
    the pass is a single wave. Each is fact-gated: a host the demo only
    previewed plans nothing here.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        systemd.service,
        name="Stop and disable the AWS Inspector agent.",
        service=SERVICE,
        running=False,
        enabled=False,
        sudo=True,
    )
    for path in (INIT_SCRIPT, ENV_PATH, _UNDO_VARS.installer_dest):
        yield op(
            files.file,
            name=f"Remove {path}.",
            path=path,
            present=False,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_aws_inspector)
    print("\n== Undo pass: the awsagent unit stopped and its files removed ==")


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo finally
    # below: while it is still ``None`` no host was contacted, so there is
    # nothing to hand back. ``demo_ok`` distinguishes the two ways the program
    # can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted. The demo
        # hosts are not EC2 instances, so default missing mappings to upstream's
        # non-EC2 test mode. setdefault preserves an explicit inventory opt-in
        # to the real installer with role_test_mode=False.
        for entry in inventory:
            entry.setdefault("roles", {}).setdefault("aws_inspector", {}).setdefault(
                "role_test_mode", True
            )
        vars_set = resolve_vars(AwsInspectorVars, "aws_inspector", inventory)
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = aws_inspector(vars_set)

        # Dry preview: the download wave is planned, then the run parks on the
        # checkpoint that reads the notification -- nothing is applied.
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH, each barrier closing its own wave.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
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
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError and a
        # RoleVarsError for an unknown key in the aws_inspector mapping are
        # both a ValueError), or the role body's own hard error: the vendor
        # installer exited non-zero. The body raises after the ``creates:``
        # gate and before the service wave, so a failed install never reports
        # the unit healthy.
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
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded monitoring agent on an otherwise clean run must fail the
        # program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
