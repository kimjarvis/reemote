# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install a package and remove its configuration using a sudo password.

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

The vehicle is a package all three families ship: ``nano``, plus the root-owned
``/etc/nanorc`` that package owns. Installing one package and removing one
root-owned file is the two command shapes an escalation flag is visible in -- a
transaction and a removal -- and neither starts a service, so the demo cannot take
port ``80`` away from the web-server examples. Each host is addressed by its own
family's package manager, read from ``PACKAGE_MODULES``, which is why the deploy
carries **no** family guard: every host in the inventory is contacted and none
logs a skipped line. ``sudo`` sits in all three repositories, but a stock Alpine
image does not install it -- it ships only ``doas`` -- so ``main`` awaits
:func:`provision_privilege.provision_sudo`, which puts that one missing binary on
the Alpine hosts. No grant file comes with it: cloud-init has already written the
login user's passwordless sudoers rule on every family in the fleet.

The hosts come from ``inventory.json`` in the current working directory, parsed as
JSON and validated with ``validate_inventory``. The ``privilege`` section this demo
needs is not in the shared file, so ``main`` attaches it to every loaded entry:
privilege stays an *inventory* parameter, never a deploy-script one.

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

    uv run python examples/demonstrations/privilege/privilege_sudo_pw.py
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
    NANO_PACKAGES,
    NANORC,
    PACKAGE_MODULES,
    provision_sudo,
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
    """Install nano, then remove the configuration file that package owns.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases, and both operations are flagged ``sudo=True``. Neither names a run-as
    user or a password -- the inventory's ``privilege`` section does -- and
    neither carries a ``when``: the only per-host variation is the package
    manager, picked from the host's static ``family``, and every family in the
    inventory can elevate with sudo once
    :func:`provision_privilege.provision_sudo` has run.
    """
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install nano",
        packages=NANO_PACKAGES,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the nano configuration",
        path=NANORC,
        present=False,
        sudo=True,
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

    print("== Inventory loaded from inventory.json ==")
    # Provision first, on the inventory as the shared file has it: the helper
    # elevates with whatever each host already has, and a ``sudo_password`` in its
    # privilege section would make reemote assume the sudo that a stock Alpine
    # image does not ship -- the very binary this step is there to install. The
    # step is fact-gated, so it is a silent no-op on the six hosts that already
    # have sudo, and it installs the binary on the two that do not.
    await provision_sudo(inventory)

    # The shared inventory carries no privilege section; attach this demo's to
    # every entry now that the tool is in place, so elevation stays an inventory
    # parameter. Nothing is scoped to one family any more -- every host elevates,
    # and every host needs the credential the demo is named after.
    for entry in inventory:
        entry["privilege"] = dict(PRIVILEGE)

    try:
        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects the host's real pre-deployment state; no command
        # that mutates the host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply over SSH, elevating each ``sudo=True``
        # command with the inventory's sudo password via the askpass helper.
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
        # ``sudo_password``, or a run-as user the login user may not become.
        # One line naming the host rather than sudo's three "Sorry, try again."
        # retries; the exit status and stderr stay on ``exc.__cause__``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # sudo authenticated, but the command it ran exited non-zero. The typed
        # message already names the host, the credential-free command and its
        # stderr, so print just that one report -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
