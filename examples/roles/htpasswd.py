# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``htpasswd`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.htpasswd`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` naming the offending entry
   before any host is materialized or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``htpasswd`` role mapping (``credentials``, ``required_packages``,
   ``nolog`` -- the fields of
   :class:`~reemote.roles.htpasswd.HtpasswdVars`) is bound under the bare
   field names, and a bad value raises before any host is contacted. The demo
   credentials are written into each entry's mapping (reemote's ``host_vars``
   channel), because the managed path and its owning group are per family --
   ``/etc/apache2/.htpasswd`` ``root:www-data`` on Ubuntu, ``/etc/httpd/.htpasswd``
   ``root:apache`` on RedHat, exactly upstream's two molecule scenarios. A
   call-site ``overrides=`` mapping would instead reach every host alike.
3. Build the deploy -- ``htpasswd(vars_set)`` is the role's whole task list,
   one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs: the read-back of each managed file is a
   ``fact(FileContents)`` barrier *inside* the body, not a separate ``run()``
   call. ``run_waves`` owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's
``SimulatedHost`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``): each plain ``Host`` lazily opens
an asyncssh connection from its ``connection`` data, gathers facts and runs
commands for real. Edit ``inventory.json`` in the current working directory to
target your machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by
``asyncio.run``.

Installing and running
----------------------

The role needs no extra: the hashing (``$apr1$``, ``{SHA}``, bcrypt and DES
all supported) ships as plain standard-library Python in the ``files`` module
(``files.htpasswd``), done control-side, so no password ever crosses to the
host as a command argument and nothing needs installing on the controller.
Run it with::

    uv run python examples/roles/htpasswd.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass plans the
package request and parks at the first ``FileContents`` barrier
(``barrier: FileContents -> unknown until run``), reading no file and applying
no request. Run the whole program a second time and the apply pass reports no
change: the packages are installed, every managed line's stored hash verifies
against the desired password (so the file content is recomputed byte-identical
despite the random salt), and the ownership and mode already match.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. Within the two target
families only the package task dispatches per host: ``apt.packages``
(``apache2-utils``) on Ubuntu, ``dnf.packages`` (``httpd-tools``) on RedHat --
every other request, the read barrier and the write pair, is shared.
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
from reemote.roles import HtpasswdVars, htpasswd

# The demo's two users, per target family -- upstream's ``htpasswd_credentials``
# list, spelled the way each family's molecule scenario spells it: the path its
# webserver reads and the group that webserver runs as. They are written into
# the inventory entry's ``htpasswd`` mapping below, the channel that varies per
# host (call-site ``overrides`` reach every host alike). Each group is created
# by the family's webserver package -- ``apache2`` / ``httpd`` -- which is why
# upstream runs that role first; on a host without it the install's ``chown``
# fails there exactly as Ansible's task would.
DEMO_CREDENTIALS: dict[str, tuple[dict[str, object], ...]] = {
    "Ubuntu": (
        {
            "path": "/etc/apache2/.htpasswd",
            "name": "admin",
            "password": "change-me-admin",
            "owner": "root",
            "group": "www-data",
        },
        {
            "path": "/etc/apache2/.htpasswd",
            "name": "deploy",
            "password": "change-me-deploy",
            "owner": "root",
            "group": "www-data",
            "hash_scheme": "sha1",
        },
    ),
    "RedHat": (
        {
            "path": "/etc/httpd/.htpasswd",
            "name": "admin",
            "password": "change-me-admin",
            "owner": "root",
            "group": "apache",
        },
        {
            "path": "/etc/httpd/.htpasswd",
            "name": "deploy",
            "password": "change-me-deploy",
            "owner": "root",
            "group": "apache",
            "hash_scheme": "sha1",
        },
    ),
}


def bind_credentials(inventory: list[dict]) -> None:
    """Give each in-family entry its family's ``htpasswd`` role mapping.

    The inventory's ``roles`` mapping is reemote's ``host_vars`` equivalent, so
    this is what a shipped inventory would already carry; hosts in no target
    family get nothing, and the role's guard skips them regardless.
    """
    for entry in inventory:
        credentials = DEMO_CREDENTIALS.get(entry.get("family", ""))
        if credentials is None:
            continue
        entry.setdefault("roles", {})["htpasswd"] = {"credentials": credentials}


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Give every target entry its family's credentials, then resolve the
        # role's variables before any host is contacted: the model defaults,
        # overlaid with the inventory's htpasswd mappings. A rejected value --
        # a relative path, a colon in a name, a non-octal mode, an unsupported
        # hash scheme, or a key that names no field -- raises here, not mid-run.
        bind_credentials(inventory)
        vars_set = resolve_vars(HtpasswdVars, "htpasswd", inventory)
        # The role's whole task list: one per-host generator, barriers and
        # all. A plain (non-async) factory, so it is called, not awaited.
        deploy = htpasswd(vars_set)

        # Dry preview: the run parks at the first FileContents barrier,
        # reading no remote file and applying no request. run_waves owns the
        # hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH, each barrier closing its own wave.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema; the
        # message names the offending entry, and no host was contacted.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError and a
        # RoleVarsError for an unknown key are both a ValueError), or the
        # role body's own hard error. Each is raised before any request runs,
        # so nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed
        # error whose message names the host and the failing command.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
