# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``rustup`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.rustup`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``rustup`` role mapping (``requirements``, ``packages``, ``default_version``
   and ``cargo_crates`` -- the fields of
   :class:`~reemote.roles.rustup.RustupVars`) is bound under the bare field
   names, and a bad value raises before any host is contacted.
3. Build the deploy -- ``rustup(vars_set)`` is the role's whole task list, one
   per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs. The role yields a single ``fact(FileExists)`` barrier
   between the package installs and the toolchain/crate requests: the
   ``rustup.toolchains``/``cargo.packages`` operations read the Rust state by
   invoking ``rustup``/``cargo``, so they may only be planned once the binary
   the earlier wave installed provably exists. ``run_waves`` owns the host
   connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.
The factory itself is a plain (non-``async``) function, so ``rustup(vars_set)``
is *called*, not awaited.

Installing and running
----------------------

The role needs no extra: nothing is templated, and the Rust toolchain comes from
the distribution's own packages -- the ``rustup`` deb on Ubuntu, the AppStream
``rust``/``cargo``/``rustfmt``/``clippy`` set on RedHat, which has no ``rustup``
RPM in any EL repository. Run it with::

    uv run python examples/roles/rustup.py

The target needs egress to the distro mirrors (``apt``/``dnf`` install the Rust
packages) and to ``static.rust-lang.org`` (``rustup toolchain install`` fetches
the toolchain, on Ubuntu only) plus ``crates.io`` (``cargo install`` builds the
crates); the ``gcc``/``make`` requirement packages are what the crate builds
compile with. The connecting user must be able to ``sudo`` -- both package
requests are elevated, while the rustup/cargo requests run unprivileged against
the user's own ``~/.rustup``/``~/.cargo``.

``main`` drives the deploy twice: a ``dry=True`` preview first, then the real
apply. The dry pass previews wave 0 (the two package installs) and parks at the
``FileExists`` barrier -- it reads no Rust state, so on a host that does not yet
have the toolchain binary the following requests are never materialized and no
probe exits 127. The real apply runs wave 0, reads the barrier (now true, the
package having installed the binary), then wave 1. A converged rerun is the
honest preview: run the whole program a second time and the apply reports no
change -- the packages are installed, the default toolchain already answers the
``RustupToolchains`` read (Ubuntu) and the crates are in ``cargo install --list``.

Hosts outside the ``"Ubuntu"`` and ``"RedHat"`` target families -- the role's
parity set; Alpine is unsupported upstream -- emit nothing at all: the guard is
the body's opening ``if``, so such a host returns before its first ``yield`` and
appears in no wave. Both families run the same requests through ``dnf`` or
``apt`` under the same names, with two per-family differences: RedHat installs
the AppStream compiler set because no EL repository ships a ``rustup`` RPM, and
it therefore emits no toolchain request -- its ``default_version`` is not
consulted, and a RedHat host pins its compiler through ``packages`` instead.
"""

import asyncio
import json
import sys
from pathlib import Path

from reemote import (
    CommandError,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    resolve_vars,
    run_waves,
    validate_inventory,
)
from reemote.roles import RustupVars, rustup


async def main() -> None:
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's rustup role mapping over the model defaults. A rejected
        # value -- an empty default_version, a key that names no field --
        # raises here, not mid-run.
        vars_set = resolve_vars(RustupVars, "rustup", inventory)

        # The role's whole task list: one per-host generator, four requests at
        # most and one FileExists barrier. A plain (non-async) factory, so it is
        # called, not awaited.
        deploy = rustup(vars_set)

        # Dry preview: wave 0 planned, then parked at the FileExists barrier --
        # the wave-1 requests are never materialized, so a host without the
        # toolchain binary is never probed. run_waves owns hosts and closes them.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, parked at the barrier) ==")
        print(report.tree())

        # Real run: wave 0 (the build requirements, the family's Rust packages),
        # the FileExists barrier, then wave 1 (the default toolchain on Ubuntu,
        # the cargo crates) -- planned only once the binary landed exists.
        report, _hosts = await run_waves(inventory, deploy)
        print("\n== Wave tree (apply phase) ==")
        print(report.tree())
    except (OSError, json.JSONDecodeError) as exc:
        # The inventory file is missing, unreadable or not valid JSON. Python's
        # own message already names the file and the reason, so print just that
        # -- no host was contacted and there is no traceback worth showing.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except InventoryError as exc:
        # The document parsed but did not match the inventory schema. The
        # message names the offending entry by its list index, which is the
        # whole report -- and it fails before any host is materialized.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (ValueError, TypeError) as exc:
        # A rejected role variable: pydantic's ValidationError and a
        # RoleVarsError for an unknown key in the rustup mapping are both a
        # ValueError, and each is raised before any request runs, so nothing is
        # half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # Every host-level failure is a typed error naming the host and the
        # failing command -- a missing sudo for the package requests, or a
        # CommandNotFoundError if a toolchain binary is not on the exec PATH.
        # Print that, no traceback, and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
