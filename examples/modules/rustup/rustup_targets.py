# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Add and remove cross-compilation targets with ``rustup target``.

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
   runs the same four requests.
3. Run the prepare phase to get a plan, and the apply phase to execute it.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example uses
the *default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens
an asyncssh connection from its ``connection`` data, gathers facts and runs
commands for real, and ``run`` closes those connections when it finishes. The
inventory is read from ``inventory.json`` in the current working directory; edit
it there to target your machines.

``rustup.targets`` adds or removes cross-compilation target triples of one
toolchain. Its idempotence reads the ``RustupTargets`` fact
(``rustup [+<toolchain>] target list --installed``) for exactly the toolchain the
commands will mutate: ``present=True`` adds only the requested triples the fact
lacks, in one ``rustup target add`` batch, and ``present=False`` removes only the
ones it reports installed. Re-running the same request is a no-op once the target
is present.

The requests cover setup, add, idempotence and removal. The first is a
``rustup.toolchains`` request that only *ensures a stable toolchain exists* -- a
target verb needs an installed toolchain to act on, and a freshly provisioned
rustup has none -- so the operation under demo below has something to extend.
The second adds the ``aarch64-unknown-linux-musl`` triple to ``stable``; the third
repeats the same add and is the honest no-op the apply phase reports; the fourth
removes the target again (``present=False``), leaving the toolchain exactly as the
setup step created it -- that triple is fully self-restoring. It is the triple the
example picks for that reason: an ARM musl target is foreign on every demo
family, whereas ``x86_64-unknown-linux-musl`` *is* the Alpine host's own target,
and removing a toolchain's host target succeeds (rustup only warns "removing the
last target") while leaving a toolchain that can no longer build anything.

No request flags ``sudo``: ``rustup target`` writes the *connecting user's*
``~/.rustup`` tree, and the fact reads that same tree, so elevating would manage
root's targets instead. The ``+<toolchain>`` selector is rustup's top-level
argument -- it rides *before* the ``target`` subcommand (``rustup +stable target
add ...``), the grammar the shipped ``RustupTargets`` fact also follows.

No request carries a ``when`` guard: the deploy runs on every host the shared
``inventory.json`` holds -- the Alpine host, both RedHat hosts and the Ubuntu
one -- because ``rustup target`` manages the *connecting user's* ``~/.rustup``
tree the same way on every distribution, so neither the commands nor the fact
behind them are per-family work. Plan and log therefore show a line per host
instead of a ``[skipped: when guard ...]`` one. That is safe only because of the
provisioning step below: the ``rustup`` commands are not self-guarding, so on an
unprovisioned host they fail with ``CommandNotFoundError``, and no demo host
ships rustup until it is asked for -- Ubuntu the ``rustup`` deb, Alpine the
``rustup`` apk (whose only binary is ``rustup-init``, symlinked into place),
Enterprise Linux nothing at all, because no repository there carries a rustup
RPM, so upstream's own static installer is downloaded. ``main`` first awaits
``provision_rustup`` from the sibling ``provision_rustup.py``, which installs
that family's rustup idempotently, so the run is cheap on a host that already has
it.

Run it with::

    uv run python examples/modules/rustup/rustup_targets.py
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
from provision_rustup import provision_rustup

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
    request is setup (a ``rustup.toolchains`` install of ``stable`` so the target
    verb has a toolchain to extend); the second adds the ARM musl triple, the
    third is its no-op repeat once it is present, and the fourth removes it again
    (``present=False``), so the toolchain's target list ends where it began.

    No request is elevated: the targets live in the connecting user's
    ``~/.rustup`` tree, and ``sudo`` would manage root's instead.
    """
    yield op(
        rustup.toolchains,
        name="Ensure stable toolchain (setup)",
        toolchains=(TOOLCHAIN,),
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
        name="Remove the musl target",
        targets=TARGETS,
        toolchain=TOOLCHAIN,
        present=False,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install the rustup toolchain manager on every host, by each family's
        # own route, before anything below reads or mutates rustup state, so the
        # example runs even on a host where rustup was never installed (see
        # provision_rustup.py).
        print("\n== Provisioning rustup (provision_rustup.py) ==")
        await provision_rustup(inventory)

        # --dry: prepare phase only. Facts are still gathered over SSH (the
        # installed-target listing is read-only) so the plan reflects each host's
        # real pre-deployment state; no command that mutates a host is sent. No
        # request carries a ``when`` guard, so every inventory host is planned.
        plans, _, _hosts = await run(inventory, deploy, dry=True)
        print("\n== Plan (prepare phase, --dry) ==")
        print(format_plan(plans))

        # Real run: prepare, then apply in lockstep across hosts over SSH.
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
        # whose message names the host and the failing command (a missing rustup
        # binary surfaces as CommandNotFoundError, a CommandError subclass --
        # and here even the *fact* read raises it, the command being bare).
        # Print that message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
