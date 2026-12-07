# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``exim`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.exim`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``exim`` role mapping (``dc_eximconfig_configtype``, ``dc_localdelivery`` and
   ``primary_hostname``, the whole :class:`~reemote.roles.exim.EximVars` model)
   is bound under the bare field names -- upstream's ``exim_`` prefix is the
   mapping key, not part of the name -- and a bad value raises before any host is
   contacted. The shipped ``inventory.json`` carries no ``exim`` role mapping, so
   the model defaults decide the site: ``dc_eximconfig_configtype='internet'``
   and ``dc_localdelivery='mail_spool'``, no forced ``primary_hostname``, and the
   unit started and enabled. That is upstream's ``defaults/main.yml`` verbatim.
   What the *family* decides -- and no variable does -- is which package and
   which file: ``exim4`` and ``/etc/exim4/update-exim4.conf.conf`` on Ubuntu,
   ``exim`` and ``/etc/exim/exim.conf`` on RedHat, because upstream's
   ``include_vars`` made them role data, not operator data.
3. Build the deploy -- one per-host generator that embeds ``exim(vars_set)``,
   the role's whole task list, behind the composed ``repo_epel`` prerequisite on
   RedHat hosts -- and drive it with ``run_waves``, the barrier-aware driver a
   role needs: the handler notification is a ``checkpoint`` barrier *inside*
   the body, not a separate ``run()`` call. ``run_waves`` owns the host
   connections and closes them itself.

The two families do not print the same tree, and that is the role's point. Ubuntu
takes five requests and then a restart, because its two ``dc_*`` edits are what
notify; a default RedHat host takes two requests and *no* restart -- the play's
``when: ansible_facts.os_family == 'Debian'`` means it runs no config edit at all,
so nothing notifies even though the package installed and the unit started. Set
``primary_hostname`` and RedHat gains its edit, its mode companion and its handler
wave.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

Installing and running
----------------------

No extra is needed beyond the library itself -- the role renders nothing; both
configuration edits are pure text transforms::

    pip install reemote

Run it with::

    uv run python examples/roles/exim.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
``run_waves`` plans the requests, parks on the
``checkpoint("configure done")`` barrier and stops (``barrier: configure done ->
unknown until run``), gathering nothing and applying nothing. A converged rerun
is the honest preview: run the whole program a second time and it reports no
change anywhere and no handler wave at all, because the package is installed, the
directives are set, the file is ``0644``, and the unit is running and enabled.

On a machine rather than the simulated host, pass 1 also shows two no-change lines
the pinned tree does not: ``apt-get install exim4``'s own postinst writes
``/etc/exim4/update-exim4.conf.conf`` (already answering
``dc_localdelivery='mail_spool'``) and starts and enables the unit, so only the
``dc_eximconfig_configtype`` edit differs. The wave shape is unchanged -- five
requests, the checkpoint, one restart.

Hosts outside the ``"Ubuntu"``/``"RedHat"`` families emit nothing at all -- the
role's family guard is its body's opening ``if``, so such a host returns before
its first ``yield`` and appears in no wave. The ``alpine`` entry of the shipped
inventory is therefore skipped: upstream ships no ``vars/Alpine.yml``, so its own
``include_vars`` would fail there outright.

On RedHat, Exim is an EPEL package and this role installs no repository -- the
whole EL install relies on the ``exim`` RPM living under ``@epel``, which a bare
EL host has never enabled. This script composes the shipped
:func:`~reemote.roles.repo_epel.repo_epel` role ahead of ``exim`` on RedHat
hosts (the ``elasticsearch_curator``/``clamav`` pattern), so a reader who runs
only this example gets the repository and the mailer in one pass.

Sharing the demo host
---------------------

The ``ubuntu`` demo host also runs the other role examples, and Debian carries
only one MTA at a time: ``postfix`` declares ``Conflicts:
mail-transport-agent``, which the Exim daemon ``Provides``, so installing
``exim4`` on a host that runs Postfix *removes* Postfix and hands
``/usr/sbin/sendmail`` to Exim through ``update-alternatives``. What Exim then
*listens* on is not this role's decision: ``dc_eximconfig_configtype='internet'``
selects internet *delivery*, while the listener is ``dc_local_interfaces`` -- a
key the role never touches and which Ubuntu's non-interactive postinst leaves at
``127.0.0.1 ; ::1``, so a live run left port 25 on loopback only. Check what a
host holds before running::

    ssh <user>@<ubuntu-host> 'dpkg -l "*exim*" postfix | tail -n +4'

To undo a real run, disable and purge Exim -- naming the packages actually
installed, which on Ubuntu 24.04 are ``exim4``, ``exim4-base``, ``exim4-config``
and ``exim4-daemon-heavy`` (plus the ``bsd-mailx`` they drag in) -- and put the
previous MTA back::

    ssh <user>@<ubuntu-host> 'sudo systemctl disable --now exim4'
    ssh <user>@<ubuntu-host> 'sudo apt-get -y --purge remove exim4 exim4-base exim4-config exim4-daemon-heavy bsd-mailx'
    ssh <user>@<ubuntu-host> 'sudo apt-get install -y postfix && sudo systemctl enable --now postfix'

Name the packages rather than running a bare ``apt-get autoremove``, which also
drops orphans that predate the run. The purge leaves the edited
``update-exim4.conf.conf`` behind as a conffile residue (``rc`` in ``dpkg -l``), so
a host you want pristine needs
``sudo rm /etc/exim4/update-exim4.conf.conf`` before purging. The RedHat hosts take
the same steps under ``dnf`` with the single ``exim`` package and
``/etc/exim/exim.conf``.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the mail server back too. Two
requests per host and no barrier: the package the family's profile names, then
the configuration file the demo's ``lineinfile`` edits landed in.

The package and file names come from the role's frozen ``FAMILIES`` table --
``exim4`` with ``/etc/exim4/update-exim4.conf.conf`` on Ubuntu, ``exim`` with
``/etc/exim/exim.conf`` on RedHat -- so the pass reads the same two rows the
configure plan does. Both files are package payload: apt's purge deletes its
conffile outright, and rpm leaves a *modified* file behind when the package is
erased, which is why the removal is issued after the package rather than being
trusted to it.

Spooled mail is not chased. The demo only set ``dc_eximconfig_configtype`` and
the local-delivery mode; whatever the mailer had queued, or had already
delivered into ``/var/mail``, belongs to the host, and on Ubuntu the
``exim4-base`` spool is shared with any other mailer the image ships. The
composed ``epel-release`` stays for the same reason the ``clamav`` example's
does: an EL host may well have had it before the demo, and every other
EPEL-consuming role example brings it up at its own boundary too.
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
from reemote.roles import EpelVars, EximVars, exim, repo_epel
from reemote.roles.exim import FAMILIES


def is_redhat(host: Host) -> bool:
    """Whether the host belongs to the ``"RedHat"`` family.

    Reads only the static inventory entry (``host.family``), never a fact, so
    the composed EPEL prerequisite and the role's own family guard take the same
    branch in the prepare and apply phases -- the ``clamav`` pattern.
    """
    return host.family == "RedHat"


def undo_exim(host: Host) -> Generator[OperationRequest]:
    """Hand the family's exim package and edited config back.

    The profile lookup is a table read, not a ``fact``, so the pass is one
    wave. Each request is fact-gated: a host the demo never landed on
    plans nothing.
    """
    if host.family not in FAMILIES:
        return
    profile = FAMILIES[host.family]
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove exim4.",
            packages=(profile.package,),
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove exim.",
            packages=(profile.package,),
            present=False,
            sudo=True,
        )
    yield op(
        files.file,
        name="Remove the edited exim configuration.",
        path=profile.config_file,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_exim)
    print("\n== Undo pass: the exim package and its edited configuration removed ==")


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
        # inventory's exim role mapping over the model defaults. A rejected
        # value raises here -- a pydantic ValidationError, which is a ValueError
        # -- not mid-run.
        vars_set = resolve_vars(EximVars, "exim", inventory)
        # The prerequisite role's variables: the stock ``/etc/yum.repos.d/
        # epel.repo``, no repo_disable, the version-derived URL and key. Nothing
        # needs overriding -- the RedHat exim RPM only needs the repo.
        epel_vars = resolve_vars(EpelVars, "epel", inventory)

        # One per-host generator embedding both role factories: EPEL first and
        # only on RedHat-family hosts (``repo_epel`` raises elsewhere), so the
        # ``exim`` RPM the install names resolves from ``@epel``; then the role
        # itself, barriers and all. The scope labels put each role in front of
        # its lines in the wave tree. Both factories are plain (non-async), so
        # each is called, not awaited.
        def deploy(host: Host):
            if is_redhat(host):
                yield from scoped("epel", repo_epel(epel_vars))(host)
            yield from scoped("exim", exim(vars_set))(host)

        # Dry preview: one wave deep. run_waves plans Ubuntu's package, its two
        # ``dc_*`` edits, their mode companion and the unit state -- and
        # RedHat's package and unit state only -- then parks on the
        # checkpoint("configure done") barrier, applying nothing (on RedHat the
        # composed ``repo_epel``'s distribution read parks it one wave earlier).
        # run_waves owns the hosts it materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- on RedHat the composed EPEL repository wave first, then
        # the request wave, then the handler wave on the hosts whose config
        # actually changed.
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
        # ``apt-get install exim4`` (an un-enabled EPEL does this on EL), an
        # ``exim4`` that will not bind port 25, an unreachable host, a sudo that
        # will not run. This role adds no error of its own: it has no ``act``
        # barrier to interpret. Print that message -- no traceback -- and exit
        # non-zero so the failure stays script-visible.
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
