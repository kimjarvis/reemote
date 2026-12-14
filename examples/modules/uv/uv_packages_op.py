# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and remove uv-managed packages with ``uv pip install``/``uninstall``.

This is a *usage* example, not part of the library. It drives reemote's
two-phase execution model end to end over a **real SSH transport** (asyncssh):

1. Read the target hosts from the inventory file named by ``--inventory`` (e.g.
   ``inventory.json``) -- a list of dictionaries, each a host's name plus its
   SSH ``connection`` data -- and validate it up front with
   ``validate_inventory`` so a malformed file fails with an ``InventoryError``
   before any host is materialized or connected.
2. Build the deploy script as a generator yielding ``OperationRequest``
   objects, none of them guarded by a ``when`` predicate.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` is read-only: it never bootstraps or removes the venv and
   stops after the plan, or reports that the example venv is absent).

Unlike the pytest suite -- which injects ``SimulatedHost`` via ``run``'s
``host_factory`` and never touches the network -- this example uses the
*default* factory (``Host.from_inventory``); each ``Host`` lazily opens an
asyncssh connection, gathers facts and runs commands for real, and ``run``
closes those connections when it finishes.

``uv.packages`` is reemote's port of pyinfra's ``uv.packages``: it installs,
upgrades or removes Python packages given as bare names or ``<pkg>==<version>``
pins, or applies a ``requirements`` file. The operation is idempotent on the
``uv.Packages`` fact (``uv pip list --format json``): a pinned request is
present only when an installed version satisfies the pin -- verbatim for a
literal one, or by ``fnmatch`` for a wildcard such as ``six==1.16.*`` (issue
#82, mirroring ``apt.packages``' #41, ``dnf.packages``' #80 and
``pip.packages``/``apk.packages``' #81) -- an unpinned one when the
name is installed at any version, and a request and a fact entry meet at the
*lowercased* name (uv prints each distribution's canonical name, so there is no
PEP 503 folding here as ``pip.packages`` does). The script yields the *same*
install request twice and the *same* removal request twice to show that
idempotence across the two phases: prepare plans both halves of each pair as
changes (nothing is sent yet), while apply runs the first and reports the
second as a no-op, because the fresh per-step fact cache re-reads the listing
against the updated state. Installing, removing and finally deleting the whole
venv makes the example *self-restoring*: it leaves the host as it found it,
which matters because ``run_examples.py`` sweeps every example over the same
shared hosts.

The pinned ``six==1.16.0`` rides through to the shell exactly as spelled
(``uv pip install --no-progress --python /tmp/reemote-uv-example-packages-venv
six==1.16.0``, then ``uv pip uninstall --no-progress
--python /tmp/reemote-uv-example-packages-venv six`` -- removal feeds uv *bare
names*, since ``uv pip uninstall`` rejects ``==`` requirement tokens); a
wildcard pin such as ``six==1.16.*`` rides through quoted the same way, with no
translation, since PEP 440's prefix is uv's own spelling. Every command keeps
pyinfra's ``--no-progress`` so uv never repaints a progress bar into captured
stdout.

Which environment uv manages is a choice rather than an inference, and on this
host the unscoped form cannot mutate anything: uv reads its fallback
interpreter happily -- ``uv pip list`` reports it, no ``--system`` needed --
but refuses to install into one, exiting 2 with "No virtual environment found;
run `uv venv` to create an environment, or pass `--system`" (verified live on
uv 0.12.21). So the script names its environment instead: a virtual
environment's root directory, ``venv=PACKAGES_VENV``, passed as uv's
``--python`` to the
``Packages`` read *and* to every command, so the listing the operation compares
against is the very environment it mutates. That venv must exist before
``run`` gathers facts, since ``uv pip list --python <missing>`` exits 2 on the
target and the prepare read would fail -- so ``main`` bootstraps it with a
short ``uv.venv`` deploy before the main run and removes it again with a
cleanup deploy when the run is done. ``--check`` never creates or removes that
venv: it probes the venv with a dry bootstrap plan, and only when every host
already has it does it print the scoped deploy plan; otherwise it reports the
hosts where the venv is absent and returns. The sibling ``uv_venv.py`` covers creation
on its own, and ``uv_packages_venv.py`` joins the two on real hosts -- it creates
the venv and then drives the scoped request on ``run_waves``, so every step
lands before the next one is planned. Installing
into a venv under the connecting user's ``/tmp`` is per-user and unprivileged,
so no request carries ``sudo``; managing the *system* interpreter instead would
need ``--system`` and root -- ``sudo`` on the Ubuntu and RedHat hosts, ``doas``
on the sudo-less Alpine one.

No request carries a ``when`` guard: the deploys run on every host the supplied
inventory holds -- the Alpine host, both RedHat hosts and the Ubuntu
one -- because each addresses the same venv through the same ``uv pip`` commands,
and the ``/tmp`` path it names is writable for every SSH user. Plan and log
therefore show four lines per host instead of a ``[skipped: when guard ...]``
one. That is safe only because the hosts are assumed to have uv already
provisioned: run the standalone ``provision_uv.py --inventory inventory.json
--present True`` first. The ``Packages`` read is a bare ``uv pip list --format
json`` (pyinfra's
``requires_command`` gating is deliberately dropped), so on a host with no uv it
exits 127 and the gather raises ``CommandNotFoundError`` before a single change
is planned. This example does not provision uv itself.

Run it with::

    uv run python examples/modules/uv/uv_packages_op.py --inventory inventory.json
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
    format_log,
    format_plan,
    op,
    run,
    uv,
    validate_inventory,
)

# The uv provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_uv`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_uv import inventory_parser

# The package to install and remove again -- pinned so the idempotence is a
# version match rather than a bare name. A module-level tuple, so the request
# kwargs stay hashable and identical in the prepare and apply phases.
PACKAGES = ("six==1.16.0",)

# The venv every request names with ``venv=`` -- created by the ``bootstrap``
# deploy before the main run gathers facts and removed by ``cleanup`` after it
# (see the module docstring). Under the connecting user's ``/tmp`` so the whole
# cycle is unprivileged, and distinct from ``uv_venv.py``'s probe path so the
# two examples never touch each other's tree on a shared sweep.
PACKAGES_VENV = "/tmp/reemote-uv-example-packages-venv"


def bootstrap(host: Host) -> Generator[OperationRequest]:
    """Create the example venv with ``uv.venv``.

    The pre-run step the scoped deploy needs: ``uv pip list --python <path>``
    exits 2 on a missing target, so the venv has to exist before the main
    run's prepare phase reads the ``Packages`` fact. ``uv.venv`` is idempotent
    on its own existence probe, so a sweep that died before cleanup converges
    without re-creating.
    """
    yield op(
        uv.venv,
        name="Create the example venv",
        path=PACKAGES_VENV,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example venv again -- the ``present=False`` direction.

    ``uv.venv`` removal is the whole-tree ``rm -rf`` and is itself idempotent
    (absent path, no change), so the shared host is left exactly as found even
    if the venv never got created.
    """
    yield op(
        uv.venv,
        name="Remove the example venv",
        path=PACKAGES_VENV,
        present=False,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the package -- twice, to show idempotence -- then remove it.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError). Every
    request names ``venv=PACKAGES_VENV``, so the ``Packages`` read and the
    ``uv pip`` commands all address the bootstrap-created environment. The
    first request installs whatever pin the ``Packages`` listing does not carry
    yet; the second carries the same arguments and is a no-op in the apply
    phase once the first install landed it. The third removes the package again
    (``present=False``) and the fourth is its no-op repeat; the venv itself
    leaves with the ``cleanup`` run, leaving the environment as found so the
    shared-host example sweep is not polluted.

    Installing into a venv under the user's ``/tmp`` is unprivileged on every
    family, so no request needs elevation; the *system* interpreter would flag
    ``sudo=True`` (``doas=True`` on Alpine) next to a ``--system``
    ``extra_args``.
    """
    yield op(
        uv.packages,
        name="Install six",
        packages=PACKAGES,
        venv=PACKAGES_VENV,
    )
    yield op(
        uv.packages,
        name="Re-run install (no-op)",
        packages=PACKAGES,
        venv=PACKAGES_VENV,
    )
    yield op(
        uv.packages,
        name="Remove six again",
        packages=PACKAGES,
        present=False,
        venv=PACKAGES_VENV,
    )
    yield op(
        uv.packages,
        name="Re-run removal (no-op)",
        packages=PACKAGES,
        present=False,
        venv=PACKAGES_VENV,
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
            # Read-only preview: the uv.venv existence probe and the scoped
            # Packages read gather facts for real, but no create, install or
            # removal command is sent. A scoped plan needs the venv to exist
            # already, so report any host missing it instead of bootstrapping.
            print("\n== Check (read-only): probing the example venv ==")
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
                    "\nExample venv is absent on "
                    + ", ".join(missing)
                    + "; skipping the scoped plan (run without --check to create it)."
                )
                return

            plans, _, _hosts = await run(inventory, deploy, dry=True)
            print("\n== Plan (prepare phase, --dry) ==")
            print(format_plan(plans))
            return

        # Create the example venv before the deploy below can name it: the
        # prepare-phase ``Packages`` read issues ``--python <path>``, and uv
        # exits 2 on a missing target (see bootstrap()). Nothing is guarded,
        # so the venv is created on every host of the inventory.
        print("\n== Bootstrapping the example venv ==")
        await run(inventory, bootstrap)

        ok = False
        try:
            # --dry: prepare phase only. Facts are still gathered over SSH (the
            # ``uv pip list`` read is read-only) so the plan reflects each host's
            # real pre-deployment state; no command that mutates a host is sent.
            # No request carries a ``when`` guard, so every host gets a plan line
            # for every request.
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
            # Remove the venv whatever happened above -- the shared host must
            # come back exactly as the sweep found it (see cleanup()). A cleanup
            # failure must not replace the deploy's own error: print it and exit
            # non-zero only when the deploy itself succeeded.
            print("\n== Cleaning up the example venv ==")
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
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, and it fails
        # before any host is materialized.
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
