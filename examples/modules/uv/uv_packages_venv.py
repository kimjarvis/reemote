# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Manage one named virtualenv end to end with ``uv.packages(venv=...)``.

This is a *usage* example, not part of the library. It is the runnable
counterpart to the ``venv=`` prose in ``docs/modules/uv.md``. The sibling
``uv_packages_op.py`` is scoped too -- uv refuses to mutate the bare fallback
interpreter unless told ``--system``, so that example bootstraps its venv in a
separate ``run`` *before* the deploy that names it -- because a scoped read of a
virtual environment that does not exist yet fails on the target: ``uv pip list
--format json --python <missing>`` exits 2, and ``run``'s prepare phase gathers
that read before it has sent anything. Here the deploy creates the venv
*itself* on the inventory hosts, so the ``--python`` flag is really issued,
really scoped and really compared against the environment it mutates.

The wave driver, ``run_waves``, makes that possible. Unlike ``run``, it
materializes and applies one request per step before pulling the next, so there
is no prepare/apply window for the host's state to be stale in: the scoped
``Packages`` read happens *after* ``uv venv`` has run. That per-step ordering is
exactly what a create-then-manage chain needs -- each request below depends on
the state the one before it left behind, which is why they cannot all ride one
``run()``.

The deploy therefore reads as a build-up and a demonstration -- one request per
step, every step inside ``wave 0``, since a wave only ends at a barrier::

    step 1  uv.venv        create /tmp/reemote-uv-example-packages-venv-waves
    step 2  uv.packages    six==1.16.0 into the venv, venv=VENV
    step 3  uv.packages    the same request again  -> [no change]
    step 4  uv.packages    present=False, venv=VENV
    step 5  uv.packages    the same removal again  -> [no change]

The example assumes uv is already provisioned on every inventory host: run the
standalone ``provision_uv.py --inventory inventory.json --present True`` first.
It does not provision uv, Python or pip itself, and it drops the old container
bootstrap: the venv comes from ``uv.venv``, built from the host's interpreter
that uv resolves by default, and only then does ``venv=VENV`` name it to
``uv.packages``. The option rides onto the ``Packages`` fact read *and* every
command as uv's ``--python``, so the listing the operation compares against is
the environment it mutates. The log lines that follow are the point of the
example -- ``uv pip install --no-progress --python
/tmp/reemote-uv-example-packages-venv-waves six==1.16.0``, then the scoped
uninstall fed the *bare* name.

The venv lives in the connecting user's own ``/tmp`` path, so neither the
create, the package commands nor the cleanup need elevation on any family -- no
request carries ``sudo``. Branch-free requests make every host in the inventory
pull the same sequence. After the wave run, ``main`` removes the venv again
with a separate ``uv.venv present=False`` run in a ``finally``, so even a
failed wave leaves the shared hosts free of the example directory. A cleanup
error is printed on its own and never replaces the original wave failure, while
a cleanup failure after a successful wave still exits non-zero.

There is deliberately no ``dry=True`` preview here, unlike the SSH examples. A
dry wave plans the scoped request against pristine state before ``uv venv`` has
applied anything, so the scoped read would run before the venv exists and exit
2 -- the very constraint this script is built around. The no-op repeats are
still shown, because the wave driver re-reads the scoped listing per step:
within one run the second install and the second removal genuinely report ``[no
change: ...]``.

Run it with::

    uv run python examples/modules/uv/uv_packages_venv.py --inventory inventory.json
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
    format_waves,
    op,
    run,
    run_waves,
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

# The virtual environment every scoped request names -- a per-user ``/tmp`` path
# distinct from the sibling examples', so the whole cycle is unprivileged and
# never collides with another script's tree on a shared sweep.
VENV = "/tmp/reemote-uv-example-packages-venv-waves"

# Module-level tuples throughout: ``op()`` builds an ``OperationRequest`` whose
# arguments must stay hashable.
PACKAGES = ("six==1.16.0",)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Create the venv, then manage a package inside it.

    One request per step, in dependency order: each is planned only after the
    previous one has been applied to the host, which is what lets the later
    scoped ``Packages`` read ask about the venv ``uv venv`` just created. The
    body stays branch-free, so every host in the inventory pulls the same
    sequence.
    """
    # 1. The environment the rest of the run targets: ``uv venv``, idempotent on
    #    its own existence probe.
    yield op(uv.venv, name="Create the app venv", path=VENV)
    # 2. The scoped install. ``venv=VENV`` becomes uv's ``--python`` on the
    #    ``Packages`` read and on the install command.
    yield op(
        uv.packages,
        name="Install six into the venv",
        packages=PACKAGES,
        venv=VENV,
    )
    # 3. The same request again: the venv now carries the pin, so the wave
    #    reports no change and sends nothing.
    yield op(
        uv.packages,
        name="Re-run the scoped install",
        packages=PACKAGES,
        venv=VENV,
    )
    # 4. And the scoped removal, fed bare names (``uv pip uninstall`` rejects
    #    ``==`` tokens) with the same ``--python``.
    yield op(
        uv.packages,
        name="Remove six from the venv",
        packages=PACKAGES,
        present=False,
        venv=VENV,
    )
    # 5. Its no-op repeat, proving the removal is scoped too: an unscoped
    #    listing would not know the venv has gone empty again.
    yield op(
        uv.packages,
        name="Re-run the scoped removal",
        packages=PACKAGES,
        present=False,
        venv=VENV,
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
        path=VENV,
        present=False,
    )


async def main(argv: list[str] | None = None) -> None:
    args = inventory_parser().parse_args(argv)
    inventory_path = args.inventory
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print(f"== Inventory loaded from {inventory_path} ==")
        print(", ".join(entry["host"] for entry in inventory))

        ok = False
        try:
            # A single wave-deep run with no barriers: each request is planned
            # and applied in its own step, so the scoped reads see the venv the
            # earlier step created.
            report, _hosts = await run_waves(inventory, deploy)

            print(
                "\n== Wave tree (each request planned after the last was applied) =="
            )
            print(format_waves(report))
            ok = True
        finally:
            # Remove the venv whatever happened above -- the shared hosts must
            # come back exactly as the sweep found them (see cleanup()). A
            # cleanup failure must not replace the wave's own error: print it
            # and exit non-zero only when the wave itself succeeded.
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
