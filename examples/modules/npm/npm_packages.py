# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install, upgrade and remove npm packages across global, project and prefix scopes.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) -- an inventory is just a list of dictionaries, each
   holding a host's name plus its SSH ``connection`` information -- and validate
   it up front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Build the deploy scripts as generators yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` probes the example setup read-only and stops after the plan,
   never bootstrapping or cleaning anything).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host`` lazily
opens an asyncssh connection from its ``connection`` data, gathers facts and
runs commands for real, and ``run`` closes those connections when it finishes.

``npm.packages`` installs, upgrades or removes Node.js packages given as bare
names or ``<pkg>=<version>`` pins, globally (the default, npm's ``-g``) or
inside one project directory, applies a ``package.json`` manifest, and rebuilds
a project from its lockfile with ``ci=True``. The operation is idempotent on
the ``NpmPackages`` fact: a pinned request is present when an installed version
satisfies the pin -- verbatim for a literal one, or by ``fnmatch`` for a
wildcard such as ``minimist=1.2.*`` -- and an unpinned one when the name is
installed at any version, so re-running is a no-op. With ``latest=True`` the
operation additionally reads ``NpmOutdated`` and updates only installed,
unpinned packages whose ``wanted`` version differs from ``current``, so an
already-current package reports no change. The script yields the *same* install,
upgrade and removal requests twice where convergence is demonstrated: prepare
plans against pre-deployment state (where the packages are not yet installed),
while apply runs the first request and reports the repeat as a no-op through the
fresh per-step fact cache.

The operation example covers the operation's scopes and options:

* **Global install, repeat and remove** -- one pinned package
  (``minimist=1.2.8``) beside one unpinned one (``ms``), each ``sudo=True``
  because a global install writes into npm's root-owned prefix. ``minimist`` is
  reemote's one user-facing pin spelling, translated into npm's own grammar as
  ``minimist@1.2.8``; removal keeps the pin as the gate alone and feeds npm the
  bare names, because ``npm uninstall`` ignores a versioned argument.
* **Upgrade with ``latest=True``** -- installs the older ``minimist=1.2.0``,
  asks for the unpinned ``minimist`` with ``latest=True`` and
  ``ignore_scripts=True`` (prepare sees it absent and plans an install, apply
  sees the installed package and builds ``NpmUpdateCommand`` when
  ``NpmOutdated`` reports a newer ``wanted`` version), repeats the no-op, then
  removes it.
* **Manifest and lockfile** -- stages a ``package.json`` in the project
  directory and applies it with the stateless ``package_json=`` direction
  (``NpmPackageJsonCommand`` with ``ignore_scripts=True``, which writes
  ``package-lock.json`` and ``node_modules``), then rebuilds the project from
  its lockfile with ``ci=True, global_=False, directory=...`` and
  ``ignore_scripts=True`` (``NpmCiCommand``).
* **Project scope** -- installs ``is-number=7.0.0`` with ``global_=False``,
  ``directory=...``, ``production=True`` and ``ignore_scripts=True`` inside the
  unprivileged project tree, repeats the no-op, then removes it with
  ``present=False`` and repeats the removal no-op.
* **Relocated prefix** -- installs ``left-pad=1.3.0`` into
  ``/tmp/reemote-npm-example-prefix`` with ``prefix=``, ``unsafe_perm=True``,
  ``executable="npm"`` and ``registry="https://registry.npmjs.org"`` --
  unprivileged -- repeats the no-op, then removes it and repeats the removal
  no-op. This exercises ``NPM_CONFIG_PREFIX``, ``NPM_CONFIG_UNSAFE_PERM``,
  ``executable`` and ``--registry`` on both the fact reads and the commands.

The setup the project and prefix requests need is created by a ``bootstrap``
deploy before the main run -- ``files.directory`` creates
``/tmp/reemote-npm-example-project`` and ``/tmp/reemote-npm-example-prefix``,
and ``files.install`` stages ``package.json`` in the project directory. A
``cleanup`` deploy in a ``finally`` removes any leftover global ``minimist``/``ms``
packages and both directories again, so the example is *self-restoring*: even a
main deploy that fails partway leaves the shared hosts clean and a rerun starts
pristine. ``--check``
never bootstraps or cleans: it probes the setup with a dry ``bootstrap`` plan and
only prints the main dry plan when every host already has it.

Both demo families split the client and runtime differently, but once
``provision_npm.py --inventory inventory.json --present True`` has installed
them this script assumes npm is already present and does not provision it
itself. Every request carries ``when=is_ubuntu_or_redhat``: on a host outside
the ``"Ubuntu"`` and ``"RedHat"`` families -- the Alpine demo hosts -- the driver
skips each request without materializing it, so neither the ``npm`` commands nor
the facts behind them run, and plan and log render
``[skipped: when guard is_ubuntu_or_redhat]``. That guard is not cosmetic: the
fact reads are bare ``npm`` invocations, because the baseline's
``requires_command`` gating is deliberately dropped, so on a host without npm
they exit 127 and raise ``CommandNotFoundError``.

Run it with::

    uv run python examples/modules/npm/npm_packages.py --inventory inventory.json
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
    npm,
    op,
    run,
    validate_inventory,
)

# The npm provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_npm`` resolves whether the example is run
# by path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_npm import inventory_parser

# The packages to install and remove again -- one ``<pkg>=<version>`` pin and
# one bare name, so the run shows both of the fact's presence rules. A
# module-level tuple, so the request kwargs stay hashable and identical in the
# prepare and apply phases.
PACKAGES = ("minimist=1.2.8", "ms")

# Everything the global half of the example can leave behind, for the cleanup
# deploy to remove by bare name (removal always sends npm bare names).
GLOBAL_CLEANUP_PACKAGES = ("minimist", "ms")

# An older release of the first package, installed before the ``latest=True``
# upgrade request so there is a real pending update for ``NpmOutdated`` to
# report, and the unpinned name that upgrade and its removal request.
OUTDATED_PACKAGE = ("minimist=1.2.0",)
UPGRADE_PACKAGE = ("minimist",)

# The unprivileged project tree the manifest, ``ci=True`` and project-scope
# requests name. Created by ``bootstrap`` and removed by ``cleanup``.
PROJECT_DIR = "/tmp/reemote-npm-example-project"
PROJECT_MANIFEST_PATH = f"{PROJECT_DIR}/package.json"
PROJECT_MANIFEST = (
    '{\n'
    '  "name": "reemote-npm-example",\n'
    '  "version": "1.0.0",\n'
    '  "private": true,\n'
    '  "dependencies": {\n'
    '    "left-pad": "1.3.0"\n'
    '  },\n'
    '  "devDependencies": {\n'
    '    "ms": "2.1.3"\n'
    '  }\n'
    '}\n'
)
PROJECT_PACKAGE = ("is-number=7.0.0",)

# The relocated global prefix that exercises ``prefix``/``unsafe_perm``/
# ``executable``/``registry`` without needing root. Created by ``bootstrap``
# and removed by ``cleanup``.
PREFIX_DIR = "/tmp/reemote-npm-example-prefix"
PREFIX_PACKAGE = ("left-pad=1.3.0",)
NPM_EXECUTABLE = "npm"
NPM_REGISTRY = "https://registry.npmjs.org"


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision and the
    determinism guard holds. The Ubuntu and RedHat demo hosts are the ones
    ``provision_npm.py`` installs npm on (see the module docstring), so every
    request is guarded to those two families; on the Alpine hosts outside them
    the bare ``npm`` fact reads would fail before doing anything, so the driver
    skips every request instead.
    """
    return host.family in ("Ubuntu", "RedHat")


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Create the example project and relocated-prefix directories.

    The pre-run setup the manifest, ``ci`` and prefix requests need: the
    project directory must exist before ``files.install`` writes the staged
    manifest into it, and the relocated prefix must exist before npm installs
    into it. ``files.directory`` is idempotent on the ``Directory`` fact and
    ``files.install`` on the file's content, so a sweep that died before
    cleanup converges without re-creating either. Every request carries the
    ``when`` guard, so the Alpine hosts are skipped without being touched.
    """
    yield op(
        files.directory,
        name="Create the example project directory",
        path=PROJECT_DIR,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        files.install,
        name="Stage the example package.json",
        content=PROJECT_MANIFEST,
        dest=PROJECT_MANIFEST_PATH,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        files.directory,
        name="Create the relocated npm prefix",
        path=PREFIX_DIR,
        when=is_ubuntu_or_redhat,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove leftover global packages and both example directories again.

    Runs after the main deploy, in a ``finally``: removing any leftover global
    ``minimist``/``ms`` (a no-op when the main run removed them) and both
    ``files.directory`` trees (``rm -rf``, a fact-gated no-op when already
    absent) leaves the shared host exactly as found even after the main deploy
    fails partway.
    """
    yield op(
        npm.packages,
        name="Remove any leftover global packages",
        packages=GLOBAL_CLEANUP_PACKAGES,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        files.directory,
        name="Remove the example project directory",
        path=PROJECT_DIR,
        present=False,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        files.directory,
        name="Remove the relocated npm prefix",
        path=PREFIX_DIR,
        present=False,
        when=is_ubuntu_or_redhat,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Exercise ``npm.packages`` across global, project, manifest and prefix scopes.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError). Each
    pair of identical install/upgrade/remove requests shows idempotence across
    the two phases: prepare plans against the pre-deployment state (the install
    and upgrade pairs plan changes because the packages are not installed yet,
    while the removal pairs plan no change), and apply runs the first request
    against fresh per-step facts and reports the identical repeat as a no-op.
    See the module docstring for the coverage each group provides.

    A global tree lives under npm's root-owned prefix, so global requests are
    elevated; the project directory and relocated prefix belong to the
    connecting user and stay unprivileged.
    """
    yield op(
        npm.packages,
        name="Install minimist and ms globally",
        packages=PACKAGES,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Re-run global install (no-op)",
        packages=PACKAGES,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Remove the global packages again",
        packages=PACKAGES,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Re-run global removal (no-op)",
        packages=PACKAGES,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Install an outdated minimist globally",
        packages=OUTDATED_PACKAGE,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Upgrade unpinned minimist to latest",
        packages=UPGRADE_PACKAGE,
        latest=True,
        ignore_scripts=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Re-run upgrade (no-op)",
        packages=UPGRADE_PACKAGE,
        latest=True,
        ignore_scripts=True,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Remove the upgraded minimist again",
        packages=UPGRADE_PACKAGE,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Re-run upgraded removal (no-op)",
        packages=UPGRADE_PACKAGE,
        present=False,
        sudo=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Install the staged package.json manifest",
        package_json=PROJECT_MANIFEST_PATH,
        ignore_scripts=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Rebuild the project from its lockfile",
        global_=False,
        directory=PROJECT_DIR,
        ci=True,
        ignore_scripts=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Install a project package with production and ignore-scripts",
        packages=PROJECT_PACKAGE,
        global_=False,
        directory=PROJECT_DIR,
        production=True,
        ignore_scripts=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Re-run project install (no-op)",
        packages=PROJECT_PACKAGE,
        global_=False,
        directory=PROJECT_DIR,
        production=True,
        ignore_scripts=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Remove the project package",
        packages=PROJECT_PACKAGE,
        present=False,
        global_=False,
        directory=PROJECT_DIR,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Re-run project removal (no-op)",
        packages=PROJECT_PACKAGE,
        present=False,
        global_=False,
        directory=PROJECT_DIR,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Install a package into the relocated prefix",
        packages=PREFIX_PACKAGE,
        prefix=PREFIX_DIR,
        unsafe_perm=True,
        executable=NPM_EXECUTABLE,
        registry=NPM_REGISTRY,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Re-run relocated prefix install (no-op)",
        packages=PREFIX_PACKAGE,
        prefix=PREFIX_DIR,
        unsafe_perm=True,
        executable=NPM_EXECUTABLE,
        registry=NPM_REGISTRY,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Remove the package from the relocated prefix",
        packages=PREFIX_PACKAGE,
        present=False,
        prefix=PREFIX_DIR,
        unsafe_perm=True,
        executable=NPM_EXECUTABLE,
        registry=NPM_REGISTRY,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        npm.packages,
        name="Re-run relocated prefix removal (no-op)",
        packages=PREFIX_PACKAGE,
        present=False,
        prefix=PREFIX_DIR,
        unsafe_perm=True,
        executable=NPM_EXECUTABLE,
        registry=NPM_REGISTRY,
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
            # Read-only preview: the Directory/File and npm facts gather for
            # real, but no create, install or removal command is sent. The
            # scoped deploy needs the project/prefix directories and the staged
            # manifest to exist already, so report any host missing them
            # instead of bootstrapping.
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
                    "\nExample setup (project directory, package.json or prefix) "
                    "is absent on "
                    + ", ".join(missing)
                    + "; skipping the deploy plan (run without --check to create it)."
                )
                return

            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        # Create the project and prefix directories and stage package.json
        # before the deploy below can name them (see bootstrap()).
        print("\n== Bootstrapping the example setup ==")
        await run(inventory, bootstrap)

        ok = False
        try:
            # --dry: prepare phase only. Facts are still gathered over SSH (the
            # npm ls / npm outdated reads are read-only) so the plan reflects
            # each host's real pre-deployment state; no command that mutates a
            # host is sent. A request the ``when`` guard rejects is planned as
            # [skipped: when guard is_ubuntu_or_redhat] without materializing
            # it, so its fact is not read on that host either.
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
            # Remove leftover global packages and both directories whatever
            # happened above -- the shared host must come back exactly as the
            # sweep found it (see cleanup()). A cleanup failure must not
            # replace the deploy's own error: print it and exit non-zero only
            # when the deploy itself succeeded.
            print("\n== Cleaning up the example setup ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc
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
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed
        # error whose message names the host and the failing command (a
        # missing npm binary surfaces as CommandNotFoundError, a
        # CommandError subclass). Print that message -- no traceback -- and
        # exit non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
