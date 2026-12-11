# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``zfs`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.zfs`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` naming the offending entry
   before any host is materialized or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``zfs`` role mapping (``pools``, ``volumes``, ``filesystems``, the service
   toggles and the rest of the :class:`~reemote.roles.zfs.ZfsVars` fields) is
   bound under the bare field names, the call-site ``ZFS_OVERRIDES`` below wins
   over them, and a bad value raises before any host is contacted.
3. Build the deploy -- ``zfs(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: its ``LinuxDistribution``/``ZfsPools``/``SystemdUnitFiles``
   reads, its ``zpool import`` probe and its configure/unit-file checkpoints are
   barriers *inside* the body, not separate ``run()`` calls. ``run_waves`` owns
   the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

The call-site ``overrides`` channel
-----------------------------------

``ZFS_OVERRIDES`` manages a single ``tank`` pool out of ``/dev/sdb`` with one
filesystem and one volume, and turns on the import-cache and mount units while
leaving the rest at their defaults. It is handed to ``resolve_vars`` and wins
over the inventory's ``zfs`` role mapping for every host. Precedence is model
defaults < inventory role mapping < these overrides. **This is real, mutating
configuration**: running the program against a host that already has a ``tank``
pool will manage that pool's properties, and a host without it will attempt to
``zpool create tank`` on the named devices. Edit the overrides (or point at
throwaway disks) before running against anything you care about.

Idempotence
-----------

The role is written to converge: re-running the program against a host it has
already configured reports no change anywhere -- the packages are installed,
the modprobe/udev/default files carry the rendered bytes, the pool exists so its
properties are set rather than re-created, and every declared dataset already
has its properties. That claim is what the offline suite
(``tests/roles/test_zfs.py``) pins for both families.

Installing and running
----------------------

The role renders every config file with plain f-strings (no Jinja2, no YAML), so
it needs no ``reemote[templates]`` extra::

    pip install reemote

Run it with::

    uv run python examples/roles/zfs.py

``main`` drives the deploy twice -- a ``dry=True`` one-wave preview first, then
the real apply -- and prints the wave tree after each. The dry pass parks on the
role's first barrier (the ``LinuxDistribution`` read), gathering facts over SSH
but applying nothing. The role targets both the ``"Ubuntu"`` and the ``"RedHat"``
families; hosts outside both -- Alpine, say -- emit nothing at all, because the
family guard is the body's opening ``if``, so such a host returns before its
first ``yield`` and appears in no wave.

The two opt-in Ansible branches the migration scoped out (:attr:`ZfsVars.
use_zfs_mount_generator` and :attr:`ZfsVars.zrepl_enabled`) are inert here: a
truthy value raises at resolve time rather than being silently ignored.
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
from reemote.roles import ZfsVars, zfs

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names -- the same names the inventory's
# ``zfs`` role mapping uses -- and win over it for every host. One ``tank``
# pool, one filesystem and one volume, with the import-cache and mount units
# on (both already the defaults) so the demo exercises a real vdev create.
ZFS_OVERRIDES = {
    "pools": (
        {
            "name": "tank",
            "vdev": "mirror\n  /dev/sdb\n  /dev/sdc",
            "scrub": True,
            "trim": True,
            "properties": {"ashift": "12"},
        },
    ),
    "filesystems": ({"name": "tank/data"},),
    "volumes": ({"name": "tank/swap", "properties": {"volsize": "4G"}},),
}


async def main() -> None:
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in entries))

        # Resolve the role's variables before any host is contacted: the
        # inventory's zfs role mappings, overlaid with the call-site overrides.
        # A rejected value raises here (a pydantic ValidationError, which is a
        # ValueError), not mid-run.
        vars_set = resolve_vars(ZfsVars, "zfs", entries, overrides=ZFS_OVERRIDES)
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = zfs(vars_set)

        # Dry preview: one wave deep. Facts are still gathered over SSH
        # (read-only) so the plan reflects each host's real pre-deployment
        # state, but the run parks on the first barrier and applies nothing.
        report, _hosts = await run_waves(entries, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH, each barrier closing its own wave.
        report, _hosts = await run_waves(entries, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema; the
        # message names the offending entry by its list index.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError:
        # an unknown key, a bad pool/volume mapping, or a truthy scoped-out
        # flag), or the role body's own hard error (a create-only ZFS property
        # that drifted on an existing dataset, or an unparseable import probe).
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
