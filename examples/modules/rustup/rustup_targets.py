# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Add and remove cross-compilation targets with ``rustup target``.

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

``rustup.targets`` adds or removes cross-compilation target triples of one
toolchain. Its idempotence reads the ``RustupTargets`` fact
(``rustup [+<toolchain>] target list --installed``) for exactly the toolchain the
commands will mutate: ``present=True`` adds only the requested triples the fact
lacks, in one ``rustup target add`` batch, and ``present=False`` removes only the
ones it reports installed. Re-running the same request is a no-op once the target
is present.

The requests cover setup, add, idempotence and removal. The first is a
``rustup.toolchains`` request that only *ensures a minimal stable toolchain
exists and is the default* -- a target verb needs an installed toolchain to act
on, and a freshly provisioned rustup has none -- so the operation under demo
below has something to extend. The second adds the ``aarch64-unknown-linux-musl``
triple to ``stable`` using the explicit ``+stable`` selector; the third repeats
the same add and is the honest no-op the apply phase reports; the fourth removes
the target again (``present=False``) with ``toolchain`` omitted, so it acts on
the *active* toolchain (the ``stable`` default the setup request selected) and
exercises both spellings of the operation. The toolchain's target list ends
where the setup step left it -- that triple is fully self-restoring. It is the
triple the example picks for that reason: an ARM musl target is foreign on every
demo family, whereas ``x86_64-unknown-linux-musl`` *is* the Alpine host's own
target, and removing a toolchain's host target succeeds (rustup only warns
"removing the last target") while leaving a toolchain that can no longer build
anything. A separate ``cleanup`` deploy in a ``finally`` removes the target again
if the main run fails partway; ``--check`` stops after the read-only plan and
skips cleanup because nothing is applied.

No request flags ``sudo``: ``rustup target`` writes the *connecting user's*
``~/.rustup`` tree, and the fact reads that same tree, so elevating would manage
root's targets instead. The ``+<toolchain>`` selector is rustup's top-level
argument -- it rides *before* the ``target`` subcommand (``rustup +stable target
add ...``), the grammar the shipped ``RustupTargets`` fact also follows.

No request carries a ``when`` guard: the deploy runs on every host the supplied
inventory holds -- the Alpine hosts, both RedHat hosts and the Ubuntu hosts --
because ``rustup target`` manages the *connecting user's* ``~/.rustup`` tree the
same way on every distribution, so neither the commands nor the fact behind them
are per-family work. Plan and log therefore show a line per host instead of a
``[skipped: when guard ...]`` one. The ``rustup`` commands are not self-guarding,
so on an unprovisioned host they fail with ``CommandNotFoundError``. This
example assumes rustup is already provisioned on every host: run the standalone
``provision_rustup.py --inventory inventory.json --present True`` first. It does
not provision rustup itself -- it only imports the shared ``inventory_parser``
utility from the helper -- and it leaves the supporting software installed.

Run it with::

    uv run python examples/modules/rustup/rustup_targets.py --inventory inventory.json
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

# The one target triple the run adds to ``stable`` and removes again, and the
# toolchain it is added to. Module-level constants, so the request kwargs stay
# hashable and identical in the prepare and apply phases. The triple is the one
# that is foreign on all three families: ``x86_64-unknown-linux-musl`` would be
# the *host* target of the Alpine toolchain, whose removal would leave a rustc
# with no build target at all (see the module docstring).
TARGETS = ("aarch64-unknown-linux-musl",)
TOOLCHAIN = "stable"


def deploy(host: Host) -> Generator[OperationRequest]:
    """Ensure a toolchain, add a target twice, then remove it.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError). The first
    request is setup (a ``rustup.toolchains`` install of ``stable`` with the
    ``minimal`` profile and default selection, so the target verb has a
    toolchain to extend and the active-toolchain request below has a default);
    the second adds the ARM musl triple with the explicit ``+stable`` selector,
    the third is its no-op repeat once it is present, and the fourth removes it
    again (``present=False``) with ``toolchain`` omitted, so it addresses the
    active (``stable``) toolchain, ending the toolchain's target list where it
    began.

    No request is elevated: the targets live in the connecting user's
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
        rustup.targets,
        name="Add the musl target",
        targets=TARGETS,
        toolchain=TOOLCHAIN,
    )
    yield op(
        rustup.targets,
        name="Re-run add (no-op)",
        targets=TARGETS,
        toolchain=TOOLCHAIN,
    )
    yield op(
        rustup.targets,
        name="Remove the musl target from the active toolchain",
        targets=TARGETS,
        present=False,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example target again -- the ``present=False`` direction.

    A fact-gated removal, so it is idempotent when the deploy already removed
    the target and cleans up a partial failure that left it installed.
    """
    yield op(
        rustup.targets,
        name="Remove the example target",
        targets=TARGETS,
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
        # installed-target listing is read-only) so the plan reflects each host's
        # real pre-deployment state; no command that mutates a host is sent. No
        # request carries a ``when`` guard, so every inventory host is planned.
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
            # Remove any target the deploy left behind -- a partial failure must
            # not pollute the shared hosts. A cleanup failure must not replace
            # the deploy's own error: print it and exit non-zero only when the
            # deploy itself succeeded.
            print("\n== Cleaning up the example target ==")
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
