# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: create and remove files as a real target account with ``su``.

This is a *usage* example, not part of the library. It is the ``su``
counterpart of ``privilege_sudo_pw.py`` -- same two-phase ``run`` flow over the
real asyncssh transport -- but the operations ask to elevate with ``su=True``
instead of ``sudo=True``.

Only *default* ``su`` is supported: ``su <user> -c '<command>'``, with no login
shell (``su -l``), no environment preservation and no shell override. As with
sudo, the deploy script never names a user or a password -- it only asks for
``su=True`` -- so the run-as target and the credential come from the inventory
``privilege`` section alone:

- ``su_user`` is the target of ``su <user> -c``. Since ``su`` defaults to
  ``root``, a ``su_user`` of ``root`` (or none at all) collapses to a bare
  ``su -c '<command>'``.
- ``su_password`` supplies the target's password. ``su`` has no ``-A`` askpass
  mechanism like sudo, so reemote generates a small helper on the host that
  prints the password and pipes it to su's stdin
  (``env REEMOTE_SU_PASSWORD=... <helper> | su ...``), which works over
  asyncssh's non-interactive channels. Without a password, plain ``su`` is
  used (which assumes the login user may already become the target).

Combining escalations. An operation may be flagged both ``sudo=True`` and
``su=True``; they are then applied in a fixed order -- ``sudo`` then ``su`` --
so ``sudo`` is the outer escalation and runs ``su`` inside it
(``sudo ... su <user> -c ...``). ``privilege_combined.py`` demonstrates that
chain; this example flies each flag on its own requests -- and its second pair
shows the one run-as form the sudo demo does not: a *non-root* ``sudo_user``.

The target is a real account the standalone provisioner creates. ``su``
authenticates the *target account's own* password, and no account on the demo
fleet -- not ``root``, whose password is locked on the Enterprise Linux images
-- has one to give, so run the standalone ``provision_privilege.py --inventory
inventory.json --present True`` first: it creates the unprivileged
``reemote_su_demo`` account on every family and sets its password from
``REEMOTE_SU_PASSWORD``. That variable is an operator secret kept out of the
repository exactly like ``TAILSCALE_AUTH_KEY``: the script exits up front,
naming the variable, when it is unset. The demo's four operations are then
exactly what that account can do -- create and remove a marker in its own home
as the account (``su=True``, into a home the login user may not even traverse
on the Enterprise Linux images), then create and remove a second marker
through the *other* escalator (``sudo=True`` with the same ``privilege``
section's non-root ``sudo_user``, rendering as ``sudo -u reemote_su_demo``) --
so every host in the inventory is in scope, no ``httpd`` and no host state
beyond the provisioned account is depended on, and both success paths are
covered on all three families. The run
is self-restoring: each creation is removed again inside the deploy, and a
``finally`` cleanup repeats both removals idempotently so even a failed run
leaves no residue. This example does not provision the account itself.

The hosts come from the inventory file named by ``--inventory`` (e.g.
``inventory.json``), parsed as JSON and validated with ``validate_inventory``.
The deploy carries no family guard and no inner ``when``: the account is
provisioned on every family, so the whole fleet runs all four requests. The
``privilege`` section this demo needs is not in the shared file, so ``main``
attaches it to every loaded entry: privilege stays an *inventory* parameter,
never a deploy-script one.

The password is plain text in the inventory -- the only supported form -- and
is shell-quoted into the command sent over the encrypted channel. It never
reaches the rendered log: ``format_log`` shows the credential-free
``$ su reemote_su_demo -c 'touch ...'``, because the log renders command
descriptors through ``command_shell``, which is deliberately password-free.

A wrong password is reported once, plainly. ``Host.run_shell_su`` recognises
su's *own* authentication rejection (``su: Authentication failure``) and raises
``PrivilegeError`` -- the privilege counterpart of ``HostConnectionError`` --
whose message names the affected host(s) and nothing else, keeping the exit
status and su's stderr as ``__cause__`` for diagnosis. ``main`` below catches it
and prints one line. A command that fails *after* su has authenticated is still
the ordinary ``CommandError``: it also aborts the run, and ``main`` reports it
the same way -- one line, no traceback.

Run it with::

    REEMOTE_SU_PASSWORD=... uv run python examples/core/privilege/privilege_su.py --inventory inventory.json

``--check`` stops after the dry plan and makes no host changes.
"""

import asyncio
import json
import os
import sys
from collections.abc import Generator
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    files,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_privilege`` resolves whether the example is
# run by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_privilege import (
    SU_DEMO_HOME,
    SU_DEMO_USER,
    SU_PASSWORD_ENV,
    inventory_parser,
    su_credential,
)

# The marker the demo creates in the account's own home, as the account: one
# of the two writes only that account can perform (its home is not traversable
# by the login user on the Enterprise Linux images). Created and removed again
# inside the same run, so nothing is left behind.
SU_DEMO_NOTE = f"{SU_DEMO_HOME}/note"

# The second marker, written through the *other* escalator: ``sudo=True`` with
# the inventory's ``sudo_user`` -- the demo account itself -- so the command
# runs as ``sudo -u reemote_su_demo`` instead of a bare ``sudo``. ``sudo``'s
# own default target is root, which the sudo demo shows; this is the non-root
# run-as form, and the one place a non-root ``sudo_user`` is visible in this
# directory.
SU_SUDO_NOTE = f"{SU_DEMO_HOME}/sudo-note"

# The privilege section this demo attaches to every loaded inventory entry (the
# shared file carries none). ``su_user`` is the ``su`` target -- the unprivileged
# account ``provision_privilege.py --present True`` creates, because ``su``
# authenticates the *target's* password and that is the one account on the fleet
# provisioned with one. ``su_password`` is that account's password, read from the
# operator's ``REEMOTE_SU_PASSWORD`` environment variable at run time -- an
# operator secret in the tailscale-key tradition, never a committed value.
# ``sudo_user`` names the same account for the ``sudo=True`` half of the deploy:
# it is ignored by the ``su=True`` requests and turns the ``sudo=True`` ones
# into ``sudo -u reemote_su_demo``. One account, two escalators -- and the
# deploy script supplies neither the users nor the password -- it only asks for
# the flags.
SU_PASSWORD = os.environ.get(SU_PASSWORD_ENV)
PRIVILEGE = {
    "sudo_user": SU_DEMO_USER,
    "su_user": SU_DEMO_USER,
    "su_password": SU_PASSWORD,
}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create and remove two markers in the account's home, one per escalator.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases. The first pair is flagged ``su=True``: it runs *as*
    ``reemote_su_demo`` -- the account writes into its own home, which the
    login user may not even traverse on the Enterprise Linux images. The
    second pair is flagged ``sudo=True``: with the inventory's ``sudo_user`` it
    renders as ``sudo -u reemote_su_demo``, the non-root run-as form the sudo
    demo does not show. Every removal reads as no-change in the dry plan (the
    creation it undoes has not applied yet) and genuinely fires in the apply
    phase, which re-reads each request against the state the one before it
    left. Neither operation names a target user or a password -- the
    inventory's ``privilege`` section does -- and neither carries a ``when``:
    the account is provisioned on every family, so every host is in scope and
    nothing is skipped.
    """
    yield op(
        files.file,
        name="Create the account's marker",
        path=SU_DEMO_NOTE,
        present=True,
        mode="0600",
        su=True,
    )
    yield op(
        files.file,
        name="Remove the account's marker",
        path=SU_DEMO_NOTE,
        present=False,
        su=True,
    )
    yield op(
        files.file,
        name="Create the sudo -u marker",
        path=SU_SUDO_NOTE,
        present=True,
        mode="0600",
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the sudo -u marker",
        path=SU_SUDO_NOTE,
        present=False,
        sudo=True,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove both markers again -- the crash-residue direction.

    Idempotent repeats of the deploy's removals, one per escalator: a host the
    deploy never reached (or one whose run died midway) is left exactly as
    found. Skipped entirely under ``--check``, which never mutates a host.
    """
    yield op(
        files.file,
        name="Remove the account's marker",
        path=SU_DEMO_NOTE,
        present=False,
        su=True,
    )
    yield op(
        files.file,
        name="Remove the sudo -u marker",
        path=SU_SUDO_NOTE,
        present=False,
        sudo=True,
    )


async def main(argv: list[str] | None = None) -> None:
    parser = inventory_parser()
    parser.add_argument("-c", "--check", action="store_true", help="Check, dry run")
    args = parser.parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)

        # The target account's password is an operator secret: it comes from
        # REEMOTE_SU_PASSWORD and is never a committed value. Fail up front,
        # naming the variable, before anything is contacted.
        su_credential()

        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # The shared inventory carries no privilege section; attach this demo's
        # to every entry, so elevation stays an inventory parameter and the
        # credential is scoped to the run that uses it.
        for entry in inventory:
            entry["privilege"] = dict(PRIVILEGE)

        # --dry: prepare phase only. Facts are still gathered over SSH
        # (read-only) so the plan reflects the host's real pre-deployment state;
        # no command that mutates the host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply over SSH, running each ``su=True``
            # command as the demo account with its password piped to su's
            # stdin via the askpass helper, and each ``sudo=True`` command as
            # the inventory's ``sudo_user``.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Undo the demo's own artifacts whatever happened above -- the
            # shared hosts must come back exactly as the sweep found them (see
            # cleanup()). A cleanup failure must not replace the run's own
            # error: print it and exit non-zero only when the run succeeded.
            print("\n== Cleaning up the demo's own artifacts ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command. Print that message
        # -- no traceback -- and exit non-zero so the failure stays visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
