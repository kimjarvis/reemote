# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``tailscale`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.tailscale`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` before any host is contacted.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``tailscale`` role mapping (``state``, ``auth_key``, ``hostname``,
   ``advertise_tags`` and the rest of the
   :class:`~reemote.roles.tailscale.TailscaleVars` fields) is bound under the
   bare field names, the call-site overrides ``build_overrides()`` returns win
   over them, and a
   bad value raises before any host is contacted.
3. Build the deploy -- ``tailscale(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: the ``LinuxDistribution`` read that keys the vendor
   repository and the ``TailscaleStatus`` read that carries the connected
   assertion and the outputs are barriers *inside* the body, not separate
   ``run()`` calls. ``run_waves`` owns the host connections and closes them.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection and installs, starts and authenticates Tailscale for real. Edit
``inventory.json`` in the current working directory to target your machines.

Auth key vs ``up_skip``
-----------------------

Bringing a node onto a tailnet needs a ``TAILSCALE_AUTH_KEY`` secret, which has
no place in an inventory-driven example. So the demo reads that key from the
environment: with the key set the role installs, starts ``tailscaled`` **and**
authenticates and connects each host; without it the demo falls back to
``up_skip=True``, which installs the client and starts the daemon but leaves the
node logged out -- the standing prerequisite the module's own examples document.
Set the key in your shell and re-run to see the authentication wave:

    export TAILSCALE_AUTH_KEY=tskey-auth-...

The role targets both the ``"Ubuntu"`` and the ``"RedHat"`` families: an Ubuntu
host gets the apt ``tailscale-stable`` repository (keyed by the release
codename), a RedHat host the dnf one (keyed by the enterprise-linux major
version). Hosts outside both families -- Alpine, say -- emit nothing at all: the
family guard is the role's body's opening ``if``, so such a host returns before
its first ``yield`` and appears in no wave.

Installing and running
----------------------

This role renders no templates, so it needs no extra beyond ``reemote`` itself.
Run it with::

    uv run python examples/roles/tailscale.py

``main`` drives the role twice -- a ``dry=True`` preview first, then the real
apply -- printing ``report.tree()`` after each. The dry pass plans the first
wave and parks on the ``LinuxDistribution`` barrier (``barrier: ... -> unknown
until run``), gathering facts over SSH but applying nothing. The apply runs
every wave: repository and package, the ``tailscaled`` unit, then -- when a key
is present -- authentication, and the closing status read. Re-running the apply
against a host the first pass converged reports no change: the package is
installed, the unit is running, and an already-``Running`` node makes
``ensure_authenticated`` a no-op, which is exactly what the offline suite pins.

To take Tailscale back off the hosts, set ``state="absent"`` in the overrides
(or in the inventory's ``tailscale`` mapping) and re-run: the role stops the
daemon, removes the package and the vendor repository, and deletes the state
trees. **This program mutates the machines named in ``inventory.json``; do not
run it against hosts you do not own.**
"""

import asyncio
import json
import os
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
from reemote.roles import TailscaleVars, tailscale


def build_overrides() -> dict[str, object]:
    """The demo's role variables: present, with a key if the environment has one.

    A ``TAILSCALE_AUTH_KEY`` in the environment makes the run authenticate and
    connect each host; without it the demo sets ``up_skip=True`` so it still
    installs the client and starts the daemon without a secret. Bare field names
    (``state``, ``auth_key``, ``up_skip``), which is what
    :func:`~reemote.rolevars.resolve_vars` overlays on the inventory's
    ``tailscale`` mapping.
    """
    overrides: dict[str, object] = {"state": "present"}
    auth_key = os.environ.get("TAILSCALE_AUTH_KEY")
    if auth_key:
        overrides["auth_key"] = auth_key
    else:
        overrides["up_skip"] = True
        print(
            "== No TAILSCALE_AUTH_KEY in the environment: "
            "installing and starting the daemon, leaving the node logged out =="
        )
    return overrides


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: a rejected
        # value raises here (pydantic's ValidationError is a ValueError).
        vars_set = resolve_vars(
            TailscaleVars, "tailscale", inventory, overrides=build_overrides()
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = tailscale(vars_set)

        # Dry preview: one wave deep. Facts are still gathered over SSH
        # (read-only), but the run parks on the LinuxDistribution barrier and
        # applies nothing. run_waves owns the hosts it materializes.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH, each barrier closing its own wave.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON; no host
        # was contacted, so print just Python's own message.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema; the
        # message names the offending entry, and it fails before any connect.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable, or the role body's own hard error: no auth
        # key for a connect that is not skipped, an unreadable distribution
        # fact, or the node not Running after up. Each is raised before the next
        # wave is built, so nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error naming
        # the host and the failing command; print it and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
