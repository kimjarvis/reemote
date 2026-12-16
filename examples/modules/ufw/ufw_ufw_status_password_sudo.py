# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: read ``ufw.UfwStatus`` with per-family privilege (sudo password or doas).

This is a *usage* example, not part of the library. Where the plain fact
example (``examples/modules/ufw/ufw_ufw_status.py``) leaves the fact's
elevated re-read to probe the host's privilege tools, this one shows that
rung carrying explicit inventory credentials, chosen per OS family: it
attaches a ``sudo_user``/``sudo_password`` ``privilege`` section to the
Ubuntu entries and a passwordless ``doas_user`` section to the Alpine
entries before gathering the fact, exactly as
``examples/core/actions/action_shell_sudo.py`` does for a bespoke command. A
stock Alpine image ships no ``sudo``; its ``doas`` is passwordless (a
``permit nopass`` rule in ``/etc/doas.conf``), so it takes a run-as target
and no credential.

The read is two-tier (the module's privilege note):

1. A cheap in-shell probe runs ``ufw status verbose`` as the login user,
   and on failure retries under passwordless ``sudo -n``. On a host whose
   user has no passwordless sudo this whole probe is denied (and on stock
   Alpine, where ``sudo`` itself is absent, so is the retry).
2. When the probe is *denied* -- recognised by an error signature such as
   "a password is required", never by empty output -- the fact re-reads
   through ``host.run_shell_privileged_auto``, which uses the inventory's
   ``privilege.method`` when named or probes sudo, then doas, then su. On
   Ubuntu the attached ``sudo_password`` elevates over a generated askpass
   helper; on Alpine the attached ``doas_user`` runs passwordless
   ``doas -n``. This matters for ufw specifically: an unprivileged login
   used to fall back to the *inactive-shaped* empty record, and
   ``ufw.state`` read that as "already disabled" and skipped a needed
   disable. The elevated re-read returns the true ``active`` flag.

Privilege stays an *inventory* parameter: the ``gather_fact`` call names
neither user nor password, and the credential never reaches the parsed
fact or any log -- it lives only in the execution string sent over the
encrypted channel. If the host *rejects* the configured sudo password, that
is sudo's own authentication failure and raises ``PrivilegeError`` (the
privilege counterpart of ``HostConnectionError``) rather than travelling
back as an empty status; ``main`` catches it and prints one line naming
the host. A host without ``ufw`` installed raises ``CommandNotFoundError``
instead.

The hosts come from the inventory file named by ``--inventory`` (e.g.
``inventory.json``), parsed as JSON and validated with ``validate_inventory``;
``is_supported`` (``host.family in ("Ubuntu", "Alpine")``) filters the host
list before the ``gather_fact`` fan-out -- RedHat is unsupported and not
recommended -- and the ``privilege`` section is attached only to those
supported entries (sudo credential on Ubuntu, doas target on Alpine) so each
credential is scoped to the family that actually elevates. Edit that file to
target your machines and export ``REEMOTE_SUDO_PASSWORD`` with the Ubuntu
login user's real sudo password.

This example assumes ufw is already provisioned on the hosts it reads: run the
standalone ``provision_ufw.py --inventory inventory.json --present True`` first.
It does not install the package itself.

Run it with::

    uv run python examples/modules/ufw/ufw_ufw_status_password_sudo.py --inventory inventory.json
"""

import asyncio
import json
import os
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    UfwStatus,
    gather_fact,
    validate_inventory,
)

# The ufw provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_ufw`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_ufw import SUPPORTED_FAMILIES, inventory_parser

# The privilege sections this demo attaches to the loaded inventory entries
# (the shared file carries none), chosen per family. ``sudo_user``/
# ``sudo_password`` authenticate a sudo request; ``doas_user`` is the run-AS
# target of a passwordless ``doas -n`` request, so Alpine needs no credential.
# Both targets are ``root``, because only root may read the live ufw state;
# ``root`` is each escalator's own default, so the elevated command is a bare
# ``sudo ufw status verbose``/``doas -n ufw status verbose``. The gather_fact
# call itself supplies neither user nor password. The password is the login
# user's own: it comes from the operator's ``REEMOTE_SUDO_PASSWORD``
# environment variable, and the placeholder below is a documented non-secret
# default, never a real credential -- the demo fleet's sudo is passwordless
# (cloud-init's ``NOPASSWD: ALL``), so the value is inert there and only ever
# consulted on a host whose sudoers really demands one.
SUDO_PASSWORD_ENV = "REEMOTE_SUDO_PASSWORD"
SUDO_PASSWORD = os.environ.get(SUDO_PASSWORD_ENV, "<login user's password>")
SUDO_PRIVILEGE = {"sudo_user": "root", "sudo_password": SUDO_PASSWORD}
DOAS_PRIVILEGE = {"doas_user": "root"}


def is_supported(host: Host) -> bool:
    """``when`` guard: the host belongs to a family ufw serves.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. ufw runs on
    Ubuntu and Alpine; RedHat is unsupported and not recommended, and a host
    outside the supported families has no ``ufw`` binary to run, so the gather
    skips it rather than failing on ``command not found``.
    """
    return host.family in SUPPORTED_FAMILIES


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)

        # The shared inventory carries no privilege section; attach this
        # demo's per-family section before materialising the entries, so the
        # fact's elevated tier has the right escalator (sudo on Ubuntu, doas
        # on Alpine). Privilege stays an inventory parameter, scoped to the
        # supported families.
        for entry in inventory:
            family = entry.get("family")
            if family == "Ubuntu":
                entry["privilege"] = dict(SUDO_PRIVILEGE)
            elif family == "Alpine":
                entry["privilege"] = dict(DOAS_PRIVILEGE)

        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front, then guard the gather
        # below -- a skipped host never reaches the fan-out at all.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_supported(host)]
        skipped = [host.name for host in all_hosts if host not in hosts]
        if skipped:
            print("\n== Skipped (when guard is_supported): " + ", ".join(skipped) + " ==")
        # Gather the fact across the guarded hosts concurrently. The login
        # probe is denied on a password-sudo host, so the fact falls through
        # to run_shell_privileged_auto, which elevates with the attached
        # per-family privilege -- the true active flag comes back rather than
        # the inactive-shaped empty record.
        status = await gather_fact(hosts, UfwStatus)
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError) as exc:
        # Unreachable host, or ufw not installed (a CommandNotFoundError).
        # Print the typed message -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except PrivilegeError as exc:
        # The host was reached but its escalator rejected the configured
        # credential, so the elevated re-read failed. One line naming the
        # host -- not sudo's "Sorry, try again." retries; the exit status and
        # stderr stay on exc.__cause__.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # Close every connection gather_fact may have opened, concurrently.
        await asyncio.gather(*(host.aclose() for host in hosts))
    # Print in inventory order (gather_fact keys the results by host name).
    for host in hosts:
        print(f"== {host.name}: ufw.UfwStatus ==")
        print(json.dumps(status[host.name], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
