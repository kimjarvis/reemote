# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install, default-select and remove Rust toolchains with ``rustup``.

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

``rustup.toolchains`` installs, updates or removes rustup toolchains and selects
the default. Its idempotence reads the ``RustupToolchains`` fact
(``rustup toolchain list``): ``present=True`` installs only the requested names
the reading lacks, in one batch carrying the optional ``profile``/``components``
/``targets`` flags, and marks ``default`` only when it differs from the current
one; ``present=False`` uninstalls only the requested names it finds installed.
Re-running the same request is therefore a no-op once the host has converged.

The three requests show install, idempotence and removal, and together they
exercise the optional install flags too. The first installs ``stable`` with the
``minimal`` profile and selects it as the default. The second installs
``nightly`` with the ``minimal`` profile plus the optional ``components`` and
``targets`` flags -- ``rust-src`` and the ARM musl triple -- so the
``--component``/``--target`` install-path flags are exercised on a toolchain
that is removed again. The third repeats the same nightly request and is the
honest no-op the apply phase reports (the fresh per-step fact cache re-reads the
listing against the now-installed toolchain); the fourth removes ``nightly``
again (``present=False``), the non-default half of the pair, so the request is
self-restoring -- rustup refuses to uninstall the *default* toolchain, so
``stable`` deliberately stays behind as the host's baseline Rust install. That
one leftover is the whole difference from the package examples: provisioning a
default toolchain *is* the meaningful end state of this operation, and the
shared-host sweep is left with a usable ``stable``, never a mutation that breaks
a later example. A separate ``cleanup`` deploy in a ``finally`` removes
``nightly`` again if the main run fails partway; ``--check`` stops after the
read-only plan and skips cleanup because nothing is applied.

No request flags ``sudo``: ``rustup`` writes the *connecting user's*
``~/.rustup`` tree, and the facts read that same tree, so elevating would manage
root's toolchains instead. One behavior is demonstrated by the pytest suite
rather than here: ``profile``, ``components`` and ``targets`` shape only *new*
installs -- refreshing an existing toolchain's components is
``rustup.components``' job -- and an unknown ``profile`` or a ``default`` given
with ``present=False`` raises ``ValueError`` up front, in the plan rather than
in the SSH shell.

No request carries a ``when`` guard: the deploy runs on every host the supplied
inventory holds -- the Alpine hosts, both RedHat hosts and the Ubuntu hosts --
because ``rustup`` manages the *connecting user's* ``~/.rustup`` tree the same
way on every distribution, so neither the commands nor the fact behind them are
per-family work. Plan and log therefore show a line per host instead of a
``[skipped: when guard ...]`` one. The ``rustup`` commands are not self-guarding,
so on an unprovisioned host they fail with ``CommandNotFoundError``. This
example assumes rustup is already provisioned on every host: run the standalone
``provision_rustup.py --inventory inventory.json --present True`` first. It does
not provision rustup itself -- it only imports the shared ``inventory_parser``
utility from the helper -- and it leaves the supporting software installed.
Note that the provisioning helper installs the *toolchain manager*, not a
toolchain: the first ``RustupToolchains`` reading is only whatever the
connecting user already keeps (``{}`` on a host the examples never touched) and
the first request below is what fetches stable.

Run it with::

    uv run python examples/modules/rustup/rustup_toolchains.py --inventory inventory.json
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

# The baseline toolchain that becomes the default and stays installed, and the
# extra toolchain installed with optional flags and then removed again. All
# module-level constants, so the request kwargs stay hashable and identical in
# the prepare and apply phases.
STABLE = "stable"
NIGHTLY = "nightly"
NIGHTLY_COMPONENTS = ("rust-src",)
NIGHTLY_TARGETS = ("aarch64-unknown-linux-musl",)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install stable, install nightly with flags, no-op re-run, remove nightly.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError). The first
    request installs ``stable`` with the ``minimal`` profile and selects it as
    the default; the second installs ``nightly`` with the optional
    ``components`` and ``targets`` flags; the third carries the same nightly
    arguments and is a no-op in the apply phase once the second landed; the
    fourth removes ``nightly`` (``present=False``) -- safe precisely because
    ``stable`` is the default, so rustup's "cannot uninstall default toolchain"
    guard does not fire.

    No request is elevated: the toolchains live in the connecting user's
    ``~/.rustup`` tree, and ``sudo`` would manage root's instead.
    """
    yield op(
        rustup.toolchains,
        name="Install stable toolchain (baseline)",
        toolchains=(STABLE,),
        profile="minimal",
        default=STABLE,
    )
    yield op(
        rustup.toolchains,
        name="Install nightly with component and target",
        toolchains=(NIGHTLY,),
        profile="minimal",
        components=NIGHTLY_COMPONENTS,
        targets=NIGHTLY_TARGETS,
    )
    yield op(
        rustup.toolchains,
        name="Re-run nightly install (no-op)",
        toolchains=(NIGHTLY,),
        profile="minimal",
        components=NIGHTLY_COMPONENTS,
        targets=NIGHTLY_TARGETS,
    )
    yield op(
        rustup.toolchains,
        name="Remove nightly again",
        toolchains=(NIGHTLY,),
        present=False,
    )


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove nightly again -- the ``present=False`` direction.

    A fact-gated removal, so it is idempotent when the deploy already removed
    the toolchain and cleans up a partial failure that left it installed.
    ``stable`` is the default baseline and deliberately stays.
    """
    yield op(
        rustup.toolchains,
        name="Remove the example nightly toolchain",
        toolchains=(NIGHTLY,),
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
        # toolchain listing is read-only) so the plan reflects each host's real
        # pre-deployment state; no command that mutates a host is sent. No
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
            # Remove any nightly toolchain the deploy left behind -- a partial
            # failure must not pollute the shared hosts. A cleanup failure must
            # not replace the deploy's own error: print it and exit non-zero
            # only when the deploy itself succeeded.
            print("\n== Cleaning up the example nightly toolchain ==")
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
