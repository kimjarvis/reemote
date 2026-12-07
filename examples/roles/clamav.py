# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``clamav`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.clamav`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``clamav`` role mapping (``packages``, ``daemon``, ``daemon_state``,
   ``daemon_configuration_changes``, ``freshclam_configuration_changes`` and the
   rest of the :class:`~reemote.roles.clamav.ClamavVars` fields) is bound under
   the bare field names and a bad value raises before any host is contacted.
   The shipped ``inventory.json`` carries no ``clamav`` role mapping, so the
   model defaults decide the site -- per family, from the role's frozen
   ``vars/<Family>.yml`` tables: the Debian package trio and the two
   ``clamav-*`` units on Ubuntu, the dnf quartet, the ``clamd@scan`` instance
   and the ``clamd-freshclam`` unit on RedHat. Both get the role's own two
   default ``clamd.conf`` rules (drop ``Example``, set the family's own
   ``LocalSocket`` line).
3. Build the deploy -- one per-host generator that embeds ``clamav(vars_set)``,
   the role's whole task list, behind the composed ``repo_epel`` prerequisite on
   RedHat hosts -- and drive it with ``run_waves``, the barrier-aware driver a
   role needs: the freshclam gate and the handler notification are
   ``checkpoint`` barriers *inside* the body, not separate ``run()`` calls.
   ``run_waves`` owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

Installing and running
----------------------

No extra is needed beyond the library itself -- the role renders nothing, the
two config edits are pure text transforms::

    pip install reemote

Run it with::

    uv run python examples/roles/clamav.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep.
On Ubuntu ``run_waves`` plans the package request, parks on the
``checkpoint("packages installed")`` barrier and stops (``barrier: packages
installed -> unknown until run``), gathering nothing and applying nothing; on
RedHat the composed EPEL role gets there first, so those hosts park on its
``LinuxDistribution`` barrier one wave earlier in the body. A converged rerun is
the honest preview: run the whole program a second time and it reports no change
anywhere, because EPEL is already enabled on the EL hosts, the packages are
installed, the ``Example`` line is gone from the family's daemon config, the
socket directive is set, both units are running and enabled -- and on RedHat the
``clamd-freshclam.service`` file is in place, so its reload is never built.

Hosts outside the ``"Ubuntu"``/``"RedHat"`` families emit nothing at all -- the
role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. The ``alpine`` entry of the
shipped inventory is therefore skipped: upstream ships no ``vars/Alpine.yml``,
so there is nothing to migrate for it.

On the EL side the whole RedHat quartet -- ``clamav``, ``clamav-update``,
``clamav-scanner-systemd`` and ``clamav-data``, the last two of them virtual
``Provides:`` values settled through :func:`~reemote.modules.dnf.packages`'
fallback (issue #76) -- comes from EPEL, which a bare EL host has never enabled:
none of the four names is in the CentOS Stream 9 base set, so the install request
answers ``Unable to find a match``. Upstream has no repository task and neither
does the role, so this script composes the shipped
:func:`~reemote.roles.repo_epel.repo_epel` role ahead of ``clamav`` on RedHat
hosts (the ``elasticsearch_curator`` example's pattern), which is exactly what
the role's own reference tells a site to do.

Sharing the demo host
---------------------

The ``ubuntu`` demo host also runs the other role examples. This role leaves
``clamav-daemon`` listening on the ``/var/run/clamav/clamd.ctl`` unix socket
(no TCP port is opened -- the package default) and ``clamav-freshclam``
updating the virus databases a few times a day; the initial ``freshclam``
download is a couple of hundred megabytes into ``/var/lib/clamav``.

On a bare Ubuntu 26.04 resolute host, the packaged ``clamav-freshclam``
postinst auto-starts the daemon as part of the role's ``apt.packages`` wave,
and that daemon then holds a lock on ``/var/log/clamav/freshclam.log`` while
the role's own freshclam ``act`` shells ``sudo freshclam`` -- the daemon and
the CLI both target the same ``UpdateLogFile``. The act exits 2 with
``ERROR: Problem with internal logger (UpdateLogFile =
/var/log/clamav/freshclam.log)`` / ``libfreshclam init failed``, the same
race geerlingguy's own task comment anticipated. ``main`` therefore leads the
Ubuntu branch with an explicit ``apt.packages`` of the same quartet plus a
``systemd.service(running=False, enabled=False, service="clamav-freshclam")``
stop: the role's own install reports ``no change``, the ``changed_hosts``
gate skips the act, and the race never fires. The role's configure wave
starts and re-enables the daemon at the end of the deploy, so the demo's
ergonomics are unchanged.

To stop and disable both units again after a real run::

    ssh <user>@<ubuntu-host> 'sudo systemctl disable --now clamav-daemon clamav-freshclam'

The RedHat hosts get the same treatment under their own names -- plus the unit
file this role installs, which a purge of the packages would leave behind::

    ssh <user>@<redhat-host> 'sudo systemctl disable --now clamd@scan clamd-freshclam'
    ssh <user>@<redhat-host> 'sudo rm /lib/systemd/system/clamd-freshclam.service && sudo systemctl daemon-reload'

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the scanner back too. The
order is deliberate: the unit this role wrote by hand goes first, the packages
second, the edited configuration last.

``/lib/systemd/system/clamd-freshclam.service`` is not package payload -- the
RedHat branch renders it itself -- so it has to be stopped, deleted and followed
by ``systemd.daemon_reload``. Without those three requests an EL host keeps a
live ``clamd-freshclam`` unit pointing at a binary that has just been erased. On
Ubuntu the freshclam unit ships in ``clamav-freshclam`` and leaves with it, which
is why the three unit requests sit behind a family test instead of being issued
everywhere.

Both configuration files are edited in place by the role's transform tasks:
``/etc/clamav/clamd.conf`` and ``freshclam.conf`` on apt, ``/etc/clamd.d/scan.conf``
and ``/etc/freshclam.conf`` on EL. A purge deletes apt's conffiles, so the two
removals exist for the rpm half, where a modified file survives its erase as an
orphan; naming them for both families costs an Ubuntu host nothing.

The signature database under ``/var/lib/clamav`` stays. It is the package's own
state directory, the demo's ``freshclam`` run only refreshed definitions inside
it, and on apt the purge takes the directory with the package. The composed EPEL
repository stays for the same reason the apt side's defaults do: ``epel-release``
is a package the host may well have had before the demo, and the other examples
that need EPEL bring it up at their own boundary too.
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
    systemd,
    validate_inventory,
)
from reemote.roles import (
    ClamavVars,
    EpelVars,
    clamav,
    repo_epel,
)
from reemote.roles.clamav import FAMILIES, FRESHCLAM_UNIT_PATH


def undo_clamav(host: Host) -> Generator[OperationRequest]:
    """Retire the hand-written unit, the packages, the config.

    Everything comes from the role's frozen ``FAMILIES`` table, so the
    pass is one wave and carries no barrier -- the deploy's own reads are
    the freshclam ``act`` and the handler checkpoint.
    """
    if host.family not in FAMILIES:
        return
    profile = FAMILIES[host.family]
    if host.family == "RedHat":
        yield op(
            systemd.service,
            name="Stop and disable the Freshclam unit.",
            service=profile.freshclam_daemon,
            running=False,
            enabled=False,
            sudo=True,
        )
        yield op(
            files.file,
            name="Remove the Freshclam unit file.",
            path=FRESHCLAM_UNIT_PATH,
            present=False,
            sudo=True,
        )
        yield op(
            systemd.daemon_reload,
            name="Reload systemd after removing the unit.",
            sudo=True,
        )
    if host.family == "Ubuntu":
        yield op(
            apt.packages,
            name="Remove ClamAV.",
            packages=profile.packages,
            present=False,
            purge=True,
            sudo=True,
        )
    else:
        yield op(
            dnf.packages,
            name="Remove ClamAV.",
            packages=profile.packages,
            present=False,
            sudo=True,
        )
    yield op(
        files.file,
        name="Remove the edited clamd configuration.",
        path=profile.clamd_conf,
        present=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the edited freshclam configuration.",
        path=profile.freshclam_conf,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_clamav)
    print("\n== Undo pass: the scanner, its unit file and its edited configuration removed ==")


def is_redhat(host: Host) -> bool:
    """Whether the host belongs to the ``"RedHat"`` family.

    Reads only the static inventory entry (``host.family``), never a fact, so
    the composed EPEL prerequisite and the role's own family guard take the same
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
        # inventory's clamav role mapping over the model defaults. A rejected
        # value raises here -- a pydantic ValidationError, which is a ValueError
        # -- not mid-run.
        vars_set = resolve_vars(ClamavVars, "clamav", inventory)
        # The prerequisite role's variables: the stock ``/etc/yum.repos.d/
        # epel.repo``, no repo_disable, the version-derived URL and key. Nothing
        # needs overriding -- the RedHat ClamAV names only need the repo.
        epel_vars = resolve_vars(EpelVars, "epel", inventory)

        # One per-host generator embedding both role factories: EPEL first and
        # only on RedHat-family hosts (``repo_epel`` raises elsewhere), so the
        # quartet the install names resolves; then the role itself, barriers and
        # all. On Ubuntu the ClamAV quartet is pre-installed up front and the
        # packaged ``clamav-freshclam`` daemon is stopped immediately after:
        # the postinst auto-starts that daemon, which then holds a lock on
        # ``/var/log/clamav/freshclam.log`` while the role's own freshclam act
        # shells ``sudo freshclam`` (exit 2, ``Problem with internal logger`` /
        # ``libfreshclam init failed`` -- the same race geerlingguy's own task
        # comment anticipated). Pre-installing the exact same package set means
        # the role's ``apt.packages`` reports ``no change``, its checkpoint's
        # ``changed_hosts`` gate skips the act, and the race never fires. The
        # ``enabled=False`` half of the stop also keeps the daemon off boot until
        # the role's configure wave starts and re-enables it.
        ubuntu_profile = FAMILIES["Ubuntu"]

        def deploy(host: Host):
            if is_redhat(host):
                yield from scoped("epel", repo_epel(epel_vars))(host)
            if host.family == "Ubuntu":
                yield op(
                    apt.packages,
                    name="Pre-install ClamAV so the packaged freshclam starts here",
                    packages=ubuntu_profile.packages,
                    sudo=True,
                )
                yield op(
                    systemd.service,
                    name="Stop and disable clamav-freshclam before the role's act",
                    service=ubuntu_profile.freshclam_daemon,
                    running=False,
                    enabled=False,
                    sudo=True,
                )
            yield from scoped("clamav", clamav(vars_set))(host)

        # Dry preview: one wave deep. On Ubuntu run_waves plans the package
        # request, parks on the checkpoint("packages installed") barrier and
        # stops; on RedHat the composed EPEL role's LinuxDistribution barrier
        # comes first. Either way nothing is applied. run_waves owns the hosts it
        # materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH -- the install wave, the freshclam act it gates, the unit
        # file (RedHat) and its gated reload, the configure-and-service wave,
        # then the handler wave if anything notified.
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
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including the
        # role's freshclam gate: a non-zero ``freshclam`` (or the database-lock
        # message) raises CommandError from inside the body, as the play's
        # abort did. Print that message -- no traceback -- and exit non-zero so
        # the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded scanner on an otherwise clean run must fail the program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
