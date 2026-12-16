# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Drop a dnf repository's cached metadata, scoped to that repo alone.

This is a *usage* example, not part of the library. It shows the
ansible-datadog role's metadata-clean step end to end over a **real SSH
transport** (asyncssh): ensure the repository file with ``dnf.repo``, then
drop its cached metadata with
``dnf.clean(what="metadata", repos=("DockerCE",))`` -- the scoped form of
the role's ``dnf clean metadata --disablerepo="*" --enablerepo=datadog``
command.

Why a dedicated operation: a repo whose *content* moved (the role's case
is an agent major-version downgrade) keeps serving stale cached metadata
until it is explicitly dropped -- dnf's own expiry will not fix a
downgrade. ``dnf.packages(clean=True)`` cannot express this: it is an
unscoped ``dnf clean all`` over every repo's metadata *and* cached
packages. ``dnf.clean`` removes one cache kind (``all``, ``metadata``,
``packages``, ``dbcache`` or ``expire-cache``; anything else raises
``ValueError``), and with ``repos`` set it touches no other repo's cache:
the rendering is
``dnf clean metadata '--disablerepo=*' --enablerepo=DockerCE`` (the disable
flag is shell-quoted whole so the remote shell never globs the ``*``).
dnf re-fetches the metadata on next use; pair this with ``dnf.makecache``
(see ``dnf_makecache.py``) to fetch it immediately, as the role does.

``dnf.clean`` is **non-idempotent** like ``dnf.update``: it reads no fact,
always reports a change and always runs -- the command is itself cheap
when the cache is already empty. The Ansible role gates the clean on the
repo task's ``changed`` flag; reemote cannot gate on a same-deploy write
(a ``when`` predicate must reach the same decision in both phases, and the
repo-file fact flips between prepare and apply), so the clean is
unconditional and sits right after the ``dnf.repo`` request in the same
deploy. The role also marks its step ``failed_when: false``; reemote
keeps its fail-fast convention -- a failing clean raises ``CommandError``
at apply, which ``main`` reports without a traceback.

The deploy exercises every accepted ``what`` kind and both scoping forms:
scoped ``metadata``, ``expire-cache``, ``packages`` and ``dbcache`` requests
against ``DockerCE``, then an unscoped ``clean`` with ``what`` left at its
``all`` default. A cleanup pass in a ``finally`` removes the repo file again,
restoring ``/etc/yum.repos.d``.

The requests carry ``when=is_redhat`` (static inventory data only) and
``sudo=True``: writing the repo file and removing cached data from the shared
cache need root. The script reads the inventory file named by ``--inventory``
(e.g. ``inventory.json``) and validates it up front, runs the prepare phase
(``dry=True``) to print the plan, then the real run -- the same two-phase shape
as ``dnf_repo.py``, whose plain Docker CE arguments it reuses so both agree on
one repo-file content. ``--check`` stops after the dry plan, making no host
changes and running no cleanup.

The example assumes ``dnf`` is already present on the RedHat hosts (run the
standalone ``provision_dnf.py --inventory inventory.json --present True``
first -- an explicit no-op on RedHat); it does not provision the software
itself.

Run it with::

    uv run python examples/modules/dnf/dnf_clean.py --inventory inventory.json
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

# The Docker CE repository -- identical arguments to dnf_repo.py's, so every
# dnf example converges on the same /etc/yum.repos.d/DockerCE.repo content.
DOCKER_REPO = {
    "src": "DockerCE",
    "description": "Docker CE Stable",
    "baseurl": "https://download.docker.com/linux/centos/$releasever/$basearch/stable",
    "gpgkey": "https://download.docker.com/linux/centos/gpg",
}


def is_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"RedHat"`` OS family.

    Reads only static inventory data (``host.family``), never a mutable fact,
    and stays a stable module-level function -- the two rules every ``when``
    predicate follows so both deploy phases reach the same eligibility
    decision. ``dnf`` only exists on the RedHat hosts.
    """
    return host.family == "RedHat"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure the repo file, then drop every cache kind it scopes to.

    Branch-free: the request sequence is identical in both phases and on
    every host; eligibility rides the ``when=is_redhat`` guard. The repo
    write is content-idempotent (a no-op once the file matches), while every
    clean is stateless and runs on every deploy -- the unconditional-refresh
    design, since gating on the same-deploy write would not be
    determinism-safe. ``repos`` is a tuple because ``OperationRequest``
    kwargs must stay hashable. The final clean leaves both ``what`` and
    ``repos`` at their defaults to exercise the unscoped ``dnf clean all``
    form.
    """
    yield op(
        dnf.repo,
        name="Ensure Docker CE repo",
        sudo=True,
        when=is_redhat,
        **DOCKER_REPO,
    )
    yield op(
        dnf.clean,
        name="Drop Docker CE metadata",
        what="metadata",
        repos=("DockerCE",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.clean,
        name="Expire the Docker CE metadata cache",
        what="expire-cache",
        repos=("DockerCE",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.clean,
        name="Drop cached Docker CE packages",
        what="packages",
        repos=("DockerCE",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.clean,
        name="Drop the Docker CE dnf database cache",
        what="dbcache",
        repos=("DockerCE",),
        sudo=True,
        when=is_redhat,
    )
    yield op(
        dnf.clean,
        name="Drop all cached metadata and packages (unscoped)",
        sudo=True,
        when=is_redhat,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the Docker CE repo file this example writes.

    ``dnf.repo(present=False)`` is idempotent -- an absent file yields no
    command -- so the cleanup restores ``/etc/yum.repos.d`` whether or not the
    deploy ran.
    """
    yield op(
        dnf.repo,
        name="Remove Docker CE repo",
        src="DockerCE",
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

        # --dry: prepare phase only. Facts are gathered over SSH (read-only)
        # so the plan reflects real pre-deployment state; nothing that
        # mutates a host is sent. The stateless clean plans as a change on
        # every RedHat host, every run.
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
            # Remove the repo file whatever happened above -- the shared hosts
            # must come back as the sweep found them (see cleanup()). A cleanup
            # failure must not replace the run's own error: print it and exit
            # non-zero only when the run itself succeeded.
            print("\n== Cleaning up the example repo ==")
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
        # Typed host-level failure: print the message, no traceback, and
        # exit non-zero so the failure stays script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())