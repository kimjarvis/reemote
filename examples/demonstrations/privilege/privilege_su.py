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
(``sudo ... su <user> -c ...``). This example uses ``su`` alone.

The target is a real account this suite provisions. ``su`` authenticates the
*target account's own* password, and no account on the demo fleet -- not
``root``, whose password is locked on the Enterprise Linux images -- has one
to give, so ``main`` first awaits :func:`provision_privilege.provision_su`,
which creates the unprivileged ``reemote_su_demo`` account on every family and
sets its password from ``REEMOTE_SU_PASSWORD``. That variable is an operator
secret kept out of the repository exactly like ``TAILSCALE_AUTH_KEY``: the
script exits up front, naming the variable, when it is unset. The demo's two
operations are then exactly what that account can do -- create a marker file
in its own home (which the login user may not even traverse on the Enterprise
Linux images) and remove the welcome file the provisioner seeded there -- so
every host in the inventory is in scope, no ``httpd`` and no host state is
depended on, and the ``su=`` success path is covered on all three families.

The hosts come from ``inventory.json`` in the current working directory, parsed as
JSON and validated with ``validate_inventory``. The deploy carries no family
guard and no inner ``when``: the account is provisioned on every family, so the
whole fleet runs both requests. The ``privilege`` section this demo needs is not
in the shared file, so ``main`` attaches it to every loaded entry: privilege stays
an *inventory* parameter, never a deploy-script one.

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

    REEMOTE_SU_PASSWORD=... uv run python examples/demonstrations/privilege/privilege_su.py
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

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_privilege import (
    SU_DEMO_HOME,
    SU_DEMO_USER,
    SU_PASSWORD_ENV,
    SU_SEEDED_FILE,
    provision_su,
    su_credential,
)

# The marker the demo creates in the account's own home, as the account: one
# of the two writes only that account can perform (its home is not traversable
# by the login user on the Enterprise Linux images).
SU_DEMO_NOTE = f"{SU_DEMO_HOME}/note"

# The privilege section this demo attaches to every loaded inventory entry (the
# shared file carries none). ``su_user`` is the ``su`` target -- the unprivileged
# account ``provision_privilege.provision_su`` creates, because ``su``
# authenticates the *target's* password and that is the one account on the fleet
# provisioned with one. ``su_password`` is that account's password, read from the
# operator's ``REEMOTE_SU_PASSWORD`` environment variable at run time -- an
# operator secret in the tailscale-key tradition, never a committed value. The
# deploy script supplies neither the user nor the password -- it only asks for
# ``su=True``.
SU_PASSWORD = os.environ.get(SU_PASSWORD_ENV)
PRIVILEGE = {"su_user": SU_DEMO_USER, "su_password": SU_PASSWORD}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create the account's marker, then remove its welcome file.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases, and both operations are flagged ``su=True``: they run as
    ``reemote_su_demo`` -- the first writes into the account's own home, the
    second deletes the file the provisioner seeded there, an operation only the
    home's owner (or root) can perform. Neither names a target user or a
    password -- the inventory's ``privilege`` section does. Neither carries a
    ``when``: the account is provisioned on every family, so every host is in
    scope and nothing is skipped.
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
        name="Remove the account's welcome file",
        path=SU_SEEDED_FILE,
        present=False,
        su=True,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file itself is missing or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The file parsed, but an entry violates the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    # The target account's password is an operator secret: it comes from
    # REEMOTE_SU_PASSWORD and is never a committed value. Fail up front,
    # naming the variable, before anything is contacted.
    credential = su_credential()

    print("== Inventory loaded from inventory.json ==")
    # Provision first, on the inventory as the shared file has it: the shared
    # helper creates the su target account (and sets its password) elevating
    # with whatever each host already has, and a privilege section would only
    # get in the way of that. The step is fact-gated, so a fleet that already
    # has the account pays only for the facts.
    await provision_su(inventory, credential)

    # The shared inventory carries no privilege section; attach this demo's to
    # every entry now that the account is in place, so elevation stays an
    # inventory parameter and the credential is scoped to the run that uses it.
    for entry in inventory:
        entry["privilege"] = dict(PRIVILEGE)

    try:
        # --dry: prepare phase only. Facts are still gathered over SSH
        # (read-only) so the plan reflects the host's real pre-deployment state;
        # no command that mutates the host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply over SSH, running each ``su=True``
        # command as the demo account with its password piped to su's stdin
        # via the askpass helper.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
    except HostConnectionError as exc:
        # The host could not be reached over SSH at all. Report it plainly --
        # naming every unreachable host -- instead of dumping an asyncssh
        # traceback, and exit non-zero so the failure is script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except PrivilegeError as exc:
        # The host was reached but rejected the configured privilege -- a wrong
        # ``su_password``, or a target user the login user may not become. One
        # line naming the host; the exit status and stderr stay on
        # ``exc.__cause__``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # su authenticated, but the command it ran exited non-zero. The typed
        # message already names the host, the credential-free command and its
        # stderr, so print just that one report -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
