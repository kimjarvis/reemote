# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Empty the cargo registry/git caches (or a project's target dir).

This is a *usage* example, not part of the library. It shows how an application
drives reemote's two-phase execution model end to end over a **real SSH
transport** (asyncssh):

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information (address, username and
   client key), which is exactly what JSON expresses -- and validate it up front
   with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Build the deploy script as a generator yielding ``OperationRequest`` objects,
   none of them guarded by a ``when`` predicate, so every host in the inventory
   runs the same three requests.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example uses
the *default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens
an asyncssh connection from its ``connection`` data, gathers facts and runs
commands for real, and ``run`` closes those connections when it finishes. The
inventory is read from ``inventory.json`` in the current working directory; edit
it there to target your machines.

``cargo.cache_clean`` empties the caches cargo keeps under the user's
``$CARGO_HOME`` -- ``registry`` (downloaded crate sources and archives) and
``git`` (cached git checkouts and databases) -- or runs ``cargo clean`` on a
project directory given via ``path``. The operation is deliberately
**stateless**: unlike the design sketch -- which wanted to gate the clean on a
``CargoCacheSize`` fact that reemote does not have -- it always fires when a
direction is selected, exactly like ``dnf.clean`` and ``go.cache_clean``, so any
size or schedule gate belongs in the deploy, not the operation. The plan shows
every selected request as changed; the run log shows the shells actually sent.

The three requests cover the whole option set. The first cleans *both* caches
(``clean_registry``/``clean_git`` are on by default), so the log shows one
guarded ``rm -rf`` chain; the second selects only the registry
(``clean_git=False``), narrowing that chain; the third selects *neither* cache and
gives no ``path`` -- the one honest no-op the operation has, which the plan and
the log both report as ``[no change: no caches or project selected]``. Clearing a
cache is the disruptive half: the next ``cargo install``/``cargo build`` on that
host re-downloads whatever it needs, which costs a shared demo host some time but
breaks nothing, since cargo refills the cache on demand. Each removal sits behind
an ``if [ -d ]`` test, so the compound exits 0 even when a cache was never
populated, and it never touches the config file or the ``bin/`` tree.

No request flags ``sudo``: both cache trees belong to the *connecting user*, and
elevating would empty root's instead. The ``path`` project-clean form (which
*does* invoke ``cargo clean``) is demonstrated by the pytest suite rather than
here; this run only exercises the cache-removal descriptor, whose shell never
calls the ``cargo`` binary at all.

No request carries a ``when`` guard: the deploy runs on every host the shared
``inventory.json`` holds -- the Alpine host, both RedHat hosts and the Ubuntu one
-- because ``cargo.cache_clean`` empties the *connecting user's* ``$CARGO_HOME``
caches the same way on every distribution, and its shell is an ``if [ -d ]``-guarded
``rm -rf`` chain: a host with no cargo home simply answers 0, so neither the
commands nor the plan are per-family work. Plan and log therefore show a line per
host instead of a ``[skipped: when guard ...]`` one. Provisioning is
requested anyway -- ``main`` first awaits ``provision_cargo`` from the sibling
``provision_cargo.py``, which installs that family's own cargo package (``rustup``
via ``apt.packages``, ``cargo`` via ``dnf.packages``, ``cargo`` via
``apk.packages``) idempotently -- so the caches the run clears are real ones
rather than a directory that never existed.

Run it with::

    uv run python examples/modules/cargo/cargo_cache_clean.py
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
    cargo,
    format_log,
    format_plan,
    op,
    run,
    validate_inventory,
)

# The cargo provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_cargo`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_cargo import provision_cargo


def deploy(host: Host) -> Generator[OperationRequest]:
    """Clean both caches, then the registry alone, then nothing.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError). The first
    two requests each select at least one cache and -- because the operation is
    stateless -- report changed on *every* run, dry or applied; that is the whole
    point of the port, so the caller owns any gating. The third selects neither
    cache and no project path and is the deploy-visible no-op that names itself
    in the reason.

    No request is elevated: both caches belong to the connecting user, and a
    ``sudo`` clean would empty root's caches instead.
    """
    yield op(
        cargo.cache_clean,
        name="Clean the registry and git caches",
    )
    yield op(
        cargo.cache_clean,
        name="Clean the registry cache only",
        clean_git=False,
    )
    yield op(
        cargo.cache_clean,
        name="Select nothing (no-op)",
        clean_registry=False,
        clean_git=False,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install the cargo toolchain on every host, by its family's own route,
        # before anything below runs, so the example operates on a real cargo
        # home (see provision_cargo.py).
        print("\n== Provisioning cargo (provision_cargo.py) ==")
        await provision_cargo(inventory)

        # --dry: prepare phase only. The stateless operation consults no fact,
        # so the plan is pure request reading: both selected-cache requests show
        # as changes and nothing is sent. No request carries a ``when`` guard, so
        # every inventory host is planned.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts over SSH. The
        # two cache cleans send their shells; the nothing-selected request logs
        # as a no-op.
        plans, report, _hosts = await run(inventory, deploy)
        print("\n== Run log (apply phase) ==")
        assert report is not None
        print(format_log(report))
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
        # message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
