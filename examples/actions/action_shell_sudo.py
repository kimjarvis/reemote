# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: run an elevated bespoke command, sudo on Debian/EL and doas on Alpine.

This is a *usage* example, not part of the library. It is the action analogue
of ``examples/demonstrations/privilege/privilege_sudo_pw.py``: same inventory
``privilege`` section supplying the run-as target (and, for sudo, the password),
but driving ``action.Shell`` through ``gather_action`` instead of a two-phase
deploy. The one difference is that the escalator now follows the host's family
-- sudo on Ubuntu/RedHat, passwordless doas on the Alpine hosts.

The elevation contract is identical to an operation's:

- The call only *asks* to elevate (``sudo=True`` or ``doas=True``). It never
  names a user or a password -- those are privilege parameters and come from the
  inventory's ``privilege`` section alone (``sudo_user``/``sudo_password``, or
  ``doas_user``). Letting a caller choose them would be a security risk.
- With a ``sudo_password`` configured, the transport elevates a sudo request
  through ``sudo -A`` against a small askpass helper it generates on the host,
  so the password is supplied without a TTY (asyncssh channels are
  non-interactive). A doas request is passwordless: it runs ``doas -n``, which
  needs a ``permit nopass`` rule for the login user in ``/etc/doas.conf``.

The script runs ``id`` twice on every host in the inventory -- Alpine, Ubuntu
and RedHat alike: once unprivileged (reporting the login user) and once
elevated (reporting root). Both come back as
``Result`` objects; the elevated one rides the raw-result privileged path
(``run_shell_privileged_result``), so the command's own exit status is data --
but a *rejected credential* is different. If the escalator refuses, that is its
OWN authentication failure, not the bespoke command's outcome, and it
raises ``PrivilegeError`` (the privilege counterpart of ``HostConnectionError``)
rather than travelling back as an exit status. ``main`` catches it and prints
one line naming the host, keeping the exit status and stderr as ``__cause__``.

The hosts come from ``inventory.json`` in the current working directory, parsed
as JSON and validated with ``validate_inventory``. The escalator is chosen from
each host's ``family`` rather than filtering the host list: ``sudo=True`` is
sent to the Ubuntu and RedHat hosts (which ship sudo and carry the fleet-wide
password), and passwordless ``doas=True`` to the Alpine hosts (stock Alpine
ships no sudo binary; doas is reemote's passwordless escalator, so there is no
credential to attach -- see the doas demonstration at
``examples/demonstrations/privilege/privilege_doas.py``). Because an action
fan-out forwards one escalation flag per call, ``main`` groups the hosts by
escalator and issues two ``gather_action`` calls for the elevated pass. The
``privilege`` section is likewise attached per family -- an *inventory*
parameter, never a caller one.

The password is plain text in the inventory -- the only supported form -- and
comes from the operator's ``REEMOTE_SUDO_PASSWORD`` environment variable, with
the placeholder below as its documented non-secret default. It never
reaches the ``Result`` or any log: it lives only in the execution string
sent over the encrypted channel. Each ``gather_action`` call re-connects and
closes the host (removing the askpass helper) when it finishes.

Run it with::

    uv run python examples/actions/action_shell_sudo.py
"""

import asyncio
import json
import os
import sys
from pathlib import Path

from reemote import (
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    Shell,
    gather_action,
    validate_inventory,
)

# The escalation each family uses. Ubuntu and RedHat ship ``sudo`` and take the
# password credential this demo attaches; the demo Alpine hosts are ``doas``-only
# (stock Alpine ships no ``sudo`` binary), and reemote runs doas passwordless as
# ``doas -n``, so there is no credential to supply. The escalator is chosen from
# ``host.family`` -- every family is visited, nothing is skipped.
BECOME_METHODS = {"Ubuntu": "sudo", "RedHat": "sudo", "Alpine": "doas"}

# The privilege section attached per family to the loaded inventory entries (the
# shared file carries none). ``sudo_user``/``sudo_password`` authenticate a sudo
# request; ``doas_user`` is the run-AS target of a passwordless ``doas -n``
# request. Both are ``root`` (only root may read /etc/shadow), which is each
# escalator's own default, so the sent command is a bare ``sudo id``/``doas -n
# id``. The call itself supplies neither user nor credential. The password is
# the login user's own: it comes from the operator's ``REEMOTE_SUDO_PASSWORD``
# environment variable, and the placeholder below is a documented non-secret
# default, never a real credential -- the demo fleet's sudo is passwordless
# (cloud-init's ``NOPASSWD: ALL``), so the value is inert there and only ever
# consulted on a host whose sudoers really demands one.
SUDO_PASSWORD_ENV = "REEMOTE_SUDO_PASSWORD"
SUDO_PASSWORD = os.environ.get(SUDO_PASSWORD_ENV, "<login user's password>")
SUDO_PRIVILEGE = {"sudo_user": "root", "sudo_password": SUDO_PASSWORD}
DOAS_PRIVILEGE = {"doas_user": "root"}


def is_doas(host: Host) -> bool:
    """Whether the host's family escalates with doas rather than sudo."""
    return BECOME_METHODS.get(host.family) == "doas"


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

    # The shared inventory carries no privilege section; attach the escalator
    # this demo needs to every entry, chosen from its family, so elevation
    # stays an inventory parameter and the credential is scoped to the sudo
    # group only (Alpine's doas is passwordless).
    for entry in inventory:
        if BECOME_METHODS.get(entry.get("family")) == "doas":
            entry["privilege"] = dict(DOAS_PRIVILEGE)
        else:
            entry["privilege"] = dict(SUDO_PRIVILEGE)

    print("== Inventory loaded from inventory.json ==")
    hosts = [Host.from_inventory(entry) for entry in inventory]
    try:
        # Unprivileged: id reports the login user, on every host.
        plain = await gather_action(hosts, Shell, command="id")

        # Elevated: the escalator follows the family. sudo families elevate
        # with sudo=True (askpass against the configured password); Alpine uses
        # passwordless doas=True. gather_action forwards ONE flag per call, so
        # the two groups are gathered separately, then merged back in host
        # order. id now reports root; the Result carries the command's outcome.
        sudo_hosts = [host for host in hosts if not is_doas(host)]
        doas_hosts = [host for host in hosts if is_doas(host)]
        elevated_by_name: dict = {}
        if sudo_hosts:
            elevated_by_name.update(
                await gather_action(sudo_hosts, Shell, command="id", sudo=True)
            )
        if doas_hosts:
            elevated_by_name.update(
                await gather_action(doas_hosts, Shell, command="id", doas=True)
            )
        elevated = {host.name: elevated_by_name[host.name] for host in hosts}
    except HostConnectionError as exc:
        # The host could not be reached over SSH at all.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except PrivilegeError as exc:
        # The host was reached but its escalator refused the credential.
        # One line naming the host -- not sudo's three "Sorry, try again."
        # retries; the exit status and stderr stay on exc.__cause__.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    for label, results in (("id (unprivileged)", plain), ("id (elevated)", elevated)):
        print(f"== {label} ==")
        for name, result in results.items():
            print(
                f"{name}: exit={result['exit_status']} ok={result['exit_status'] == 0}"
            )
            print(f"  {result['stdout'].strip()}")
        print()


if __name__ == "__main__":
    asyncio.run(main())
