# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Install and remove crates with ``cargo install`` and ``cargo uninstall``.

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
   runs the same six requests.
3. Run the prepare phase to get a plan, and the apply phase to execute it
   (``--check`` stops after the plan).

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
via ``run``'s ``host_factory`` and never touches the network -- this example uses
the *default* factory (``Host.from_inventory``). Each plain ``Host`` lazily opens
an asyncssh connection from its ``connection`` data, gathers facts and runs
commands for real, and ``run`` closes those connections when it finishes. The
inventory is read from the file named by ``--inventory``; edit it there to
target your machines.

``cargo.packages`` is reemote's port of the baseline's ``cargo.packages``: it
installs, upgrades or removes the ``cargo install`` crates on a host, given as
bare crate names or ``<pkg>=<version>`` pins. The operation is idempotent on
the ``CargoPackages`` fact (the ``cargo install --list`` header rows): a
pinned request is present when an installed version satisfies the pin --
verbatim for a literal one, or by ``fnmatch`` for a wildcard such as
``ripgrep=14.1.*`` (issue #81, mirroring ``apt.packages``' #41 and
``dnf.packages``' #80) -- while an unpinned one -- and one pinned to the
special ``latest`` -- is present when the crate is installed at any version, so
re-running is a no-op. The script yields six branch-free requests: it installs
``PACKAGES`` twice, checks the wildcard pin ``xsv=0.13.*``, re-asserts the
unpinned ``cargo-arch`` with ``latest=True``, then removes ``PACKAGES`` twice.
Prepare reads the pristine crate listing, so the install, wildcard and
``latest`` requests plan changes while both removal requests plan
``[no change: no packages to remove]``; apply runs the first of each pair and
reports the repeat as a no-op against the fresh per-step fact cache. The
wildcard request plans ``xsv@0.13.*`` in prepare and, in apply, converges on the
installed ``xsv`` 0.13.0 through the ``fnmatch`` presence rule; the ``latest``
request plans an install in prepare and, in apply, reads
``CargoAvailableVersion`` (``cargo search cargo-arch --limit 100``) and no-ops
because that newest version is already installed. Installing and then removing
the same crates makes the deploy *self-restoring*, and a separate ``cleanup``
deploy in a ``finally`` removes them again if the main run fails partway: the
host's ``~/.cargo`` tree is left as it found it (as long as the crates were not
installed beforehand), which matters because ``run_examples.py`` sweeps every
example over the same shared hosts.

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

Every install request passes ``locked=True`` (``cargo install --locked``), which
is unrelated to the pin/unpin demonstration but needed to build across the whole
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
not already installed. A current crate yields no command and no change -- the
live ``latest`` request above exercises that convergence -- while pinned
requests are never upgraded and a missing registry answer raises
``OperationError``. Git installs remain unconditional because their installed
source revision is not available as a fact. The pytest suite exercises the
actual upgrade, git, feature, scoped-home/root and error paths.

No request carries a ``when`` guard: the deploy runs on every host the supplied
inventory holds -- the Alpine hosts, both RedHat hosts and the Ubuntu hosts --
because ``cargo install`` writes the *connecting user's* ``~/.cargo`` tree the
same way on every distribution, so neither the commands nor the fact behind them
are per-family work. Plan and log therefore show a line per host instead of a
``[skipped: when guard ...]`` one. The install and removal shells are not
self-guarding, so on an unprovisioned host they fail with
``CommandNotFoundError``. This example assumes cargo is already provisioned on
every host: run the standalone
``provision_cargo.py --inventory inventory.json --present True`` first. It does
not provision cargo itself -- it only imports the shared ``inventory_parser``
utility from the helper -- and it leaves the supporting software installed.

Run it with::

    uv run python examples/modules/cargo/cargo_packages.py --inventory inventory.json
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
from provision_cargo import inventory_parser

# The crates to install and remove again -- one ``<pkg>=<version>`` pin and one
# bare crate name, so the run shows both of the fact's presence rules. Both are
# pure Rust, so the same pair compiles on the glibc families and on Alpine's
# musl host (see the module docstring). A module-level tuple, so the request
# kwargs stay hashable and identical in the prepare and apply phases.
PACKAGES = ("xsv=0.13.0", "cargo-arch")
# A wildcard pin is present once any installed version matches the glob, so
# ``xsv=0.13.*`` converges against the 0.13.0 the first request installed; the
# prepare plan still renders cargo's ``xsv@0.13.*`` token while xsv is absent.
WILDCARD = ("xsv=0.13.*",)
# The unpinned ``latest=True`` request against the crate installed above: prepare
# plans an install, apply reads CargoAvailableVersion and converges on the
# current newest version (the registry comparison) instead of rebuilding it.
LATEST = ("cargo-arch",)


def deploy(host: Host) -> Generator[OperationRequest]:
    """Install the crates, exercise the pin/registry rules, then remove them.

    Branch-free, so the request sequence is identical in the prepare and apply
    phases (a branch on a mutable fact would raise DeterminismError). The first
    request installs ``PACKAGES`` (a literal pin beside an unpinned crate) and
    the second repeats it as an apply-phase no-op. The third checks the wildcard
    pin -- it plans ``xsv@0.13.*`` in prepare and no-ops in apply because
    ``xsv`` 0.13.0 satisfies the glob. The fourth asks for the unpinned
    ``cargo-arch`` with ``latest=True``: prepare plans an install, while apply's
    fresh fact cache sees it installed, reads ``CargoAvailableVersion`` and
    converges on the newest version already present. The fifth removes
    ``PACKAGES`` with ``present=False`` and the sixth is its no-op repeat.
    ``cleanup`` removes the crates once more if the run fails partway, leaving
    the host's ``~/.cargo`` tree as found so the shared-host example sweep is
    not polluted.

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
        name="Check the wildcard pin xsv=0.13.*",
        packages=WILDCARD,
        locked=True,
    )
    yield op(
        cargo.packages,
        name="Check latest for cargo-arch (registry compare)",
        packages=LATEST,
        latest=True,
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


def cleanup(host: Host) -> Generator[OperationRequest]:
    """Remove the example crates again -- the ``present=False`` direction.

    A fact-gated removal, so it is idempotent when the deploy already removed
    them and cleans up a partial failure that left either crate installed.
    """
    yield op(
        cargo.packages,
        name="Remove the example crates",
        packages=PACKAGES,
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
        # crate listing is read-only) so the plan reflects each host's real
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
            # Remove any crate the deploy left behind -- a partial failure must
            # not pollute the shared hosts. A cleanup failure must not replace
            # the deploy's own error: print it and exit non-zero only when the
            # deploy itself succeeded.
            print("\n== Cleaning up the example crates ==")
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
        # whose message names the host and the failing command (a missing cargo
        # binary surfaces as CommandNotFoundError, a CommandError subclass --
        # and here even the *fact* read raises it, the command being bare).
        # Print that message -- no traceback -- and exit non-zero.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
