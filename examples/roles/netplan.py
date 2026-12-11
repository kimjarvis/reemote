# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``netplan`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.netplan`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` naming the offending entry
   before any host is contacted.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``netplan`` role mapping (the :class:`~reemote.roles.netplan.NetplanVars`
   fields) is bound under the bare names, the call-site ``NETPLAN_OVERRIDES``
   below wins over it, and a bad value -- a mapping without a ``network`` root
   key, a non-``.yaml`` ``config_file`` -- raises before any host is contacted.
3. Build the deploy -- ``netplan(vars_set)`` is the role's whole task list, one
   resumable per-host generator -- and drive it with ``run_waves``: the
   cloud-init backup gate is a ``fact`` barrier, the handler chain a pair of
   ``act`` barriers, and the notification read a ``checkpoint``, all *inside*
   the body. ``run_waves`` owns the host connections and closes them itself.

Installing and running
----------------------

The role dumps its YAML document through the ``reemote[templates]`` seam::

    pip install "reemote[templates]"

Run it with::

    uv run python examples/roles/netplan.py

``main`` drives the demo deploy twice, exactly like an operation example -- a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep:
``run_waves`` plans the install requests, parks on the ``FileExists`` barrier
(``barrier: FileExists -> unknown until run``), gathering facts over SSH but
applying nothing.

Why the demo config is ``version: 2`` only
------------------------------------------

**This role writes and applies live network configuration.** ``NETPLAN_OVERRIDES``
therefore manages the drop-in with a document that names no interface, no address
and no route -- ``network: {version: 2}`` -- so the ``netplan generate``/``netplan
apply`` handler chain re-renders exactly what the distro's own ``50-cloud-init.yaml``
already provides, and connectivity cannot change. That is also what makes the run
worth watching on a real machine: the recovery block (backup, generate/apply
barriers, 60-second wait, cleanup) all executes for real, harmlessly. Edit the
overrides (or the inventory's ``netplan`` mapping) to carry a real configuration
once you are on a machine you can afford to reach over a serial console.

The teardown pass, then, is what makes the example *self-restoring*: a third
run over the target-family entries asks ``netplan.absent`` for the managed
drop-in, so the demo host ends with its original single cloud-init file again.
It sits in a ``finally`` around the apply, so it also runs when the demo is
interrupted or fails part-way -- and it is ordinary convergent Python, so a
drop-in that was never written reports no change. The packages stay: Ubuntu's
``netplan.io`` is base-image-owned, and the RedHat ``netplan`` RPM is exactly
what ``examples/modules/netplan/provision_netplan.py`` installs fleet-wide.

What convergence means here
---------------------------

Re-apply the demo deploy against a converged host and the config write no-ops,
the checkpoint selects nobody, and no ``netplan`` command runs again -- with one
faithful exception: in recovery mode (the default) the cloud-init backup and its
cleanup are per-pass transients, reported changed on every run exactly as
upstream's ``block`` was. The offline suite pins all of it: both modes, both
families, and the rollback branch (a failing apply restores the backup, removes
the drop-in and raises the upstream ``fail`` text).

The role targets the ``"Ubuntu"`` and ``"RedHat"`` families; hosts outside both
-- Alpine, say -- emit nothing at all: the family guard is the body's opening
``if``, so such a host returns before its first ``yield`` and appears in no wave.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    ConnectionTimeoutError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    op,
    resolve_vars,
    run,
    run_waves,
    validate_inventory,
)
from reemote.modules import netplan as netplan_mod
from reemote.roles import NetplanVars, netplan
from reemote.roles.netplan import DEFAULT_CONFIG_FILE, TARGET_FAMILIES

# The demo's role variables, handed to ``resolve_vars`` as call-site overrides.
# Bare field names, winning over any inventory ``netplan`` mapping (precedence:
# model defaults < inventory role mapping < overrides). The document deliberately
# names no interface -- see the docstring -- and satisfies the role's own
# ``network``-root-key validation.
NETPLAN_OVERRIDES = {"configuration": {"network": {"version": 2}}}


def remove_managed_dropin(host: Host) -> Generator[OperationRequest]:
    """Delete the file the demo managed, leaving the distro's own config alone.

    The mirror of the role's ``Configure netplan`` request rather than a second
    view of it: the same ``netplan.absent`` the role's own rollback uses. Hosts
    outside :data:`~reemote.roles.netplan.TARGET_FAMILIES` return before the
    ``yield``, exactly as the role's family guard does for them, and the request
    is content-gated, so a drop-in that was never written sends nothing.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        netplan_mod.absent,
        name="Remove the demo netplan drop-in",
        path=DEFAULT_CONFIG_FILE,
        sudo=True,
    )


async def restore_hosts(inventory: list[dict]) -> None:
    """Take the demo's drop-in back off the hosts that got one.

    A second, request-only view of the same inventory -- the family key of each
    entry is inventory data, so filtering on it selects the machines to restore
    without a fact read. Removing the file needs no re-apply: the demo wrote a
    document that generates nothing of its own into ``/run``, so what the
    renderer keeps is whatever the distro's own files describe.
    """
    managed = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not managed:
        print("\n== Teardown pass: no Ubuntu or RedHat entries, nothing to remove ==")
        return
    await run(managed, remove_managed_dropin)
    print("\n== Teardown pass: demo drop-in removed, original config restored ==")


async def main() -> None:
    # Read by the teardown below: while it is still ``None`` no host has been
    # contacted, so there is no drop-in to remove. ``demo_ok`` distinguishes the
    # two ways the program can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        inventory = entries
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's netplan role mappings, overlaid with the demo's own. A
        # rejected value raises here -- a pydantic ValidationError, which is a
        # ValueError -- not mid-run.
        vars_set = resolve_vars(
            NetplanVars, "netplan", inventory, overrides=NETPLAN_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = netplan(vars_set)

        # Dry preview: one wave deep. Facts are gathered over SSH (read-only),
        # but the run parks on the FileExists barrier and applies nothing.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- install, backup gate, config write, the generate/apply
        # handler barriers, the connectivity wait, the cleanup.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema; it fails
        # before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError),
        # or the role body's own hard error: recovery mode, the generate or
        # apply barrier exited non-zero, and the rollback already restored the
        # cloud-init backup -- the upstream ``fail`` task's text.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (
        CommandError,
        HostConnectionError,
        PrivilegeError,
        ConnectionTimeoutError,
    ) as exc:
        # Every host-level failure is a typed error naming the host and the
        # failing command -- including an expired connectivity wait, the
        # "console access required" outcome of a netplan apply that did cost
        # the host its SSH.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The teardown runs whether the demo converged, raised one of the
        # errors above or was cut short between two waves by Ctrl-C -- an
        # interrupted pass is exactly when the managed drop-in is stranded on
        # the host. Only the ``inventory is None`` case skips it, which means
        # no host was ever contacted. Catching ``Exception`` rather than the
        # typed list above is deliberate, and re-raising only when ``demo_ok``
        # is set keeps the exit status honest in both directions -- a stranded
        # drop-in on an otherwise clean run must fail the program, and a
        # teardown hiccup on a run that already failed must not replace the
        # error those handlers are propagating.
        if inventory is not None:
            try:
                await restore_hosts(inventory)
            except Exception as exc:
                print(f"\nERROR: teardown pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
