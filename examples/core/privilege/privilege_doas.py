# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install a package and manage a root-owned file using ``doas``.

This is a *usage* example, not part of the library. It is the ``doas`` counterpart
of ``privilege_sudo_pw.py`` -- the same vehicle, the same two-phase ``run``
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
example uses ``doas`` alone; ``privilege_combined.py`` demonstrates the chain.

The vehicle is the same one the sudo demo uses -- install ``nano``, then
create and remove the root-owned ``/etc/reemote-privilege-demo`` marker the
deploy itself installs -- chosen because all three families ship the package,
the marker needs elevation to exist in ``/etc``, and neither starts a service.
The run is self-restoring: the deploy removes the marker it created and
uninstalls ``nano`` again where the image does not ship it, and a ``finally``
cleanup repeats those removals idempotently so even a failed run leaves no
residue. The eligibility boundary is where the two demos differ. doas is native
to Alpine, sits in Ubuntu's universe, and exists in **no** Enterprise Linux
repository -- neither the EL 10 base set nor AppStream, CRB or EPEL carries it
under any name or provides ``*/bin/doas`` -- so this demo composes the named
guard :func:`supports_doas` (``host.family in ("Alpine", "Ubuntu")``) onto its
deploy *and* its cleanup instead of running everywhere. That is the one place
in the directory where a family is skipped, and it is skipped for a reason
provisioning cannot fix: building the tool from source is not a step an example
may take. On Ubuntu the standalone ``provision_privilege.py --inventory
inventory.json --present True`` installs the package and writes the ``permit
nopass`` line the deb does not ship; Alpine needs neither step, and RedHat is
never contacted by the requests below.

This example assumes the supporting software is already provisioned on every
host and does not provision it itself. The hosts come from the inventory file
named by ``--inventory`` (e.g. ``inventory.json``), parsed as JSON and
validated with ``validate_inventory``. The ``privilege`` section this demo
needs is not in the shared file, so ``main`` attaches it to the loaded entries
whose family :data:`DOAS_FAMILIES` covers: privilege stays an *inventory*
parameter, never a deploy-script one.

The rendered log shows the credential-free ``$ doas -n apk add nano`` on
Alpine (the Ubuntu images already ship ``nano``, so their install is a
no-change and logs no command) and the ``$ doas -n sh -c '...'`` marker
install and ``$ doas -n rm -f ...`` removal on every host: ``format_log``
renders command descriptors through ``command_shell``, which never carries a
credential -- and for doas there is none to carry anyway.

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

    uv run python examples/core/privilege/privilege_doas.py --inventory inventory.json

``--check`` stops after the dry plan and makes no host changes.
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

# The privilege section this demo attaches to the loaded inventory entries of the
# two families that can use it (the shared file carries none). ``doas_user`` is the
# ``doas`` target -- ``root`` here, because installing a package needs superuser.
# ``root`` is ``doas``'s own default target, so the command sent is a bare
# ``doas -n ...`` with no explicit user. There is NO password: doas is
# passwordless in reemote, so the host must grant the login user a
# ``permit nopass`` rule in ``/etc/doas.conf`` -- e.g. ``permit nopass kim``, which
# is exactly what the provisioning step writes on Ubuntu. The deploy script
# supplies neither the user nor a credential -- it only asks for ``doas=True``.
PRIVILEGE = {"doas_user": "root"}

# The families with a doas to elevate with: Alpine ships it in its base image and
# Ubuntu's repository carries it; Enterprise Linux has no package for it at all.
# The provisioning bracket covers the Ubuntu half of that list, and needs no
# Alpine step.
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
    """Install the vehicle, then remove the demo's own artifacts again.

    Branch-free except for the static ``family`` choice of package manager and
    the ``nano`` uninstall every family except Ubuntu needs, so the request
    sequence is identical in the prepare and apply phases, and every operation
    is flagged ``doas=True``. None names a target user -- the inventory's
    ``privilege`` section does -- and none carries a ``when``: the
    :func:`supports_doas` family guard is composed onto the whole deploy below,
    so it need not be repeated on the inner operations. The package manager
    comes from the host's static ``family``, so the two eligible families are
    addressed by their own tool. The removals read as no-change in the dry plan
    (the creation they undo has not applied yet) and genuinely fire in the
    apply phase, which re-reads each request against the state the one before
    it left.
    """
    yield op(
        PACKAGE_MODULES[host.family],
        name="Install nano",
        packages=NANO_PACKAGES,
        doas=True,
    )
    yield op(
        files.install,
        name="Install the demo marker",
        content=DEMO_CONTENT,
        dest=DEMO_FILE,
        mode="0644",
        doas=True,
    )
    yield op(
        files.file,
        name="Remove the demo marker",
        path=DEMO_FILE,
        present=False,
        doas=True,
    )
    if host.family != "Ubuntu":
        # The Ubuntu images ship nano; uninstalling it there would delete state
        # the demo did not create. Alpine does not, so the install above is a
        # real transaction and the package goes home with the demo.
        yield op(
            PACKAGE_MODULES[host.family],
            name="Remove nano again",
            packages=NANO_PACKAGES,
            present=False,
            doas=True,
        )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the demo's own artifacts -- the crash-residue direction.

    Idempotent repeats of the deploy's removals, elevated with the demo's own
    escalator: a host the deploy never reached (or one whose run died midway)
    is left exactly as found. Skipped entirely under ``--check``, which never
    mutates a host.
    """
    yield op(
        files.file,
        name="Remove the demo marker",
        path=DEMO_FILE,
        present=False,
        doas=True,
    )
    if host.family != "Ubuntu":
        yield op(
            PACKAGE_MODULES[host.family],
            name="Remove nano",
            packages=NANO_PACKAGES,
            present=False,
            doas=True,
        )


# The family guard, composed once at the outermost level of both deploys: every
# request above runs only where a doas exists, and a skipped request is never
# materialized, so its facts (the family's installed-packages fact, the marker's
# ``FilesInfo``) are never read on the RedHat hosts either.
deploy = sub_deploy(deploy, when=supports_doas)
cleanup = sub_deploy(cleanup, when=supports_doas)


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
        # to the entries whose family the guard above admits, so elevation
        # stays an inventory parameter and the grant is scoped to the hosts
        # that can use it.
        for entry in inventory:
            if entry.get("family") in DOAS_FAMILIES:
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
            # Real run: prepare, then apply over SSH, running each ``doas=True``
            # command as the inventory's doas target via passwordless
            # ``doas -n``.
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
