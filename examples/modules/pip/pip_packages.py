# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install, upgrade, force-reinstall and remove pip packages.

This is a *usage* example, not part of the library. It shows how an application
drives reemote's two-phase execution model end to end over a **real SSH
transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) -- an inventory is just a list of dictionaries, each
   holding a host's name plus its SSH ``connection`` information (address,
   username and client key), which is exactly what JSON expresses -- and
   validate it up front with ``validate_inventory``, so a malformed file fails
   with an ``InventoryError`` naming the offending entry before any host is
   materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` is read-only: it never bootstraps or removes the venv or the
   staged requirements file, and stops after the plan, or reports that the
   example setup is absent).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host``
lazily opens an asyncssh connection from its ``connection`` data, gathers facts
and runs commands for real, and ``run`` closes those connections when it
finishes.

``pip.packages`` is reemote's port of the baseline's ``pip.packages``: it
installs, upgrades, force-reinstalls or removes Python packages given as bare
names, named PEP 508 requirements, or applies a ``requirements`` file. The
operation is idempotent on the ``PipPackages`` fact (``<pip> freeze --all``): a
constrained request is present when a frozen version satisfies its complete
PEP 440 specifier set, and an unpinned one when the name is installed at any
version. PEP 440 equality normalizes equivalent releases (``1.16`` matches
``1.16.0``), and ``six==1.16.*`` is a prefix wildcard that also matches a bare
``1.16``. Requirement tokens need no translation: they reach the shell quoted
and pip resolves the candidate. Removal is version-aware but feeds pip *bare
names*, since ``pip uninstall`` rejects ``==`` requirement tokens.

The script exercises every direction of the operation in one branch-free
sequence, with the pinned install, constrained removal, unpinned removal and
unpinned install repeated so the apply log shows the fresh per-step fact cache
converging:

* A pinned install of ``six==1.16.0`` and ``packaging==25.0`` with
  ``extra_install_args="--no-cache-dir"``, then its no-op repeat.
* A wildcard pin (``six==1.16.*``), a compound range with an exclusion
  (``packaging>=24.0,<26,!=24.0``) and a compatible release
  (``packaging~=25.0``): prepare sees them absent and plans installs, while
  apply sees the frozen versions satisfy each full specifier set and reports
  no change.
* ``forcereinstall=True`` on the exact ``six==1.16.0`` pin -- stateless like
  Ansible's ``state=forcereinstall``: it reads no fact and always builds
  ``pip install --force-reinstall``.
* ``latest=True`` on unpinned ``six``: prepare sees it absent and plans an
  install, while apply sees the installed package and builds
  ``pip install --upgrade six``.
* Version-aware constrained removal: a non-matching pin (``six==1.15.*``) is a
  no-op, while ``packaging>=24.0,<26`` matches the installed version and
  removes the bare name ``packaging``, followed by its no-op repeat.
* Unpinned removal of ``six`` and its repeat, then unpinned install of ``six``
  and its repeat, then removal of ``six`` with ``forcereinstall=True`` (ignored
  on the removal side).
* A ``requirements`` file install with ``latest=True`` and
  ``extra_install_args`` (stateless: the command is always built with
  ``--upgrade``), followed by its removal (``pip uninstall --yes -r <path>``).

Installing and then removing every package, deleting the staged requirements
file and finally deleting the whole venv make the example *self-restoring*: it
leaves each host as it found it, which matters because the shared hosts are
swept by every example. A cleanup deploy in a ``finally`` repeats the venv and
file removal as a safety net if bootstrap or the main deploy fails partway; a
cleanup failure does not mask a main failure and exits non-zero after a
successful run.

Every package command -- the ``PipPackages`` freeze read included -- targets
the interpreter named by ``pip``, here
``/tmp/reemote-pip-example-packages-venv/bin/pip``: a disposable virtualenv
under the connecting user's ``/tmp``, created by a bootstrap deploy before the
main run and removed by the cleanup deploy. The
virtualenv lives in the SSH user's own writable ``/tmp`` path, so every request
is unprivileged; installing into a *system* interpreter's site-packages would
need root (``sudo=True``) and, on modern Ubuntu, a ``--break-system-packages``
extra argument, since PEP 668 marks that interpreter externally managed. The
bootstrap steps are plain reemote requests -- ``pip.venv`` to create the
stdlib virtualenv and ``files.install`` to stage
``/tmp/reemote-pip-example-packages-requirements.txt`` -- and each request
carries ``when=is_ubuntu_or_redhat``: hosts in the ``"Alpine"`` family are
skipped with ``[skipped: when guard is_ubuntu_or_redhat]`` and never contacted.

The example assumes pip's supporting virtualenv tooling is already provisioned:
run the standalone ``provision_pip.py --inventory inventory.json --present True``
first. That helper installs ``python3-venv`` and ``python3-virtualenv`` through
``apt.packages`` on Ubuntu and (after EPEL when needed) ``python3-pip-wheel``
and ``python3-virtualenv`` through ``dnf.packages`` with ``enable_repos=("crb",)``
on RedHat. This example does not provision it and only imports utility functions
from the helper.

Without ``--check`` it bootstraps the venv and staged requirements file, prints
the prepare-phase plan, runs apply, and prints the run log; ``--check`` probes
the setup with a dry bootstrap plan and, when it is absent on any host, reports
those hosts and returns without creating or removing anything.

Run it with::

    uv run python examples/modules/pip/pip_packages.py --inventory inventory.json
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
    pip,
    run,
    validate_inventory,
)

# The pip provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_pip`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_pip import SUPPORTED_FAMILIES, inventory_parser

# The disposable virtualenv the package and fact requests name through
# ``pip=`` -- created by the bootstrap deploy before the main run gathers facts
# and removed by cleanup. Under the connecting user's /tmp so the whole cycle
# is unprivileged, and distinct from the sibling examples' paths so a sweep
# never collides.
PACKAGES_VENV = "/tmp/reemote-pip-example-packages-venv"

# Every package command, including the PipPackages freeze read, targets this
# venv's pip.
PIP_EXECUTABLE = f"{PACKAGES_VENV}/bin/pip"

# The requirements file staged by bootstrap and removed by cleanup. The content
# names a package distinct from six and packaging so both directions are real.
REQUIREMENTS_PATH = "/tmp/reemote-pip-example-packages-requirements.txt"
REQUIREMENTS_CONTENT = "iniconfig==2.0.0\n"

# Free-form arguments appended unquoted to the install commands, exercising
# ``extra_install_args`` on install, force-reinstall, upgrade and requirements.
EXTRA_INSTALL_ARGS = "--no-cache-dir"

# Module-level tuples/strings so every request's kwargs stay hashable and
# identical across the prepare and apply phases.
PINNED_PACKAGES = ("six==1.16.0", "packaging==25.0")
WILDCARD_PACKAGES = ("six==1.16.*",)
RANGE_EXCLUSION_PACKAGES = ("packaging>=24.0,<26,!=24.0",)
COMPATIBLE_PACKAGES = ("packaging~=25.0",)
UNPINNED_SIX = ("six",)
FORCE_REINSTALL = ("six==1.16.0",)
NON_MATCHING_REMOVAL = ("six==1.15.*",)
CONSTRAINED_REMOVAL = ("packaging>=24.0,<26",)


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function so both deploy phases reach the same eligibility
    decision. The Ubuntu and RedHat demo hosts are the ones ``provision_pip.py``
    provisions with the virtualenv tooling; Alpine hosts are skipped without
    being contacted.
    """
    return host.family in SUPPORTED_FAMILIES


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Create the example venv and stage the requirements file.

    The pre-run step the scoped deploy needs: ``<venv>/bin/pip freeze --all``
    fails on a missing interpreter, so the venv has to exist before the main
    run's prepare phase reads the ``PipPackages`` fact. ``pip.venv`` is
    idempotent on its interpreter probe and ``files.install`` on the file's
    content, so a sweep that died before cleanup converges without re-creating
    either. Both requests stay guarded to the supported families.
    """
    yield op(
        pip.venv,
        name="Create the example venv",
        path=PACKAGES_VENV,
        python="python3",
        when=is_ubuntu_or_redhat,
    )
    yield op(
        files.install,
        name="Stage the requirements file",
        content=REQUIREMENTS_CONTENT,
        dest=REQUIREMENTS_PATH,
        when=is_ubuntu_or_redhat,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example venv and requirements file again.

    ``pip.venv`` removal is the whole-tree ``rm -rf`` and ``files.file``
    removal is ``rm -f``; both are idempotent (absent path, no change) and stay
    guarded to the supported families, so the shared host is left exactly as
    found even if the setup never got created.
    """
    yield op(
        pip.venv,
        name="Remove the example venv",
        path=PACKAGES_VENV,
        present=False,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        files.file,
        name="Remove the example requirements file",
        path=REQUIREMENTS_PATH,
        present=False,
        when=is_ubuntu_or_redhat,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise every package direction on the disposable venv.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError); every
    request names ``pip=PIP_EXECUTABLE`` and carries
    ``when=is_ubuntu_or_redhat``. The pinned install and its repeat establish
    the fixture; the wildcard, range/exclusion and compatible-release requests
    show constrained matching (prepare plans them, apply converges), the force
    reinstall and latest upgrade build their stateless/upgrade descriptors, and
    the removal requests cover version-aware constrained removal, non-matching
    no-op removal, bare unpinned removal, reinstall, requirements install with
    ``--upgrade`` and requirements removal. Every package installed here is
    removed again before the deploy ends, and the venv and staged file leave
    with ``cleanup``.
    """
    yield op(
        pip.packages,
        name="Install pinned packages",
        packages=PINNED_PACKAGES,
        pip=PIP_EXECUTABLE,
        extra_install_args=EXTRA_INSTALL_ARGS,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Re-run pinned install (no-op)",
        packages=PINNED_PACKAGES,
        pip=PIP_EXECUTABLE,
        extra_install_args=EXTRA_INSTALL_ARGS,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Install wildcard pin six==1.16.*",
        packages=WILDCARD_PACKAGES,
        pip=PIP_EXECUTABLE,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Match packaging with a range and exclusion",
        packages=RANGE_EXCLUSION_PACKAGES,
        pip=PIP_EXECUTABLE,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Match packaging with a compatible release",
        packages=COMPATIBLE_PACKAGES,
        pip=PIP_EXECUTABLE,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Force-reinstall the pinned six",
        packages=FORCE_REINSTALL,
        forcereinstall=True,
        pip=PIP_EXECUTABLE,
        extra_install_args=EXTRA_INSTALL_ARGS,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Upgrade unpinned six to latest",
        packages=UNPINNED_SIX,
        latest=True,
        pip=PIP_EXECUTABLE,
        extra_install_args=EXTRA_INSTALL_ARGS,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Remove non-matching constraint (no-op)",
        packages=NON_MATCHING_REMOVAL,
        present=False,
        pip=PIP_EXECUTABLE,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Remove packaging matching the range",
        packages=CONSTRAINED_REMOVAL,
        present=False,
        pip=PIP_EXECUTABLE,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Re-run constrained removal (no-op)",
        packages=CONSTRAINED_REMOVAL,
        present=False,
        pip=PIP_EXECUTABLE,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Remove unpinned six",
        packages=UNPINNED_SIX,
        present=False,
        pip=PIP_EXECUTABLE,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Re-run removal (no-op)",
        packages=UNPINNED_SIX,
        present=False,
        pip=PIP_EXECUTABLE,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Install unpinned six from absent",
        packages=UNPINNED_SIX,
        pip=PIP_EXECUTABLE,
        extra_install_args=EXTRA_INSTALL_ARGS,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Re-run unpinned install (no-op)",
        packages=UNPINNED_SIX,
        pip=PIP_EXECUTABLE,
        extra_install_args=EXTRA_INSTALL_ARGS,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Remove six ignoring forcereinstall",
        packages=UNPINNED_SIX,
        present=False,
        forcereinstall=True,
        pip=PIP_EXECUTABLE,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Install the requirements file with latest=True",
        requirements=REQUIREMENTS_PATH,
        latest=True,
        pip=PIP_EXECUTABLE,
        extra_install_args=EXTRA_INSTALL_ARGS,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.packages,
        name="Remove the requirements file packages",
        requirements=REQUIREMENTS_PATH,
        present=False,
        pip=PIP_EXECUTABLE,
        when=is_ubuntu_or_redhat,
    )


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

        if args.check:
            # Read-only preview: the venv probe, the requirements file read and
            # the PipPackages read gather facts for real, but no create,
            # install or removal command is sent. A scoped plan needs the venv
            # and the requirements file to exist already, so report any host
            # missing either instead of bootstrapping.
            print("\n== Check (read-only): probing the example setup ==")
            bootstrap_plans, _, _hosts = await run(inventory, bootstrap, dry=True)
            print("\n== Bootstrap plan (prepare phase, --dry) ==")
            print(format_plan(bootstrap_plans))
            missing = [
                host_name
                for host_name, host_plans in bootstrap_plans.items()
                if any(planned.changed for planned in host_plans)
            ]
            if missing:
                print(
                    "\nExample setup (venv or requirements file) is absent on "
                    + ", ".join(missing)
                    + "; skipping the scoped plan (run without --check to create it)."
                )
                return

            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        ok = False
        try:
            # Create the example venv and stage the requirements file before
            # the deploy below can name them: the prepare-phase PipPackages
            # read issues ``<venv>/bin/pip freeze --all``, which exits 127 on
            # a missing venv. Inside the try so a partial bootstrap is cleaned
            # up too.
            print("\n== Bootstrapping the example setup ==")
            await run(inventory, bootstrap)

            # --dry: prepare phase only. Facts are still gathered over SSH (the
            # pip freeze read is read-only) so the plan reflects each host's
            # real pre-deployment state; no mutating command is sent.
            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))

            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove the venv and staged requirements file whatever happened
            # above -- the shared host must come back exactly as the sweep
            # found it (see cleanup()). A cleanup failure must not replace the
            # deploy's own error: print it and exit non-zero only when the
            # deploy itself succeeded.
            print("\n== Cleaning up the example setup ==")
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
        # message names the host and the failing command. Print it and exit
        # non-zero -- no traceback.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
