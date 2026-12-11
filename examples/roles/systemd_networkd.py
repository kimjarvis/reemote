# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``systemd_networkd`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.systemd_networkd`; this script is the runnable artifact -- a
plain ``main()`` that does what every reemote program does, with no shared runner
and no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``systemd_networkd`` role mapping (``prefix``, ``netdevs``, ``networks``,
   ``resolved``, ``run_networkd`` and the rest of the
   :class:`~reemote.roles.systemd_networkd.SystemdNetworkdVars` fields) is bound
   under the bare field names, the call-site ``NETWORKD_OVERRIDES`` below wins
   over them, and a bad value raises before any host is contacted.
3. Build the deploy -- ``systemd_networkd(vars_set)`` is the role's whole task
   list, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs: its ``configure done`` checkpoint and the
   ``systemd-detect-virt --container`` probe the initramfs step needs are barriers
   *inside* the body, not separate ``run()`` calls. ``run_waves`` owns the host
   connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

What the demo writes (and why it is safe to point at a real host)
-----------------------------------------------------------------

``NETWORKD_OVERRIDES`` sets up one bridge: a ``br0`` ``.netdev``, a ``.network``
that enslaves the (nonexistent here) member interface ``eth-reemote-demo`` to it,
and a ``[Resolve]`` DNS line. Two facts make that harmless on a live machine. The
role's unit writes are staged with ``reload=False`` and, because
``systemd_run_networkd`` defaults to ``False`` upstream, no restart handler fires
either -- so the files land under ``/etc/systemd/network`` without systemd-networkd
being asked to apply them, exactly the deferred behaviour the module documents.
And the two interfaces are ones nothing is configured on, so even a later manual
``networkctl reload`` would match no live link. Reviewing the dry preview below is
still the right first step: changing the addressing of the interface you connect
through is the classic way to drop your own session.

Installing and running
----------------------

The role renders its units as plain Python, so it needs **no** extra -- just the
base library::

    pip install reemote

Run it with::

    uv run python examples/roles/systemd_networkd.py

``main`` drives the demo deploy twice, exactly like an operation example -- a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep:
the configure wave (the family packages, the directory and every unit) is planned,
then the run parks on the ``configure done`` checkpoint (``barrier: configure done
-> unknown until run``) and applies nothing -- a dry pass never reads the report,
so the handler wave (and the initramfs probe inside it) is never reached.
Convergence is what each apply is measured against: re-run the whole program
against a host the apply already configured and it reports no change and queues no
handler, because the packages are installed, the directory exists, every unit file
is byte-identical and nothing therefore notifies. The offline suite pins that
rerun for both families.

The role targets the ``"Ubuntu"`` and ``"RedHat"`` families: an Ubuntu host gets
the apt branch and the ``systemd-resolved`` package, a RedHat host the dnf branch
(no ``systemd-resolved``, resolved writes skipped by the family's
``resolved_available`` constant). Hosts outside both families -- Alpine, say --
emit nothing at all: the role's family guard is its body's opening ``if``, so such
a host returns before its first ``yield`` and appears in no wave.
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import SystemdNetworkdVars, systemd_networkd

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``netdevs``, ``networks``, ``resolved``)
# -- the same names the inventory's ``systemd_networkd`` role mapping uses -- and
# win over it for every host. Precedence is model defaults < inventory role mapping
# < these overrides. The shipped ``inventory.json`` carries no ``systemd_networkd``
# role mapping, so these overrides decide everything: one bridge netdev, one
# member-less network, and one resolved DNS line (see the docstring for why that
# is safe to point at a live host -- nothing is reloaded or restarted).
NETWORKD_OVERRIDES: dict[str, Any] = {
    "prefix": "reemote-demo",
    "netdevs": (
        {
            "filename": "50-br0",
            "NetDev": {"Name": "br0", "Kind": "bridge"},
            "Bridge": {"VLANFiltering": "yes"},
        },
    ),
    "networks": (
        {
            "interface": "eth-reemote-demo",
            "filename": "50-br0-slave",
            "bridge": "br0",
        },
    ),
    "resolved": {"DNS": "9.9.9.9"},
}


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's systemd_networkd role mappings, overlaid with the call-site
        # overrides. A rejected value (or a key that names no field) raises here,
        # not mid-run -- pydantic's ValidationError and a RoleVarsError are both a
        # ValueError.
        vars_set = resolve_vars(
            SystemdNetworkdVars,
            "systemd_networkd",
            inventory,
            overrides=NETWORKD_OVERRIDES,
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = systemd_networkd(vars_set)

        # Dry preview: one wave deep. Facts and transfers still run over SSH
        # (read-only), but the run parks on the ``configure done`` checkpoint and
        # applies nothing -- a dry pass never reads the report, so no handler runs.
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts over
        # SSH, each barrier closing its own wave. Re-run against a converged host
        # and this whole tree reports no change -- the honest preview.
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
        # A rejected role variable (a bad ``netdevs``/``networks``/``resolved``
        # shape, or an unknown key in the mapping) or the role body's own hard
        # error: a unit filename that is not a bare ``.network``/``.netdev``/
        # ``.link`` name. Each is raised before the configure wave is applied, so
        # nothing is half-written.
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
