# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``nut_client`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.nut_client`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``nut_client`` role mapping (``ups``, ``server``, ``username``, ``password``,
   ``type``, ``state`` and ``enabled``, the whole
   :class:`~reemote.roles.nut_client.NutClientVars` model) is bound under the
   bare field names and a bad value raises before any host is contacted. The
   shipped ``inventory.json`` carries no ``nut_client`` role mapping, so the
   model defaults decide the site: the ``nut-client`` package, the
   ``MONITOR nut-server@127.0.0.1 1 observer password_here secondary`` line in
   the family's ``upsmon.conf``, ``MODE=netclient`` in its ``nut.conf``, both at
   ``0640``, and the unit started and enabled. That is upstream's
   ``defaults/main.yml`` verbatim -- including its placeholder UPS, password and
   loopback address, which describe no real server. A site points the client at
   its actual ``nut-server`` by writing
   ``{"roles": {"nut_client": {"server": "192.0.2.50", "ups": "eaton-5p",
   "username": "monuser", "password": "..."}}}`` on its entries; the role never
   invents one.
3. Build the deploy -- ``nut_client(vars_set)`` is the role's whole task list, one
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
config edits are pure text transforms::

    pip install reemote

Run it with::

    uv run python examples/roles/nut_client.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep
-- the composed EPEL role's opening ``LinuxDistribution`` barrier parks every
RedHat host at once, while the Ubuntu hosts plan their six requests and park on
the ``checkpoint("configure done")`` barrier, so the wave closes
(``barrier: ... -> unknown until run``) having gathered and applied nothing. A
converged rerun is the honest preview: run the whole program a second time and it
reports no change anywhere and no handler wave at all, because EPEL is already
enabled, the package is installed, both directives are set, both files are
``0640``, and the unit is running and enabled.

Hosts outside the ``"Ubuntu"``/``"RedHat"`` families emit nothing at all -- the
role's family guard is its body's opening ``if``, so such a host returns before
its first ``yield`` and appears in no wave. The ``alpine`` entry of the shipped
inventory is therefore skipped: upstream has no Alpine support to migrate.

On the EL side the ``nut-client`` name comes from EPEL. The role does not enable
a repository -- upstream never does -- so this script composes the shipped
:func:`~reemote.roles.repo_epel.repo_epel` role ahead of ``nut_client`` on RedHat
hosts (the ``elasticsearch_curator`` example's pattern) and the package
resolves. The composed repository is the one thing the undo pass leaves in
place: ``epel-release`` is a package the host may well have had before the demo,
and the other examples that need EPEL bring it up at their own boundary too.

Sharing the demo host
---------------------

The ``ubuntu`` demo host also runs the other role examples. This role leaves
``nut-client`` running and enabled at boot, with an edited
``/etc/nut/upsmon.conf`` and ``/etc/nut/nut.conf`` (``/etc/ups/`` on RedHat)
whose ``MODE=netclient`` line makes the box a NUT client pointed at whatever
``server`` its variables named. To undo a real run::

    ssh <user>@<ubuntu-host> 'sudo systemctl disable --now nut-client'
    ssh <user>@<ubuntu-host> 'sudo apt-get purge --auto-remove -y nut-client'

The RedHat hosts take the same two steps under ``dnf``, for the ``nut-monitor``
unit::

    ssh <user>@<redhat-host> 'sudo systemctl disable --now nut-monitor'
    ssh <user>@<redhat-host> 'sudo dnf remove -y nut-client'

``purge`` drops the two edited files with the package, so nothing else needs
cleaning on Debian/Ubuntu; on EL the removal leaves the edited files behind and
an uninstalled ``/etc/ups`` keeps its pre-role content only if it was copied
aside first. Because the demo host ships no NUT at all, installing and purging
the package is the whole restore.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the UPS client back too. Three
requests and no barrier: the ``nut-client`` package, then the two files the
demo's ``lineinfile`` tasks edited.

The package name is the role's own :data:`~reemote.roles.nut_client.PACKAGE`,
identical on both families, but the *paths* are per-family -- which is why the
pass looks them up with :func:`~reemote.roles.nut_client.edit_paths` on the
family's ``config_path``: ``/etc/nut/upsmon.conf`` and ``/etc/nut/nut.conf`` on
Ubuntu, ``/etc/ups/upsmon.conf`` and ``/etc/ups/nut.conf`` on RedHat. Reading
them from the table instead of hard-coding one pair is what keeps an EL host's
edited ``MODE=netclient`` line from surviving the teardown.

The ``upsmon`` unit goes with the package -- the ``nut-monitor`` service file is
rpm payload, ``nut-client``'s Debian counterpart is systemd payload -- so no
``systemd.service`` request is issued, and the credentials in ``upsmon.conf``
disappear with the file that holds them, on both families.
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
    scoped,
    validate_inventory,
)
from reemote.roles import (
    EpelVars,
    NutClientVars,
    nut_client,
    repo_epel,
)
from reemote.roles.nut_client import FAMILIES, PACKAGE, edit_paths


def undo_nut_client(host: Host) -> Generator[OperationRequest]:
    """Remove the client package, then the two files it left.

    The edit paths come from the family's profile, so the pass needs no
    ``LinuxDistribution`` barrier -- ``host.family`` is inventory data.
    """
    if host.family not in FAMILIES:
        return
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove the NUT client.",
            packages=(PACKAGE,),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove the NUT client.",
            packages=(PACKAGE,),
            present=False,
            sudo=True,
        )
    for path in edit_paths(FAMILIES[host.family].config_path):
        yield op(
            files.file,
            name="Remove the edited NUT configuration.",
            path=path,
            present=False,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_nut_client)
    print("\n== Undo pass: nut-client and its edited configuration removed ==")


def is_redhat(host: Host) -> bool:
    """Whether the host belongs to the ``"RedHat"`` family.

    Reads only the static inventory entry (``host.family``), never a fact, so the
    composed EPEL prerequisite and the role's own ``when`` guards take the same
    branch in the prepare and apply phases.
    """
    return host.family == "RedHat"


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
        # inventory's nut_client role mapping over the model defaults. A rejected
        # value raises here -- a pydantic ValidationError, which is a ValueError
        # -- not mid-run.
        vars_set = resolve_vars(NutClientVars, "nut_client", inventory)
        # The prerequisite role's variables: the stock ``/etc/yum.repos.d/
        # epel.repo``, no repo_disable, the version-derived URL and key. Nothing
        # needs overriding -- the EL ``nut-client`` name only needs the repo.
        epel_vars = resolve_vars(EpelVars, "epel", inventory)

        # One per-host generator embedding both role factories: EPEL first and
        # only on RedHat-family hosts, so the ``nut-client`` request that follows
        # resolves; then the role itself, barrier and all. The scope labels put
        # each role in front of its lines in the wave tree. Both factories are
        # plain (non-async), so they are called, not awaited.
        def deploy(host: Host):
            if is_redhat(host):
                yield from scoped("epel", repo_epel(epel_vars))(host)
            yield from scoped("nut_client", nut_client(vars_set))(host)

        # Dry preview: one wave deep. The RedHat hosts park on the composed EPEL
        # role's LinuxDistribution barrier, the Ubuntu hosts plan the package, the
        # two lineinfile edits and their mode companions and the unit state, then
        # park on the checkpoint("configure done") barrier -- applying nothing.
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the request wave, then the handler wave on the hosts whose
        # upsmon.conf actually changed.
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
        # ``apt-get install nut-client``, a ``systemctl`` the unit rejects, an
        # unreachable host. This role adds no error of its own: it has no ``act``
        # barrier to interpret. Print that message -- no traceback -- and exit
        # non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded UPS client on an otherwise clean run must fail the program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
