# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``pip`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.pip`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``pip`` role mapping (``package``, ``executable``, ``install_packages`` --
   the three fields of :class:`~reemote.roles.pip.PipVars`) is bound under the
   bare field names, the call-site ``PIP_OVERRIDES`` below wins over them, and
   a bad value raises before any host is contacted.
3. Build the deploy -- the role's whole task list, one
   per-host generator -- behind the interpreter prerequisite (see below), and
   drive it with ``run_waves``, the barrier-aware
   driver a role needs: the interpreter-version read is a ``fact`` barrier
   *inside* the body, not a separate ``run()`` call. ``run_waves`` owns the host
   connections and closes them itself.

Prerequisite
------------

The ``virtualenv`` entry of ``install_packages`` is created with
``python -m venv`` -- a *bare* ``python`` on the PATH. Modern Ubuntu ships
``python3`` only (``command -v python`` finds nothing there even though
``python3.12-venv`` is installed), and Ubuntu 26.04 resolute additionally
ships the interpreter without the stdlib ``venv`` module (bare ``python -m
venv`` exits 1 even once the alias resolves), so the example installs both
apt packages itself instead of leaving them to the operator: one
``op(apt.packages, packages=("python-is-python3", "python3-venv"),
sudo=True, when=is_ubuntu)`` request leads the deploy -- the
``python-is-python3`` metapackage of the shipped ``python3``, and the
``python3-venv`` package that puts the module behind it -- and lands in the
wave ahead of the role's ``pip.venv`` create. A host outside the family gets
only the ``when`` guard's skipped line, since the role's own guard emits
nothing there.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function, so ``pip(vars_set)`` is
*called*, not awaited.

The call-site ``overrides`` channel
-----------------------------------

``PIP_OVERRIDES`` turns on the ``install_packages`` loop with a version pin,
a bare name and a virtualenv entry, so the demonstration exercises the whole
stream -- the apt pip package, the ``EXTERNALLY-MANAGED`` removal and the pip
loop -- and not just the package install. Overrides and the inventory mapping
both use the model's bare field names -- there is no key prefix anywhere.
Precedence is model defaults < inventory role mapping < these overrides.

Installing and running
----------------------

The role needs no extra: it renders no template and reads no YAML (the
``php``/``nodejs`` precedent). Run it with::

    uv run python examples/roles/pip.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
and because the prerequisite request is followed at once by the role's
``PythonVersion`` barrier, it parks there (``barrier: PythonVersion -> unknown
until run``) with only the gated ``python-is-python3`` line planned, reading no
version and applying no request. A converged rerun is the honest preview: run the
whole program a second time and it reports no change, because the pip package is
installed, the ``EXTERNALLY-MANAGED`` marker is gone, and every pip package (in
its named virtualenv where it has one) is already present at its requested
version.

Hosts outside the ``"Ubuntu"`` family emit no role work at all -- the role's family
guard is its body's opening ``if``, so such a host returns before its first role
``yield``; the only line they contribute is the prerequisite request the
``when=is_ubuntu`` guard skips. The role's RedHat branch (the EPEL dependency,
``python3-pip`` from a different repository) is out of scope, so the CentOS hosts
in the sample inventory are skipped rather than served by a second path.

Undoing the demo
----------------

The program does not leave pip, its packages or the virtualenv behind: like the
apache example's restore pass, ``main`` ends with an undo pass in a ``finally``,
so a failed or interrupted run tears the demo down too. The pass is a plain
``run`` over the Ubuntu entries that walks the same ``install_packages`` list the
overrides handed the role and inverts it -- but only for what this run actually
installed. ``main`` records, per host, the commands the apply phase really sent:
every ``PipInstallCommand``'s ``(pip executable, spec)`` pair, every
``AptInstallCommand``'s bare name and every ``PipVenvCreateCommand``'s path.
The undo removes an item only when it is in that record, which matters because
the ``PipPackages`` fact cannot tell the two origins apart: Ubuntu 24.04 and
22.04 already ship ``colorama`` as the Debian ``python3-colorama`` wheel, so the
role's install request no-ops there and hands back something it never added --
and ``pip uninstall`` refuses a distro wheel, which carries no ``RECORD`` file,
with exit 1 ("Cannot uninstall colorama ... installed by debian"). The apt trio
is gated for a quieter reason: purging a package the base image already shipped
does not fail, it simply succeeds and takes tooling the demo never added along
with it -- and the same goes for an operator-owned virtualenv the role found
already there, which a whole-tree ``files.directory(present=False)`` would
otherwise delete. Only install and create commands are recorded: ``state=latest``
and ``state=forcereinstall`` change a package that was already present instead of
creating it, and pip keeps those on their own descriptors. A host the run never
reported (the apply died before any record) keeps no entry, and its undo
falls back to the unconditional teardown. Each removal that does run goes by
bare name, since ``==<version>`` is the install-direction spelling, and through
the same ``pip=`` target the install used, so the virtualenv's own ``bin/pip``
runs its own removal -- then one ``files.directory(present=False)`` per
virtualenv this run created, and finally the apt trio (the role's
``python3-pip`` and the example's ``python-is-python3``/``python3-venv``
prerequisite pair) with ``purge=True``. The PEP 668
``EXTERNALLY-MANAGED`` marker is deliberately not restored: the role deletes a
distro-owned file, and putting it back would mean reinstalling the interpreter
package itself -- out of scope for handing a demo back. The plan needs no
barrier, because only the marker path interpolates the interpreter version.
Every request is fact-gated, so an already-clean host plans nothing and
non-Ubuntu hosts receive nothing at all.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from reemote import (
    ApplyReport,
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    OperationRequest,
    PrivilegeError,
    files,
    op,
    resolve_vars,
    run,
    run_waves,
    scoped,
    validate_inventory,
)

# The pip module is aliased because ``pip`` already names the role below -- the
# same collision the role's own source resolves with ``pip_mod``.
from reemote import pip as pip_ops
from reemote.modules import apt
from reemote.roles import PipVars, pip
from reemote.roles.pip import derive_executable, pip_executable_for, pip_spec

# The ``python`` on PATH that ``pip.venv`` calls ``python -m venv`` with.
# Ubuntu's ``python3`` package ships no bare alias; this metapackage adds one.
# ``python3-venv`` is the companion the stdlib ``venv`` module actually lives in
# -- ``python -m venv`` exits 1 without it (verified on Ubuntu 26.04 resolute,
# where the alias alone is not enough because the interpreter has no venv).
PYTHON_ALIAS_PACKAGE = "python-is-python3"
PYTHON_VENV_PACKAGE = "python3-venv"

# Common role variables handed to ``resolve_vars`` as call-site ``overrides``.
# ``install_packages`` turns on the pip loop so the demonstration covers the full
# stream, not just the package install: a version pin, a bare name and a
# virtualenv entry. Overrides use the model's bare field names -- the same
# names the inventory's ``pip`` role mapping uses -- and win over it for every
# host.
PIP_OVERRIDES = {
    "install_packages": [
        {"name": "ipaddress", "version": "1.0.18"},
        "colorama",
        {"name": "six", "virtualenv": "/srv/app/venv"},
    ],
}

# The variables the undo runs on: the model with this demo's call-site overrides
# folded in, so it can remove the items the role was handed. ``executable`` and
# ``package`` keep their defaults, which is what the deploy resolves too -- and
# the install record below decides which items actually get removed.
_UNDO_VARS = PipVars(**PIP_OVERRIDES)


# What the apply phase created on one host, as the undo pass reads it back.
@dataclass(frozen=True)
class DeployInstalls:
    """One host's apply-phase installs, split by what has to undo them.

    :attr:`pip` holds ``(pip executable, spec)`` pairs -- the spec is the
    original ``<pkg>`` or ``<pkg>==<version>`` token, so one name installed in
    the system interpreter and in a virtualenv stays two records -- :attr:`apt`
    holds bare names, with apt's ``<pkg>=<version>`` pin stripped to what the
    removal spells, and :attr:`venvs` holds the tree paths the run built.
    """

    pip: frozenset[tuple[str, str]] = frozenset()
    apt: frozenset[str] = frozenset()
    venvs: frozenset[str] = frozenset()


# Per host, the :class:`DeployInstalls` the apply phase produced. ``main`` fills
# this from the finished run just before the undo pass reads it; a host with no
# entry was never reported -- the apply raised or was interrupted before any
# record existed -- and its undo falls back to removing every item, since nothing
# is known about what landed.
_INSTALLED_BY_DEPLOY: dict[str, DeployInstalls] = {}


def deployed_installs(report: ApplyReport) -> dict[str, DeployInstalls]:
    """Group the installs one finished apply really sent, per host.

    ``LogEntry.commands`` holds only the commands the driver executed, so a
    request that no-oped contributes nothing. ``PipInstallCommand`` is the single
    pip direction that creates a package's presence -- an upgrade
    (``state=latest``) or a force-reinstall (``state=forcereinstall``) acts on a
    package the host already had, on its own descriptor. ``AptInstallCommand`` is
    the whole install direction; its ``latest`` upgrade path shares the
    descriptor, which this demo never asks for. ``PipVenvCreateCommand`` covers both
    shapes of the create direction -- a missing tree's create, and the second half of
    an interpreter-mismatch recreate, where the deploy has already ``rm -rf``'d the
    tree it found, so the path names a tree this run built.
    """
    pairs: dict[str, set[tuple[str, str]]] = {}
    names: dict[str, set[str]] = {}
    venvs: dict[str, set[str]] = {}
    hosts: set[str] = set()
    for entry in report.log:
        # Every host the run reported gets an entry, even one that installed
        # nothing -- a missing key is how the undo spots a host it cannot explain.
        hosts.add(entry.host)
        for command in entry.commands:
            if isinstance(command, pip_ops.PipInstallCommand):
                pairs.setdefault(entry.host, set()).update(
                    (command.pip, package) for package in command.packages
                )
            elif isinstance(command, apt.AptInstallCommand):
                names.setdefault(entry.host, set()).update(
                    package.split("=", 1)[0] for package in command.packages
                )
            elif isinstance(command, pip_ops.PipVenvCreateCommand):
                venvs.setdefault(entry.host, set()).add(command.path)
    return {
        host: DeployInstalls(
            pip=frozenset(pairs.get(host, ())),
            apt=frozenset(names.get(host, ())),
            venvs=frozenset(venvs.get(host, ())),
        )
        for host in hosts
    }


def undo_pip(host: Host) -> Generator[OperationRequest]:
    """Hand everything the role installed back: packages, venv, apt pair.

    The pip removals come first, while ``pip`` itself is still installed, and
    each rides the same ``pip=`` target the install used. Only what
    :data:`_INSTALLED_BY_DEPLOY` records for this host is removed -- by pip
    target and spec for the loop items, by name for the apt trio, by path for the
    virtualenv trees: a distro wheel looks installed to the ``PipPackages`` fact
    but has no pip ``RECORD`` file, an apt purge of a base-image package simply
    overreaches, and a virtualenv the host already had is not the demo's to
    ``rm -rf``. The branches read only ``host.family`` -- static inventory data
    -- and every request is fact-gated: a host the demo never touched plans
    nothing.
    """
    if host.family != "Ubuntu":
        return
    executable = _UNDO_VARS.executable or derive_executable(_UNDO_VARS.package)
    created = _INSTALLED_BY_DEPLOY.get(host.name)
    for item in _UNDO_VARS.install_packages:
        if item.state == "absent":
            # The role removed that one; there is nothing to hand back.
            continue
        target = pip_executable_for(item, executable)
        if created is not None and (target, pip_spec(item)) not in created.pip:
            # The install either no-oped (already present) or ran a direction that
            # does not create presence, so this package is not the demo's to undo.
            continue
        yield op(
            pip_ops.packages,
            name=f"Remove pip package {item.name}",
            packages=(item.name,),
            pip=target,
            present=False,
            sudo=True,
        )
    for venv in tuple(
        dict.fromkeys(
            item.virtualenv for item in _UNDO_VARS.install_packages if item.virtualenv
        )
    ):
        if created is not None and venv not in created.venvs:
            # The create request no-oped: the tree was there before the demo, and
            # deleting it would take an operator's virtualenv with it.
            continue
        yield op(
            files.directory,
            name=f"Remove virtualenv {venv}",
            path=venv,
            present=False,
            sudo=True,
        )
    purge_names = tuple(
        package
        for package in (_UNDO_VARS.package, PYTHON_ALIAS_PACKAGE, PYTHON_VENV_PACKAGE)
        if created is None or package in created.apt
    )
    if purge_names:
        yield op(
            apt.packages,
            name=f"Remove {', '.join(purge_names)}",
            packages=purge_names,
            present=False,
            purge=True,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the family the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") == "Ubuntu"]
    if not entries:
        print("\n== Undo pass: no Ubuntu entries, nothing to hand back ==")
        return
    await run(entries, undo_pip)
    print("\n== Undo pass: installed pip and apt packages, created virtualenvs removed ==")


def is_ubuntu(host: Host) -> bool:
    """Whether the host belongs to the ``"Ubuntu"`` family.

    Reads only the static inventory entry (``host.family``), never a fact, so the
    prerequisite request takes the same branch in the prepare and apply phases --
    and it is the same guard the role's body opens with.
    """
    return host.family == "Ubuntu"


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
        # inventory's pip role mappings, overlaid with the call-site overrides.
        # A rejected value raises here -- a pydantic ValidationError, which is a
        # ValueError -- not mid-run.
        vars_set = resolve_vars(PipVars, "pip", inventory, overrides=PIP_OVERRIDES)
        # One per-host generator: the interpreter alias the virtualenv create
        # needs first, then the role's whole task list (a plain, non-async
        # factory, so it is called, not awaited). The scope label puts the role
        # in front of each of its lines in the wave tree.
        def deploy(host: Host):
            yield op(
                apt.packages,
                name="Ensure a bare python is on PATH with the venv module",
                packages=(PYTHON_ALIAS_PACKAGE, PYTHON_VENV_PACKAGE),
                sudo=True,
                when=is_ubuntu,
            )
            yield from scoped("pip", pip(vars_set))(host)

        # Dry preview: one wave deep. The prerequisite request is planned, then
        # the role's PythonVersion barrier stops the run before the interpreter
        # version is read, so nothing is applied. run_waves owns the hosts it
        # materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts over
        # SSH -- the python-is-python3 request, then the interpreter-version
        # barrier, the apt pip package, the EXTERNALLY-MANAGED removal and the
        # pip-package loop (each virtualenv item creating its venv first, now
        # that ``python`` resolves).
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
        # Arm the undo pass below with what this run really installed, so it
        # leaves a pre-existing distro wheel (Debian's colorama) or base-image
        # apt package alone.
        _INSTALLED_BY_DEPLOY.update(deployed_installs(report.merged()))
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
        # A rejected role variable (pydantic's ValidationError and a RoleVarsError
        # for an unknown key in the pip mapping are both a ValueError), or the
        # role body's own hard error after the barrier and before any request
        # runs -- the interpreter version cannot be read. Nothing is
        # half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded virtualenv on an otherwise clean run must fail the program, a
        # teardown hiccup on a failed run must not mask it.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
