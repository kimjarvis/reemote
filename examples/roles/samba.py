# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``samba`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.samba`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``samba`` role mapping holds the one variable the role reads, ``daemon`` (the
   :class:`~reemote.roles.samba.SambaVars` field, upstream's ``samba_daemon``),
   and a bad value raises before any host is contacted. No call-site
   ``overrides`` are passed here, so precedence is just model defaults < the
   inventory role mapping.
3. Build the deploy -- ``samba(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``. The role happens to
   carry no barriers, so the driver has nothing to park on; it is still the
   right driver, and it owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

Installing and running
----------------------

The role installs packages and manages a unit; it renders no template, so it
needs no extra. Run it with::

    uv run python examples/roles/samba.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. Because the role has no barrier
to stop at, the preview shows the **whole** one-wave plan -- both requests with
their reasons, no commands run -- and the apply follows. A converged rerun is the
honest preview: run the whole program a second time and both entries report
``no change``, because the packages are installed and the unit is running and
enabled.

On a machine that has never had Samba, the apply can differ from its own preview
in one harmless direction: Debian's maintainer script enables and starts
``smbd.service`` while the package is unpacked, and a wave applies its requests
in yield order, so the service request reads a unit that is already up and prints
``no change`` instead of ``will start``. Ansible's ``service`` task behaves the
same way on the same host; nothing about the role changed mid-run.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. The two families differ in
three places and nowhere else: the module (``apt.packages`` of
``samba``/``samba-common`` on Ubuntu against ``dnf.packages`` of
``samba``, ``samba-client``, ``samba-common`` and ``cifs-utils`` on RedHat), the
unit (:data:`~reemote.roles.samba.DAEMONS` says ``smbd`` for Debian, ``smb`` for
RedHat) and the task name, which keeps the upstream ``(Debian).``/``(RedHat).``
spellings verbatim.

**Scoped-out branch.** Upstream carries a third install task for the ``Suse``
OS family, with ``vars/Suse.yml`` and SLES/openSUSE in ``meta/main.yml``. reemote
inventories declare ``family`` as ``RedHat``/``Ubuntu``/``Alpine`` and ship no
zypper modules, so that branch cannot be expressed and is not implemented --
there is no host this role will run on that it has not been shown to support.

**One wave, no handler.** The stream is one wave on either pass: nothing is read
back between the two tasks, and ``handlers/main.yml``'s ``restart smb`` is
notified by no task upstream, so the migration carries no notification set and no
checkpoint -- a package change never restarts a running daemon in either
implementation (deviation D3).

**Samba opens file-share ports.** The role's service task starts and enables the
daemon, which binds ports 137-139 and 445 -- the upstream README's only
"Requirements" note, which defers the actual port opening to a firewall role.
Nothing here configures a firewall, exports a share or creates a Samba user:
an empty ``smb.conf`` plus an enabled ``smbd`` is a listening service, so run it
on a host where that is intended. Where the unit must not be touched, set the
mapping's ``daemon`` to the unit you actually manage, the same as an operator
passing ``-e samba_daemon=nmb``.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the demo back too. The role is
two stages, and neither creates anything of its own: the family's frozen package
list, then the started and enabled unit. The undo is that package list,
reversed -- purge on apt, plain removal on dnf.

``/etc/samba/smb.conf``, the shares directory and the ``smb``/``nmb`` units are
all package payload, so removing the packages retires them, and dpkg's prerm
with the rpm scriptlet stop and disable the daemon -- which is why the pass
issues no ``systemd.service`` request of its own, the same reading the memcached
example makes. The names come from :func:`~reemote.roles.samba.samba_packages`,
not from a copy, so Ubuntu's two and RedHat's four stay the role's.

Share *data* is deliberately left alone. ``/srv`` and what the operator exported
from it were never this role's to create or destroy; the demo only started the
server.

One name is kept back. :func:`samba_packages` is the role's *install* list, and on
the EL10 demo image one of its four RedHat entries is already there before the
demo runs: ``samba-common`` carries the image's install-time, so removing it does
not restore the host, it takes the host below it -- and because removals cascade
to now-unused dependents, that one name also dragged out ``sssd-common``,
``sssd-kcm`` and ``sssd-krb5-common``. See :data:`BASE_IMAGE_PACKAGES`.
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
    apt,
    dnf,
    op,
    resolve_vars,
    run,
    run_waves,
    validate_inventory,
)
from reemote.roles import SambaVars, samba
from reemote.roles.samba import TARGET_FAMILIES, samba_packages

#: RedHat names the demo image already carries, so the undo must not hand them
#: back. Evidence on alma10: ``rpm -q --qf '%{INSTALLTIME:date}'`` answers the
#: image build (Mon 16 Nov 2026, the same stamp as ``bash`` and ``shadow-utils``)
#: for ``samba-common``, while ``dnf history info 65`` shows the demo's own
#: transaction adding the other three names. The keep matters beyond the one
#: package: removing it leaves ``samba-libs`` orphaned, and dnf then drops it too
#: -- the December sweep took ``samba-core-libs``, ``samba-ndr-libs``,
#: ``sssd-common``, ``sssd-kcm`` and ``sssd-krb5-common`` down with it.
BASE_IMAGE_PACKAGES: tuple[str, ...] = ("samba-common",)


def undo_samba(host: Host) -> Generator[OperationRequest]:
    """Hand the family's Samba packages back.

    Two static tuples and no barrier: :func:`samba_packages` answers from the
    role's own frozen per-family table, exactly as the apply did -- minus the
    names the image already shipped, which the pass keeps.
    """
    if host.family not in TARGET_FAMILIES:
        return
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove the Samba packages.",
            packages=samba_packages("Ubuntu"),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove the Samba packages.",
            packages=tuple(
                name
                for name in samba_packages("RedHat")
                if name not in BASE_IMAGE_PACKAGES
            ),
            present=False,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_samba)
    print("\n== Undo pass: the Samba packages removed ==")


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
        # inventory's samba role mappings over the model defaults. A rejected
        # value raises here -- a pydantic ValidationError, which is a ValueError
        # -- not mid-run.
        vars_set = resolve_vars(SambaVars, "samba", inventory)
        # The role's whole task list: one per-host generator, barriers and all
        # (there are none). A plain factory, so it is called, not awaited.
        deploy = samba(vars_set)

        # Dry preview: the role has no barrier, so the whole single-wave plan is
        # visible at once -- both requests, their reasons, no command run.
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, the whole one-wave plan) ==")
        print(report.tree())

        # Real run: one wave, planned and applied in lockstep across hosts over
        # SSH -- the package install, then the started-and-enabled unit.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        demo_ok = True
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable (pydantic's ValidationError is a ValueError)
        # -- an empty ``daemon``, or a key the model does not have, which
        # resolve_vars reports as a RoleVarsError rather than ignoring. It is
        # raised before any host is contacted, so nothing is half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- an install
        # whose repository is unreachable, or ``systemctl start`` of a unit the
        # packages did not ship. Print that message -- no traceback -- and exit
        # non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded Samba server on an otherwise clean run must fail the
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
