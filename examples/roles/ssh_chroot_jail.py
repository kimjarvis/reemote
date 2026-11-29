# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``ssh_chroot_jail`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.ssh_chroot_jail`; this script is the runnable artifact -- a
plain ``main()`` that does what every reemote program does, with no shared
runner and no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``ssh_chroot_jail`` role mapping (``jail_path``, ``group_name``, ``users``,
   ``dirs``, ``devs``, ``bins``, ``copy_extra_items``, ``sshd_jail_config`` and
   the rest of the :class:`~reemote.roles.SshChrootJailVars` fields) is bound
   under the bare field names, the call-site ``JAIL_OVERRIDES`` below wins over
   them, and a bad value raises before any host is contacted.
3. Build the deploy -- ``ssh_chroot_jail(vars_set)`` is the role's whole task
   list plus its four handlers, one per-host generator -- and drive it with
   ``run_waves``, the barrier-aware driver a role needs: the device ``creates:``
   gate, the ``mknod``/``readlink``/``l2chroot`` commands and the handler
   notification are barriers *inside* the body, not extra ``run()`` calls.
   ``run_waves`` owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

The call-site ``overrides`` channel
-----------------------------------

``JAIL_OVERRIDES`` below is handed to ``resolve_vars`` and wins over the
inventory's ``ssh_chroot_jail`` role mapping for every host. Overrides and the
inventory mapping both use the model's bare field names -- there is no key
prefix anywhere -- so ``roles.ssh_chroot_jail.group_name`` in the inventory and
``group_name`` here set the same field. Precedence is model defaults < inventory
role mapping < these overrides.

The shipped ``inventory.json`` carries no ``ssh_chroot_jail`` role mapping, so
these overrides decide the run: ``users`` is left empty and the group name
stays the upstream ``ssh_jailed``, which has no members. That is deliberate --
see the warning below -- so this run builds the jail (the directories, the four
device nodes, ``l2chroot``, the binaries and their libraries, the ``/etc``
files, the group) and writes the ``Match group`` block without confining a real
account.

Read the safety note as the warning it is: this role edits
``/etc/ssh/sshd_config`` and restarting sshd is one of its handlers. A ``Match``
block only affects members of the jailed group, so an empty ``users`` list cannot
lock anyone out -- but the moment you list an account, the account's login
happens *inside* the jail: ``ChrootDirectory`` requires the jail and every path
above it to be root-owned and not group- or world-writable, and the jail's
``/etc/passwd`` is a snapshot the handler copies, so it goes stale as soon as the
host's changes. Add one account, log in as it, and only then add the rest.

Installing and running
----------------------

The role needs **no extra**: both templated files (``ssh-chroot.conf`` and
``l2chroot``) are rendered in plain Python -- the tmpfiles config is one
formatted line per device, and the ``l2chroot`` script is carried verbatim with
its single ``{{ ssh_chroot_jail_path }}`` placeholder substituted -- so neither
``jinja2`` nor ``pyyaml`` is imported. Naming any other ``l2chroot_template``
raises, because a custom template is a Jinja2 file this role takes on no
dependency for.

Run it with::

    uv run python examples/roles/ssh_chroot_jail.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
``run_waves`` plans the directories and the prerequisite install, parks on the
``fact(DirectoryEntries)`` barrier and stops (``barrier: DirectoryEntries ->
unknown until run``), gathering nothing and applying nothing. A converged rerun
is the honest preview: run the whole program a second time and it reports no
change, notifies no handler and emits no ``mknod``, because the directories
exist, all four device nodes are listed in ``<jail>/dev``, every binary is copied
at its asserted mode, the ``Match`` block is already fenced in the config, and
the group is present. The one shell it does run is the ``readlink`` read the
binary copies need before they can be planned (D17), and it changes nothing.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. The Alpine entry of the
shipped inventory is therefore skipped, which is also how the role's missing
``vars/Alpine.yml`` branch would have failed upstream.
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
from reemote.roles import SshChrootJailVars, ssh_chroot_jail

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``jail_path``, ``group_name``,
# ``users``) -- the same names the inventory's ``ssh_chroot_jail`` role mapping
# uses -- and win over it for every host. ``users`` stays empty so no real
# account is confined by a demo run; the jail itself is built and can be
# inspected (or torn out) without affecting any login.
JAIL_OVERRIDES = {
    "jail_path": "/var/jail",
    "group_name": "ssh_jailed",
    "users": (),
}


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's ssh_chroot_jail role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            SshChrootJailVars, "ssh_chroot_jail", inventory, overrides=JAIL_OVERRIDES
        )
        # The role's whole task list and handlers: one per-host generator,
        # barriers and all. A plain (non-async) factory, so it is called.
        deploy = ssh_chroot_jail(vars_set)

        # Dry preview: one wave deep. run_waves plans the prerequisite install
        # and the nine jail directories, parks on the DirectoryEntries barrier
        # and stops, so nothing here says whether the devices will be created or
        # sshd restarted.
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: the waves, planned and applied in lockstep across hosts over
        # SSH -- the device gate, the configs and binaries, the one checkpoint
        # that selects which hosts get the skeleton copy and the four handlers,
        # and the ``mknod``/``readlink``/``l2chroot``/``libns*`` command barriers.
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
        # A rejected role variable (pydantic's ValidationError is a ValueError):
        # a custom l2chroot template, a device type outside c/b/p, an account
        # name carrying a newline. All are raised while the variables resolve, so
        # no host has been touched yet.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including a
        # non-zero ``mknod`` or ``l2chroot``, which fails the play exactly as the
        # Ansible ``command:`` task did.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
