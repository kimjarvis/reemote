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
  RHEL-family hosts, so the two branches never overlap.

Both land ``pip3`` ahead of the role's ``pip.packages`` request, and every
``when``/branch reads only ``host.family``, so the dry and real passes take the
same path. Because the composed ``pip`` role opens with a ``fact`` barrier while
the ``dnf`` request needs none, an Ubuntu host runs one wave more than a RedHat
one -- the ordering within each host is still the role's own.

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
barrier is the ``checkpoint`` (``run_waves`` stops there because the
notification read needs a real apply report); on Ubuntu it is the composed
``pip`` role's interpreter read, one wave earlier.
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
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    op,
    resolve_vars,
    run_waves,
    scoped,
    validate_inventory,
)
from reemote.modules import dnf
from reemote.roles import PipVars, SupervisorVars, pip, supervisor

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


async def main() -> None:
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
            yield op(
                dnf.packages,
                name="Ensure python3-pip is installed",
                packages=("python3-pip",),
                sudo=True,
                when=is_redhat,
            )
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


if __name__ == "__main__":
    asyncio.run(main())
