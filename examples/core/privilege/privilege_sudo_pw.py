# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install a package and manage a root-owned file with a sudo password.

This is a *usage* example, not part of the library. It is the sudo counterpart of
the ``apt``/``dnf``/``apk`` ``packages`` examples -- same two-phase ``run`` flow
over the real asyncssh transport -- and it adds the one thing they assume away: a
sudo **password**.

The difference lives entirely in the inventory. An entry may carry a
``privilege`` section, and here it supplies the run-as user and the password:

- The deploy script is unchanged in shape: every operation still only *asks* to
  elevate with ``sudo=True``. It never names a user or a password -- those
  are privilege parameters, and letting a deploy script choose them is a
  security risk, so they come from the inventory alone.
- With a ``sudo_password`` configured, the real transport elevates through
  ``sudo -A`` against a small askpass helper it generates on the host, so the
  password is supplied without a TTY (asyncssh channels are non-interactive).
  Without one, elevation would assume passwordless sudo.

The vehicle is a package all three families ship -- ``nano`` -- plus the
demo-created marker file ``/etc/reemote-privilege-demo``: installing the
package, installing the marker with ``files.install`` and removing it again
with ``files.file`` gives every demo one elevated package transaction and one
elevated file install and removal -- the command shapes the escalation flag is
visible in -- and neither starts a service, so the demo cannot take port ``80``
away from the web-server examples. Each host is addressed by its own family's
package manager, read from ``PACKAGE_MODULES``, which is why the deploy carries
**no** family guard: every host in the inventory is contacted and none logs a
skipped line. The run is self-restoring: the deploy removes the marker it
created and uninstalls ``nano`` again on the families whose images do not ship
it (the Ubuntu images do, so their install request is a no-op and the package
is left exactly as found), and a ``finally`` cleanup repeats those removals
idempotently so even a failed run leaves no residue.

This example assumes the supporting software is already provisioned on every
host: run the standalone ``provision_privilege.py --inventory inventory.json
--present True`` first. A stock Alpine image does not install ``sudo`` -- it
ships only ``doas`` -- and that helper puts the missing binary on the Alpine
hosts and restores root's stock sudoers grant there (cloud-init's replacement
of Alpine's ``/etc/sudoers`` dropped it), leaving the login user's passwordless
rule cloud-init wrote on every family in the fleet as found. This example does
not provision sudo itself.

The hosts come from the inventory file named by ``--inventory`` (e.g.
``inventory.json``), parsed as JSON and validated with ``validate_inventory``.
The ``privilege`` section this demo needs is not in the shared file, so
``main`` attaches it to every loaded entry: privilege stays an *inventory*
parameter, never a deploy-script one.

The password is plain text in the inventory -- the only supported form -- and
is shell-quoted into the command sent over the encrypted channel. It comes
from the operator's ``REEMOTE_SUDO_PASSWORD`` environment variable, with the
placeholder below as its documented non-secret default. It never
reaches the rendered log: ``format_log`` shows the credential-free
``$ sudo dnf install -y nano`` (``apt`` and ``apk`` on the other two families),
because the log renders command descriptors through ``command_shell``, which is
deliberately password-free. The rule on the demo hosts is passwordless, so sudo
never has to prompt there; the ``-A`` wrapper is still what carries the request,
and on a host whose sudoers does ask it is what supplies the password without a
TTY.

A wrong password is reported once, not three times. reemote invokes ``sudo -A``
exactly once, but sudo re-runs the askpass helper up to its own ``passwd_tries``
limit (3 by default), so one bad credential costs three identical attempts plus
sudo's ``Sorry, try again.`` noise. ``Host.run_shell_sudo`` recognises that
output as sudo's *own* authentication rejection and raises ``PrivilegeError`` --
the privilege counterpart of ``HostConnectionError`` -- whose message names the
affected host(s) and nothing else, keeping the exit status and sudo's stderr as
``__cause__`` for diagnosis. ``main`` below catches it and prints one line, so a
rejected credential is reported plainly instead of as a traceback. A command
that fails *after* sudo has authenticated is still the ordinary
``CommandError``: it also aborts the run, and ``main`` reports it the same way
-- one line, no traceback.

Run it with::

    uv run python examples/core/privilege/privilege_sudo_pw.py --inventory inventory.json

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
    DEMO_CONTENT,
    DEMO_FILE,
    NANO_PACKAGES,
    PACKAGE_MODULES,
    inventory_parser,
)

# The privilege section this demo attaches to every loaded inventory entry (the
# shared file carries none). ``sudo_user`` is the run-AS target -- ``root`` here,
# because installing a package needs superuser (``sudo -u kim dnf install`` fails:
# kim is not root). ``root`` is ``sudo``'s own default target, so the command sent
# is a bare ``sudo dnf install ...`` with no ``-u root``. ``sudo_password``
# authenticates the elevation through the askpass helper: it is the login user's
# own password, read from the operator's ``REEMOTE_SUDO_PASSWORD`` environment
# variable, and the placeholder below is a documented non-secret default, never
# a real credential -- the demo fleet's sudo is passwordless (cloud-init's
# ``NOPASSWD: ALL``), so the value is inert there and only ever consulted on a
# host whose sudoers really demands one. The deploy script supplies neither user
# nor password -- it only asks for ``sudo=True``.
SUDO_PASSWORD_ENV = "REEMOTE_SUDO_PASSWORD"
SUDO_PASSWORD = os.environ.get(SUDO_PASSWORD_ENV, "<login user's password>")
PRIVILEGE = {"sudo_user": "root", "sudo_password": SUDO_PASSWORD}


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the vehicle, then remove the demo's own artifacts again.

    Branch-free except for the static ``family`` choice of package manager and
    the ``nano`` uninstall every family except Ubuntu needs, so the request
    sequence is identical in the prepare and apply phases, and every operation
    is flagged ``sudo=True``. None names a run-as user or a password -- the
    inventory's ``privilege`` section does -- and none carries a ``when``: every
    family in the inventory can elevate with sudo once ``provision_privilege.py
    --present True`` has run. The removals read as no-change in the dry plan
    (the creation they undo has not applied yet) and genuinely fire in the
    apply phase, which re-reads each request against the state the one before
    it left.
    """
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install nano",
        packages=NANO_PACKAGES,
        sudo=True,
    )
    yield op(
        files.install,
        name="Install the demo marker",
        content=DEMO_CONTENT,
        dest=DEMO_FILE,
        mode="0644",
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the demo marker",
        path=DEMO_FILE,
        present=False,
        sudo=True,
    )
    if host.family != "Ubuntu":
        # The Ubuntu images ship nano; uninstalling it there would delete state
        # the demo did not create. Everywhere else the install above is a real
        # transaction, so the package goes home with the demo.
        yield op(
            PACKAGE_MODULES[host.family],
            name="Remove nano again",
            packages=NANO_PACKAGES,
            present=False,
            sudo=True,
        )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the demo's own artifacts -- the crash-residue direction.

    Idempotent repeats of the deploy's removals: a host the deploy never
    reached (or one whose run died midway) is left exactly as found. Skipped
    entirely under ``--check``, which never mutates a host.
    """
    yield op(
        files.file,
        name="Remove the demo marker",
        path=DEMO_FILE,
        present=False,
        sudo=True,
    )
    if host.family != "Ubuntu":
        yield op(
            PACKAGE_MODULES[host.family],
            name="Remove nano",
            packages=NANO_PACKAGES,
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
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # The shared inventory carries no privilege section; attach this demo's
        # to every entry so elevation stays an inventory parameter. Nothing is
        # scoped to one family -- every host elevates, and every host needs the
        # credential the demo is named after.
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
            # Real run: prepare, then apply over SSH, elevating each
            # ``sudo=True`` command with the inventory's sudo password via the
            # askpass helper.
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
