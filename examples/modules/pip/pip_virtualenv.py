# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Create, reconcile and remove a virtualenv with the ``virtualenv`` tool.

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
   (``--check`` is read-only: it prints the plan and stops before any command
   that mutates a host is sent).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example
uses the *default* factory (``Host.from_inventory``). Each plain ``Host``
lazily opens an asyncssh connection from its ``connection`` data, gathers facts
and runs commands for real, and ``run`` closes those connections when it
finishes.

``pip.virtualenv`` is reemote's port of the baseline's ``pip.virtualenv``:
it creates, reconciles or removes a virtualenv through the standalone
``virtualenv`` tool -- ``virtualenv -p python3 <path>`` here, since
``python="python3"`` names the base interpreter (the tool takes it as
``-p``; the stdlib sibling ``pip.venv`` runs ``<python> -m venv``
instead). The two operations share one reconciliation: idempotence reads a
private guarded probe of the virtualenv's *own* interpreter, so a missing
tree yields the create, an existing tree matching the requested
interpreter at ``major.minor`` is converged, and a mismatch yields a
remove-then-create pair -- the deliberate step beyond the baseline's
existence-only check, which makes a later ``python=`` change a silent
no-op (upstream bug #2028). ``site_packages=True`` and
``always_copy=True`` render the tool's ``--system-site-packages``
and ``--always-copy`` flags. The mismatch branch is not exercised live
because recreate only appears once a different ``python=`` is present; the
rendering is covered by the unit tests.

The script exercises every direction of the operation in one branch-free
sequence, with each changing request repeated so the apply log shows the fresh
per-step fact cache converging:

* Create ``/tmp/reemote-pip-virtualenv-example`` with ``python="python3"``
  (``virtualenv -p python3 <path>``), then its no-op repeat.
* Converge the existing tree with ``python=None``: omitting ``python`` skips
  the interpreter version check, so the same tree is reported as unchanged.
* Create ``/tmp/reemote-pip-virtualenv-flags-example`` with
  ``site_packages=True`` and ``always_copy=True`` (``virtualenv -p python3
  --system-site-packages --always-copy <path>``), then its no-op repeat.
* Create ``/tmp/reemote-pip-virtualenv-default-example`` with ``python=None``:
  unlike the stdlib branch, a fresh ``virtualenv <path>`` call works because
  the tool finds its own default interpreter, so the bare create renders
  without ``-p`` and its repeat is a no-op.
* Remove all three trees with ``present=False`` (the whole-tree ``rm -rf``) and
  repeat each removal to show its no-op.

Creating and then removing all three paths makes the example *self-restoring*:
it leaves each host as it found it, which matters because the shared hosts are
swept by every example. A cleanup deploy in a ``finally`` repeats the three
removals as a safety net if the main deploy fails partway; a cleanup failure
does not mask a main failure and exits non-zero after a successful run.

No request here needs ``sudo``: every path is under the SSH user's own writable
``/tmp``, so the create, the probe reads and the ``rm -rf`` removals all run
unprivileged (creating under a root-owned parent would be the case for flagging
the request ``sudo=True``).

Every request carries ``when=is_ubuntu_or_redhat`` -- a stable module-level
predicate reading the static ``host.family`` -- because ``provision_pip.py``
provisions only the Ubuntu and RedHat hosts. Plan and log show
``[skipped: when guard is_ubuntu_or_redhat]`` for Alpine hosts, which are never
contacted.

The tool itself is the prerequisite, and both supported families ship it under
``python3-virtualenv``: Ubuntu in the deb suite, Enterprise Linux in EPEL (whose
build needs ``python3-wheel-wheel`` from the configured-but-disabled ``crb``
repo, so the provisioning request enables that repo additively). The example
assumes the supporting tooling is present: run the standalone
``provision_pip.py --inventory inventory.json --present True`` first. That
helper installs ``python3-venv`` and ``python3-virtualenv`` through
``apt.packages`` on Ubuntu and (after EPEL when needed) ``python3-pip-wheel``
and ``python3-virtualenv`` through ``dnf.packages`` with ``enable_repos=("crb",)``
on RedHat. This example does not provision it and only imports utility functions
from the helper.

Run it with::

    uv run python examples/modules/pip/pip_virtualenv.py --inventory inventory.json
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

# The example virtualenvs: their own /tmp paths, so a sweep never collides with
# the sibling examples' paths. Module-level strings, so the request kwargs stay
# hashable and identical in the prepare and apply phases.
VENV_PATH = "/tmp/reemote-pip-virtualenv-example"
FLAGS_VENV_PATH = "/tmp/reemote-pip-virtualenv-flags-example"
DEFAULT_VENV_PATH = "/tmp/reemote-pip-virtualenv-default-example"

# The base interpreter to reconcile against: naming one activates the
# interpreter check -- the probe's answer for the existing tree is compared
# with this interpreter's own version at major.minor. The tool takes it as -p.
PYTHON = "python3"


def is_ubuntu_or_redhat(host: Host) -> bool:
    """``when`` guard: the host belongs to the ``"Ubuntu"`` or ``"RedHat"`` family.

    Reads only static inventory data (``host.family``, set by the ``"family"``
    key of the inventory entry), never a mutable fact, and stays a stable
    module-level function so both deploy phases reach the same eligibility
    decision. The Ubuntu and RedHat demo hosts are the ones ``provision_pip.py``
    provisions with the ``virtualenv`` tool; Alpine hosts are skipped without
    being contacted.
    """
    return host.family in SUPPORTED_FAMILIES


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove all three example virtualenvs again.

    ``pip.virtualenv`` removal is the whole-tree ``rm -rf``; it is idempotent
    (an absent path plans no change) and stays guarded to the supported
    families, so the shared host is left exactly as found even if the main
    deploy never created any tree.
    """
    yield op(
        pip.virtualenv,
        name="Remove the example virtualenv",
        path=VENV_PATH,
        present=False,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.virtualenv,
        name="Remove the flags example virtualenv",
        path=FLAGS_VENV_PATH,
        present=False,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.virtualenv,
        name="Remove the default example virtualenv",
        path=DEFAULT_VENV_PATH,
        present=False,
        when=is_ubuntu_or_redhat,
    )


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create, converge and remove all three example virtualenvs.

    Branch-free, so the request sequence is identical in the prepare and
    apply phases (a branch on a mutable fact would raise DeterminismError);
    every request carries ``when=is_ubuntu_or_redhat``. The first pair creates
    the default tree with ``python="python3"`` and repeats it to show the apply
    phase's no-op; the next request converges the existing tree with
    ``python=None`` (no interpreter check); the flags pair renders
    ``--system-site-packages`` and ``--always-copy``; the default pair shows a
    fresh ``virtualenv <path>`` create without ``-p``; the removal pairs
    exercise the whole-tree ``rm -rf`` and its no-op. All three paths leave
    removed, so the shared host is left as found.
    """
    yield op(
        pip.virtualenv,
        name="Create the example virtualenv",
        path=VENV_PATH,
        python=PYTHON,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.virtualenv,
        name="Re-run create (no-op)",
        path=VENV_PATH,
        python=PYTHON,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.virtualenv,
        name="Converge the existing virtualenv without an interpreter check",
        path=VENV_PATH,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.virtualenv,
        name="Create the flags virtualenv with site packages and copies",
        path=FLAGS_VENV_PATH,
        python=PYTHON,
        site_packages=True,
        always_copy=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.virtualenv,
        name="Re-run flags create (no-op)",
        path=FLAGS_VENV_PATH,
        python=PYTHON,
        site_packages=True,
        always_copy=True,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.virtualenv,
        name="Create the default virtualenv without an interpreter",
        path=DEFAULT_VENV_PATH,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.virtualenv,
        name="Re-run default create (no-op)",
        path=DEFAULT_VENV_PATH,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.virtualenv,
        name="Remove the example virtualenv",
        path=VENV_PATH,
        present=False,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.virtualenv,
        name="Re-run removal (no-op)",
        path=VENV_PATH,
        present=False,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.virtualenv,
        name="Remove the flags example virtualenv",
        path=FLAGS_VENV_PATH,
        present=False,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.virtualenv,
        name="Re-run flags removal (no-op)",
        path=FLAGS_VENV_PATH,
        present=False,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.virtualenv,
        name="Remove the default example virtualenv",
        path=DEFAULT_VENV_PATH,
        present=False,
        when=is_ubuntu_or_redhat,
    )
    yield op(
        pip.virtualenv,
        name="Re-run default removal (no-op)",
        path=DEFAULT_VENV_PATH,
        present=False,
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

        # --dry: prepare phase only. Facts are still gathered over SSH (the
        # guarded interpreter probe is read-only) so the plan reflects each
        # host's real pre-deployment state; no mutating command is sent.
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
            # Remove all three trees whatever happened above -- the shared host
            # must come back exactly as the sweep found it (see cleanup()). A
            # cleanup failure must not replace the deploy's own error: print it
            # and exit non-zero only when the deploy itself succeeded.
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
