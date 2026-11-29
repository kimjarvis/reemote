# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``dotfiles`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.dotfiles`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``dotfiles`` role mapping (``repo``, ``repo_version``, ``repo_accept_hostkey``,
   ``repo_local_destination``, ``home`` and ``files`` -- the fields of
   :class:`~reemote.roles.dotfiles.DotfilesVars`) is bound under the bare field
   names, the call-site ``DOTFILES_OVERRIDES`` below wins over them, and a bad
   value raises before any host is contacted.
3. Build the deploy -- ``dotfiles(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs. The role yields its single barrier -- ``fact(server.Home)``
   -- *inside* the body, not in a gather-then-run split, and ``run_waves`` owns
   the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines. Nothing elevates: the clone and every symlink land inside the login
user's own home, exactly like the Ansible play's ``become: false``.

Installing and running
----------------------

The role needs no extras -- it renders no template (no Jinja2, no PyYAML), it
only clones a repository and links files. Run it with::

    uv run python examples/roles/dotfiles.py

The call-site ``overrides`` channel
-----------------------------------

``DOTFILES_OVERRIDES`` narrows ``files`` to two names that exist at the root of
the default checkout, so the demonstration drives the per-name ``files.link``
loop on real targets rather than the upstream default four (whose ``.zshrc``
presupposes zsh). Everything else stays at upstream's ``defaults/main.yml``:
the public ``geerlingguy/dotfiles`` repository, its ``master`` branch, checked
out into ``~/Documents/dotfiles``. Overrides and the inventory mapping both use
the model's bare field names -- there is no key prefix anywhere. Precedence is
model defaults < inventory role mapping < these overrides. Point ``repo`` at
your own dotfiles repository (an ``https`` URL, or an ``ssh://`` one that the
login user's own ``known_hosts`` can resolve) to run the role as intended.

The stream and the home barrier
-------------------------------

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function, so ``dotfiles(vars_set)``
is *called*, not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep,
and the role's *only* barrier is that first wave: the run parks at
``barrier: Home -> unknown until run``. Because the clone destination and every
link path are built from that resolved home, nothing past the barrier is faked
-- no request is planned and nothing is applied.

The real run is two waves: ``fact(server.Home)`` closes wave 0; the
``git.repo`` clone/update and one ``files.link`` per name (each carrying
``force=True`` and ``create_remote_dir=True``, so the play's probe + ``absent``
+ ``directory`` + ``link`` quartet lives inside the one request) run in wave 1,
in yield order so the checkout lands before the links that point into it. There
is no checkpoint -- upstream has no handler, so a checkpoint would report to
nobody.

Convergence is what the offline pytest suite pins: on a rerun against a
converged host the repository reads ``already up to date`` (no fetch, no pull)
and every link reads ``already exists`` -- the whole stream still runs, but no
entry changes. Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit
nothing at all -- the role's family guard is its body's opening ``if``, so such
a host (the Ansible role has no OS dispatch to branch on) returns before its
first ``yield`` and appears in no wave.

Sharing the demo host
---------------------

The role edits the *login user's own dotfiles* on the demo host, and the link
operation is ``force=True``: a regular file standing where a symlink belongs is
replaced. Check ``ls -la ~`` first (and back up any real ``~/.vimrc``/
``~/.gitignore`` you care about) before running this against a machine you use.
After a real run the checkout lives in ``~/Documents/dotfiles`` and the names in
``files`` are symlinks into it. To undo a real run::

    ssh <user>@<host> 'rm -f ~/.zshrc ~/.gitignore ~/.inputrc ~/.vimrc'
    ssh <user>@<host> 'rm -rf ~/Documents/dotfiles'

Only remove links (``-f`` drops a symlink but would also delete a real file --
restore any backup over it afterwards). The role changes nothing else: no
package, no service, no system file, nothing elevated.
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
from reemote.roles import DotfilesVars, dotfiles

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# They use the model's bare field names (``files``) -- the same names the
# inventory's ``dotfiles`` role mapping uses -- and win over it for every host.
# Two root-level names of the default checkout keep every symlink real; a
# nested name (e.g. ``.config/git/config``) would work too -- ``files.link``'s
# ``create_remote_dir`` makes the parent folder -- but would dangle unless the
# repository actually carries that path. ``resolve_vars`` validates the tuple,
# rejecting empty or absolute entries before any host is contacted.
DOTFILES_OVERRIDES = {
    "files": [".gitignore", ".vimrc"],
}


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's dotfiles role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            DotfilesVars, "dotfiles", inventory, overrides=DOTFILES_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barrier and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = dotfiles(vars_set)

        # Dry preview: one wave deep. The role's single barrier is that wave,
        # so the run parks on the home read -- the clone destination and every
        # link path are built from it, so nothing is planned past it and
        # nothing is applied. run_waves owns the hosts it materializes and
        # closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the home barrier) ==")
        print(report.tree())

        # Real run: both waves, planned and applied in lockstep across hosts
        # over SSH -- the home read, then the clone/update and the per-name
        # symlinks, all unprivileged inside the login user's own home.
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
        # A rejected role variable (pydantic's ValidationError, or a
        # RoleVarsError for an unknown key in the dotfiles mapping, is a
        # ValueError). The deploy body itself raises nothing: a host outside
        # the target families, or one whose home cannot be resolved, is
        # skipped rather than failing the run.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- a refused
        # ``git clone`` (an unreachable repository, or an ``ssh://`` URL the
        # login user's known_hosts cannot resolve) or a failed ``ln -s``.
        # Print that message -- no traceback -- and exit non-zero so the
        # failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
