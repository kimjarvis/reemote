# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and remove crates with ``cargo install`` and ``cargo uninstall``.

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

``cargo.packages`` is reemote's port of the baseline's ``cargo.packages``: it
installs, upgrades or removes the ``cargo install`` crates on a host, given as
bare crate names or ``<pkg>=<version>`` pins. The operation is idempotent on
the ``CargoPackages`` fact (the ``cargo install --list`` header rows): a
pinned request is present when an installed version satisfies the pin --
verbatim for a literal one, or by ``fnmatch`` for a wildcard such as
``ripgrep=14.1.*`` (issue #81, mirroring ``apt.packages``' #41 and
``dnf.packages``' #80) -- while an unpinned one -- and one pinned to the
special ``latest`` -- is present when the crate is installed at any version, so
re-running is a no-op. The script yields
the *same* install request twice and the *same* removal request twice to show
that idempotence across the two phases: the prepare phase plans both halves of
each pair as changes (nothing is sent yet), while the apply phase runs the first
and reports the second as a no-op, because the fresh per-step fact cache
re-reads the listing against the updated state. Installing and then removing the
same crates makes the example *self-restoring*: it leaves the host's
``~/.cargo`` tree as it found it (as long as the crates were not installed
beforehand), which matters because ``run_examples.py`` sweeps every example over
the same shared hosts.

The two crates show both presence rules. ``xsv=0.13.0`` is reemote's one
user-facing pin spelling -- shared with apt, dnf, apk, npm and go -- and rides
through to the install shell translated into cargo's own grammar as
``xsv@0.13.0`` (the baseline's ``@`` input spelling is deliberately not
accepted); ``cargo-arch`` is unpinned, so it renders as the bare crate name --
cargo resolves the newest version from crates.io, which has no ``latest``
version to name (deliberately unlike go, whose shell demands ``@latest``). Both
are pure Rust with no build script that shells out to a C library, which is what
makes them runnable on all three families: ``cargo install`` compiles from
source, and the heavyweight CLI crates a reader might expect here die on the
musl host -- ``ripgrep``'s allocator and ``cargo-edit``'s TLS bindings both want
native libraries Alpine's default image does not carry -- while these two build
and uninstall in a minute on a two-core machine.

Both install requests pass ``locked=True`` (``cargo install --locked``), which is
unrelated to the pin/unpin demonstration but needed to build across the whole
demo fleet: the pre-noble Ubuntu route in ``provision_cargo.py`` installs the
plain ``cargo`` deb, and jammy's backport ships a 1.75 ``rustc``, so an unpinned
``cargo install cargo-arch`` resolves the newest crate against crates.io's
current dependency graph, where ``textwrap`` 0.16.4 wants ``rustc`` >= 1.88 and
the compile dies with ``error: some crates failed to install``. ``--locked``
still installs that same newest ``cargo-arch`` but builds it against the version
set frozen in the crate's own committed ``Cargo.lock`` -- older ``textwrap``
revisions that compile on 1.75 -- so the run converges on every host while
``cargo-arch`` stays unpinned and keeps showing the newest-version presence
rule. Removal carries no such flag; ``cargo uninstall`` never rebuilds.

Removal is version-aware, the baseline verbatim and deliberately unlike go's
name-based one: cargo tracks its global installs, so a bare name removes the
crate at any version while a pin fires for an installed version it satisfies --
verbatim for a literal pin, by ``fnmatch`` for a wildcard one (issue #81, the
same comparison the presence gate makes) -- and each token keeps its pin in the
command -- the unpinned ``cargo-arch`` leaves nothing behind and
``xsv=0.13.0`` uninstalls as ``xsv@0.13.0``, cargo selecting the
version through its own package-ID spec.

No request flags ``sudo``: ``cargo install`` and ``cargo uninstall`` both act
on the *connecting user's* ``~/.cargo`` tree, and elevating them would install
into root's tree -- one the unprivileged ``CargoPackages`` read never sees. For a
shared installation, ``root="/usr/local"`` passes ``--root /usr/local`` to the
comparison read and both commands, putting binaries in ``/usr/local/bin``; that
root must be writable by the connecting user. The cycle below leaves ``root``
unset so it restores the user's own install tree. ``latest=True`` is
fact-gated and idempotent for registry installs: an installed unpinned request
reads ``CargoAvailableVersion`` and upgrades only when the published version is
not already installed. A current crate yields no command and no change; pinned
requests are never upgraded, and a missing registry answer raises
``OperationError``. Git installs remain unconditional because their installed
source revision is not available as a fact. The pytest suite exercises those
upgrade and convergence paths rather than this self-restoring script.

No request carries a ``when`` guard: the deploy runs on every host the shared
``inventory.json`` holds -- the Alpine host, both RedHat hosts and the Ubuntu one
-- because ``cargo install`` writes the *connecting user's* ``~/.cargo`` tree the
same way on every distribution, so neither the commands nor the fact behind them
are per-family work. Plan and log therefore show a line per host instead of a
``[skipped: when guard ...]`` one. That is safe only because of the
provisioning step below: the install and removal shells are not self-guarding, so
on an unprovisioned host they fail with ``CommandNotFoundError``, and cargo is
*not* installed by default on any demo host -- so this example provisions the
tooling itself before deploying: ``main`` first awaits ``provision_cargo`` from
the sibling ``provision_cargo.py``, which installs that family's own package
(``rustup`` via ``apt.packages``, ``cargo`` via ``dnf.packages``, ``cargo`` via
``apk.packages``) plus the C compiler ``cargo install`` needs to link, each
idempotently, so the run is cheap on a host that already has it. The example
therefore runs even on a host where cargo was never installed.

Run it with::

    uv run python examples/modules/cargo/cargo_packages.py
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

# The crates to install and remove again -- one ``<pkg>=<version>`` pin and one
# bare crate name, so the run shows both of the fact's presence rules. Both are
# pure Rust, so the same pair compiles on the glibc families and on Alpine's
# musl host (see the module docstring). A module-level tuple, so the request
# kwargs stay hashable and identical in the prepare and apply phases.
PACKAGES = ("xsv=0.13.0", "cargo-arch")


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the crates -- twice, to show idempotence -- then remove them.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError). The first
    request installs whatever the ``cargo install --list`` reading does not
    carry yet; the second carries the same arguments and is a no-op in the apply
    phase once the first install landed. The third removes the crates again
    (``present=False``) and the fourth is its no-op repeat, leaving the host's
    ``~/.cargo`` tree as found so the shared-host example sweep is not polluted.

    No request is elevated: both commands work on the connecting user's cargo
    tree, and ``sudo`` would install into root's ``~/.cargo`` instead.
    """
    yield op(
        cargo.packages,
        name="Install xsv and cargo-arch",
        packages=PACKAGES,
        locked=True,
    )
    yield op(
        cargo.packages,
        name="Re-run install (no-op)",
        packages=PACKAGES,
        locked=True,
    )
    yield op(
        cargo.packages,
        name="Remove them again",
        packages=PACKAGES,
        present=False,
    )
    yield op(
        cargo.packages,
        name="Re-run removal (no-op)",
        packages=PACKAGES,
        present=False,
    )


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Install the cargo toolchain on every host, by its family's own route,
        # before anything below reads or mutates cargo state, so the example runs
        # even on a host where cargo was never installed (see provision_cargo.py).
        print("\n== Provisioning cargo (provision_cargo.py) ==")
        await provision_cargo(inventory)

        # --dry: prepare phase only. Facts are still gathered over SSH (the
        # crate listing is read-only) so the plan reflects each host's real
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
        # whose message names the host and the failing command (a missing cargo
        # binary surfaces as CommandNotFoundError, a CommandError subclass --
        # and here even the *fact* read raises it, the command being bare).
        # Print that message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
