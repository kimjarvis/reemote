# Copyright (c) 2026 Kim Jarvis.
# SPDX-License-Identifier: EPL-2.0

"""Run the ``repo_remi`` role against an inventory, end to end.

This is a *usage* example, not part of the library. The role itself lives in
:mod:`reemote.roles.repo_remi`; this script is the runnable artifact -- a plain
``main()`` that does what every reemote program does, with no shared runner and
no framework:

1. Read the target hosts from ``inventory.json`` in the current working
   directory -- an inventory is just a list of dictionaries, each holding a
   host's name plus its SSH ``connection`` information -- and validate it up
   front with ``validate_inventory``, so a malformed file fails with an
   ``InventoryError`` naming the offending entry before any host is materialized
   or connected.
2. Resolve the role's variables with ``resolve_vars``: the inventory entry's
   ``remi`` role mapping (``repo_url``, ``repo_gpg_key_url`` -- the two fields
   of :class:`~reemote.roles.repo_remi.RemiVars`) is bound under the bare field
   names, and a bad value raises before any host is contacted. No call-site
   ``overrides`` are passed here, so precedence is just model defaults < the
   inventory role mapping.
3. Build the deploy -- ``repo_remi(vars_set)`` is the role's whole task list,
   one per-host generator -- and drive it with ``run_waves``, the barrier-aware
   driver a role needs: its distribution read, its repo-file ``stat`` and its
   control-side key fetch are barriers *inside* the body, not separate ``run()``
   calls. ``run_waves`` owns the host connections and closes them itself.

Unlike the pytest suite -- which injects the test framework's ``SimulatedHost``
and never touches the network -- this example uses the *default* factory
(``Host.from_inventory``): each plain ``Host`` lazily opens an asyncssh
connection from its ``connection`` data, gathers facts and runs commands for
real. Edit ``inventory.json`` in the current working directory to target your
machines.

``run_waves`` is a coroutine, so ``main`` is async and driven by ``asyncio.run``.

Installing and running
----------------------

The role needs no extra, but it reads the GPG key and the release RPM
**control-side** (``files.fetch_url`` / ``files.download``), so the machine
running this script -- not the target host -- needs egress to
``rpms.remirepo.net``. Run it with::

    uv run python examples/roles/repo_remi.py

``main`` drives the deploy twice, exactly like an operation example: a
``dry=True`` preview first, then the real apply. The dry pass is one wave deep --
and because the role's very first item is the ``LinuxDistribution`` barrier, it
parks there at once (``barrier: LinuxDistribution -> unknown until run``),
reading no state, fetching nothing and applying no request. A converged rerun is
the honest preview: run the whole program a second time and it reports no change
at all, because the repo file the release RPM ships already exists, so the
install stage yields nothing -- this role has no configure stage to re-verify.

Hosts outside the ``"RedHat"`` family emit nothing at all -- the role's family
guard is its body's opening ``if``, so such a host returns before its first
``yield`` and appears in no wave. Remi's repository exists only for the RHEL
family, so an Ubuntu or Alpine host is skipped rather than served a different
vendor repository.

Undoing the demo
----------------

Like the apache example's restore pass, ``main`` ends with an undo pass in a
``finally``, so a failed or interrupted run tears the demo down too. The pass is
two kinds of request and no barrier: the release package the staged RPM laid --
``dnf.packages(present=False)``, which takes ``/etc/yum.repos.d``'s repository
files with it, because the RPM owns them -- and the GPG key the role imported.
The role removes its own ``/tmp`` spool as its last task, so nothing staged has
to be cleaned here, and the ``enabled`` flag the configure stage tunes is a line
inside a file that is about to disappear.

The key removals sweep :data:`~reemote.roles.repo_remi.REMI_KEY_IDS` rather than re-deriving
the host's major version: every ``dnf.key(present=False)`` reads the rpm keyring
first, so the ids this host never imported plan nothing and the pass needs no
``LinuxDistribution`` barrier of its own.

What is deliberately left installed is anything the operator installed *from* the
repository. The demo's own transaction was the release package; chasing reverse
dependencies would have the teardown uninstall software it never put there.

The three files the release RPM owns (``remi``, ``remi-modular``, ``remi-safe``)
are one package's payload, so the single removal below takes all three; a
half-cleaned ``remi.repo`` is exactly what an rpm-level teardown must
avoid.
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
    OperationRequest,
    PrivilegeError,
    dnf,
    op,
    resolve_vars,
    run,
    run_waves,
    validate_inventory,
)
from reemote.roles import RemiVars, repo_remi
from reemote.roles.repo_remi import REMI_KEY_IDS

# The package the staged release RPM lays, named by the role's own
# ``package=`` identity hint. It owns every ``remi*.repo`` file, so the
# one removal below is the whole repository teardown.
RELEASE_PACKAGE = "remi-release"


def undo_repo_remi(host: Host) -> Generator[OperationRequest]:
    """Uninstall the release package, forget the keys it imported.

    Static names throughout, so the pass is one wave: the package comes from
    the role's ``dnf.rpm(package=)`` hint and the key ids from the pinned
    table. Each request is fact-gated.
    """
    if host.family != "RedHat":
        return
    yield op(
        dnf.packages,
        name="Remove the remi release package.",
        packages=(RELEASE_PACKAGE,),
        present=False,
        sudo=True,
    )
    for key_id in REMI_KEY_IDS.values():
        yield op(
            dnf.key,
            name=f"Remove the remi GPG key ({key_id}).",
            keyid=key_id,
            present=False,
            sudo=True,
        )


async def undo_demo(inventory: list[dict[str, Any]]) -> None:
    """Run the undo deploy over the RedHat hosts the role actually served."""
    entries = [entry for entry in inventory if entry.get("family") == "RedHat"]
    if not entries:
        print("\n== Undo pass: no RedHat entries, nothing to hand back ==")
        return
    await run(entries, undo_repo_remi)
    print("\n== Undo pass: remi-release and its GPG keys removed ==")


async def main() -> None:
    # Armed as soon as a validated inventory exists and read by the undo finally
    # below: while it is still ``None`` no host was contacted, so there is
    # nothing to hand back. ``demo_ok`` distinguishes the two ways the program
    # can fail -- see the ``finally``.
    inventory: list[dict] | None = None
    demo_ok = False
    try:
        inventory = json.loads(Path("inventory.json").read_text(encoding="utf-8"))
        validate_inventory(inventory)
        print("== Inventory loaded from inventory.json ==")
        print(", ".join(entry["host"] for entry in inventory))

        # Resolve the role's variables before any host is contacted: the
        # inventory's remi role mappings over the model defaults. A rejected
        # value -- or a key that names no field -- raises here, not mid-run.
        vars_set = resolve_vars(RemiVars, "remi", inventory)
        # The role's whole task list: one per-host generator, barriers and all.
        # A plain (non-async) factory, so it is called, not awaited.
        deploy = repo_remi(vars_set)

        # Dry preview: one wave deep. The role's first item is the
        # LinuxDistribution barrier, so the run parks there before reading any
        # state, fetches nothing and applies nothing. run_waves owns the hosts it
        # materializes and closes them itself.
        report, _hosts = await run_waves(inventory, deploy, dry=True)
        print("\n== Wave tree (dry preview, one wave deep) ==")
        print(report.tree())

        # Real run: every wave, planned and applied in lockstep across hosts
        # over SSH, each barrier closing its own wave.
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
        # A rejected role variable (pydantic's ValidationError and a RoleVarsError
        # for an unknown key in the remi mapping are both a ValueError), or the
        # role body's own hard error: the machine is not RHEL-family, or its
        # major version has no pinned Remi key id. Each is raised after the
        # distribution barrier and before any request runs, so nothing is
        # half-applied.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except (CommandError, HostConnectionError, PrivilegeError) as exc:
        # The library already reports every host-level failure as a typed error
        # whose message names the host and the failing command. Print that
        # message -- no traceback -- and exit non-zero so the failure stays
        # script-visible.
        print(f"\nERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    finally:
        # The undo pass the restructure is for: it runs whether the demo
        # converged, raised one of the errors above or was cut short between
        # two waves by Ctrl-C. Broad ``Exception`` catching, ``demo_ok``-gated
        # re-raise: same contract as the apache example's restore finally -- a
        # stranded third-party repository on an otherwise clean run must fail
        # the program.
        if inventory is not None:
            try:
                await undo_demo(inventory)
            except Exception as exc:
                print(f"ERROR: undo pass: {exc}", file=sys.stderr)
                if demo_ok:
                    raise SystemExit(1) from exc


if __name__ == "__main__":
    asyncio.run(main())
