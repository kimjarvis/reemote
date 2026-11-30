# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``backup`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.backup`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: each entry's ``backup``
   role mapping is bound under the bare field names (``hour`` there is Ansible's
   ``backup_hour``), and a bad value raises before any host is contacted. With no
   mapping anywhere in the inventory the library defaults apply, which is what
   this script demonstrates -- including ``backup_user`` falling back to the
   inventory login name, so ``backup_path`` becomes that user's
   ``~backupuser/backups``.
3. Build the deploy -- ``backup(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware driver
   a role needs. There is nothing to wait for here: the role ships no
   ``handlers/main.yml`` and reads nothing between its tasks, so both passes are
   exactly one wave deep, and ``run_waves`` still owns the host connections and
   closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function, so ``backup(vars_set)``
is *called*, not awaited.

Installing and running
----------------------

The role needs no extra: both files are rendered as plain f-strings, so there is
no Jinja2 and no PyYAML. Run it with::

    uv run python examples/roles/backup.py

**This program writes to real hosts.** It creates the backup directory, drops
``backup.sh`` and ``backup-exclude.txt`` into it and installs a nightly cron
entry, so point ``inventory.json`` at machines you own. The role installs no
packages of its own -- exactly like upstream's Requirements section, it assumes
``rsync`` and a cron daemon are already present (``setup.yml`` or your base
image is the place to install them). SSH access to each Ubuntu or RedHat host
with passwordless sudo (or a ``privilege`` section in the inventory): every file
request carries ``sudo=True``, because the directory and both files are owned by
a named user, which only root can arrange, and reemote has no play-level
``become``.

Before the first run, edit ``backup_remote_connection`` in the inventory to the
rsync destination that actually exists -- the shipped default,
``user@backup.example.com``, is a placeholder, and the generated script only
runs at 03:00, so nothing fails during the deploy itself. The remaining knobs are
all optional: ``directories`` replaces the two derived ``~/domains``/
``~/repositories`` paths, ``exclude_items`` the three default rsync excludes,
``identifier`` the remote subdirectory name, ``remote_connection_ssh_options``
the ``-e 'ssh ...'`` argument, and ``remote_host_name`` together with
``remote_host_key`` adds the backup server's key to ``/etc/ssh/ssh_known_hosts``
(both must be set; either alone is the upstream no-op).

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. Because the body yields no
barrier, the dry pass plans the *whole* wave -- every request and what it would
do, applied as nothing at all. A converged rerun is the honest preview: run the
whole program a second time and it reports no change, because the directory
exists with its mode and owner, both files hold the rendered bytes, and the cron
entry is already in the table under its ``Backup cron job`` name.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. There is nothing else to
branch on: the upstream role carries no per-family variables, no setup include
and no package task, so both families get the identical six requests.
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
from reemote.roles import BackupVars, backup


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's backup role mapping over the model defaults. A rejected
        # value -- a cron state that is neither present nor absent, backup_mysql
        # turned on, an unknown key -- raises here, not mid-run. Nothing is
        # overridden, so the library defaults (and each host's login user) decide
        # every path.
        vars_set = resolve_vars(BackupVars, "backup", inventory)
        # The role's whole task list: one per-host generator. A plain
        # (non-async) factory, so it is called, not awaited.
        deploy = backup(vars_set)

        # Dry preview. The role has no barrier, so this is not the usual
        # one-wave-deep stub: the whole wave is planned, and each line says what
        # would happen. run_waves owns the hosts it materializes and closes them
        # itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, the whole wave) ==")
        print(report.tree())

        # Real run: the same single wave, planned and applied over SSH. The
        # backup user's crontab is edited unprivileged when that user is the
        # login user, and elevated when backup_user is root.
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
        # A rejected role variable (pydantic's ValidationError and a RoleVarsError
        # for an unknown key in the backup mapping are both a ValueError), or the
        # role body's own hard error: a backup_user that names a third user's
        # crontab, or a host with neither a backup_user nor a connection username
        # to derive one from. Both are raised while the host's plan is built,
        # ahead of the first request, so nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- a mkdir in a
        # home directory sudo cannot reach, a crontab the target has no cron
        # daemon for. Print that message -- no traceback -- and exit non-zero so
        # the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
