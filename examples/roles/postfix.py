# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``postfix`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.postfix`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``postfix`` role mapping (``config_file``, ``service_state``,
   ``service_enabled``, ``inet_interfaces`` and ``inet_protocols``, the whole
   :class:`~reemote.roles.postfix.PostfixVars` model) is bound under the bare
   field names and a bad value raises before any host is contacted. The shipped
   ``inventory.json`` carries no ``postfix`` role mapping, so the model defaults
   decide the site: the ``postfix`` package, ``/etc/postfix/main.cf`` at
   ``0644``, ``inet_interfaces = localhost`` and ``inet_protocols = all``, and
   the unit started and enabled. That is upstream's ``defaults/main.yml``
   verbatim; the one place its own CI deviates is RedHat, where
   ``converge.yml`` sets ``postfix_inet_protocols: ipv4`` for want of IPv6 in
   the container -- a role *variable*, so a site without IPv6 writes
   ``{"roles": {"postfix": {"inet_protocols": "ipv4"}}}`` on its RedHat entries
   rather than the role guessing.
3. Build the deploy -- ``postfix(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: the handler notification is a ``checkpoint`` barrier
   *inside* the body, not a separate ``run()`` call. ``run_waves`` owns the host
   connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

Installing and running
----------------------

No extra is needed beyond the library itself -- the role renders nothing; both
``main.cf`` edits are pure text transforms::

    pip install reemote

Run it with::

    uv run python examples/roles/postfix.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- ``run_waves`` plans the five requests, parks on the
``checkpoint("configure done")`` barrier and stops (``barrier: configure done ->
unknown until run``), gathering nothing and applying nothing. A converged rerun
is the honest preview: run the whole program a second time and it reports no
change anywhere and no handler wave at all, because the package is installed,
both directives are set, the file is ``0644``, and the unit is running and
enabled.

Hosts outside the ``"Ubuntu"``/``"RedHat"`` families emit nothing at all -- the
role's family guard is its body's opening ``if``, so such a host returns before
its first ``yield`` and appears in no wave. The ``alpine`` entry of the shipped
inventory is therefore skipped: upstream has no Alpine support to migrate.

Sharing the demo host
---------------------

The ``ubuntu`` demo host also runs the other role examples. This role leaves
``postfix`` running and enabled, listening on port 25 of ``localhost`` only
(``inet_interfaces = localhost``), with the system's mail spool now served by
Postfix instead of whatever the image shipped. To undo a real run::

    ssh <user>@<ubuntu-host> 'sudo systemctl disable --now postfix'
    ssh <user>@<ubuntu-host> 'sudo apt-get purge --auto-remove -y postfix'

The RedHat hosts take the same two steps under ``dnf``::

    ssh <user>@<redhat-host> 'sudo systemctl disable --now postfix'
    ssh <user>@<redhat-host> 'sudo dnf remove -y postfix'

Neither step restores the packaged ``main.cf`` -- the purge leaves the edited
file behind as a conffile-less residue on Debian/Ubuntu, so a host you want
pristine needs ``rm /etc/postfix/main.cf`` before the purge, or the distro's
package reinstall. Where Postfix came with the image rather than with this role
(it does on the demo host), skip the purge entirely: copy ``main.cf`` aside
before the run, restore it afterwards, and ``systemctl restart postfix``.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the mail server back too. The
role is one package name and one edited file, both family-neutral, so the pass
is two requests and no barrier: ``dnf`` or ``apt`` removes ``postfix``, then
``files.file`` takes ``main.cf``.

The second request is what makes the RedHat half complete. ``postfix_config_file``
is package payload, apt's purge deletes a conffile and rpm does not: the demo
wrote ``inet_interfaces`` and ``inet_protocols`` into a packaged file, so rpm
would leave that modified file orphaned. Naming the path costs the Ubuntu host
nothing -- the file is already gone, and ``files.file(present=False)`` is a
no-op then -- and the path is read from the same variable the plan used.

Aliases, the ``chroot`` spool under ``/var/spool/postfix`` and any queue are
package payload or mail the transport itself accepted; the pass takes none of
them deliberately, for the same reason it does not stop the unit first.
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
    files,
    op,
    resolve_vars,
    run,
    run_waves,
    validate_inventory,
)
from reemote.roles import PostfixVars, postfix
from reemote.roles.postfix import CONFIG_FILE, FAMILIES, PACKAGE


def undo_postfix(host: Host) -> Generator[OperationRequest]:
    """Remove the postfix package, then the config it left.

    Static names throughout -- ``postfix`` and ``main.cf`` are the same on
    both families -- so one wave, no fact, no checkpoint.
    """
    if host.family not in FAMILIES:
        return
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove postfix.",
            packages=(PACKAGE,),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove postfix.",
            packages=(PACKAGE,),
            present=False,
            sudo=True,
        )
    yield op(
        files.file,
        name="Remove the edited postfix configuration.",
        path=CONFIG_FILE,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_postfix)
    print("\n== Undo pass: postfix and its edited main.cf removed ==")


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
        # inventory's postfix role mapping over the model defaults. A rejected
        # value raises here -- a pydantic ValidationError, which is a ValueError
        # -- not mid-run.
        vars_set = resolve_vars(PostfixVars, "postfix", inventory)
        # The role's whole task list: one per-host generator, barrier and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = postfix(vars_set)

        # Dry preview: one wave deep. run_waves plans the package, the two
        # directive edits, their mode companion and the unit state, parks on the
        # checkpoint("configure done") barrier and stops, applying nothing.
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the request wave, then the handler wave on the hosts whose
        # config actually changed.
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
        # or a typoed role-mapping key (RoleVarsError). Both are raised while
        # the inventory is resolved, so no host was contacted.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library reports every host-level failure as a typed error whose
        # message names the host and the failing command -- a refused
        # ``apt-get install postfix``, an unreachable host, a sudo that will not
        # run. This role adds no error of its own: it has no ``act`` barrier to
        # interpret. Print that message -- no traceback -- and exit non-zero so
        # the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded mail transport on an otherwise clean run must fail the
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
