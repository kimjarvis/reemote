# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``github_users`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.github_users`; this script is the runnable artifact -- a
plain ``main()`` that does what every reemote program does, with no shared
runner and no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory and validate it up front with ``validate_inventory``, so a
   malformed file fails with an ``InventoryError`` naming the offending entry
   before any host is materialized or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``github_users`` role mapping (``users``, ``absent``,
   ``authorized_keys_exclusive``, ``url`` and ``become_method``, under the bare
   field names) is bound there, the call-site ``GITHUB_USERS_OVERRIDES`` below
   wins over it, and a bad value raises before any host is contacted.
3. Build the deploy -- ``github_users(vars_set)`` is the role's whole three-task
   list, one per-host generator -- and drive it with ``run_waves``, the
   barrier-aware driver a role needs. The stream is two request waves around
   one ``control`` barrier: the ``user`` creations, then the control-side
   fetch of every ``<github_url>/<user>.keys`` body, then the
   ``user_authorized_keys`` writes and the ``github_users_absent`` removals in
   the role's task order. ``run_waves`` owns the host connections and closes
   them itself.

**This example creates a real account and rewrites its key file.** The
overrides manage one GitHub account -- the repository owner's login, whose
published keys GitHub serves at ``https://github.com/<login>.keys`` -- and
delete a namespaced ``reemote-gone``, which no demo host has, so the removal
plans nothing. Edit the login to your own before running it anywhere. Nothing
the host logs in as is touched: on the shipped demo inventory the logins are
``supervisor`` and ``alpine``, and every request asks for root, because
``useradd``/``usermod``/``userdel`` and any write into another user's
``~/.ssh`` are privileged. *Which* tool is asked for is the family default
(deviation D9): ``sudo`` on the Ubuntu and RedHat hosts, ``doas`` on the
Alpine one, which ships no sudo at all -- set ``become_method`` to pick
another. The key transfer itself stays unprivileged -- the spool-and-install
pair elevates only the final ``cp``.

Three families run, because the upstream tasks carry no OS branch at all: the
Ubuntu and RedHat hosts create the account with ``/bin/bash``, the Alpine host
with ``/bin/sh`` (deviation D2 -- a stock Alpine image ships no bash). On
Alpine the account tooling is detected rather than assumed: BusyBox's own
``adduser``/``deluser`` are rendered when the ``addgroup`` applet resolves to
the ``busybox`` binary and the shadow tools otherwise, so no ``shadow`` package
is needed on a stock image while an Ubuntu host carrying ``busybox-static``
keeps ``useradd`` (GitHub issues #77, #89; deviation D8). ``sudo`` is not
needed either, and that too
is the library's doing rather than the role's: an operation's elevated *read*
fallback -- the one that re-verifies a key file inside a home the login user
cannot read -- picks its own tool, probing ``sudo`` then ``doas`` then ``su``
unless the inventory names one with ``privilege.method`` (issue #78), so a
sudo-less image converges on a **repeat** run exactly as the first one does
(deviation D10).

Installing and running
----------------------

The role renders nothing, so no ``reemote[templates]`` extra is needed. It also
needs **outbound HTTPS from the control machine** to ``github.com`` (or
whatever ``url`` says): the ``.keys`` bodies are fetched here, not on the
target. Run it with::

    uv run python examples/roles/github_users.py

``main`` drives the deploy twice: a ``dry=True`` preview first, then the real
apply. The dry pass stops at the ``control`` barrier, so it plans wave 0 --
every ``useradd`` -- and no key write, because the key requests take the
fetched bodies as their input. The rerun of the whole program is the honest
preview: on a converged host every request reports no change, although the
bodies are fetched again to make the comparison.

A host whose ``family`` is outside the three target families emits nothing at
all -- the family guard is the body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave.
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
from reemote.roles import GithubUsersVars, github_users

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# ``kimjarvis`` is the repository owner's GitHub login, and GitHub serves that
# account's public keys at ``https://github.com/kimjarvis.keys`` -- which is
# what the role's second task reads, so the name has to be a real account. The
# deletion entry is a namespaced account no demo host has: the task runs and
# plans nothing. Overrides use the model's bare field names -- the same names
# the inventory's ``github_users`` role mapping uses -- and win over it for
# every host.
GITHUB_USERS_OVERRIDES = {
    "users": ("kimjarvis",),
    "absent": ("reemote-gone",),
    "authorized_keys_exclusive": True,
}


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(f"{e['host']} ({e['family']})" for e in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's github_users role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic
        # ValidationError, which is a ValueError -- with nothing applied.
        vars_set = resolve_vars(
            GithubUsersVars, "github_users", inventory, overrides=GITHUB_USERS_OVERRIDES
        )
        # The role's whole task list: one per-host generator, barriers and
        # all. A plain (non-async) factory, so it is called, not awaited.
        deploy = github_users(vars_set)

        # Dry preview: the creations are planned, and the run parks on the
        # ``control`` barrier -- the key writes depend on bodies this run will
        # not fetch.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview) ==")
        print(report.tree())

        # Real run: wave 0 applies the ``useradd``s, the barrier fetches every
        # ``.keys`` body control-side, wave 1 writes the key files and runs the
        # deletions -- in the role's task order.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON -- or a
        # ``.keys`` URL was unreachable: the barrier raises OSError out of the
        # run, after the accounts exist and before any key file is written.
        # Python's own message already names the file or the URL, so print
        # just that.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable: a blank account name, a duplicate in one
        # list, a non-http ``url``, an unknown ``become_method``, or a
        # ``.keys`` body that is not UTF-8 text.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed
        # error whose message names the host and the failing command.
        # Print that message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
