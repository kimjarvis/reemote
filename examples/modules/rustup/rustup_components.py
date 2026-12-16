# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Add and remove toolchain components with ``rustup component``.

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
2. Build the deploy script as a generator yielding ``OperationRequest`` objects,
   none of them guarded by a ``when`` predicate, so every host in the inventory
   runs the same four requests.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example uses
the *default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens
an asyncssh connection from its ``connection`` data, gathers facts and runs
commands for real, and ``run`` closes those connections when it finishes. The
inventory is read from the file named by ``--inventory``; edit it there to
target your machines.

``rustup.components`` adds or removes components -- ``clippy``, ``rustfmt``,
``llvm-tools``, ``rust-src`` -- of one toolchain. It is the exact sibling of
``rustup.targets``: the idempotence reads the ``RustupComponents`` fact
(``rustup [+<toolchain>] component list --installed``) for the toolchain the
commands mutate, ``present=True`` adds only the missing names in one
``rustup component add`` batch, and ``present=False`` removes only the ones it
reports installed. The comparison is name-for-name against what rustup prints,
and rustup prints a *target-qualified* name for every component that belongs to a
host triple -- ``clippy-x86_64-unknown-linux-gnu`` on the two gnu families,
``rustfmt-x86_64-unknown-linux-musl`` on Alpine -- so the lint components have no
single spelling this example could request on all three families: a bare
``clippy`` would be re-added on every run and never removed again. ``rust-src`` is
the one component rustup's manifest declares target-independent, so it is listed
under its bare name on every host and round-trips honestly through both halves of
the gate.

The requests cover setup, add, idempotence and removal. The first is a
``rustup.toolchains`` request that *installs minimal stable and selects it as
the default* -- so the run behaves the same on a host that has no toolchain yet
and on one that already carries a default-profile stable, and the active
toolchain used below is ``stable``. The second adds ``rust-src`` to ``stable``
using the explicit ``+stable`` selector; the third repeats the same add and is
the honest no-op the apply phase reports; the fourth removes it again
(``present=False``) with ``toolchain`` omitted, so it acts on the *active*
toolchain and exercises both spellings of the operation. The toolchain's
component list ends where the setup step left it -- fully self-restoring. A
separate ``cleanup`` deploy in a ``finally`` removes the component again if the
main run fails partway; ``--check`` stops after the read-only plan and skips
cleanup because nothing is applied.

No request flags ``sudo``: ``rustup component`` writes the *connecting user's*
``~/.rustup`` tree, and the fact reads that same tree, so elevating would manage
root's components instead. The ``+<toolchain>`` selector is rustup's top-level
argument and rides *before* the ``component`` subcommand (``rustup +stable
component add ...``), the grammar the shipped ``RustupComponents`` fact follows.

No request carries a ``when`` guard: the deploy runs on every host the supplied
inventory holds -- the Alpine hosts, both RedHat hosts and the Ubuntu hosts --
because ``rustup component`` manages the *connecting user's* ``~/.rustup`` tree
the same way on every distribution, so neither the commands nor the fact behind
them are per-family work. Plan and log therefore show a line per host instead of
a ``[skipped: when guard ...]`` one. The ``rustup`` commands are not
self-guarding, so on an unprovisioned host they fail with ``CommandNotFoundError``.
This example assumes rustup is already provisioned on every host: run the
standalone ``provision_rustup.py --inventory inventory.json --present True``
first. It does not provision rustup itself -- it only imports the shared
``inventory_parser`` utility from the helper -- and it leaves the supporting
software installed. The one family-dependent difference is invisible here: the
example asks for the single component rustup spells without a host triple, so
the same name is what the read returns on every family.

Run it with::

    uv run python examples/modules/rustup/rustup_components.py --inventory inventory.json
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
    rustup,
    validate_inventory,
)

# The rustup provisioning helper sits beside this script; add its directory to
# sys.path so ``import provision_rustup`` resolves whether the example is run by
# path or imported by the offline example harness.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
from provision_rustup import inventory_parser

# The one component the run adds to ``stable`` and removes again, and the
# toolchain it is added to: ``rust-src`` is target-independent, so rustup lists it
# under this bare name on every family (see the module docstring). Module-level
# tuple, so the request kwargs stay hashable and identical in the prepare and
# apply phases.
COMPONENTS = ("rust-src",)
TOOLCHAIN = "stable"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure a stable toolchain, add rust-src twice, then remove it.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError). The first
    request is setup (a ``rustup.toolchains`` install of ``stable`` with the
    ``minimal`` profile and default selection, so the active-toolchain request
    below has a default); the second adds the component with the explicit
    ``+stable`` selector, the third is its no-op repeat once it is present, and
    the fourth removes it again (``present=False``) with ``toolchain`` omitted,
    so it addresses the active (``stable``) toolchain.

    No request is elevated: the components live in the connecting user's
    ``~/.rustup`` tree, and ``sudo`` would manage root's instead.
    """
    yield op(
        rustup.toolchains,
        name="Ensure minimal stable toolchain (setup)",
        toolchains=(TOOLCHAIN,),
        profile="minimal",
        default=TOOLCHAIN,
    )
    yield op(
        rustup.components,
        name="Add rust-src",
        components=COMPONENTS,
        toolchain=TOOLCHAIN,
    )
    yield op(
        rustup.components,
        name="Re-run add (no-op)",
        components=COMPONENTS,
        toolchain=TOOLCHAIN,
    )
    yield op(
        rustup.components,
        name="Remove it from the active toolchain",
        components=COMPONENTS,
        present=False,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example component again -- the ``present=False`` direction.

    A fact-gated removal, so it is idempotent when the deploy already removed
    the component and cleans up a partial failure that left it installed.
    """
    yield op(
        rustup.components,
        name="Remove the example component",
        components=COMPONENTS,
        toolchain=TOOLCHAIN,
        present=False,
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
        # installed-component listing is read-only) so the plan reflects each
        # host's real pre-deployment state; no command that mutates a host is
        # sent. No request carries a ``when`` guard, so every inventory host is
        # planned.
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
            # Remove any component the deploy left behind -- a partial failure
            # must not pollute the shared hosts. A cleanup failure must not
            # replace the deploy's own error: print it and exit non-zero only
            # when the deploy itself succeeded.
            print("\n== Cleaning up the example component ==")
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
        # whose message names the host and the failing command (a missing rustup
        # binary surfaces as CommandNotFoundError, a CommandError subclass --
        # and here even the *fact* read raises it, the command being bare).
        # Print that message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
