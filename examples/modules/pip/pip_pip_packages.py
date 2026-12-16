# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Example: gather the ``pip.PipPackages`` fact from a disposable virtualenv.

This is a *usage* example, not part of the library. Like
``examples/modules/git/git_git_config.py``, its subject is a single **fact**
read directly over the *real SSH transport* (asyncssh) rather than a two-phase
deploy; ``run`` is used only for the disposable bootstrap, seed and cleanup
deploys:

1. Read the inventory file named by ``--inventory`` (e.g. ``inventory.json``)
   and parse it as JSON -- an inventory is just a list of dictionaries, which
   is exactly what JSON expresses -- then validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   naming the offending entry, *before* any host is materialized or connected.
2. Materialize each entry into a plain ``Host`` with the default
   ``Host.from_inventory`` factory, keeping only the supported-family hosts for
   the fact gather.
3. Bootstrap a disposable venv on every supported-family host -- ``pip.venv``
   under ``op`` with the same ``is_ubuntu_or_redhat`` guard -- so the fact's
   ``<pip> freeze --all`` command has an interpreter to run. Gather
   ``PipPackages`` once before seeding, install ``six==1.16.0`` with
   ``pip.packages``, then gather the fact again, and print both answers with
   ``json.dumps(..., indent=2)``.

``PipPackages`` mirrors the baseline's ``pip.PipPackages`` fact. It runs
``<pip> freeze --all`` (the ``pip`` argument names the environment's
executable; here ``/tmp/reemote-pip-fact-example-venv/bin/pip``) and parses
each ``<name>==<version>`` row into a sorted, unique list of
``PipPackageInfo`` dictionaries: the package ``name`` is PEP 503-normalized,
the ``version`` stays verbatim, and editable/URL rows are skipped. A missing
pip exits 127 and surfaces as ``CommandNotFoundError`` rather than a silently
empty answer.

The venv fixture and its seed package are created and removed by this script
itself: ``bootstrap`` creates ``/tmp/reemote-pip-fact-example-venv`` with
``pip.venv(path=..., python="python3")``, ``seed`` installs ``six==1.16.0``
with ``pip.packages(packages=("six==1.16.0",), pip=...)``, and ``cleanup``
removes the whole tree with ``pip.venv(..., present=False)``. Cleanup runs in
a ``finally`` deploy as a safety net, so the shared host is left as the sweep
found it even if bootstrap, the gather or the seed fails partway; a cleanup
failure does not mask a main failure and exits non-zero after a successful run.
The setup is unprivileged because the venv lives under the SSH user's ``/tmp``,
and every request carries ``when=is_ubuntu_or_redhat`` -- Alpine hosts are
skipped by the guard and never contacted.

The example assumes pip's supporting virtualenv tooling is already
provisioned: run the standalone ``provision_pip.py --inventory inventory.json
--present True`` first. That helper installs ``python3-venv`` and
``python3-virtualenv`` through ``apt.packages`` on Ubuntu and (after EPEL when
needed) ``python3-pip-wheel`` and ``python3-virtualenv`` through
``dnf.packages`` with ``enable_repos=("crb",)`` on RedHat. This example does
not provision it and only imports utility functions from the helper.

The fact gather is read-only and changes nothing except the disposable venv
and seed it creates and removes; it has no ``--check`` switch. Every host's
connection is closed with ``aclose`` once the run finishes. ``gather_fact``
and ``run`` are coroutines, so ``main`` is async and driven by
``asyncio.run``.

Run it with::

    uv run python examples/modules/pip/pip_pip_packages.py --inventory inventory.json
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
    PipPackages,
    PrivilegeError,
    gather_fact,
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

# The disposable venv the fact reads, under the connecting user's /tmp so the
# whole cycle is unprivileged and distinct from the sibling examples' paths.
FACT_VENV = "/tmp/reemote-pip-fact-example-venv"

# Every fact read and seed install targets this venv's pip.
PIP_EXECUTABLE = f"{FACT_VENV}/bin/pip"

# A module-level tuple so the seed request's kwargs stay hashable and identical
# across the prepare and apply phases.
SEED_PACKAGES = ("six==1.16.0",)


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
    """Create the disposable fact-example venv.

    ``<venv>/bin/pip freeze --all`` fails on a missing interpreter, so the venv
    has to exist before the fact gather runs. ``pip.venv`` is idempotent on its
    interpreter probe, so a sweep that died before cleanup converges without
    re-creating it. The request stays guarded to the supported families.
    """
    yield op(
        pip.venv,
        name="Create the fact example venv",
        path=FACT_VENV,
        python="python3",
        when=is_ubuntu_or_redhat,
    )


def seed(host: Host) -> Generator[OperationRequest]:
    """Install the seed package the second fact gather reports."""
    yield op(
        pip.packages,
        name="Seed six in the fact example venv",
        packages=SEED_PACKAGES,
        pip=PIP_EXECUTABLE,
        when=is_ubuntu_or_redhat,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the disposable fact-example venv again.

    ``pip.venv`` removal is the whole-tree ``rm -rf``; it is idempotent (an
    absent path plans no change) and stays guarded to the supported families,
    so the shared host is left exactly as found.
    """
    yield op(
        pip.venv,
        name="Remove the fact example venv",
        path=FACT_VENV,
        present=False,
        when=is_ubuntu_or_redhat,
    )


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    all_hosts: list[Host] = []
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Materialize every inventory entry up front, then filter to the
        # supported families for the fact gather -- gather_fact takes no
        # ``when`` guard, so the host list itself is filtered and the skipped
        # hosts are reported rather than silently omitted.
        all_hosts = [Host.from_inventory(entry) for entry in inventory]
        hosts = [host for host in all_hosts if is_ubuntu_or_redhat(host)]
        skipped = [
            host.name for host in all_hosts if not is_ubuntu_or_redhat(host)
        ]
        if skipped:
            print(
                "\n== Skipped (when guard is_ubuntu_or_redhat): "
                + ", ".join(skipped)
                + " =="
            )

        ok = False
        try:
            print("\n== Bootstrapping the fact example venv ==")
            await run(inventory, bootstrap)

            initial = await gather_fact(hosts, PipPackages, pip=PIP_EXECUTABLE)
            print("\n== Seeding six==1.16.0 in the fact example venv ==")
            await run(inventory, seed)
            seeded = await gather_fact(hosts, PipPackages, pip=PIP_EXECUTABLE)
            ok = True
        finally:
            # Remove the venv whatever happened above -- the shared host must
            # come back exactly as the sweep found it (see cleanup()). A
            # cleanup failure must not replace the run's own error: print it
            # and exit non-zero only when the run itself succeeded.
            print("\n== Cleaning up the fact example venv ==")
            try:
                await run(inventory, cleanup)
            except Exception as exc:
                print(f"\nERROR: cleanup: {exc}", file=sys.stderr)
                if ok:
                    raise SystemExit(1) from exc

        # Print in inventory order (gather_fact keys the results by host name).
        for host in hosts:
            print(f"== {host.name}: pip.PipPackages (before seeding) ==")
            print(json.dumps(initial.get(host.name, []), indent=2))
            print(
                f"== {host.name}: pip.PipPackages (after seeding six==1.16.0) =="
            )
            print(json.dumps(seeded.get(host.name, []), indent=2))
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
    finally:
        # Close every connection the run or gather_fact may have opened,
        # concurrently.
        await asyncio.gather(*(host.aclose() for host in all_hosts))


if __name__ == "__main__":
    asyncio.run(main())
