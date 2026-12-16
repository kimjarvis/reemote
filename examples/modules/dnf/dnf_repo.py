# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Add a dnf repository ``.repo`` file, with content-based idempotence.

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

The deploy adds the Docker CE repository by constructing its
``/etc/yum.repos.d/DockerCE.repo`` file from ``dnf.repo``'s arguments
(``baseurl``, ``description``, ``gpgkey``). Unlike the baseline -- whose
``dnf.repo`` can also download a remote ``.repo`` file -- reemote has no
download operation, so ``dnf.repo`` takes a repository *name* and builds the
file itself; a URL ``src`` raises ``ValueError``. The ``$releasever`` and
``$basearch`` in the baseurl are dnf's own substitutions: the content rides
the scp transfer as data, so it reaches the file literally and dnf expands
it when it reads the repo.

``dnf.repo`` reads the current file back through the ``DnfRepoFile`` fact and
writes only when the content differs, so re-running is a no-op. The script
yields the *same* repository request twice to show that idempotence across
the two phases: the prepare phase plans both as changes (nothing is written
yet, so both compare against the same pre-deployment file), while the apply
phase writes on the first and reports the second as a no-op, because the
fresh per-step fact cache now sees the file the first step wrote.

The deploy also exercises the extension fields and the removal direction. A
second, disabled example repository (``ReemoteExample``) sets every optional
field -- ``enabled=False``, ``gpgcheck=False``, ``repo_gpgcheck=True``,
``includepkgs="reemote-*"``, ``module_hotfixes=True``, ``priority=10``,
``skip_if_unavailable=True``, ``proxy``, ``proxy_username`` and
``proxy_password`` -- so its generated file carries those lines and is
installed ``0600`` because of the password. It is written twice (the
idempotence repeat) and then removed with ``present=False`` twice; the first
removal deletes the file and the second is a no-op.

Writing under ``/etc/yum.repos.d`` needs root -- the directory is root-owned
-- so the request is flagged ``sudo=True``. One request yields two commands
at different privilege levels: ``DnfRepoUploadCommand`` spools the generated
text to a ``/tmp`` path over scp as the login user (transfers never elevate),
then ``DnfRepoInstallCommand`` runs one elevated ``sh -c`` that creates the
directory, copies the file, chmods it ``0644`` (or ``0600`` when a
``proxy_password`` is set) and removes the spool -- the
``apt.sources_file`` pattern.

The example assumes ``dnf`` is already present on the RedHat hosts (run the
standalone ``provision_dnf.py --inventory inventory.json --present True``
first -- an explicit no-op on RedHat); it does not provision the software
itself. A cleanup pass in a ``finally`` removes both repository files again,
so the example restores ``/etc/yum.repos.d``; ``--check`` stops after the dry
plan, making no host changes and running no cleanup.

Every request also carries ``when=is_redhat``, the declarative eligibility
guard (see ``examples/demonstrations/composition/composed_when_guard.py``).
The predicate reads only **static** inventory data -- ``host.family``, set by
the ``"family"`` key of the inventory entry -- and is a stable module-level
function, so the prepare and apply phases reach the same skip decision. The
driver skips a rejected request without materializing it, so on the Alpine
and Ubuntu hosts neither the commands nor the ``DnfRepoFile`` fact behind
them run, and plan and log render the step as
``[skipped: when guard is_redhat]`` in its lockstep slot. The shared
inventory holds RedHat-family hosts alongside hosts in other families, so the
run visibly writes the repo files on the RedHat hosts and skips every other
one.

Run it with::

    uv run python examples/modules/dnf/dnf_repo.py --inventory inventory.json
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

# The Docker CE repository, described by the arguments dnf.repo turns into an
# /etc/yum.repos.d/DockerCE.repo file. Shared by both requests below so they
# carry identical operation kwargs (only the log ``name`` differs).
DOCKER_REPO = {
    "src": "DockerCE",
    "description": "Docker CE Stable",
    "baseurl": "https://download.docker.com/linux/centos/$releasever/$basearch/stable",
    "gpgkey": "https://download.docker.com/linux/centos/gpg",
}

# A second repository that sets every optional field, including a
# ``proxy_password`` (which makes dnf.repo install the file ``0600``). It is
# disabled and points at a placeholder host, so it is only ever written and
# removed -- never fetched.
REEMOTE_EXAMPLE_REPO = {
    "src": "ReemoteExample",
    "description": "Reemote example repository",
    "baseurl": "https://reemote.example.invalid/repo/$releasever/$basearch/",
    "enabled": False,
    "gpgcheck": False,
    "repo_gpgcheck": True,
    "includepkgs": "reemote-*",
    "module_hotfixes": True,
    "priority": 10,
    "skip_if_unavailable": True,
    "proxy": "http://proxy.example.invalid:3128/",
    "proxy_username": "reemote",
    "proxy_password": "secret",
}


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function -- the two rules every ``when`` predicate follows
    so both deploy phases reach the same eligibility decision. ``dnf`` only
    exists on the RedHat hosts, so the guard keeps the repo writes (and the
    facts they read) off the Alpine and Ubuntu hosts.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Write both repo files -- twice each -- then remove the example repo.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError),
    and identical on every host: eligibility is expressed with the
    ``when=is_redhat`` guard each request carries, not with an ``if``. Each
    write is followed by the same request again, which is a guaranteed no-op
    in the apply phase because the first write is already visible through the
    fresh per-step fact cache. The extended repository is removed with
    ``present=False`` twice -- the first removal deletes the file, the second
    is a no-op -- covering the removal direction as well.

    Writing a ``.repo`` file under root-owned ``/etc/yum.repos.d`` needs root,
    so every request is flagged ``sudo=True`` and the driver elevates its
    command over SSH.
    """
    yield op(
        dnf.repo,
        name="Add Docker CE repo",
        sudo=True,
        when=is_redhat,
        **DOCKER_REPO,
    )
    yield op(
        dnf.repo,
        name="Re-add Docker CE repo (no-op)",
        sudo=True,
        when=is_redhat,
        **DOCKER_REPO,
    )
    yield op(
        dnf.repo,
        name="Add extended example repo",
        sudo=True,
        when=is_redhat,
        **REEMOTE_EXAMPLE_REPO,
    )
    yield op(
        dnf.repo,
        name="Re-add extended example repo (no-op)",
        sudo=True,
        when=is_redhat,
        **REEMOTE_EXAMPLE_REPO,
    )
    yield op(
        dnf.repo,
        name="Remove extended example repo",
        src="ReemoteExample",
        present=False,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.repo,
        name="Re-remove extended example repo (no-op)",
        src="ReemoteExample",
        present=False,
        sudo=True,
        when=is_redhat,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove both repository files this example writes.

    ``dnf.repo(present=False)`` is idempotent -- an absent file yields no
    command -- so the cleanup restores ``/etc/yum.repos.d`` whether or not the
    deploy ran. The Docker CE repo is left in place by the deploy and removed
    here; the extended repo is already removed by the deploy, so its removal
    is a safety no-op.
    """
    yield op(
        dnf.repo,
        name="Remove Docker CE repo",
        src="DockerCE",
        present=False,
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.repo,
        name="Remove extended example repo",
        src="ReemoteExample",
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
            # Remove the repo files whatever happened above -- the shared hosts
            # must come back as the sweep found them (see cleanup()). A cleanup
            # failure must not replace the run's own error: print it and exit
            # non-zero only when the run itself succeeded.
            print("\n== Cleaning up the example repos ==")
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
