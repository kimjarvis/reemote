# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install, default-select and remove Rust toolchains with ``rustup``.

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

``rustup.toolchains`` installs, updates or removes rustup toolchains and selects
the default. Its idempotence reads the ``RustupToolchains`` fact
(``rustup toolchain list``): ``present=True`` installs only the requested names
the reading lacks, in one batch carrying the optional ``profile``/``components``
/``targets`` flags, and marks ``default`` only when it differs from the current
one; ``present=False`` uninstalls only the requested names it finds installed.
Re-running the same request is therefore a no-op once the host has converged.

The three requests show install, idempotence and removal. The first installs
``stable`` and ``nightly`` with the ``minimal`` profile and selects ``stable`` as
the default; the second repeats the same request and is the honest no-op the
apply phase reports (the fresh per-step fact cache re-reads the listing against
the now-installed toolchains); the third removes ``nightly`` again
(``present=False``), the non-default half of the pair, so the request is
self-restoring -- rustup refuses to uninstall the *default* toolchain, so
``stable`` deliberately stays behind as the host's baseline Rust install. That
one leftover is the whole difference from the package examples: provisioning a
default toolchain *is* the meaningful end state of this operation, and the
shared-host sweep is left with a usable ``stable``, never a mutation that breaks
a later example.

No request flags ``sudo``: ``rustup`` writes the *connecting user's*
``~/.rustup`` tree, and the facts read that same tree, so elevating would manage
root's toolchains instead. One behavior is demonstrated by the pytest suite
rather than here: ``profile``, ``components`` and ``targets`` shape only *new*
installs -- refreshing an existing toolchain's components is
``rustup.components``' job -- and an unknown ``profile`` or a ``default`` given
with ``present=False`` raises ``ValueError`` up front, in the plan rather than
in the SSH shell.

No request carries a ``when`` guard: the deploy runs on every host the shared
``inventory.json`` holds -- the Alpine host, both RedHat hosts and the Ubuntu
one -- because ``rustup`` manages the *connecting user's* ``~/.rustup`` tree the
same way on every distribution, so neither the commands nor the fact behind them
are per-family work. Plan and log therefore show a line per host instead of a
``[skipped: when guard ...]`` one. That is safe only because of the provisioning
step below: the ``rustup`` commands are not self-guarding, so on an unprovisioned
host they fail with ``CommandNotFoundError``, and no demo host ships rustup until
it is asked for -- Ubuntu the ``rustup`` deb, Alpine the ``rustup`` apk (whose
only binary is ``rustup-init``, symlinked into place), Enterprise Linux nothing
at all, because no repository there carries a rustup RPM, so upstream's own static
installer is downloaded. ``main`` first awaits ``provision_rustup`` from the
sibling ``provision_rustup.py``, which installs that family's rustup
idempotently, so the run is cheap on a host that already has it. None of the
three downloads a *toolchain* -- fetching one is a network operation no package
performs -- so the first ``RustupToolchains`` reading is only whatever the
connecting user already keeps (``{}`` on a host the examples never touched) and
the first request below is what fetches the pair.

Run it with::

    uv run python examples/modules/rustup/rustup_toolchains.py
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

# The toolchains the run installs -- a module-level tuple, so the request kwargs
# stay hashable and identical in the prepare and apply phases. ``stable`` becomes
# the default (and stays installed as the host baseline); ``nightly`` is added and
# then removed again to show the version-aware removal gate.
TOOLCHAINS = ("stable", "nightly")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the pair with a minimal profile and a default, no-op re-run, remove nightly.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError). The first
    request installs whatever the ``rustup toolchain list`` reading does not
    carry yet and selects ``stable`` as the default; the second carries the same
    arguments and is a no-op in the apply phase once the first landed; the third
    removes ``nightly`` (``present=False``) -- safe precisely because ``stable``
    is the default, so rustup's "cannot uninstall default toolchain" guard does
    not fire.

    No request is elevated: the toolchains live in the connecting user's
    ``~/.rustup`` tree, and ``sudo`` would manage root's instead.
    """
    yield op(
        rustup.toolchains,
        name="Install stable and nightly",
        toolchains=TOOLCHAINS,
        profile="minimal",
        default="stable",
    )
    yield op(
        rustup.toolchains,
        name="Re-run install (no-op)",
        toolchains=TOOLCHAINS,
        default="stable",
    )
    yield op(
        rustup.toolchains,
        name="Remove nightly again",
        toolchains=("nightly",),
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
        # toolchain listing is read-only) so the plan reflects each host's real
        # pre-deployment state; no command that mutates a host is sent. No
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
