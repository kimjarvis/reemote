# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: install httpd and remove its welcome page on real RedHat hosts.

This is a *usage* example, not part of the library. It shows how an
application drives reemote's two-phase execution model end to end over a
**real SSH transport** (asyncssh):

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``) and
   parse it as JSON -- an inventory is just a list of dictionaries, which is exactly
   what JSON expresses -- then validate it up front with ``validate_inventory`` so a
   malformed file fails with an ``InventoryError`` naming the offending entry, *before*
   any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, each guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan (``--check`` stops after the plan), and the
   apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost`` via
``run``'s ``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens an
asyncssh connection from its ``connection`` data, gathers facts and runs commands for
real, and ``run`` closes those connections when it finishes. The inventory is read from
the file named by ``--inventory`` (e.g. ``inventory.json``); edit it to target your
machines.

``run`` is a coroutine (both phases are async), so ``main`` is async and
driven by ``asyncio.run``.

The deploy mirrors the design doc section 9 scenario, adapted to RedHat hosts
(where nginx no longer ships a default site): install httpd, then remove the
default welcome configuration the package drops in ``/etc/httpd/conf.d/`` --
the *next* operation's fresh fact cache sees the file over SSH and removes it.
The deploy then converges on the installed httpd with a wildcard version pin
and drops the package again with ``present=False``, so it leaves the hosts
restored; a cleanup pass in a ``finally`` removes httpd as a safety net.

``dnf.packages`` reads the installed versions through the ``DnfPackages``
fact, so a name pinned as ``<pkg>=<version>`` counts as present when an
installed version satisfies the pin -- verbatim for a literal pin, or by
``fnmatch`` for a wildcard pin such as ``nodejs=16.*`` (Ansible's
``nodejs-16*`` glob spelling, issue #80 mirroring apt's #41; never a
name-only match). ``allow_downgrade=True`` would render ``dnf downgrade
--allowerasing`` for a pinned package whose name is already installed at a
different version -- dnf's dedicated verb for crossing that boundary, since
``dnf install`` alone refuses to and has no equivalent flag; this example
leaves it unset, since the wildcard pin matches the installed httpd 2.x.

Repo scoping has three first-class spellings on ``dnf.packages``:
``repos=(<id>, ...)`` renders ``--disablerepo='*' --enablerepo=<id>...``
(*enable only these*), ``disable_repos=(<id>, ...)`` renders a bare
``--disablerepo=<id>`` per name (*every repo except these* -- Ansible's
``disablerepo: appstream`` shape), and ``enable_repos=(<id>, ...)`` renders
a bare ``--enablerepo=<id>`` per name (*these repos too*, additively --
Ansible's ``yum: enablerepo=<id>``, the postgresql role's
``postgresql_enablerepo``), so none of them has to be smuggled through
``extra_install_args``. ``update_cache=True`` yields a scoped
``dnf -y makecache`` ahead of the transaction -- Ansible's
``update_cache: true`` -- inheriting the same
``repos``/``disable_repos``/``enable_repos`` scoping so the refresh and the
install agree on which repos are in play. The install selects
``repos=("baseos", "appstream")`` with ``update_cache=True`` (so the scoped
``dnf -y makecache`` runs before the transaction), ``nobest=True``,
``allowerasing=True``, ``extra_install_args="--setopt=install_weak_deps=False"``
and ``exclude=("nano",)``; the removal keeps the bare spellings
``disable_repos=("appstream",)`` and ``enable_repos=("baseos",)`` plus
``extra_uninstall_args="-q"``, so both install and remove exercise their
repo-scoping flags and extra-argument fields.

``exclude=(<pkg>, ...)`` renders one ``--exclude=<pkg>`` per name on the
install/downgrade/update transactions -- Ansible's ``yum: exclude=`` (the
postgresql role's ``exclude: python-unversioned-command``) -- keeping the
named packages out of dnf's dependency resolution. Here it is set on the
install and ``latest`` requests (``nano`` is not in httpd's dependency
closure, so the option stays command-scoping). ``latest=True`` reads
``DnfUpgradable`` and upgrades httpd only if a pending update exists, and
``clean=True`` on the wildcard-pin request exercises the unscoped
``dnf clean all`` ahead of the presence check. ``update=True`` (a full system
upgrade) is not exercised here; its ``dnf update -y`` command is the same one
``dnf_update.py`` exercises through ``dnf.update``.

Every request carries ``when=is_redhat``, the declarative eligibility guard
(see ``examples/demonstrations/composition/composed_when_guard.py``). The
predicate reads only **static** inventory data -- ``host.family``, set by the
``"family"`` key of the inventory entry -- and is a stable module-level
function, so the prepare and apply phases reach the same skip decision. The
driver skips a rejected request without materializing it, so on the Alpine
and Ubuntu hosts neither the commands nor the facts behind them run, and
plan and log render the step as ``[skipped: when guard is_redhat]`` in its
lockstep slot. The shared inventory holds RedHat-family hosts alongside hosts
in other families, so the run visibly deploys on the RedHat hosts and skips
every other one.

The example assumes ``dnf`` is already present on the RedHat hosts (run the
standalone ``provision_dnf.py --inventory inventory.json --present True``
first -- an explicit no-op on RedHat); it does not provision the software
itself. ``--check`` stops after the dry plan, making no host changes and
running no cleanup.

Run it with::

    uv run python examples/modules/dnf/dnf_packages.py --inventory inventory.json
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
    dnf,
    files,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The dnf provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_dnf`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_dnf import inventory_parser

HTTPD_WELCOME_CONF = "/etc/httpd/conf.d/welcome.conf"


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. The ``dnf``
    operations below only make sense on a RedHat host, so the guard keeps
    them (and the facts they read) off the Alpine and Ubuntu hosts.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install httpd, converge it with a pin, then remove it again.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError),
    and identical on every host: eligibility is expressed with the
    ``when=is_redhat`` guard each request carries, not with an ``if``.

    The install request exercises the repo scoping, ``update_cache``,
    ``nobest``, ``allowerasing``, ``exclude`` and ``extra_install_args``
    options; its repeat carries the same arguments without ``update_cache`` so
    it is a pure no-op once httpd is installed. ``latest=True`` then asks for
    an upgrade only if one is pending, and the wildcard pin with ``clean=True``
    exercises ``dnf clean all`` plus a satisfied glob pin. Removing the
    welcome configuration and then httpd with ``present=False`` restores the
    host; the removal's repeat is a no-op.

    Every request needs root -- installing and removing system packages and
    removing a root-owned file under ``/etc/httpd/conf.d/`` -- so every one is
    flagged ``sudo=True`` and the driver elevates its command over SSH.
    """
    yield op(
        dnf.packages,
        name="Install httpd from baseos/appstream",
        packages=("httpd",),
        repos=("baseos", "appstream"),
        update_cache=True,
        nobest=True,
        allowerasing=True,
        exclude=("nano",),
        extra_install_args="--setopt=install_weak_deps=False",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Re-install httpd with the same options (no-op)",
        packages=("httpd",),
        repos=("baseos", "appstream"),
        nobest=True,
        allowerasing=True,
        exclude=("nano",),
        extra_install_args="--setopt=install_weak_deps=False",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Upgrade httpd if a newer version is available",
        packages=("httpd",),
        latest=True,
        exclude=("nano",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Converge on the installed httpd 2.x with a wildcard pin after dnf clean",
        packages=("httpd=2.*",),
        clean=True,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        files.file,
        name="Remove welcome configuration",
        path=HTTPD_WELCOME_CONF,
        present=False,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Remove httpd",
        packages=("httpd",),
        present=False,
        disable_repos=("appstream",),
        enable_repos=("baseos",),
        extra_uninstall_args="-q",
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.packages,
        name="Re-remove httpd (no-op)",
        packages=("httpd",),
        present=False,
        disable_repos=("appstream",),
        enable_repos=("baseos",),
        extra_uninstall_args="-q",
        sudo=True,
        when=is_redhat,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove httpd again if the deploy left it installed (safety net).

    ``dnf.packages(present=False)`` is idempotent -- an absent package yields
    no command -- so the cleanup restores the hosts whether or not the deploy
    completed.
    """
    yield op(
        dnf.packages,
        name="Remove httpd",
        packages=("httpd",),
        present=False,
        sudo=True,
        when=is_redhat,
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

        # --dry: prepare phase only. Facts are still gathered over SSH (read-only)
        # so the plan reflects each host's real pre-deployment state; no command
        # that mutates a host is sent. A request the ``when`` guard rejects is
        # planned as [skipped: when guard is_redhat] without materializing it,
        # so its fact is not read on that host either.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        if args.check:
            return

        ok = False
        try:
            # Real run: prepare, then apply in lockstep across hosts over SSH.
            plans, report, _hosts = await run(inventory, deploy)
            print("\n== Run log (apply phase) ==")
            assert report is not None
            print(format_log(report))
            ok = True
        finally:
            # Remove httpd whatever happened above -- the shared hosts must come
            # back as the sweep found them (see cleanup()). A cleanup failure
            # must not replace the run's own error: print it and exit non-zero
            # only when the run itself succeeded.
            print("\n== Cleaning up httpd ==")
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
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
