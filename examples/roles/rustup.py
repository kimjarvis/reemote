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

Before the deploy, ``main`` runs a read-only capability gate: the ``rustup`` deb
ships only from Ubuntu 24.04 noble onward (role deviation D8), so on an older
Ubuntu the package request exits 100 with ``Unable to locate package rustup``
while every other family and release succeeds. ``apt-cache policy rustup`` spells
"no candidate" in more than one way -- noble prints ``Candidate:
1.26.0-5ubuntu0.1``, jammy prints no stanza at all -- so the gate parses the
value through :func:`rustup_candidate` instead of matching one literal, and keeps
an Ubuntu entry only when a version is named. RedHat is always kept, since the
AppStream set needs no ``rustup`` candidate, and an inventory holding no
Ubuntu/RedHat host at all skips the gate so the no-op deploy still runs.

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

Undoing the demo
----------------

The program does not leave a Rust toolchain on the hosts: like the apache
example's restore pass, ``main`` ends with an undo pass in a ``finally``, so a
failed or interrupted run tears the demo down too. The pass is a ``run_waves``
over the same inventory that inverts the role's four requests in the reverse
order, and it leads with the role's own barrier: ``cargo``/``rustup`` are the
binaries the crate and toolchain removals drive, and both read through a bare
fact command, so planning either against a host that no longer has the binary
exits 127 rather than reporting "nothing to remove". The pass therefore opens on
the same ``FileExists`` read of :data:`~reemote.roles.rustup.TOOLCHAIN_BINS` the
role closes wave 0 with, and only issues the two removals when the binary is
still there -- which is also the state a converged rerun is in, so a second run
plans nothing instead of failing. The two removals that need a tool still on the
box go first: the crates leave through ``cargo.packages(present=False)`` and the
default toolchain through ``rustup.toolchains(present=False)`` -- the same
operations the role used, now reading the other direction -- before the
``rustup``/compiler packages are handed back with the family's own manager
(``purge=True`` on apt). The build
requirements (``curl``, ``gcc``, ``make``, and ``acl`` on Ubuntu) stay: they are
stock distro tools, the containerd example's dependency precedent. Nothing needs
removing under ``~/.rustup`` or ``~/.cargo`` -- the role never elevates those
requests, and the crate/toolchain removals above are what clean them out.
Every request is fact-gated, so an already-clean host plans nothing, and
unsupported families receive nothing at all.
"""

import asyncio
import json
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any

from reemote import (
    CommandError,
    Host,
    HostConnectionError,
    InventoryError,
    PrivilegeError,
    Shell,
    StageItem,
    apt,
    cargo,
    dnf,
    fact,
    files,
    gather_action,
    op,
    resolve_vars,
    run_waves,
    validate_inventory,
)

# The role module is aliased because ``rustup`` already names the role below --
# the same collision the role's own source resolves with ``rustup_mod``.
from reemote import rustup as rustup_ops
from reemote.roles import RustupVars, rustup
from reemote.roles.rustup import TARGET_FAMILIES, TOOLCHAIN_BINS

# The variables the undo runs on: the model defaults, which is what this demo
# hands the role -- it passes no call-site overrides, so the crates, the
# toolchain alias and both package tables are the shipped ones.
_UNDO_VARS = RustupVars()


def undo_rustup(host: Host) -> Generator[StageItem, Any]:
    """Hand everything the role installed back, in removal order.

    The crates and the toolchain go while ``cargo``/``rustup`` are still
    installed -- they are the removals those binaries perform -- then the
    packages themselves. The branches read only ``host.family`` -- static
    inventory data.

    The pass leads with the role's own D4 barrier, inverted: the crate and
    toolchain operations read the CargoPackages/RustupToolchains facts *while
    being planned*, through a bare ``cargo``/``rustup`` invocation, so on a host
    that has neither binary any more the read exits 127 and the teardown raises
    ``CommandNotFoundError`` where it should report a clean host. The
    ``FileExists`` read of the family's toolchain binary answers first, and the
    two requests behind it only exist once the binary is there -- the same guard
    the role puts in front of the same two operations on the way in.
    """
    if host.family not in TARGET_FAMILIES:
        return
    toolchain_bin = yield fact(files.FileExists, TOOLCHAIN_BINS[host.family])
    if toolchain_bin:
        if _UNDO_VARS.cargo_crates:
            yield op(
                cargo.packages,
                name="Remove the demo's cargo crates",
                packages=_UNDO_VARS.cargo_crates,
                present=False,
            )
        # D7 again: only Ubuntu selects a toolchain alias, so only Ubuntu has one
        # to hand back.
        if host.family == "Ubuntu":
            yield op(
                rustup_ops.toolchains,
                name=f"Remove the {_UNDO_VARS.default_version} toolchain",
                toolchains=(_UNDO_VARS.default_version,),
                present=False,
            )
    packages = _UNDO_VARS.packages_for(host.family)
    if packages:
        # The same family dispatch the role writes, with the apt half carrying
        # ``purge`` -- the removal direction dnf has no equivalent of.
        if host.family == "RedHat":
            yield op(
                dnf.packages,
                name="Remove the Rust packages",
                packages=packages,
                present=False,
                sudo=True,
            )
        else:
            yield op(
                apt.packages,
                name="Remove the Rust packages",
                packages=packages,
                present=False,
                purge=True,
                sudo=True,
            )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the families the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") in TARGET_FAMILIES]
    if not entries:
        print("\n== Undo pass: no Ubuntu/RedHat entries, nothing to hand back ==")
        return
    await run_waves(entries, undo_rustup)
    print("\n== Undo pass: crates, toolchain and Rust packages removed ==")


#: The ``apt-cache policy`` probe the capability gate below runs on each Ubuntu
#: host. Read-only, non-mutating, exits 0 whether or not the package is known, so
#: the gate parses the ``Candidate:`` value out of the stdout and never the exit
#: status. Measured live on the three demo Ubuntus: noble (24.04) prints
#: ``Candidate: 1.26.0-5ubuntu0.1`` and resolute (26.04) ``Candidate: 1.27.1-8``,
#: while jammy (22.04) prints **nothing at all** -- an unknown package name gets no
#: stanza, not a ``Candidate: (none)`` one (issue #123's class 43).
RUSTUP_PROBE = "apt-cache policy rustup"

#: The ``Candidate:`` values that name no installable version: ``(none)`` and
#: ``N/A`` are ``apt-cache``'s own spellings for a known package with no
#: candidate, an empty string is a truncated line. The fourth case -- jammy's --
#: is the line being absent entirely, which :func:`rustup_candidate` reports as
#: ``None``.
UNUSABLE_CANDIDATES = ("", "(none)", "N/A")


def rustup_candidate(stdout: str) -> str | None:
    """The candidate ``apt-cache policy`` named in *stdout*, else ``None``.

    One ``Candidate:`` line is the whole question -- the first one belongs to the
    named package itself -- and any value outside :data:`UNUSABLE_CANDIDATES` is a
    version the archive can install. ``None`` means the probe printed no stanza at
    all, which is the uninstallable case a plain ``"Candidate: (none)" in stdout``
    test misses.
    """
    for line in stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("Candidate:"):
            return stripped.split(":", 1)[1].strip()
    return None


async def rustup_capable(
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """The ``TARGET_FAMILIES`` entries the Rust packages can install on.

    Ubuntu hosts are kept only when ``apt-cache policy rustup`` names a real
    ``Candidate:`` version -- the deb ships from noble (24.04) onward, and every
    other spelling of "no candidate", the empty answer included, is the apt exit
    100 the gate exists to avoid (issue #123's class 43). RedHat hosts are always
    kept, since they install the AppStream ``rust``/``cargo`` set from
    ``baseos``/``appstream`` and no ``rustup`` candidate is needed there. Returns
    ``None`` when the inventory holds no Ubuntu/RedHat entry at all (nothing to
    gate and ``main`` runs its no-op deploy unchanged); otherwise the capable
    subset in inventory order. An empty subset is the blocked case the demo skips.
    Connection handling mirrors :func:`undo_demo`: fresh hosts, one unprivileged
    ``Shell`` action per Ubuntu entry, every connection closed in the
    ``finally``.
    """
    supported = [entry for entry in entries if entry.get("family") in TARGET_FAMILIES]
    if not supported:
        return None
    ubuntu = [entry for entry in supported if entry.get("family") == "Ubuntu"]
    blocked: set[str] = set()
    if ubuntu:
        hosts = [Host.from_inventory(entry) for entry in ubuntu]
        try:
            results = await gather_action(hosts, Shell, command=RUSTUP_PROBE)
        finally:
            await asyncio.gather(*(host.aclose() for host in hosts))
        for entry in ubuntu:
            result = results[entry["host"]]
            # A missing probe result (host unreachable) is treated as capable so
            # the underlying deploy surfaces the real error.
            if not result:
                continue
            candidate = rustup_candidate(result["stdout"])
            # Jammy's answer is the empty case: no ``Candidate:`` line, because
            # the name is unknown to the cache rather than merely candidate-less.
            if candidate is None or candidate in UNUSABLE_CANDIDATES:
                blocked.add(entry["host"])
    return [entry for entry in supported if entry["host"] not in blocked]


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo finally
    # below: while it is still ``None`` no host was contacted, so there is
    # nothing to hand back. ``demo_ok`` distinguishes the two ways the program
    # can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        entries = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(entries)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in entries))

        # Capability gate (issue #120 section 4, repaired for issue #123's class
        # 43): Ubuntu 22.04 jammy's archive carries no ``rustup`` deb -- the
        # package only starts shipping in noble (24.04), so an
        # ``apt.packages(("rustup",))`` install exits 100 with ``Unable to locate
        # package rustup`` on jammy while the other target families and Ubuntu
        # releases succeed unchanged. Read-only ``apt-cache policy rustup`` is the
        # safe probe on the shared demo host, but it answers in *two* spellings:
        # noble prints ``Candidate: 1.26.0-5ubuntu0.1`` and resolute
        # ``Candidate: 1.27.1-8``, while jammy prints nothing at all -- measured
        # live, an empty stdout with exit 0, because an unknown package name gets
        # no stanza. Both are "no candidate"; the gate parses the value instead of
        # grepping for ``Candidate: (none)``, which never matched jammy and so let
        # the abort through. RedHat is always kept (installs the AppStream ``rust``
        # set) and so are the other Ubuntus; only an Ubuntu entry whose ``rustup``
        # deb has no candidate is dropped. Returns ``None`` when the inventory
        # holds no Ubuntu/RedHat host at all -- nothing to gate, the no-op deploy
        # runs unchanged.
        capable = await rustup_capable(entries)
        if capable is not None:
            if not capable:
                print(
                    "\n== Skipped: no Ubuntu/RedHat host in this inventory can install "
                    "the Rust packages -- an Ubuntu older than noble has no ``rustup`` "
                    "deb candidate and RedHat needs the AppStream ``rust`` set, both "
                    "unreachable here =="
                )
                return
            entries = capable

        # Arm the undo pass now that the demo will really deploy (the capability
        # probe above is the only host IO so far). Resolve the role's variables
        # before any further host is contacted: the inventory's rustup role
        # mapping over the model defaults. A rejected value -- an empty
        # default_version, a key that names no field -- raises here, not mid-run.
        inventory = entries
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
        demo_ok = True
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
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded toolchain on an otherwise clean run must fail the program, a
        # teardown hiccup on a failed run must not mask it.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
