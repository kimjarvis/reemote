# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``supervisor`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.supervisor`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``supervisor`` role mapping (``version``, ``config_path``, ``programs``,
   ``started`` and the rest of the
   :class:`~reemote.roles.supervisor.SupervisorVars` fields) is bound under the
   bare field names, the call-site ``SUPERVISOR_OVERRIDES`` below wins over
   them, and a bad value raises before any host is contacted.
3. Build the deploy -- the role's whole task list and its handler, one per-host
   generator -- composed behind the prerequisite pip install (see below), and
   drive it with ``run_waves``, the barrier-aware driver a role needs: the
   ``checkpoint("configure done")`` that reads the config changes and selects
   the ``restart supervisor`` hosts sits *inside* the body, not in a separate
   gather-then-run split. ``run_waves`` owns the host connections and closes
   them itself.

Prerequisite
------------

The role installs Supervisor *with pip* -- exactly like the Ansible role, whose
README says "this role requires pip", e.g. via ``geerlingguy.pip``. Instead of
asking the operator to run that role out of band, this example installs the
prerequisite itself, as the leading stage of the same deploy:

* on an Ubuntu host, ``yield from scoped("pip", pip(pip_vars))(host)`` runs the
  shipped :func:`~reemote.roles.pip.pip` role first -- the reemote equivalent of
  ``geerlingguy.pip``. It installs ``python3-pip`` and deletes the PEP 668
  ``EXTERNALLY-MANAGED`` marker, which is what a system-wide Supervisor install
  needs.
* on a RedHat host, one ``op(dnf.packages, packages=("python3-pip",), ...)``
  installs the same package from the base repository -- ``python3-pip`` needs no
  EPEL there, and the ``pip`` role's own family guard means it emits nothing on
  RHEL-family hosts, so the two branches never overlap. A bare EL image has no
  ``pip3`` binary before that install lands, so the RedHat branch follows it
  with a ``fact(files.FileExists, "/usr/bin/pip3")`` barrier: the dry pass would
  otherwise plan the role's ``pip.packages`` request in the same wave, and that
  request reads the ``PipPackages`` fact by shelling ``pip3 list``, which
  exits 127 on a host whose interpreter toolchain has not been installed yet.

Both land ``pip3`` ahead of the role's ``pip.packages`` request, and every
``when``/branch reads only ``host.family``, so the dry and real passes take the
same path. The Ubuntu branch inherits the ``fact(PythonVersion)`` barrier that
the composed ``pip`` role opens with; the RedHat branch adds the ``FileExists``
equivalent after its dnf install, so both families park one wave before the
supervisor role's ``pip.packages`` request runs.

Installing and running
----------------------

The role renders ``supervisord.conf``, the program configs and the systemd unit
with Jinja2, which reemote does not ship: install the ``reemote[templates]``
extra (or run inside this repo, whose ``dev`` group declares jinja2). Run it
with::

    uv run python examples/roles/supervisor.py

The call-site ``overrides`` channel
-----------------------------------

``SUPERVISOR_OVERRIDES`` pins nothing (an empty ``version`` installs
unpinned, the role's ``default(omit)``) but manages one demo program -- a
``sleep 3600`` with an extra configuration line -- so the demonstration writes
``conf.d/demo.conf`` visibly and the ``restart supervisor`` handler has
something to fire on. Overrides and the inventory mapping both use the model's
bare field names -- there is no key prefix anywhere -- and the overrides win
over the inventory's ``supervisor`` role mapping for every host. Everything
else stays default: the unix http server with its ``{SHA}``-hashed password,
the loopback-only posture (``inet_http_server_enable`` is false by default),
the ``/etc/supervisor`` config path and the ``0755`` ``/var/log/supervisor``
log directory.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function -- the role reads no
facts, its only barrier is the checkpoint -- so ``supervisor(vars_set)`` is
*called*, not awaited.

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass plans the request
wave and parks on the first barrier, so nothing is applied: on RedHat that
barrier is the ``FileExists`` pip3 probe that follows the ``dnf.packages``
install; on Ubuntu it is the composed ``pip`` role's interpreter read, one wave
even earlier. Only after the barrier does the supervisor role's own
``checkpoint`` (the notification read that gates the restart handler) appear.
Convergence is what the offline pytest suite pins: on a rerun against a
converged host every request reports no change, the notification set is empty,
and the handler wave never appears -- the package is installed, the directories
and the three rendered files are in place, the unit is running and enabled, and
the state-gated daemon-reload (issue #50) emits no command.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` families emit nothing at all --
the role's family guard is its body's opening ``if``, so such a host returns
before its first ``yield`` and appears in no wave. Within the two target
families there is nothing to dispatch: upstream's ``vars/Debian.yml`` and
``vars/RedHat.yml`` are byte-identical and every task is family-neutral, so an
Ubuntu and a RedHat host in the same inventory emit the same requests in the
same order and converge on the same second pass.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run hands the host back too. The role
ships no uninstall switch -- upstream's task list only ever converges toward
running -- so the pass is explicit, and its order is the one that keeps every
step legal: the service down, its unit gone, the manager reloaded, the
distribution out of site-packages, then the files.

``/etc/systemd/system/supervisord.service`` is the reason a service request is
load-bearing here. Supervisor came from pip, so no package removal will stop or
un-register it, and the unit the role rendered is not dpkg or rpm payload: it has
to be deleted, followed by ``systemd.daemon_reload``, or PID 1 keeps a live unit
whose ``ExecStart`` binary has just been uninstalled.

The two ``/usr/local/bin`` entries are the console scripts the same install
created. ``pip uninstall`` normally sweeps them, and the two requests are no-ops
when it has; naming them covers the case the role's own comment about
``supervisor_bin_path`` exists for -- a script left behind by an earlier,
differently-installed Supervisor that the pip removal cannot see.

``/etc/supervisor`` goes as a directory, which takes the main config and the
``conf.d`` drop-in for the demo's ``demo`` program with it; ``/var/log/supervisor``
is the log directory the role ensured. Both are removed rather than emptied,
because both were created.

What stays is the Python side. The demo's prerequisite -- the pip role on
Ubuntu, ``python3-pip`` on RedHat -- is the interpreter toolchain every other
pip, gem and cargo example in this corpus needs, and removing an interpreter's
package manager is a far worse residue than an unused one. So does
``supervisor.sock`` under ``/var/run``, which the running daemon owns and the
stop above takes with it.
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
    fact,
    files,
    op,
    resolve_vars,
    run,
    run_waves,
    scoped,
    validate_inventory,
)
from reemote.modules import dnf
from reemote.modules import pip as pip_ops
from reemote.modules import systemd as sd
from reemote.roles import PipVars, SupervisorVars, pip, supervisor
from reemote.roles.supervisor import (
    BIN_PATH,
    CTL_BIN_PATH,
    SERVICE,
    TARGET_FAMILIES,
    UNIT_PATH,
)

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# The managed ``demo`` program makes the first apply demonstrably write
# ``conf.d/demo.conf`` and demonstrably restart the service through the
# checkpoint -> handler wave. Overrides use the model's bare field names -- the
# same names the inventory's ``supervisor`` role mapping uses -- and win over it
# for every host.
SUPERVISOR_OVERRIDES = {
    "programs": (
        {
            "name": "demo",
            "command": "sleep 3600",
            "configuration": "autostart=true\nautorestart=true",
        },
    ),
}


def is_ubuntu(host: Host) -> bool:
    """Whether the host belongs to the ``"Ubuntu"`` family.

    Reads only the static inventory entry (``host.family``), never a fact, so
    the composed prerequisite and the ``when`` guard on its request take the
    same branch in the prepare and apply phases.
    """
    return host.family == "Ubuntu"


def is_redhat(host: Host) -> bool:
    """Whether the host belongs to the ``"RedHat"`` family.

    The other half of the prerequisite split: the shipped ``pip`` role is
    Ubuntu-only, so a RHEL-family host installs ``python3-pip`` with the distro
    package manager instead. Static for the same reason as
    :func:`is_ubuntu`.
    """
    return host.family == "RedHat"


# The distribution the role's pip request installs. The bare name is
# what an uninstall needs -- ``pip.packages(present=False)`` strips any
# ``==<version>`` pin before it builds the command.
_DISTRIBUTION = "supervisor"
# The variables the undo runs on: the demo's own overrides, so a moved
# ``supervisor_config_path`` or ``supervisor_pip`` moves this pass with
# it.
_UNDO_VARS = SupervisorVars(**SUPERVISOR_OVERRIDES)


def undo_supervisor(host: Host) -> Generator[OperationRequest]:
    """Retire the unit, the distribution, the files.

    Every value is a role constant or a model field, so the pass needs
    no barrier -- the deploy's only one is the handler checkpoint.
    """
    if host.family not in TARGET_FAMILIES:
        return
    yield op(
        sd.service,
        name="Stop and disable Supervisor.",
        service=SERVICE,
        running=False,
        enabled=False,
        sudo=True,
    )
    yield op(
        files.file,
        name="Remove the Supervisor unit file.",
        path=UNIT_PATH,
        present=False,
        sudo=True,
    )
    yield op(
        sd.daemon_reload,
        name="Reload systemd after removing the unit.",
        sudo=True,
    )
    yield op(
        pip_ops.packages,
        name="Remove the Supervisor package.",
        packages=(_DISTRIBUTION,),
        pip=_UNDO_VARS.pip,
        present=False,
        sudo=True,
    )
    for path in (BIN_PATH, CTL_BIN_PATH):
        yield op(
            files.file,
            name=f"Remove {path}.",
            path=path,
            present=False,
            sudo=True,
        )
    yield op(
        files.directory,
        name="Remove the Supervisor configuration.",
        path=_UNDO_VARS.config_path,
        present=False,
        sudo=True,
    )
    yield op(
        files.directory,
        name="Remove the Supervisor log directory.",
        path=_UNDO_VARS.log_dir,
        present=False,
        sudo=True,
    )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the two families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_supervisor)
    print("\n== Undo pass: supervisord, its unit, its config and its logs removed ==")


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
        # inventory's supervisor role mapping, overlaid with the call-site
        # overrides. A rejected value raises here -- a pydantic ValidationError,
        # which is a ValueError -- not mid-run.
        vars_set = resolve_vars(
            SupervisorVars, "supervisor", inventory, overrides=SUPERVISOR_OVERRIDES
        )
        # The prerequisite role's variables: its defaults already say exactly
        # what the Supervisor install needs -- ``python3-pip`` and no pip
        # packages of its own -- so nothing is overridden.
        pip_vars = resolve_vars(PipVars, "pip", inventory)

        # One per-host generator that embeds both role factories and the
        # RedHat package request. The prerequisite comes first: pip3 must exist
        # before the role's own ``pip.packages`` request runs. The scope labels
        # put the role in front of each line of the wave tree.
        def deploy(host: Host):
            if is_ubuntu(host):
                yield from scoped("pip", pip(pip_vars))(host)
            if is_redhat(host):
                yield op(
                    dnf.packages,
                    name="Ensure python3-pip is installed",
                    packages=("python3-pip",),
                    sudo=True,
                )
                # Wave split: a bare AlmaLinux image has no ``pip3`` binary, and
                # the supervisor role's ``pip.packages`` request reads the
                # ``PipPackages`` fact -- which shells ``pip3 list`` -- at plan
                # time. Without a barrier, the dry pass materialises the dnf
                # install and the pip request in the same wave and the fact read
                # fails with exit 127 before anything lands. The ``FileExists``
                # probe parks the wave right after the install, so pip3 exists
                # by the time the supervisor role opens.
                yield fact(files.FileExists, "/usr/bin/pip3")
            yield from scoped("supervisor", supervisor(vars_set))(host)

        # Dry preview: the run plans the first request wave and parks on its
        # barrier -- the checkpoint on RedHat, the composed pip role's
        # interpreter read on Ubuntu -- so nothing is applied. run_waves owns the
        # hosts and closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the first barrier) ==")
        print(report.tree())

        # Real run: the prerequisite (the pip role's two waves on Ubuntu, the
        # single dnf request on RedHat), then the configure wave (pip package,
        # log directory, config directories, rendered main config, program
        # configs, rendered unit, started/enabled service), the checkpoint,
        # then the handler wave on the notified hosts only.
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
        # A rejected role variable: pydantic's ValidationError is a ValueError,
        # raised by resolve_vars before any host is contacted. An ImportError
        # here would mean the reemote[templates] extra is missing -- the render
        # happens when the first configure wave is built.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command -- including a
        # Supervisor pip install that exited non-zero. The composed prerequisite
        # above installs pip3 first, so a missing interpreter is no longer an
        # expected failure here. Print that message -- no traceback -- and exit
        # non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded process supervisor on an otherwise clean run must fail the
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
