# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``users`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.users`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner
and no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is
   materialized or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``users`` role mapping (``groups_to_create``, ``users``, ``deleted``,
   ``create_per_user_group`` and the rest of the
   :class:`~reemote.roles.users.UsersVars` fields) is bound under the bare
   field names, the call-site ``USERS_OVERRIDES`` below wins over them, and a
   bad value raises before any host is contacted.
3. Build the deploy -- ``users(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs. The users role takes *no* barrier on this
   configuration (the one ``fact(Users)`` read only appears when a user
   combines ``update_password: on_create`` with a password), so its whole
   stream is a single request wave: groups, per-user groups, users and key
   pairs, authorized keys, profiles, and the deletions last. ``run_waves``
   owns the host connections and closes them itself.

**This example creates and removes real accounts.** The overrides below
manage a clearly namespaced demo user (``reemote-demo``) and delete a
likewise namespaced ``reemote-gone``; nothing you log in as is touched. On a
real host the run still needs root: every request carries ``sudo=True``,
because ``groupadd``/``useradd``/``usermod``/``userdel`` and any write into
another user's home are privileged (the transfers stay unprivileged -- the
spool-and-install family elevates only the final ``cp``).

Unlike the pytest suite -- which injects the test framework's
``SimulatedHost`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``): each plain ``Host`` lazily opens
an asyncssh connection from its ``connection`` data, gathers facts and runs
commands for real. Edit ``inventory.json`` in the current working directory
to target your machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by
``asyncio.run``. The factory itself is a plain (non-``async``) function, so
``users(vars_set)`` is *called*, not awaited.

Installing and running
----------------------

The role renders nothing: its profile block is plain text and every other
file is written by an operation, so no ``reemote[templates]`` extra is
needed. Run it with::

    uv run python examples/roles/users.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. Because this configuration
has no barrier, the dry pass *plans the whole wave* and applies nothing. A
converged rerun is the honest preview: run the whole program a second time
and it reports no change anywhere -- the groups exist with their gids, the
demo account carries its shell, comment, home and empty secondary-group
membership, its key pair and authorized key are in place, the profile block
is byte-identical between its markers, and the deleted account is already
gone.

On a *live* Ubuntu host, however, the second pass used to fail (exit 1):
``useradd -m`` creates the home as ``0750`` (Ubuntu's ``login.defs``
``HOME_MODE``) and the login user is not in that group, so the unprivileged
idempotence probes could not traverse into it -- the existing ``.ssh``
directory, key pair and authorized keys all read as *absent*, and the
re-planned ``ssh-keygen`` then collided with the private key that was really
there. That half is GitHub issue #71 (``server.ssh_keypair`` and
``server.user_authorized_keys``), now fixed: both re-probe elevated, so a
pair hidden under a locked home reads as present and no regeneration is
planned. The profile half of the same blindness -- ``files.transform``'s
rewrite churn -- is GitHub issue #70, now closed: an absent answer from under
a directory the login cannot traverse earns an elevated re-probe, so the block
reads as already in place. Live convergence for the key pair landed with the
#71 fix, not with a change to the role.

The role runs the identical stream on every Ubuntu and RedHat host -- its
tasks are distribution-neutral, which is exactly the upstream role's platform
list (EL, Fedora and Ubuntu) minus the Alpine branch it never had. Hosts
outside those families emit nothing at all -- the role's family guard is its
body's opening ``if``, so such a host returns before its
first ``yield`` and appears in no wave.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the accounts back too. The
first pass is the role itself run again: the creations emptied, and every
account the demo made named in ``deleted`` -- the variable upstream's
``users_deleted`` list is, and the role's own removal tasks are what turn it into
``userdel``.

``remove: True`` is the whole teardown for the account's files. The demo's
generated key pair, the ``.profile`` block written between the REEMOTE markers
and the ``authorized_keys`` file the key task appended all live under the home,
and ``userdel -r`` takes the home; ``create_per_user_group`` is on, so the
plan's ``deleted_groups`` removes the login group in the same pass. The block
needs no inverse transform precisely because it never left the home -- unlike a
``/etc/profile.d`` file, there is no shared shell configuration to un-edit.

One artifact survives the role, which is why the second pass exists: a group
named by ``groups_to_create`` is created by this role and never deleted by it,
whatever happens to its members. The demo's ``developers`` group is its own,
pinned to gid 10000, so ``server.group(present=False)`` retires it -- fact-gated,
so a host where the group predates the demo is left as it was found. A site that
shares that gid with a real group loses it, the same honest limit the swap
example documents for its ``absent`` state.

The demo's second deletion entry, ``reemote-gone``, is carried over unchanged. It
names an account the demo never created, so on the undo host it is the no-op it
was on the first run -- and it keeps the rerun an honest picture of what the
role was asked to delete.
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
    OperationRequest,
    PrivilegeError,
    op,
    resolve_vars,
    run,
    run_waves,
    server,
    validate_inventory,
)
from reemote.roles import UsersVars, users
from reemote.roles.users import TARGET_FAMILIES

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# A namespaced demo account exercises the whole task list -- a pinned
# ``developers`` group, a per-user group, secondary-group stripping, a
# profile block, a generated key pair and an authorized key -- and one
# deletion entry shows the removal pass. Overrides use the model's bare
# field names -- the same names the inventory's ``users`` role mapping uses
# -- and win over it for every host.
USERS_OVERRIDES = {
    "groups_to_create": ({"name": "developers", "gid": 10000},),
    "users": (
        {
            "username": "reemote-demo",
            "name": "Reemote demo account",
            "groups": ("developers",),
            "append": True,
            "profile": "export REEMOTE_DEMO=1",
            "ssh_key": (
                (
                    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI0000000000000000"
                    "000000000000000000000000 reemote-demo@example.com"
                ),
            ),
            "generate_ssh_key": True,
        },
    ),
    "deleted": ({"username": "reemote-gone", "remove": True},),
}


# Every account the undo hands back: the ones the demo's
# ``users`` list creates, with their homes, plus the deletion entry the
# demo already carried -- removing an absent account is a no-op.
_UNDO_DELETED = tuple(
    {"username": spec["username"], "remove": True}
    for spec in USERS_OVERRIDES["users"]
) + tuple(USERS_OVERRIDES["deleted"])
# The group ``groups_to_create`` made: the role has no removal for it,
# so this pass names it.
_UNDO_GROUP = USERS_OVERRIDES["groups_to_create"][0]["name"]


def undo_users(host: Host) -> Generator[OperationRequest]:
    """Remove the group the role created and never deletes.

    One fact-gated request: ``server.group`` reads ``/etc/group``
    first, so a host whose group predates the demo plans nothing.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        server.group,
        name="Remove the demo group.",
        group=_UNDO_GROUP,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the role's own deletion pass, then the group it leaves behind."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    # The role-run-again shape: the same factory over the same inventory with
    # the creations emptied and every demo account named in ``deleted``. The
    # role's own tasks do the rest -- ``userdel -r`` for the account, its home
    # and its ``.profile`` block, and the per-user group with it.
    removing = resolve_vars(
        UsersVars,
        "users",
        inventory,
        overrides={
            **USERS_OVERRIDES,
            "users": (),
            "groups_to_create": (),
            "deleted": _UNDO_DELETED,
        },
    )
    await run_waves(entries, users(removing))
    await run(entries, undo_users)
    print("\n== Undo pass: the demo account, its home and its group removed ==")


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

        # Resolve the role's variables before any host is contacted: the
        # inventory's users role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic
        # ValidationError, which is a ValueError -- not mid-run.
        vars_set = resolve_vars(UsersVars, "users", inventory, overrides=USERS_OVERRIDES)
        # The role's whole task list: one per-host generator, barriers and
        # all. A plain (non-async) factory, so it is called, not awaited.
        deploy = users(vars_set)

        # Dry preview. With no barrier on this configuration the pass plans
        # the entire single wave and applies nothing -- the honest shape of
        # a barrier-free role under run_waves (like git and nodejs).
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview) ==")
        print(report.tree())

        # Real run: the one wave, planned and applied in lockstep across
        # hosts over SSH -- groups, per-user groups, users and key pairs,
        # authorized keys, profile blocks, and the deletions last.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        # Python's own message already names the file and the reason, so
        # print just that -- no host was contacted and there is no traceback
        # worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable: pydantic's ValidationError is a
        # ValueError, so a blank username, a non-sequence ``users`` value or
        # an unknown ``update_password`` fails here, while the inventory is
        # resolved, with nothing applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed
        # error whose message names the host and the failing command. Print
        # that message -- no traceback -- and exit non-zero so the failure
        # stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded demo account on an otherwise clean run must fail the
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
