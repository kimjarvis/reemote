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

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the credential files back too.
The pass mirrors the role's own merge: read the file, keep the lines that are
not the demo's, write them back -- or delete the file when nothing else was in
it.

That read is why this pass carries a barrier and the other undos in this
directory do not. The role is additive (``merge_credentials`` preserves a file
it did not write), so the only way to be subtractive without losing somebody
else's user is the same ``FileContents`` read the role's own write depends on.
A pass that simply deleted ``/etc/apache2/.htpasswd`` would take a site's real
credentials with the demo's.

Two shapes fall out of the read. Lines remain -- the file was there before the
demo, or another role's user shares it -- so the pass re-installs what is left,
carrying the last credential's owner, group and mode exactly as the role's
install pair did. No lines remain -- the file was the demo's own -- so
``files.file(present=False)`` deletes it, which is the state the host arrived in.

The paths and names come from this example's ``DEMO_CREDENTIALS``, the same
mapping ``bind_credentials`` wrote into each inventory entry, so a demo that
gains a user or moves its file gains the matching teardown line for free. One
file per request pair, in first-appearance order, as the role groups them.

``apache2-utils`` and ``httpd-tools`` stay installed. The role asks for them as
the tool that edits the file rather than as the demo's payload, they are the
packages a box running a webserver wants anyway, and on Debian
``apache2-utils`` is entangled with ``apache2`` -- removing it here could take
the webserver with it, which is a far worse residue than an unused utility.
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
    PrivilegeError,
    StageItem,
    fact,
    files,
    op,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import HtpasswdVars, htpasswd
from reemote.roles.htpasswd import DEFAULT_MODE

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


def undo_htpasswd(host: Host) -> Generator[StageItem, Any]:
    """Un-merge the demo's users from each file it touched.

    One ``FileContents`` barrier per file, then either the rewrite or
    the deletion -- the same read the role needed to merge, so the
    pass cannot invent content the host never had.
    """
    credentials = DEMO_CREDENTIALS.get(host.family)
    if credentials is None:
        return
    for path in dict.fromkeys(str(item["path"]) for item in credentials):
        names = {
            str(item["name"]) for item in credentials if item["path"] == path
        }
        last = [item for item in credentials if item["path"] == path][-1]
        owner = str(last["owner"])
        group = str(last["group"])
        mode = str(last.get("mode", DEFAULT_MODE))
        current = yield fact(files.FileContents, path=path)
        if current is None:
            continue
        kept = [
            line
            for line in current.splitlines()
            if line.split(":", 1)[0] not in names
        ]
        if not kept:
            yield op(
                files.file,
                name=f"Remove {path}.",
                path=path,
                present=False,
                sudo=True,
            )
            continue
        yield op(
            files.install,
            name=f"Remove the demo users from {path}.",
            content="\n".join(kept) + "\n",
            dest=path,
            mode=mode,
            user=owner,
            group=group,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the the two families the demo has credentials for the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in DEMO_CREDENTIALS]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run_waves(entries, undo_htpasswd)
    print("\n== Undo pass: the demo's credential lines removed from both files ==")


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
        demo_ok = True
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
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded basic-auth user on an otherwise clean run must fail the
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
