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
fetches the vendor installer **control-side** (``files.download``), so the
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
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import AwsInspectorVars, aws_inspector


async def main() -> None:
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


if __name__ == "__main__":
    asyncio.run(main())
