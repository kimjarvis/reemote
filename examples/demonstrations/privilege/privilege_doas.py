# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install a package and remove its configuration using ``doas``.

This is a *usage* example, not part of the library. It is the ``doas`` counterpart
of ``privilege_sudo_pw.py`` -- the same two operations, the same two-phase ``run``
flow over the real asyncssh transport -- but the operations ask to elevate with
``doas=True`` instead of ``sudo=True``.

doas is passwordless here. ``doas`` (OpenBSD's ``doas``; ``opendoas`` on Linux)
has no ``-A`` askpass mechanism like sudo and reads a password only from a TTY,
which asyncssh's non-interactive channels do not provide. reemote therefore
always runs ``doas -n`` -- *non-interactive*, so it fails rather than prompts --
and there is deliberately no ``doas_password`` inventory option. The host must
grant the login user a ``permit nopass`` rule in ``/etc/doas.conf``; without one
``doas -n`` is denied and reemote reports a ``PrivilegeError``. In this respect
doas is simpler than both sudo and su: there is no credential to supply, and so
none that could leak into a log.

As with sudo and su, the deploy script never names a user -- it only asks for
``doas=True`` -- so the run-as target comes from the inventory ``privilege``
section alone:

- ``doas_user`` is the target of ``doas -n -u <user>``. Since ``doas`` defaults
  to ``root``, a ``doas_user`` of ``root`` (or none at all) collapses to a bare
  ``doas -n '<command>'``.

Combining escalations. An operation may be flagged ``doas=True`` together with
``sudo=True`` and/or ``su=True``; they are then applied in a fixed order --
``doas`` then ``sudo`` then ``su`` -- so ``doas`` is the *outermost* escalation
and ``su`` the innermost (``doas -n ... sudo ... su <user> -c ...``). This
example uses ``doas`` alone.

The vehicle is the same one the sudo demo uses -- install ``nano``, then remove
the root-owned ``/etc/nanorc`` the package owns -- chosen because all three
families ship it, it owns a file that needs elevation to delete, and it starts no
service. The eligibility boundary is where the two demos differ. doas is native to
Alpine, sits in Ubuntu's universe, and exists in **no** Enterprise Linux
repository -- neither the EL 10 base set nor AppStream, CRB or EPEL carries it
under any name or provides ``*/bin/doas`` -- so this demo composes the named guard
:func:`supports_doas` (``host.family in ("Alpine", "Ubuntu")``) onto its deploy
instead of running everywhere. That is the one place in the directory where a
family is skipped, and it is skipped for a reason provisioning cannot fix: building
the tool from source is not a step an example may take. On Ubuntu
:func:`provision_privilege.provision_doas`, which ``main`` awaits first, installs
the package and writes the ``permit nopass`` line the deb does not ship; Alpine
needs neither step, and RedHat is never contacted by the requests below.

The hosts come from ``inventory.json`` in the current working directory, parsed as
JSON and validated with ``validate_inventory``. The ``privilege`` section this demo
needs is not in the shared file, so ``main`` attaches it to the loaded entries whose
family :data:`DOAS_FAMILIES` covers: privilege stays an *inventory* parameter,
never a deploy-script one.

The rendered log shows the credential-free ``$ doas -n apt install -y nano``:
``format_log`` renders command descriptors through ``command_shell``, which never
carries a credential -- and for doas there is none to carry anyway.

A denial is reported once, plainly. ``Host.run_shell_doas`` recognises doas's
*own* authorization/authentication rejection (``doas: Operation not permitted``,
``doas: Authentication required``, ``doas: Authentication failed``) and raises
``PrivilegeError`` -- the privilege counterpart of ``HostConnectionError`` --
whose message names the affected host(s) and nothing else, keeping the exit
status and doas's stderr as ``__cause__`` for diagnosis. ``main`` below catches
it and prints one line. A command that fails *after* doas has authorized is still
the ordinary ``CommandError``: it also aborts the run, and ``main`` reports it the
same way -- one line, no traceback.

Run it with::

    uv run python examples/demonstrations/privilege/privilege_doas.py
"""

import asyncio
import json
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
    sub_deploy,
    validate_inventory,
)

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_privilege import (
    NANO_PACKAGES,
    NANORC,
    PACKAGE_MODULES,
    provision_doas,
)

# The privilege section this demo attaches to the loaded inventory entries of the
# two families that can use it (the shared file carries none). ``doas_user`` is the
# ``doas`` target -- ``root`` here, because installing a package needs superuser.
# ``root`` is ``doas``'s own default target, so the command sent is a bare
# ``doas -n apt install ...`` with no explicit user. There is NO password: doas is
# passwordless in reemote, so the host must grant the login user a
# ``permit nopass`` rule in ``/etc/doas.conf`` -- e.g. ``permit nopass kim``, which
# is exactly what the provisioning step writes on Ubuntu. The deploy script
# supplies neither the user nor a credential -- it only asks for ``doas=True``.
PRIVILEGE = {"doas_user": "root"}

# The families with a doas to elevate with: Alpine ships it in its base image and
# Ubuntu's repository carries it; Enterprise Linux has no package for it at all.
# :func:`provision_privilege.provision_doas` covers the Ubuntu half of that list,
# and needs no Alpine step.
DOAS_FAMILIES = ("Alpine", "Ubuntu")


def supports_doas(host: Host) -> bool:
    """``when`` guard: the host runs a family that has a ``doas`` binary.

    Reads only the host's static ``family`` field, so it is deterministic across
    the prepare and apply phases. This is the directory's single documented
    exclusion -- the one vehicle the fleet cannot be given -- and it is what makes
    the two RedHat hosts render as skipped rather than as a ``command not found``.
    """
    return host.family in DOAS_FAMILIES


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install nano, then remove the configuration file that package owns.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases, and both operations are flagged ``doas=True``. Neither names a target
    user -- the inventory's ``privilege`` section does. Neither carries a
    ``when``: the :func:`supports_doas` family guard is composed onto the whole
    deploy below, so it need not be repeated on the inner operations. The package
    manager comes from the host's static ``family``, so the two eligible families
    are addressed by their own tool.
    """
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install nano",
        packages=NANO_PACKAGES,
        doas=True,
    )
    yield op(
        files.file,
        name="Remove the nano configuration",
        path=NANORC,
        present=False,
        doas=True,
    )


# The family guard, composed once at the outermost level: every request above runs
# only where a doas exists, and a skipped request is never materialized, so its
# facts (the family's installed-packages fact, ``NANORC``'s ``FilesInfo``) are
# never read on the RedHat hosts either.
deploy = sub_deploy(deploy, when=supports_doas)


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
    # Provision first, on the inventory as the shared file has it: install doas and
    # write its grant file on Ubuntu, where the repository carries the package but
    # the deb ships no ``/etc/doas.conf``. Alpine needs no step at all, so the
    # helper sends nothing there and the two RedHat hosts are never contacted.
    await provision_doas(inventory)

    # The shared inventory carries no privilege section; attach this demo's to the
    # entries whose family the guard above admits, so elevation stays an inventory
    # parameter and the grant is scoped to the hosts that can use it.
    for entry in inventory:
        if entry.get("family") in DOAS_FAMILIES:
            entry["privilege"] = dict(PRIVILEGE)

    try:
        # --dry: prepare phase only. Facts are still gathered over SSH
        # (read-only) so the plan reflects the host's real pre-deployment state;
        # no command that mutates the host is sent.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply over SSH, running each ``doas=True``
        # command as the inventory's doas target via passwordless ``doas -n``.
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
        # The host was reached but doas denied the escalation -- no matching
        # ``permit nopass`` rule for the login user, or a forbidden run-as
        # target. One line naming the host; the exit status and doas's stderr
        # stay on ``exc.__cause__``.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except CommandError as exc:
        # doas authorized, but the command it ran exited non-zero. The typed
        # message already names the host, the credential-free command and its
        # stderr, so print just that one report -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
