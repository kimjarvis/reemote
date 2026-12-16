# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: chain escalations -- ``sudo`` around ``su``, with ``doas`` outside.

This is a *usage* example, not part of the library. The sudo and su demos each
flag one escalator; an operation may be flagged several at once, and reemote
applies them in a fixed order -- ``doas`` then ``sudo`` then ``su`` -- so
``doas`` is the *outermost* escalation and ``su`` the innermost. This example
chains ``sudo=True`` and ``su=True`` on the same requests: the rendered command
is ``sudo su reemote_su_demo -c '<shell>'`` -- sudo becomes root, and root's
``su`` then becomes the demo account. Root's ``su`` does not authenticate, so
the account's password rides along unused; it is still supplied, matching the
su demo's ``privilege`` section, because the credential-free log never shows
either way.

Where the host can also add ``doas``, a static per-family helper
(:func:`chain_flags`) spreads ``doas=True`` onto the same requests and the
chain renders as the full ``doas -n sudo su reemote_su_demo -c '<shell>'``:
Alpine's image ships doas and Ubuntu's repository carries it (installed, with
its ``permit nopass`` grant, by the provisioning bracket), while no Enterprise
Linux repository has a doas package at all, so the two RedHat hosts run the
``sudo`` + ``su`` pair alone -- the one family-shaped variation, read from the
host's static ``family``, that an example may branch on.

The target is the unprivileged ``reemote_su_demo`` account the standalone
provisioner creates: run ``provision_privilege.py --inventory inventory.json
--present True`` first. It creates that account on every family and sets its
password from the operator's ``REEMOTE_SU_PASSWORD`` -- an operator secret kept
out of the repository exactly like ``TAILSCALE_AUTH_KEY``: the script exits up
front, naming the variable, when it is unset. The demo's operations are then
exactly what the chain can do -- create and remove a marker in the account's
own home, a path reachable only by becoming that account, which is the point
of the chain. Every host in the inventory is in scope: the account is
provisioned everywhere, sudo is installed on the one family that does not ship
it, and the doas link simply drops out where no doas exists. The run is
self-restoring: the deploy removes the marker it created, and a ``finally``
cleanup repeats that removal idempotently so even a failed run leaves no
residue. This example does not provision the account itself.

The hosts come from the inventory file named by ``--inventory`` (e.g.
``inventory.json``), parsed as JSON and validated with ``validate_inventory``.
The ``privilege`` section this demo needs is not in the shared file, so
``main`` attaches it to every loaded entry: privilege stays an *inventory*
parameter, never a deploy-script one. It carries an ``su_user`` and an
``su_password`` and deliberately no ``sudo_user`` -- ``sudo``'s own default
target is root, and the chain wants bare ``sudo`` as its middle link.

The password never reaches the rendered log: ``format_log`` shows the
credential-free ``$ sudo su reemote_su_demo -c 'touch ...'``, because the log
renders command descriptors through ``command_shell``, which is deliberately
password-free.

A wrong password is reported once, plainly. ``Host.run_shell_su`` recognises
su's *own* authentication rejection (``su: Authentication failure``) and raises
``PrivilegeError`` -- the privilege counterpart of ``HostConnectionError`` --
whose message names the affected host(s) and nothing else, keeping the exit
status and su's stderr as ``__cause__`` for diagnosis. ``main`` below catches it
and prints one line. A command that fails *after* the chain has authenticated
is still the ordinary ``CommandError``: it also aborts the run, and ``main``
reports it the same way -- one line, no traceback.

Run it with::

    REEMOTE_SU_PASSWORD=... uv run python examples/core/privilege/privilege_combined.py --inventory inventory.json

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

# The families whose hosts can also add ``doas`` to the chain: Alpine ships it
# in its base image and Ubuntu's gets it from the provisioning bracket; no
# Enterprise Linux repository carries doas, so the chain there is the
# ``sudo`` + ``su`` pair alone.
DOAS_FAMILIES = ("Alpine", "Ubuntu")

# The marker the chained commands write, in the su demo account's own home:
# reachable only by becoming that account, which is the point of the chain.
SU_COMBINED_NOTE = f"{SU_DEMO_HOME}/combined-note"

# The privilege section this demo attaches to every loaded inventory entry (the
# shared file carries none). ``su_user`` is the ``su`` target -- the
# unprivileged account the provisioning bracket creates -- and ``su_password``
# is that account's password, read from the operator's ``REEMOTE_SU_PASSWORD``
# environment variable at run time. There is deliberately no ``sudo_user``:
# ``sudo``'s own default target is root, and the chain wants bare ``sudo`` as
# its middle link. The deploy script supplies neither the user nor the
# password -- it only asks for the flags.
SU_PASSWORD = os.environ.get(SU_PASSWORD_ENV)
PRIVILEGE = {"su_user": SU_DEMO_USER, "su_password": SU_PASSWORD}


def chain_flags(host: Host) -> dict[str, bool]:
    """The extra outermost escalation a host can add to the chain.

    ``doas`` where a doas exists and ``{}`` where none does. Reads only the
    host's static ``family`` field, so it is deterministic across the prepare
    and apply phases and the request sequence is identical in both.
    """
    return {"doas": True} if host.family in DOAS_FAMILIES else {}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create and remove the combined marker through the chained escalations.

    Branch-free except for the :func:`chain_flags` spread, so the request
    sequence is identical in the prepare and apply phases, and both operations
    are flagged ``sudo=True`` and ``su=True``: the log shows ``sudo su
    reemote_su_demo -c '<shell>'`` where no doas exists and ``doas -n sudo su
    reemote_su_demo -c '<shell>'`` where one does. The removal reads as
    no-change in the dry plan (the creation has not applied yet) and genuinely
    fires in the apply phase, which re-reads the request against the state the
    creation left. Neither operation names a target user or a password -- the
    inventory's ``privilege`` section does -- and neither carries a ``when``:
    the account is provisioned on every family and sudo is installed on the one
    that does not ship it.
    """
    yield op(
        files.file,
        name="Create the combined marker",
        path=SU_COMBINED_NOTE,
        present=True,
        mode="0600",
        sudo=True,
        su=True,
        **chain_flags(host),
    )
    yield op(
        files.file,
        name="Remove the combined marker",
        path=SU_COMBINED_NOTE,
        present=False,
        sudo=True,
        su=True,
        **chain_flags(host),
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the combined marker again -- the crash-residue direction.

    The same chained removal as the deploy's second request, run idempotently
    after the main run so even a failed run leaves nothing behind. Skipped
    entirely under ``--check``, which never mutates a host.
    """
    yield op(
        files.file,
        name="Remove the combined marker",
        path=SU_COMBINED_NOTE,
        present=False,
        sudo=True,
        su=True,
        **chain_flags(host),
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
            # Real run: prepare, then apply over SSH, running each request
            # through the chained escalations in their fixed order.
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
